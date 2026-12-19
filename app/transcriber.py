from __future__ import annotations

import os
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .config import format_transcript_with_speakers
from .diarizer import SpeakerDiarizer, split_segment_by_words


def decode_audio_16k(audio_path: str | Path) -> np.ndarray:
    """Decode any audio/video file to 16kHz mono float32 without relying on PyAV's removed metadata_errors arg."""
    path = Path(audio_path)

    # Fast path for our own 16kHz mono 16-bit PCM recordings
    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as wf:
                if (
                    wf.getnchannels() == 1
                    and wf.getsampwidth() == 2
                    and wf.getframerate() == 16000
                ):
                    raw = wf.readframes(wf.getnframes())
                    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        except Exception:
            pass

    # Universal path via PyAV (supports mp3, wav, ogg, flac, m4a, mp4, mkv, webm, etc.)
    import av

    resampler = av.audio.resampler.AudioResampler(
        format="s16", layout="mono", rate=16000
    )
    chunks: list[np.ndarray] = []

    def _push_resampled(resampled: Any) -> None:
        if not resampled:
            return
        if not isinstance(resampled, list):
            resampled = [resampled]
        for rf in resampled:
            arr = rf.to_ndarray()
            if arr.size:
                chunks.append(arr.reshape(-1))

    with av.open(str(path)) as container:
        audio_streams = [s for s in container.streams if s.type == "audio"]
        if not audio_streams:
            raise RuntimeError("В файле не найдена аудиодорожка")
        stream = audio_streams[0]
        demux_iter = iter(container.demux(stream))
        last_err: Exception | None = None
        while True:
            try:
                packet = next(demux_iter)
            except StopIteration:
                break
            except (av.error.EOFError, av.error.InvalidDataError, av.FFmpegError) as exc:
                last_err = exc
                if chunks:
                    # Keep already decoded audio if file tail is truncated/corrupt
                    break
                continue
            try:
                frames = packet.decode()
            except (av.error.EOFError, av.error.InvalidDataError, av.FFmpegError) as exc:
                # Skip corrupt/config packets (e.g. ADTS AudioSpecificConfig header packet in Telegram .aac)
                last_err = exc
                continue
            for frame in frames:
                _push_resampled(resampler.resample(frame))

        # Flush resampler
        try:
            _push_resampled(resampler.resample(None))
        except Exception:
            pass

    if not chunks:
        if last_err is not None:
            raise RuntimeError(f"Не удалось декодировать аудио: {last_err}") from last_err
        return np.zeros(0, dtype=np.float32)

    pcm16 = np.concatenate(chunks)
    return pcm16.astype(np.float32) / 32768.0


def _highpass_fft_chunked(sig: np.ndarray, sample_rate: int = 16000) -> np.ndarray:
    """Zero-phase FFT high-pass (55..80 Hz taper) in power-of-2 overlap-save blocks.

    Uses constant O(block_size) memory and O(N log B) time even on multi-hour files.
    """
    n = sig.size
    if n < 512:
        return sig

    # For short clips (< ~4 s), a single power-of-2 padded FFT is exact and instant
    if n <= 65536:
        n_fft = 1 << (n - 1).bit_length()
        spec = np.fft.rfft(sig, n=n_fft)
        freqs = np.fft.rfftfreq(n_fft, d=1.0 / sample_rate)
        gain = np.ones(freqs.size, dtype=np.float32)
        gain[freqs <= 55.0] = 0.0
        trans = (freqs > 55.0) & (freqs < 80.0)
        if np.any(trans):
            t = (freqs[trans] - 55.0) / 25.0
            gain[trans] = 0.5 - 0.5 * np.cos(np.pi * t)
        spec *= gain
        return np.fft.irfft(spec, n=n_fft)[:n].astype(np.float32, copy=False)

    block = 65536  # ~4.1 s, power of 2
    pad = 2048  # 128 ms overlap margin on each side -> eliminates edge ringing
    step = block - 2 * pad

    freqs = np.fft.rfftfreq(block, d=1.0 / sample_rate)
    gain = np.ones(freqs.size, dtype=np.float32)
    gain[freqs <= 55.0] = 0.0
    trans = (freqs > 55.0) & (freqs < 80.0)
    if np.any(trans):
        t = (freqs[trans] - 55.0) / 25.0
        gain[trans] = 0.5 - 0.5 * np.cos(np.pi * t)

    out = np.empty(n, dtype=np.float32)
    pos = 0
    while pos < n:
        end = min(n, pos + step)
        seg_len = end - pos
        src_start = pos - pad
        src_end = pos + step + pad
        buf = np.zeros(block, dtype=np.float32)
        copy_from = max(0, src_start)
        copy_to = min(n, src_end)
        dst_off = copy_from - src_start
        buf[dst_off : dst_off + (copy_to - copy_from)] = sig[copy_from:copy_to]
        spec = np.fft.rfft(buf)
        spec *= gain
        filtered = np.fft.irfft(spec, n=block)
        out[pos:end] = filtered[pad : pad + seg_len]
        pos = end
    return out


def preprocess_audio_for_asr(audio_16k: np.ndarray, sample_rate: int = 16000) -> np.ndarray:
    """Clean 16kHz speech audio: remove DC offset, sub-70Hz rumble, and gently boost quiet voices."""
    if audio_16k.size == 0:
        return audio_16k.astype(np.float32, copy=False)

    sig = audio_16k.astype(np.float32, copy=True)
    # 1. Remove DC offset
    sig -= float(sig.mean())

    # 2. Zero-phase chunked FFT high-pass filter (smooth taper 55..80 Hz) to cut hum & desk rumble
    sig = _highpass_fft_chunked(sig, sample_rate=sample_rate)

    # 3. Adaptive speech loudness normalization (boost quiet microphones without amplifying silence)
    win = 320  # 20 ms
    num_frames = sig.size // win
    if num_frames >= 5:
        blocks = sig[: num_frames * win].reshape(num_frames, win)
        frame_rms = np.sqrt(np.mean(blocks * blocks, axis=1))
        speech_level = float(np.percentile(frame_rms, 95))
    else:
        speech_level = float(np.sqrt(np.mean(sig * sig)))

    if 0.0015 < speech_level < 0.08:
        target_gain = min(10.0, 0.08 / speech_level)
        peak = float(np.max(np.abs(sig)))
        if peak > 1e-6:
            max_no_clip_gain = 0.95 / peak
            target_gain = min(target_gain, max_no_clip_gain)
        if target_gain > 1.05:
            sig *= target_gain

    return np.clip(sig, -1.0, 1.0)


def register_cuda_dlls() -> None:
    """Expose pip-installed nvidia-cublas-cu12 and nvidia-cudnn-cu12 DLLs on Windows."""
    if os.name != "nt":
        return

    candidates: list[Path] = []
    for base in sys.path:
        if not base:
            continue
        p = Path(base)
        for sub in ("nvidia/cublas/bin", "nvidia/cudnn/bin", "nvidia/cuda_nvrtc/bin"):
            d = p / sub
            if d.is_dir():
                candidates.append(d)

    # Also check .venv directly relative to sys.prefix and executable
    for root_dir in (Path(sys.prefix), Path(sys.executable).resolve().parent.parent):
        venv_site = root_dir / "Lib" / "site-packages"
        for sub in ("nvidia/cublas/bin", "nvidia/cudnn/bin", "nvidia/cuda_nvrtc/bin"):
            d = venv_site / sub
            if d.is_dir() and d not in candidates:
                candidates.append(d)

    path_entries = os.environ.get("PATH", "").split(os.pathsep)
    for d in candidates:
        d_str = str(d)
        try:
            os.add_dll_directory(d_str)
        except Exception:
            pass
        if d_str not in path_entries:
            path_entries.insert(0, d_str)
    os.environ["PATH"] = os.pathsep.join(path_entries)


AVAILABLE_MODELS = [
    {
        "id": "large-v3-turbo",
        "label": "Large v3 Turbo",
        "desc": "Баланс скорости и точности (~1.6 ГБ)",
    },
    {
        "id": "large-v3",
        "label": "Large v3",
        "desc": "Максимальная точность (~3.1 ГБ)",
    },
    {
        "id": "medium",
        "label": "Medium",
        "desc": "Средняя (~1.5 ГБ)",
    },
    {
        "id": "small",
        "label": "Small",
        "desc": "Быстрая (~480 МБ)",
    },
    {
        "id": "base",
        "label": "Base",
        "desc": "Минимальная (~145 МБ)",
    },
]


