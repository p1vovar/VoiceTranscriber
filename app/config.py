from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
THEMES_DIR = BASE_DIR / "themes"
FONTS_DIR = BASE_DIR / "fonts"
DEFAULT_TRANSCRIPTS_DIR = BASE_DIR / "transcripts"
RECORDINGS_DIR = DATA_DIR / "recordings"

SETTINGS_FILE = DATA_DIR / "settings.json"
HISTORY_FILE = DATA_DIR / "history.json"

DEFAULT_SETTINGS: dict[str, Any] = {
    "save_dir": str(DEFAULT_TRANSCRIPTS_DIR),
    "save_dir_custom": False,
    "auto_save": False,
    "auto_save_format": "txt",  # txt | md | srt
    "save_timestamps": False,
    "model": "large-v3-turbo",
    "language": "auto",  # auto | ru | en
    "device": "auto",  # auto | cuda | cpu
    "compute_type": "auto",  # auto | float16 | int8
    "beam_size": 5,
    "initial_prompt": "",
    "vad_filter": True,
    "diarization_enabled": True,
    "diarization_speakers": 0,  # 0 = auto, 1 = monologue, 2..6 = fixed count
    "diarization_sensitivity": 50,  # 0 (lenient/same speaker varies more) .. 100 (strict)
    "realtime_enabled": True,
    "mic_device": None,  # None = system default
    "theme": "deep-slate",
    "accent_color": None,  # None = theme default, or color key like "blue", "sky", "violet"
    "accent_shade": 500,   # 400 | 500 | 600
    "ui_scale": 100,  # 85..130 (%)
    "transcript_font_size": 16,  # 12..28 (px)
    "transcript_line_height": 1.65,
    "ui_font": "system",
    "transcript_font": "system",
    "replacements_enabled": True,
    "word_replacements": [],  # [{"find": "...", "replace": "..."}]
    "hotkey_enabled": False,
    "hotkey_combo": "ctrl+alt+r",
    "hotkey_auto_copy": True,
    "show_timestamps": False,
}


def ensure_directories() -> None:
    for d in (DATA_DIR, THEMES_DIR, FONTS_DIR, DEFAULT_TRANSCRIPTS_DIR, RECORDINGS_DIR):
        d.mkdir(parents=True, exist_ok=True)


def load_settings() -> dict[str, Any]:
    ensure_directories()
    settings = dict(DEFAULT_SETTINGS)
    stored: dict[str, Any] = {}
    migrated = False
    if SETTINGS_FILE.exists():
        try:
            loaded = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                stored = loaded
                settings.update(stored)
        except Exception:
            pass

    # Keep save_dir pointing to current project's transcripts folder unless user explicitly chose a custom one
    raw_save_dir = str(settings.get("save_dir") or "").strip()
    has_custom_flag = "save_dir_custom" in stored
    if has_custom_flag:
        is_custom = bool(stored.get("save_dir_custom"))
    else:
        # Legacy settings.json: paths ending in \transcripts were auto-defaulted, not custom
        is_custom = bool(raw_save_dir) and Path(raw_save_dir).name.lower() != "transcripts"

    default_dir_resolved = DEFAULT_TRANSCRIPTS_DIR.resolve()

    if not raw_save_dir or not is_custom:
        if raw_save_dir != str(DEFAULT_TRANSCRIPTS_DIR) or not has_custom_flag:
            migrated = True
        settings["save_dir"] = str(DEFAULT_TRANSCRIPTS_DIR)
        settings["save_dir_custom"] = False
    else:
        settings["save_dir_custom"] = True
        try:
            chosen = Path(raw_save_dir)
            if chosen.name.lower() == "transcripts" and chosen.parent.resolve() != BASE_DIR.resolve():
                if not (chosen.parent / "app").is_dir():
                    settings["save_dir"] = str(DEFAULT_TRANSCRIPTS_DIR)
                    settings["save_dir_custom"] = False
                    migrated = True
        except Exception:
            settings["save_dir"] = str(DEFAULT_TRANSCRIPTS_DIR)
            settings["save_dir_custom"] = False
            migrated = True

    # Ensure save_dir exists
    save_dir = Path(settings.get("save_dir") or DEFAULT_TRANSCRIPTS_DIR)
    try:
        save_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        settings["save_dir"] = str(DEFAULT_TRANSCRIPTS_DIR)
        settings["save_dir_custom"] = False
        default_dir_resolved.mkdir(parents=True, exist_ok=True)
        migrated = True

    if migrated and SETTINGS_FILE.exists():
        try:
            _write_json_atomic(SETTINGS_FILE, settings)
        except Exception:
            pass
    return settings


def _write_json_atomic(path: Path, payload: Any) -> None:
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(tmp_path, path)


def save_settings(settings: dict[str, Any]) -> dict[str, Any]:
    ensure_directories()
    merged = dict(DEFAULT_SETTINGS)
    merged.update(settings)
    _write_json_atomic(SETTINGS_FILE, merged)
    return merged


def load_history() -> list[dict[str, Any]]:
    ensure_directories()
    if not HISTORY_FILE.exists():
        return []
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_history(items: list[dict[str, Any]]) -> None:
    ensure_directories()
    _write_json_atomic(HISTORY_FILE, items)


