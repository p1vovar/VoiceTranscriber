from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import webview
from webview.dom import DOMEventHandler

from .audio_recorder import AudioRecorder
from .config import (
    DEFAULT_SETTINGS,
    DEFAULT_TRANSCRIPTS_DIR,
    FONTS_DIR,
    THEMES_DIR,
    build_export_content,
    ensure_directories,
    format_transcript_with_speakers,
    load_history,
    load_settings,
    sanitize_filename,
    save_history,
    save_settings,
)
from .transcriber import AVAILABLE_MODELS, WhisperEngine

MEDIA_EXTENSIONS = {
    ".mp3",
    ".wav",
    ".ogg",
    ".flac",
    ".m4a",
    ".aac",
    ".wma",
    ".opus",
    ".mp4",
    ".mkv",
    ".mov",
    ".avi",
    ".webm",
}

FONT_EXTENSIONS = {".ttf", ".otf", ".woff2", ".woff"}


class HotkeyManager:
    """Optional global hotkey listener using pynput."""

    def __init__(self, on_trigger: Any) -> None:
        self._on_trigger = on_trigger
        self._listener: Any = None
        self._lock = threading.Lock()

    @staticmethod
    def _to_pynput_combo(combo: str) -> str:
        parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
        mapped = []
        for p in parts:
            if p in ("ctrl", "control"):
                mapped.append("<ctrl>")
            elif p == "alt":
                mapped.append("<alt>")
            elif p == "shift":
                mapped.append("<shift>")
            elif p in ("win", "cmd", "super"):
                mapped.append("<cmd>")
            elif len(p) > 1:
                mapped.append(f"<{p}>")
            else:
                mapped.append(p)
        return "+".join(mapped)

    def configure(self, enabled: bool, combo: str) -> None:
        with self._lock:
            self.stop()
            if not enabled or not combo.strip():
                return
            try:
                from pynput import keyboard

                pynput_combo = self._to_pynput_combo(combo)
                self._listener = keyboard.GlobalHotKeys(
                    {pynput_combo: self._on_trigger}
                )
                self._listener.start()
            except Exception:
                self._listener = None

    def stop(self) -> None:
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:
                pass
            self._listener = None


class TranscriberAPI:
    def __init__(
        self,
        *,
        web_url: str = "",
        on_window_shown: Callable[[webview.Window, str], None] | None = None,
    ) -> None:
        ensure_directories()
        self._window: webview.Window | None = None
        self._settings_window: webview.Window | None = None
        self._web_url: str = web_url
        self._on_window_shown = on_window_shown
        self._settings: dict[str, Any] = load_settings()
        self._history: list[dict[str, Any]] = load_history()
        self._recorder = AudioRecorder()
        self._engine = WhisperEngine()
        self._transcribing = False
        self._state_lock = threading.Lock()
        self._live_stop = threading.Event()
        self._live_lock = threading.Lock()
        self._append_target_id: str | None = None
        self._hotkey = HotkeyManager(self._on_global_hotkey)
        self._hotkey.configure(
            bool(self._settings.get("hotkey_enabled")),
            str(self._settings.get("hotkey_combo", "ctrl+alt+r")),
        )

    def _notify_window_shown(self, window: webview.Window, title: str) -> None:
        if self._on_window_shown is None:
            return
        try:
            self._on_window_shown(window, title)
        except Exception:
            pass

    def _bind_drag_and_drop(self, window: webview.Window) -> None:
        def on_dragover(e: dict) -> None:
            pass

        def on_drop(e: dict) -> None:
            files = (e.get("dataTransfer") or {}).get("files") or []
            for f in files:
                full_path = f.get("pywebviewFullPath")
                if full_path:
                    res = self.transcribe_file_path(full_path)
                    if not res.get("ok") and res.get("error"):
                        self._emit("transcribe_error", {"error": res["error"]})
                    break

        try:
            window.dom.document.events.dragover += DOMEventHandler(
                on_dragover, prevent_default=True, stop_propagation=False
            )
            window.dom.document.events.drop += DOMEventHandler(
                on_drop, prevent_default=True, stop_propagation=False
            )
        except Exception:
            pass

    def create_main_window(
        self,
        *,
        title: str = "Voice Transcriber",
        width: int = 1240,
        height: int = 820,
        min_size: tuple[int, int] = (920, 620),
        hidden: bool = False,
    ) -> webview.Window:
        if self._window is not None:
            return self._window
        window = webview.create_window(
            title=title,
            url=self._web_url,
            js_api=self,
            width=width,
            height=height,
            min_size=min_size,
            background_color="#080c14",
            text_select=True,
            hidden=hidden,
        )
        self._window = window

        def on_shown() -> None:
            self._notify_window_shown(window, title)

        def on_loaded() -> None:
            self._notify_window_shown(window, title)
            self._bind_drag_and_drop(window)

        def on_closed() -> None:
            self.shutdown()

        window.events.shown += on_shown
        window.events.loaded += on_loaded
        window.events.closed += on_closed
        return window

    def open_settings_window(self) -> dict[str, Any]:
        """Open Settings as a real detached native Windows window."""
        if self._settings_window is not None:
            try:
                self._settings_window.restore()
                self._settings_window.show()
                return {"ok": True, "reused": True}
            except Exception:
                self._settings_window = None

        if not self._web_url:
            return {"ok": False, "error": "URL интерфейса не задан"}

        settings_url = f"{self._web_url}#settings"
        settings_title = "Настройки - Voice Transcriber"
        win = webview.create_window(
            title=settings_title,
            url=settings_url,
            js_api=self,
            width=760,
            height=640,
            min_size=(620, 480),
            background_color="#080c14",
            text_select=True,
        )
        self._settings_window = win

        def on_shown() -> None:
            self._notify_window_shown(win, settings_title)

        def on_closed() -> None:
            self._settings_window = None

        win.events.shown += on_shown
        win.events.loaded += on_shown
        win.events.closed += on_closed
        return {"ok": True}

    def close_settings_window(self) -> dict[str, Any]:
        if self._settings_window is not None:
            try:
                self._settings_window.destroy()
            except Exception:
                pass
            self._settings_window = None
        return {"ok": True}

    def shutdown(self) -> None:
        with self._live_lock:
            self._live_stop.set()
        self._hotkey.stop()
        self._recorder.cancel()
        self._engine.cancel()
        if self._settings_window is not None:
            try:
                self._settings_window.destroy()
            except Exception:
                pass
            self._settings_window = None

    def _emit(self, event_name: str, payload: dict[str, Any], target: str = "main") -> None:
        windows: list[webview.Window] = []
        if target in ("main", "all") and self._window is not None:
            windows.append(self._window)
        if target in ("settings", "all") and self._settings_window is not None:
            windows.append(self._settings_window)
        if not windows:
            return
        data = json.dumps(payload, ensure_ascii=False)
        script = f"window.__onBackendEvent && window.__onBackendEvent({json.dumps(event_name)}, {data});"
        for win in windows:
            try:
                win.evaluate_js(script)
            except Exception:
                pass

    def _on_global_hotkey(self) -> None:
        # Toggle recording on global hotkey
        status = self._recorder.get_status()
        if status["recording"]:
            self._emit("hotkey_stop", {})
        elif not self._transcribing:
            self._emit("hotkey_start", {})

    # ------------------------------------------------------------------
    # Initial State & Settings
    # ------------------------------------------------------------------
    def get_initial_state(self) -> dict[str, Any]:
        return {
            "settings": self._settings,
            "history": self._history,
            "themes": self.get_themes(),
            "fonts": self.get_fonts(),
            "devices": self._recorder.list_input_devices(),
            "models": AVAILABLE_MODELS,
            "hardware": self._engine.detect_hardware(),
            "paths": {
                "themes": str(THEMES_DIR),
                "fonts": str(FONTS_DIR),
                "save_dir": str(self._settings.get("save_dir", "")),
            },
        }

    def list_devices(self) -> list[dict[str, Any]]:
        return self._recorder.list_input_devices()

    @staticmethod
    def _dialog_type(kind: str) -> Any:
        file_dialog = getattr(webview, "FileDialog", None)
        if file_dialog is not None and hasattr(file_dialog, kind):
            return getattr(file_dialog, kind)
        return getattr(webview, f"{kind}_DIALOG")

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            return dict(self._settings)
        with self._state_lock:
            self._settings = save_settings({**self._settings, **patch})
            snapshot = dict(self._settings)
        self._hotkey.configure(
            bool(snapshot.get("hotkey_enabled")),
            str(snapshot.get("hotkey_combo", "ctrl+alt+r")),
        )
        self._emit("settings_updated", {"settings": snapshot}, target="all")
        return snapshot

    def reset_settings(self, scope: str = "all") -> dict[str, Any]:
        if scope == "appearance":
            patch = {
                "theme": DEFAULT_SETTINGS["theme"],
                "accent_color": DEFAULT_SETTINGS["accent_color"],
                "accent_shade": DEFAULT_SETTINGS["accent_shade"],
                "ui_scale": DEFAULT_SETTINGS["ui_scale"],
                "transcript_font_size": DEFAULT_SETTINGS["transcript_font_size"],
                "transcript_line_height": DEFAULT_SETTINGS["transcript_line_height"],
                "ui_font": DEFAULT_SETTINGS["ui_font"],
                "transcript_font": DEFAULT_SETTINGS["transcript_font"],
            }
            return self.update_settings(patch)
        with self._state_lock:
            self._settings = save_settings(dict(DEFAULT_SETTINGS))
            snapshot = dict(self._settings)
        self._hotkey.configure(
            bool(snapshot.get("hotkey_enabled")),
            str(snapshot.get("hotkey_combo", "ctrl+alt+r")),
        )
        self._emit("settings_updated", {"settings": snapshot}, target="all")
        return snapshot

    def apply_replacements_to_open_text(self) -> dict[str, Any]:
        self._emit("apply_replacements_now", {}, target="main")
        return {"ok": True}

    def reset_window_size(self) -> dict[str, Any]:
        if self._window is None:
            return {"ok": False}
        try:
            self._window.resize(1220, 800)
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    @staticmethod
    def _apply_word_replacements(text: str, rules: list[dict[str, Any]]) -> str:
        if not text or not rules:
            return text
        out = text
        for rule in rules:
            find = str(rule.get("find") or "").strip()
            repl = str(rule.get("replace") or "")
            if not find:
                continue
            pattern = re.compile(re.escape(find), re.IGNORECASE)
            out = pattern.sub(lambda _m, r=repl: r, out)
        return out

    @staticmethod
    def _build_hotwords(settings: dict[str, Any]) -> str:
        if not settings.get("replacements_enabled", True):
            return ""
        rules = settings.get("word_replacements") or []
        terms: list[str] = []
        seen: set[str] = set()
        for rule in rules:
            term = str(rule.get("replace") or "").strip()
            key = term.lower()
            if term and key not in seen:
                seen.add(key)
                terms.append(term)
            if len(terms) >= 30:
                break
        return " ".join(terms)

    def _dialog_owner(self) -> webview.Window | None:
        return self._settings_window or self._window

    def pick_save_dir(self) -> dict[str, Any]:
        owner = self._dialog_owner()
        if owner is None:
            return {"ok": False}
        dialog_type = self._dialog_type("FOLDER")
        result = owner.create_file_dialog(
            dialog_type,
            directory=str(self._settings.get("save_dir") or DEFAULT_TRANSCRIPTS_DIR),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        chosen_path = Path(chosen)
        chosen_path.mkdir(parents=True, exist_ok=True)
        is_default = chosen_path.resolve() == DEFAULT_TRANSCRIPTS_DIR.resolve()
        with self._state_lock:
            self._settings = save_settings(
                {**self._settings, "save_dir": chosen, "save_dir_custom": not is_default}
            )
            snapshot = dict(self._settings)
        self._emit("settings_updated", {"settings": snapshot}, target="all")
        return {"ok": True, "save_dir": chosen, "settings": snapshot}

    def reset_save_dir(self) -> dict[str, Any]:
        DEFAULT_TRANSCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
        default_str = str(DEFAULT_TRANSCRIPTS_DIR)
        with self._state_lock:
            self._settings = save_settings(
                {**self._settings, "save_dir": default_str, "save_dir_custom": False}
            )
            snapshot = dict(self._settings)
        self._emit("settings_updated", {"settings": snapshot}, target="all")
        return {"ok": True, "save_dir": default_str, "settings": snapshot}

    def open_folder(self, which: str) -> dict[str, Any]:
        ensure_directories()
        if which == "themes":
            target = THEMES_DIR
        elif which == "fonts":
            target = FONTS_DIR
        else:
            save_dir_str = str(self._settings.get("save_dir") or "").strip()
            target = Path(save_dir_str) if save_dir_str else DEFAULT_TRANSCRIPTS_DIR
            target.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(str(target))  # type: ignore[attr-defined]
            return {"ok": True, "path": str(target)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # ------------------------------------------------------------------
    # Themes & Custom Fonts
    # ------------------------------------------------------------------
    def get_themes(self) -> list[dict[str, Any]]:
        ensure_directories()
        themes: list[dict[str, Any]] = []
        for css_file in sorted(THEMES_DIR.glob("*.css")):
            try:
                content = css_file.read_text(encoding="utf-8")
            except Exception:
                continue
            theme_id = css_file.stem
            name_match = re.search(r"@name:\s*([^\n*]+)", content)
            desc_match = re.search(r"@desc:\s*([^\n*]+)", content)
            cat_match = re.search(r"@category:\s*([^\n*]+)", content)
            accent_match = re.search(r"--accent:\s*([^;]+);", content)
            bg_match = re.search(r"--bg-app:\s*([^;]+);", content)
            category = cat_match.group(1).strip().lower() if cat_match else "custom"
            if category not in ("standard", "style", "custom"):
                category = "custom"
            themes.append(
                {
                    "id": theme_id,
                    "name": name_match.group(1).strip() if name_match else theme_id,
                    "desc": desc_match.group(1).strip() if desc_match else "",
                    "category": category,
                    "accent": accent_match.group(1).strip() if accent_match else "#3b82f6",
                    "bg": bg_match.group(1).strip() if bg_match else "#080c14",
                    "css": content,
                }
            )
        return themes

    def import_theme(self) -> dict[str, Any]:
        owner = self._dialog_owner()
        if owner is None:
            return {"ok": False}
        dialog_type = self._dialog_type("OPEN")
        result = owner.create_file_dialog(
            dialog_type,
            allow_multiple=True,
            file_types=("CSS темы (*.css)",),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        ensure_directories()
        added = []
        for src_str in result:
            src = Path(src_str)
            if src.suffix.lower() != ".css":
                continue
            dst = THEMES_DIR / src.name
            shutil.copy2(src, dst)
            added.append(dst.name)
        themes = self.get_themes()
        self._emit("themes_updated", {"themes": themes}, target="all")
        return {"ok": True, "added": added, "themes": themes}

    def get_fonts(self) -> list[dict[str, Any]]:
        ensure_directories()
        fonts: list[dict[str, Any]] = []
        for f in sorted(FONTS_DIR.iterdir()):
            if not f.is_file() or f.suffix.lower() not in FONT_EXTENSIONS:
                continue
            try:
                raw = f.read_bytes()
                b64 = base64.b64encode(raw).decode("ascii")
                mime = {
                    ".ttf": "font/ttf",
                    ".otf": "font/otf",
                    ".woff2": "font/woff2",
                    ".woff": "font/woff",
                }.get(f.suffix.lower(), "application/octet-stream")
                family = re.sub(r"[_-]+", " ", f.stem).strip()
                fonts.append(
                    {
                        "id": f"custom:{f.name}",
                        "filename": f.name,
                        "family": family,
                        "data_url": f"data:{mime};base64,{b64}",
                    }
                )
            except Exception:
                continue
        return fonts

    def upload_font(self) -> dict[str, Any]:
        owner = self._dialog_owner()
        if owner is None:
            return {"ok": False}
        file_types = ("Шрифты (*.ttf;*.otf;*.woff2;*.woff)",)
        dialog_type = self._dialog_type("OPEN")
        result = owner.create_file_dialog(
            dialog_type,
            allow_multiple=True,
            file_types=file_types,
        )
        if not result:
            return {"ok": False, "cancelled": True}

        ensure_directories()
        added = []
        for src_str in result:
            src = Path(src_str)
            if src.suffix.lower() not in FONT_EXTENSIONS:
                continue
            dst = FONTS_DIR / src.name
            shutil.copy2(src, dst)
            added.append(dst.name)

        fonts = self.get_fonts()
        self._emit("fonts_updated", {"fonts": fonts}, target="all")
        return {"ok": True, "added": added, "fonts": fonts}

    def delete_font(self, filename: str) -> dict[str, Any]:
        target = FONTS_DIR / Path(filename).name
        if target.exists() and target.is_file():
            try:
                target.unlink()
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
        font_id = f"custom:{target.name}"
        with self._state_lock:
            changed = False
            if self._settings.get("ui_font") == font_id:
                self._settings["ui_font"] = "system"
                changed = True
            if self._settings.get("transcript_font") == font_id:
                self._settings["transcript_font"] = "system"
                changed = True
            if changed:
                self._settings = save_settings(self._settings)
            snapshot = dict(self._settings)
        fonts = self.get_fonts()
        self._emit("fonts_updated", {"fonts": fonts}, target="all")
        self._emit("settings_updated", {"settings": snapshot}, target="all")
        return {"ok": True, "fonts": fonts, "settings": snapshot}

    # ------------------------------------------------------------------
    # Recording & Realtime Live Transcription
    # ------------------------------------------------------------------
    def _start_live_loop(self, append_to_id: str | None) -> None:
        with self._live_lock:
            self._live_stop.set()
            stop_event = threading.Event()
            self._live_stop = stop_event
        settings_snapshot = dict(self._settings)

        def loop() -> None:
            last_duration = 0.0
            hotwords = self._build_hotwords(settings_snapshot)
            initial_prompt = str(settings_snapshot.get("initial_prompt") or "")
            while not stop_event.is_set():
                # Scale wait interval gently on long recordings to avoid saturating CPU/GPU
                wait_sec = min(6.0, max(1.8, last_duration * 0.08))
                if stop_event.wait(wait_sec):
                    break
                st = self._recorder.get_status()
                if not st.get("recording") or st.get("paused"):
                    continue
                audio, dur = self._recorder.get_current_audio()
                if dur < 0.8 or (dur - last_duration) < 0.6:
                    continue
                last_duration = dur
                try:
                    self._emit("live_state", {"busy": True})
                    live_text = self._engine.transcribe_live_chunk(
                        audio,
                        model_name=str(settings_snapshot.get("model", "large-v3-turbo")),
                        language=str(settings_snapshot.get("language", "auto")),
                        device=str(settings_snapshot.get("device", "auto")),
                        compute_type=str(settings_snapshot.get("compute_type", "auto")),
                        vad_filter=bool(settings_snapshot.get("vad_filter", True)),
                        initial_prompt=initial_prompt,
                        hotwords=hotwords,
                        stop_event=stop_event,
                        on_status=lambda msg: self._emit(
                            "live_state", {"busy": True, "message": msg}
                        ),
                    )
                    if stop_event.is_set():
                        break
                    if live_text and settings_snapshot.get("replacements_enabled", True):
                        rules = settings_snapshot.get("word_replacements") or []
                        if rules:
                            live_text = self._apply_word_replacements(live_text, rules)
                    if live_text:
                        self._emit(
                            "live_transcript",
                            {"text": live_text, "append_to_id": append_to_id},
                        )
                except Exception:
                    pass
                finally:
                    if not stop_event.is_set():
                        self._emit("live_state", {"busy": False})

        threading.Thread(target=loop, daemon=True).start()

    def start_recording(self, append_to_id: str | None = None) -> dict[str, Any]:
        if self._transcribing:
            return {"ok": False, "error": "Дождись окончания текущей расшифровки"}
        mic_id = self._settings.get("mic_device")
        try:
            self._append_target_id = append_to_id or None
            self._recorder.start(device=int(mic_id) if mic_id is not None else None)
            if self._settings.get("realtime_enabled", True):
                self._start_live_loop(self._append_target_id)
            return {"ok": True, "append_to_id": self._append_target_id}
        except Exception as exc:
            self._append_target_id = None
            return {"ok": False, "error": f"Не удалось открыть микрофон: {exc}"}

    def pause_recording(self) -> dict[str, Any]:
        paused = self._recorder.pause()
        return {"ok": True, "paused": paused}

    def cancel_recording(self) -> dict[str, Any]:
        with self._live_lock:
            self._live_stop.set()
        self._append_target_id = None
        self._recorder.cancel()
        return {"ok": True}

    def get_recording_status(self) -> dict[str, Any]:
        return self._recorder.get_status()

    def stop_recording_and_transcribe(self, from_hotkey: bool = False) -> dict[str, Any]:
        with self._live_lock:
            self._live_stop.set()
        append_to_id = self._append_target_id
        self._append_target_id = None
        try:
            wav_path, duration = self._recorder.stop_and_save()
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        title = f"Запись {datetime.now().strftime('%d.%m %H:%M')}"
        return self._start_transcription_job(
            audio_path=wav_path,
            title=title,
            source_type="mic",
            source_name=wav_path.name,
            auto_copy=from_hotkey and bool(self._settings.get("hotkey_auto_copy")),
            append_to_id=append_to_id,
        )

    # ------------------------------------------------------------------
    # File Transcription (Dialog & Drag-and-Drop)
    # ------------------------------------------------------------------
    def pick_media_file(self) -> dict[str, Any]:
        if self._window is None:
            return {"ok": False}
        if self._recorder.get_status().get("recording"):
            return {"ok": False, "error": "Сначала останови или отмени текущую запись"}
        if self._transcribing:
            return {"ok": False, "error": "Уже идёт расшифровка"}
        file_types = (
            "Аудио и видео (*.mp3;*.wav;*.ogg;*.flac;*.m4a;*.aac;*.wma;*.opus;*.mp4;*.mkv;*.mov;*.avi;*.webm)",
            "Все файлы (*.*)",
        )
        dialog_type = self._dialog_type("OPEN")
        result = self._window.create_file_dialog(
            dialog_type,
            allow_multiple=False,
            file_types=file_types,
        )
        if not result:
            return {"ok": False, "cancelled": True}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        return self.transcribe_file_path(chosen)

    def transcribe_file_path(self, file_path: str) -> dict[str, Any]:
        if self._recorder.get_status().get("recording"):
            return {"ok": False, "error": "Сначала останови или отмени текущую запись"}
        if self._transcribing:
            return {"ok": False, "error": "Уже идёт расшифровка"}
        p = Path(file_path)
        if not p.exists() or not p.is_file():
            return {"ok": False, "error": "Файл не найден"}
        if p.suffix.lower() not in MEDIA_EXTENSIONS:
            return {
                "ok": False,
                "error": f"Неподдерживаемый формат: {p.suffix or 'без расширения'}",
            }
        return self._start_transcription_job(
            audio_path=p,
            title=p.stem,
            source_type="file",
            source_name=p.name,
            auto_copy=False,
        )

    def cancel_transcription(self) -> dict[str, Any]:
        self._engine.cancel()
        return {"ok": True}

    def _start_transcription_job(
        self,
        *,
        audio_path: Path,
        title: str,
        source_type: str,
        source_name: str,
        auto_copy: bool,
        append_to_id: str | None = None,
    ) -> dict[str, Any]:
        with self._state_lock:
            if self._transcribing:
                return {"ok": False, "error": "Уже идёт расшифровка"}
            self._transcribing = True

        settings_snapshot = dict(self._settings)

        def worker() -> None:
            try:
                self._emit(
                    "transcribe_start",
                    {
                        "title": title,
                        "source_type": source_type,
                        "source_name": source_name,
                        "append_to_id": append_to_id,
                    },
                    target="all",
                )

                result = self._engine.transcribe(
                    audio_path,
                    model_name=str(settings_snapshot.get("model", "large-v3-turbo")),
                    language=str(settings_snapshot.get("language", "auto")),
                    device=str(settings_snapshot.get("device", "auto")),
                    compute_type=str(settings_snapshot.get("compute_type", "auto")),
                    beam_size=int(settings_snapshot.get("beam_size", 5)),
                    vad_filter=bool(settings_snapshot.get("vad_filter", True)),
                    diarization_enabled=bool(settings_snapshot.get("diarization_enabled", True)),
                    diarization_speakers=int(settings_snapshot.get("diarization_speakers", 0) or 0),
                    diarization_sensitivity=int(settings_snapshot.get("diarization_sensitivity", 50)),
                    initial_prompt=str(settings_snapshot.get("initial_prompt") or ""),
                    hotwords=self._build_hotwords(settings_snapshot),
                    on_status=lambda msg: self._emit(
                        "transcribe_status", {"message": msg}
                    ),
                    on_progress=lambda pct, partial: self._emit(
                        "transcribe_progress",
                        {
                            "progress": round(pct, 3),
                            "partial_text": partial,
                            "append_to_id": append_to_id,
                        },
                    ),
                )

                final_segments = result["segments"]
                final_speakers: dict[str, str] = dict(result.get("speakers") or {})
                if settings_snapshot.get("replacements_enabled", True):
                    rules = settings_snapshot.get("word_replacements") or []
                    if rules:
                        for seg in final_segments:
                            seg["text"] = self._apply_word_replacements(
                                seg.get("text", ""), rules
                            )
                        if final_speakers:
                            final_text = format_transcript_with_speakers(
                                final_segments, final_speakers
                            )
                        else:
                            final_text = self._apply_word_replacements(
                                result["text"], rules
                            )
                    else:
                        final_text = result["text"]
                else:
                    final_text = result["text"]

                updated_existing = False
                item: dict[str, Any] | None = None

                if append_to_id:
                    with self._state_lock:
                        existing = next(
                            (i for i in self._history if i.get("id") == append_to_id),
                            None,
                        )
                        if existing is not None:
                            merged_speakers = dict(existing.get("speakers") or {})
                            for spk_id, spk_name in final_speakers.items():
                                if spk_id not in merged_speakers:
                                    merged_speakers[spk_id] = spk_name
                            if merged_speakers:
                                existing["speakers"] = merged_speakers

                            offset = float(existing.get("duration") or 0.0)
                            shifted_segs = []
                            for s in final_segments:
                                shifted = {
                                    "start": round(float(s["start"]) + offset, 2),
                                    "end": round(float(s["end"]) + offset, 2),
                                    "text": s["text"],
                                }
                                if s.get("speaker"):
                                    shifted["speaker"] = s["speaker"]
                                shifted_segs.append(shifted)
                            existing["segments"] = (existing.get("segments") or []) + shifted_segs

                            append_text = (
                                format_transcript_with_speakers(
                                    shifted_segs,
                                    merged_speakers,
                                    force_labels=len(merged_speakers) >= 2,
                                )
                                if merged_speakers
                                else final_text
                            )
                            prev_text = (existing.get("text") or "").rstrip()
                            sep = "\n\n" if (merged_speakers and len(merged_speakers) >= 2) else " "
                            if prev_text and append_text:
                                existing["text"] = f"{prev_text}{sep}{append_text}"
                            elif append_text:
                                existing["text"] = append_text

                            existing["duration"] = round(
                                offset + float(result["duration"] or 0.0), 2
                            )
                            existing["updated_at"] = datetime.now().strftime("%H:%M:%S")
                            saved_path = existing.get("saved_path")
                            if saved_path and Path(saved_path).exists():
                                try:
                                    ext = Path(saved_path).suffix.lstrip(".") or "txt"
                                    use_ts = bool(existing.get("saved_include_timestamps", False))
                                    Path(saved_path).write_text(
                                        build_export_content(
                                            existing, ext, include_timestamps=use_ts
                                        ),
                                        encoding="utf-8",
                                    )
                                except Exception:
                                    pass
                            save_history(self._history)
                            item = existing
                            updated_existing = True

                if item is None:
                    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
                    item = {
                        "id": str(uuid.uuid4()),
                        "title": title,
                        "text": final_text,
                        "segments": final_segments,
                        "speakers": final_speakers,
                        "language": result["language"],
                        "duration": result["duration"],
                        "model": result["model"],
                        "device": result["device"],
                        "source_type": source_type,
                        "source_name": source_name,
                        "created_at": now_str,
                        "saved_path": None,
                    }

                    if settings_snapshot.get("auto_save", False) and item["text"]:
                        use_ts = bool(settings_snapshot.get("save_timestamps", False))
                        saved = self._write_item_to_save_dir(
                            item,
                            str(settings_snapshot.get("auto_save_format", "txt")),
                            str(settings_snapshot.get("save_dir", "")),
                            include_timestamps=use_ts,
                        )
                        if saved:
                            item["saved_path"] = str(saved)
                            item["saved_include_timestamps"] = use_ts

                    with self._state_lock:
                        self._history.insert(0, item)
                        save_history(self._history)

                if auto_copy and item["text"]:
                    self.copy_to_clipboard(item["text"])

                self._emit(
                    "transcribe_done",
                    {"item": item, "updated": updated_existing},
                    target="all",
                )
            except Exception as exc:
                self._emit("transcribe_error", {"error": str(exc)}, target="all")
            finally:
                with self._state_lock:
                    self._transcribing = False

        threading.Thread(target=worker, daemon=True).start()
        return {"ok": True}

    def _write_item_to_save_dir(
        self,
        item: dict[str, Any],
        fmt: str,
        save_dir_str: str,
        *,
        include_timestamps: bool = False,
    ) -> Path | None:
        try:
            save_dir = Path(save_dir_str.strip()) if save_dir_str and save_dir_str.strip() else DEFAULT_TRANSCRIPTS_DIR
            save_dir.mkdir(parents=True, exist_ok=True)
            fmt = fmt.lower().lstrip(".")
            stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            base = sanitize_filename(item.get("title") or "transcript")
            out_path = save_dir / f"{stamp}_{base}.{fmt}"
            content = build_export_content(item, fmt, include_timestamps=include_timestamps)
            out_path.write_text(content, encoding="utf-8")
            return out_path
        except Exception:
            return None

    # ------------------------------------------------------------------
    # History & Export
    # ------------------------------------------------------------------
    def update_transcript(
        self, item_id: str, text: str | None = None, title: str | None = None
    ) -> dict[str, Any]:
        with self._state_lock:
            for item in self._history:
                if item.get("id") == item_id:
                    if text is not None:
                        item["text"] = text
                    if title is not None and title.strip():
                        item["title"] = title.strip()
                    item["updated_at"] = datetime.now().strftime("%H:%M:%S")
                    save_history(self._history)
                    # If auto_save file exists, keep it in sync
                    saved_path = item.get("saved_path")
                    if saved_path and Path(saved_path).exists():
                        try:
                            ext = Path(saved_path).suffix.lstrip(".") or "txt"
                            use_ts = bool(item.get("saved_include_timestamps", False))
                            Path(saved_path).write_text(
                                build_export_content(
                                    item, ext, include_timestamps=use_ts
                                ),
                                encoding="utf-8",
                            )
                        except Exception:
                            pass
                    history_snapshot = list(self._history)
                    item_snapshot = dict(item)
                    break
            else:
                return {"ok": False, "error": "Запись не найдена"}
        self._emit("history_updated", {"history": history_snapshot}, target="settings")
        return {"ok": True, "item": item_snapshot}

    def rename_speaker(
        self, item_id: str, speaker_id: str, new_name: str
    ) -> dict[str, Any]:
        """Rename a detected speaker in an already transcribed conversation."""
        with self._state_lock:
            item = next((i for i in self._history if i.get("id") == item_id), None)
            if item is None:
                return {"ok": False, "error": "Запись не найдена"}

            speakers = item.get("speakers")
            if not isinstance(speakers, dict) or speaker_id not in speakers:
                return {"ok": False, "error": "Собеседник не найден"}

            cleaned = " ".join(str(new_name or "").split()).strip()[:60]
            if not cleaned:
                m = re.search(r"(\d+)$", speaker_id)
                cleaned = f"Человек {m.group(1)}" if m else "Человек 1"

            for other_id, other_name in speakers.items():
                if other_id != speaker_id and str(other_name).strip().lower() == cleaned.lower():
                    return {
                        "ok": False,
                        "error": f"Имя «{cleaned}» уже используется другим собеседником",
                    }

            old_name = str(speakers[speaker_id])
            if cleaned == old_name:
                return {"ok": True, "item": item, "unchanged": True}

            speakers[speaker_id] = cleaned
            current_text = str(item.get("text") or "")

            label_re = re.compile(rf"(?m)^{re.escape(old_name)}:(?=\s|$)")
            if label_re.search(current_text):
                item["text"] = label_re.sub(lambda _m: f"{cleaned}:", current_text)
            elif len(speakers) == 1 and current_text.strip():
                item["text"] = f"{cleaned}: {current_text.strip()}"
            elif item.get("segments"):
                item["text"] = format_transcript_with_speakers(
                    item["segments"], speakers, force_labels=True
                )

            item["updated_at"] = datetime.now().strftime("%H:%M:%S")
            save_history(self._history)

            saved_path = item.get("saved_path")
            if saved_path and Path(saved_path).exists():
                try:
                    ext = Path(saved_path).suffix.lstrip(".") or "txt"
                    use_ts = bool(item.get("saved_include_timestamps", False))
                    Path(saved_path).write_text(
                        build_export_content(item, ext, include_timestamps=use_ts),
                        encoding="utf-8",
                    )
                except Exception:
                    pass

            history_snapshot = list(self._history)
            item_snapshot = dict(item)
        self._emit("history_updated", {"history": history_snapshot}, target="settings")
        return {
            "ok": True,
            "item": item_snapshot,
            "old_name": old_name,
            "new_name": cleaned,
        }

    def delete_history_item(self, item_id: str) -> dict[str, Any]:
        with self._state_lock:
            before = len(self._history)
            self._history = [i for i in self._history if i.get("id") != item_id]
            changed = len(self._history) != before
            if changed:
                save_history(self._history)
            history_snapshot = list(self._history)
        if changed:
            self._emit("history_updated", {"history": history_snapshot}, target="settings")
        return {"ok": True, "history": history_snapshot}

    def save_to_default_folder(
        self,
        item_id: str,
        fmt: str = "txt",
        include_timestamps: bool | None = None,
    ) -> dict[str, Any]:
        with self._state_lock:
            item = next((i for i in self._history if i.get("id") == item_id), None)
            save_dir_str = str(self._settings.get("save_dir", ""))
            default_ts = bool(self._settings.get("save_timestamps", False))
        if not item:
            return {"ok": False, "error": "Запись не найдена"}
        use_ts = default_ts if include_timestamps is None else bool(include_timestamps)
        out = self._write_item_to_save_dir(
            item, fmt, save_dir_str, include_timestamps=use_ts
        )
        if not out:
            return {"ok": False, "error": "Не удалось сохранить файл"}
        with self._state_lock:
            item["saved_path"] = str(out)
            item["saved_include_timestamps"] = use_ts
            save_history(self._history)
        return {"ok": True, "path": str(out), "item": item}

    def export_transcript(
        self,
        item_id: str,
        fmt: str = "txt",
        include_timestamps: bool | None = None,
    ) -> dict[str, Any]:
        if self._window is None:
            return {"ok": False}
        with self._state_lock:
            item = next((i for i in self._history if i.get("id") == item_id), None)
            save_dir_str = str(self._settings.get("save_dir") or DEFAULT_TRANSCRIPTS_DIR)
            default_ts = bool(self._settings.get("save_timestamps", False))
        if not item:
            return {"ok": False, "error": "Запись не найдена"}

        fmt = fmt.lower().lstrip(".")
        use_ts = default_ts if include_timestamps is None else bool(include_timestamps)
        default_name = f"{sanitize_filename(item.get('title') or 'transcript')}.{fmt}"
        filter_label = {
            "txt": "Текстовый файл (*.txt)",
            "srt": "Субтитры SRT (*.srt)",
            "md": "Markdown (*.md)",
        }.get(fmt, "Все файлы (*.*)")

        dialog_type = self._dialog_type("SAVE")
        result = self._window.create_file_dialog(
            dialog_type,
            directory=save_dir_str,
            save_filename=default_name,
            file_types=(filter_label,),
        )
        if not result:
            return {"ok": False, "cancelled": True}

        out_str = result[0] if isinstance(result, (list, tuple)) else str(result)
        out_path = Path(out_str)
        if not out_path.suffix:
            out_path = out_path.with_suffix(f".{fmt}")
        try:
            out_path.write_text(
                build_export_content(item, fmt, include_timestamps=use_ts),
                encoding="utf-8",
            )
            return {"ok": True, "path": str(out_path)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def copy_to_clipboard(self, text: str) -> dict[str, Any]:
        try:
            if os.name == "nt":
                subprocess.run(
                    ["clip.exe"],
                    input=text.encode("utf-16le"),
                    check=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