class WhisperEngine:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self._model: Any = None
        self._loaded_key: tuple[str, str, str] | None = None
        self._cancel_event = threading.Event()
        self._diarizer = SpeakerDiarizer()

    @staticmethod
    def detect_hardware() -> dict[str, Any]:
        cuda_count = 0
        try:
            import ctranslate2

            cuda_count = ctranslate2.get_cuda_device_count()
        except Exception:
            cuda_count = 0
        return {
            "cuda_available": cuda_count > 0,
            "cuda_devices": cuda_count,
            "recommended_device": "cuda" if cuda_count > 0 else "cpu",
        }

    def _resolve_device_and_compute(
        self, device: str, compute_type: str
    ) -> tuple[str, str]:
        hw = self.detect_hardware()
        resolved_device = device
        if resolved_device == "auto":
            resolved_device = "cuda" if hw["cuda_available"] else "cpu"
        elif resolved_device == "cuda" and not hw["cuda_available"]:
            resolved_device = "cpu"

        resolved_compute = compute_type
        if resolved_compute == "auto":
            resolved_compute = "float16" if resolved_device == "cuda" else "int8"
        elif resolved_device == "cpu" and resolved_compute == "float16":
            resolved_compute = "int8"

        return resolved_device, resolved_compute

    def _ensure_model(
        self,
        model_name: str,
        device: str,
        compute_type: str,
        on_status: Callable[[str], None] | None = None,
    ) -> tuple[Any, str, str]:
        resolved_device, resolved_compute = self._resolve_device_and_compute(
            device, compute_type
        )
        key = (model_name, resolved_device, resolved_compute)
        with self._lock:
            if self._model is not None and self._loaded_key == key:
                return self._model, resolved_device, resolved_compute

            if on_status:
                on_status(
                    f"Загрузка модели {model_name} ({resolved_device.upper()}, {resolved_compute})..."
                )

            from faster_whisper import WhisperModel

            try:
                model = WhisperModel(
                    model_name,
                    device=resolved_device,
                    compute_type=resolved_compute,
                )
            except Exception as exc:
                # Fallback to CPU if CUDA runtime fails unexpectedly
                if resolved_device == "cuda":
                    if on_status:
                        on_status(f"CUDA недоступна ({exc}), переключаюсь на CPU...")
                    resolved_device = "cpu"
                    resolved_compute = "int8"
                    key = (model_name, resolved_device, resolved_compute)
                    model = WhisperModel(
                        model_name,
                        device=resolved_device,
                        compute_type=resolved_compute,
                    )
                else:
                    raise

            self._model = model
            self._loaded_key = key
            return self._model, resolved_device, resolved_compute

    def cancel(self) -> None:
        self._cancel_event.set()

    def transcribe(
        self,
        audio_path: str | Path,
        *,
        model_name: str = "large-v3-turbo",
        language: str = "auto",
        device: str = "auto",
        compute_type: str = "auto",
        beam_size: int = 5,
        vad_filter: bool = True,
        diarization_enabled: bool = False,
        diarization_speakers: int = 0,
        diarization_sensitivity: int = 50,
        initial_prompt: str = "",
        hotwords: str = "",
        on_status: Callable[[str], None] | None = None,
        on_progress: Callable[[float, str], None] | None = None,
    ) -> dict[str, Any]:
        self._cancel_event.clear()
        model, used_device, used_compute = self._ensure_model(
            model_name, device, compute_type, on_status=on_status
        )
        if self._cancel_event.is_set():
            raise RuntimeError("Расшифровка отменена")

        if on_status:
            on_status("Декодирование аудио...")

        raw_audio = decode_audio_16k(audio_path)
        if self._cancel_event.is_set():
            raise RuntimeError("Расшифровка отменена")
        if raw_audio.size == 0:
            raise RuntimeError("Аудиодорожка пуста")

        audio_array = preprocess_audio_for_asr(raw_audio)

        if on_status:
            on_status("Расшифровка аудио...")

        lang_arg = None if not language or language == "auto" else language
        prompt_arg = initial_prompt.strip() or None
        hotwords_arg = hotwords.strip() or None
        need_word_ts = bool(diarization_enabled and int(diarization_speakers or 0) != 1)
        vad_params = {
            "threshold": 0.35,
            "neg_threshold": 0.25,
            "min_speech_duration_ms": 180,
            "min_silence_duration_ms": 700,
            "speech_pad_ms": 400,
        }

        def _run_inference(active_model: Any) -> tuple[list[dict[str, Any]], list[str], float, str, float]:
            transcribe_kwargs: dict[str, Any] = {
                "language": lang_arg,
                "beam_size": max(1, min(10, int(beam_size))),
                "patience": 1.2,
                "repetition_penalty": 1.05,
                "compression_ratio_threshold": 2.2,
                "language_detection_segments": 3,
                "vad_filter": bool(vad_filter),
                "vad_parameters": vad_params,
                "word_timestamps": need_word_ts,
            }
            if need_word_ts:
                transcribe_kwargs["hallucination_silence_threshold"] = 1.5
            if prompt_arg:
                transcribe_kwargs["initial_prompt"] = prompt_arg
            if hotwords_arg:
                transcribe_kwargs["hotwords"] = hotwords_arg

            segments_iter, info = active_model.transcribe(audio_array, **transcribe_kwargs)

            total_dur = float(getattr(info, "duration", 0.0) or 0.0)
            det_lang = str(getattr(info, "language", "") or "")
            l_prob = float(getattr(info, "language_probability", 0.0) or 0.0)

            segs: list[dict[str, Any]] = []
            parts: list[str] = []
            last_progress_emit = 0.0

            for seg in segments_iter:
                if self._cancel_event.is_set():
                    raise RuntimeError("Расшифровка отменена")
                seg_text = (seg.text or "").strip()
                if not seg_text:
                    continue
                if need_word_ts:
                    sub_segs = split_segment_by_words(
                        seg.start, seg.end, seg_text, getattr(seg, "words", None)
                    )
                    segs.extend(sub_segs)
                    parts.extend(s["text"] for s in sub_segs)
                else:
                    segs.append(
                        {
                            "start": round(float(seg.start), 2),
                            "end": round(float(seg.end), 2),
                            "text": seg_text,
                        }
                    )
                    parts.append(seg_text)
                if on_progress:
                    now = time.monotonic()
                    if (now - last_progress_emit) >= 0.15:
                        last_progress_emit = now
                        pct = (
                            min(0.95 if need_word_ts else 0.99, float(seg.end) / total_dur)
                            if total_dur > 0
                            else 0.5
                        )
                        on_progress(pct, " ".join(parts))

            return segs, parts, total_dur, det_lang, l_prob

        with self._infer_lock:
            try:
                segments, text_parts, total_duration, detected_lang, lang_prob = _run_inference(model)
            except Exception as exc:
                if self._cancel_event.is_set():
                    raise
                if used_device == "cuda":
                    if on_status:
                        on_status(f"Ошибка CUDA ({exc}), переключаюсь на CPU...")
                    model, used_device, used_compute = self._ensure_model(
                        model_name, "cpu", "int8", on_status=on_status
                    )
                    segments, text_parts, total_duration, detected_lang, lang_prob = _run_inference(model)
                else:
                    raise

        if self._cancel_event.is_set():
            raise RuntimeError("Расшифровка отменена")

        speakers: dict[str, str] = {}
        if diarization_enabled and segments:
            segments, speakers = self._diarizer.diarize(
                audio_array,
                segments,
                num_speakers=int(diarization_speakers or 0),
                sensitivity=int(diarization_sensitivity),
                on_status=on_status,
                cancel_event=self._cancel_event,
            )
            full_text = format_transcript_with_speakers(segments, speakers)
        else:
            full_text = " ".join(text_parts).strip()

        return {
            "text": full_text,
            "segments": segments,
            "speakers": speakers,
            "language": detected_lang,
            "language_probability": round(lang_prob, 3),
            "duration": round(total_duration, 2),
            "model": model_name,
            "device": used_device,
            "compute_type": used_compute,
        }

    def transcribe_live_chunk(
        self,
        audio_array: np.ndarray,
        *,
        model_name: str = "large-v3-turbo",
        language: str = "auto",
        device: str = "auto",
        compute_type: str = "auto",
        vad_filter: bool = True,
        initial_prompt: str = "",
        hotwords: str = "",
        stop_event: threading.Event | None = None,
        on_status: Callable[[str], None] | None = None,
    ) -> str:
        """Fast non-blocking preview transcription during active microphone recording."""
        if audio_array.size < 8000:  # < 0.5s
            return ""
        # Skip if final transcription is currently holding the inference lock
        if not self._infer_lock.acquire(blocking=False):
            return ""
        try:
            model, _, _ = self._ensure_model(
                model_name, device, compute_type, on_status=on_status
            )
            if stop_event is not None and stop_event.is_set():
                return ""
            cleaned = preprocess_audio_for_asr(audio_array)
            lang_arg = None if not language or language == "auto" else language
            live_kwargs: dict[str, Any] = {
                "language": lang_arg,
                "beam_size": 1,
                "vad_filter": bool(vad_filter),
                "vad_parameters": {
                    "threshold": 0.35,
                    "neg_threshold": 0.25,
                    "min_speech_duration_ms": 150,
                    "min_silence_duration_ms": 500,
                    "speech_pad_ms": 300,
                },
                "condition_on_previous_text": False,
            }
            if initial_prompt.strip():
                live_kwargs["initial_prompt"] = initial_prompt.strip()
            if hotwords.strip():
                live_kwargs["hotwords"] = hotwords.strip()
            segments_iter, _ = model.transcribe(cleaned, **live_kwargs)
            parts = []
            for seg in segments_iter:
                if stop_event is not None and stop_event.is_set():
                    return ""
                t = (seg.text or "").strip()
                if t:
                    parts.append(t)
            return " ".join(parts).strip()
        finally:
            self._infer_lock.release()