def format_timestamp_srt(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(ms_total, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def format_timestamp_short(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


_DEFAULT_SPEAKER_RE = re.compile(r"^Человек \d+$")


def has_custom_speaker_names(speakers: dict[str, str] | None) -> bool:
    if not speakers:
        return False
    return any(not _DEFAULT_SPEAKER_RE.match(str(v).strip()) for v in speakers.values())


def format_transcript_with_speakers(
    segments: list[dict[str, Any]],
    speakers: dict[str, str] | None = None,
    *,
    force_labels: bool = False,
) -> str:
    """Format segments into readable text, grouping consecutive turns by speaker."""
    if not segments:
        return ""
    speakers = speakers or {}
    seg_spk_ids = [s.get("speaker") for s in segments if s.get("speaker")]
    unique_spks = list(dict.fromkeys(seg_spk_ids))

    use_labels = bool(speakers) and (
        force_labels or len(unique_spks) >= 2 or has_custom_speaker_names(speakers)
    )
    if not use_labels:
        return " ".join(
            (s.get("text") or "").strip() for s in segments if (s.get("text") or "").strip()
        ).strip()

    turns: list[tuple[str, list[str]]] = []
    for seg in segments:
        seg_text = (seg.get("text") or "").strip()
        if not seg_text:
            continue
        spk_id = str(seg.get("speaker") or "speaker_1")
        spk_name = str(speakers.get(spk_id) or spk_id)
        if turns and turns[-1][0] == spk_name:
            turns[-1][1].append(seg_text)
        else:
            turns.append((spk_name, [seg_text]))

    return "\n\n".join(f"{name}: {' '.join(parts)}" for name, parts in turns).strip()


def build_export_content(
    item: dict[str, Any], fmt: str, *, include_timestamps: bool = False
) -> str:
    fmt = fmt.lower().lstrip(".")
    text = (item.get("text") or "").strip()
    segments = item.get("segments") or []
    speakers = item.get("speakers") or {}
    show_spk = bool(speakers) and (
        len(speakers) >= 2 or has_custom_speaker_names(speakers)
    )

    if fmt == "srt":
        if not segments:
            return f"1\n00:00:00,000 --> 00:00:05,000\n{text}\n"
        lines: list[str] = []
        for idx, seg in enumerate(segments, start=1):
            start = format_timestamp_srt(float(seg.get("start", 0.0)))
            end = format_timestamp_srt(float(seg.get("end", 0.0)))
            seg_text = (seg.get("text") or "").strip()
            spk_id = seg.get("speaker")
            if show_spk and spk_id and spk_id in speakers:
                seg_text = f"{speakers[spk_id]}: {seg_text}"
            lines.append(f"{idx}\n{start} --> {end}\n{seg_text}\n")
        return "\n".join(lines)

    if fmt == "md":
        title = item.get("title") or "Расшифровка"
        created = item.get("created_at") or datetime.now().strftime("%Y-%m-%d %H:%M")
        lang = item.get("language") or ""
        model = item.get("model") or ""
        meta = f"> Дата: {created}"
        if lang:
            meta += f" | Язык: {lang}"
        if model:
            meta += f" | Модель: {model}"
        if speakers:
            meta += f" | Собеседники: {', '.join(speakers.values())}"
        parts = [f"# {title}", "", meta, "", text]
        if segments:
            parts.extend(["", "## Таймкоды", ""])
            for seg in segments:
                ts_start = format_timestamp_short(float(seg.get("start", 0.0)))
                ts_end = format_timestamp_short(float(seg.get("end", 0.0)))
                spk_id = seg.get("speaker")
                spk_prefix = (
                    f"**{speakers[spk_id]}:** "
                    if (show_spk and spk_id and spk_id in speakers)
                    else ""
                )
                parts.append(
                    f"- **[{ts_start} - {ts_end}]** {spk_prefix}{(seg.get('text') or '').strip()}"
                )
        return "\n".join(parts) + "\n"

    # Default: txt (optionally with inline phrase timestamps)
    if include_timestamps and segments:
        ts_lines: list[str] = []
        for seg in segments:
            seg_text = (seg.get("text") or "").strip()
            if not seg_text:
                continue
            ts_start = format_timestamp_short(float(seg.get("start", 0.0)))
            ts_end = format_timestamp_short(float(seg.get("end", 0.0)))
            spk_id = seg.get("speaker")
            if show_spk and spk_id and spk_id in speakers:
                ts_lines.append(f"[{ts_start} - {ts_end}] {speakers[spk_id]}: {seg_text}")
            else:
                ts_lines.append(f"[{ts_start} - {ts_end}] {seg_text}")
        if ts_lines:
            return "\n".join(ts_lines) + "\n"

    return text + "\n"


_WIN_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sanitize_filename(name: str) -> str:
    invalid = '<>:"/\\|?*'
    cleaned = "".join("_" if ch in invalid else ch for ch in name).strip().strip(".")
    cleaned = cleaned[:100] or "transcript"
    stem = cleaned.split(".")[0].upper()
    if stem in _WIN_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned
