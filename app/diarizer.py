from __future__ import annotations

import threading
from typing import Any, Callable

import numpy as np

SAMPLE_RATE = 16000
WESPEAKER_REPO = "Wespeaker/wespeaker-voxceleb-resnet34-LM"
WESPEAKER_FILE = "voxceleb_resnet34_LM.onnx"

# Tuned for WeSpeaker ResNet34-LM on real human speech (at sensitivity = 50%):
# - Same real speaker across varied intonation/volume typically scores 0.45..0.82
# - Different real speakers typically score -0.05..0.34
DEFAULT_NEURAL_SIM_THRESHOLD = 0.46
NEURAL_CENTROID_MERGE_THRESHOLD = 0.50
DEFAULT_FALLBACK_SIM_THRESHOLD = 0.84
FALLBACK_CENTROID_MERGE_THRESHOLD = 0.86
MAX_AUTO_SPEAKERS = 8


def resolve_diarization_thresholds(
    sensitivity: int = 50, *, is_neural: bool = True
) -> tuple[float, float, float]:
    """Map user sensitivity slider (0..100) to (sim_threshold, centroid_merge_threshold, phantom_merge_sim).

    Lower sensitivity (0) allows a single speaker's voice to vary widely without splitting;
    higher sensitivity (100) separates even closely similar voices.
    """
    t = max(0.0, min(100.0, float(sensitivity))) / 100.0
    if is_neural:
        sim_threshold = round(0.26 + 0.40 * t, 4)  # 0.26 .. 0.46 (at 50%) .. 0.66
        centroid_merge = round(sim_threshold + 0.04, 4)
        phantom_merge = round(max(0.15, sim_threshold - 0.18), 4)
        return sim_threshold, centroid_merge, phantom_merge

    sim_threshold = round(0.74 + 0.20 * t, 4)  # 0.74 .. 0.84 (at 50%) .. 0.94
    centroid_merge = round(min(0.98, sim_threshold + 0.02), 4)
    phantom_merge = round(max(0.50, sim_threshold - 0.15), 4)
    return sim_threshold, centroid_merge, phantom_merge

_FRAME_LEN = int(round(SAMPLE_RATE * 0.025))  # 400 samples (25 ms)
_FRAME_SHIFT = int(round(SAMPLE_RATE * 0.010))  # 160 samples (10 ms)
_N_FFT = 512
_NUM_MEL_BINS = 80


def _build_povey_window(frame_len: int = _FRAME_LEN) -> np.ndarray:
    n = np.arange(frame_len, dtype=np.float32)
    return np.power(0.5 - 0.5 * np.cos(2.0 * np.pi * n / (frame_len - 1)), 0.85).astype(
        np.float32
    )


def _build_kaldi_mel_fb(
    sample_rate: int = SAMPLE_RATE,
    n_fft: int = _N_FFT,
    num_mel_bins: int = _NUM_MEL_BINS,
    low_freq: float = 20.0,
) -> np.ndarray:
    low_mel = 1127.0 * np.log(1.0 + low_freq / 700.0)
    high_mel = 1127.0 * np.log(1.0 + (sample_rate / 2.0) / 700.0)
    mel_pts = np.linspace(low_mel, high_mel, num_mel_bins + 2)
    fft_freqs = np.fft.rfftfreq(n_fft, d=1.0 / sample_rate)
    fft_mels = 1127.0 * np.log(1.0 + fft_freqs / 700.0)
    fb = np.zeros((num_mel_bins, fft_freqs.size), dtype=np.float32)
    for m in range(num_mel_bins):
        left, center, right = mel_pts[m], mel_pts[m + 1], mel_pts[m + 2]
        up = (fft_mels - left) / max(1e-6, center - left)
        down = (right - fft_mels) / max(1e-6, right - center)
        fb[m] = np.maximum(0.0, np.minimum(up, down))
    return fb


_POVEY_WINDOW = _build_povey_window()
_MEL_FB_T = _build_kaldi_mel_fb().T


def compute_kaldi_fbank(audio_16k: np.ndarray) -> np.ndarray:
    """Compute 80-dim Kaldi log-mel filterbank features with CMN for WeSpeaker."""
    sig = audio_16k.astype(np.float32, copy=False) * 32768.0
    if sig.size < _FRAME_LEN:
        sig = np.pad(sig, (0, _FRAME_LEN - sig.size))
    num_frames = 1 + (sig.size - _FRAME_LEN) // _FRAME_SHIFT
    idx = np.arange(_FRAME_LEN)[None, :] + np.arange(num_frames)[:, None] * _FRAME_SHIFT
    frames = sig[idx].copy()

    # Per-frame DC removal and pre-emphasis (0.97)
    frames -= frames.mean(axis=1, keepdims=True)
    frames[:, 1:] -= 0.97 * frames[:, :-1]
    frames[:, 0] *= 1.0 - 0.97
    frames *= _POVEY_WINDOW[None, :]

    spec = np.fft.rfft(frames, n=_N_FFT, axis=1)
    power = (spec.real * spec.real + spec.imag * spec.imag).astype(np.float32)
    mel_e = np.maximum(power @ _MEL_FB_T, np.finfo(np.float32).eps)
    feats = np.log(mel_e).astype(np.float32)

    # Cepstral mean normalization (required by WeSpeaker)
    feats -= feats.mean(axis=0, keepdims=True)
    return feats


def _extract_active_speech(chunk: np.ndarray) -> tuple[np.ndarray, float]:
    """Keep active speech frames (stripping leading, trailing, and long internal pauses)."""
    if chunk.size == 0:
        return chunk, 0.0
    win = 320  # 20 ms
    n = chunk.size // win
    if n < 6:
        return chunk, chunk.size / SAMPLE_RATE

    blocks = chunk[: n * win].reshape(n, win)
    rms = np.sqrt(np.mean(blocks * blocks, axis=1))
    peak = float(rms.max())
    if peak <= 1e-5:
        return chunk, 0.0

    # Dilate active mask by ±2 frames (40 ms) to keep natural speech transitions
    mask = rms >= peak * 0.08
    if not np.any(mask):
        return chunk, 0.0
    padded = np.pad(mask, (2, 2), mode="constant", constant_values=False)
    dilated = (
        padded[0:n]
        | padded[1 : n + 1]
        | padded[2 : n + 2]
        | padded[3 : n + 3]
        | padded[4 : n + 4]
    )
    active = blocks[dilated].reshape(-1)
    active_dur = active.size / SAMPLE_RATE
    if active.size < int(0.35 * SAMPLE_RATE):
        return chunk, active_dur

    # Normalize RMS so quiet and loud utterances from the same speaker match cleanly
    active = active - float(active.mean())
    active_rms = float(np.sqrt(np.mean(active * active)))
    if active_rms > 1e-5:
        gain = min(8.0, 0.1 / active_rms)
        active = np.clip(active * gain, -0.98, 0.98)
    return active.astype(np.float32, copy=False), active_dur


def _fallback_acoustic_embedding(audio_16k: np.ndarray) -> np.ndarray:
    """Pure-NumPy acoustic speaker descriptor used only if ONNX model cannot be loaded."""
    feats = compute_kaldi_fbank(audio_16k)
    mean_f = feats.mean(axis=0)
    std_f = feats.std(axis=0)
    if feats.shape[0] > 2:
        delta = np.diff(feats, axis=0)
        delta_std = delta.std(axis=0)
    else:
        delta_std = np.zeros_like(mean_f)
    vec = np.concatenate([mean_f, std_f * 0.7, delta_std * 0.5]).astype(np.float32)
    norm = float(np.linalg.norm(vec))
    return vec / (norm + 1e-8)


def split_segment_by_words(
    seg_start: float,
    seg_end: float,
    seg_text: str,
    words: list[Any] | None,
) -> list[dict[str, Any]]:
    """Split a Whisper segment on pauses / sentence boundaries to catch mid-segment speaker turns."""
    clean_text = (seg_text or "").strip()
    if not clean_text:
        return []
    if not words:
        return [
            {
                "start": round(float(seg_start), 2),
                "end": round(float(seg_end), 2),
                "text": clean_text,
            }
        ]

    chunks: list[dict[str, Any]] = []
    cur_words: list[str] = []
    cur_start: float | None = None
    cur_end: float = float(seg_start)

    for w in words:
        w_text = str(getattr(w, "word", "") or "")
        if not w_text.strip():
            continue
        w_start = float(getattr(w, "start", cur_end) or cur_end)
        w_end = float(getattr(w, "end", w_start) or w_start)

        if cur_start is not None:
            gap = w_start - cur_end
            prev_text = "".join(cur_words).rstrip()
            ends_sentence = bool(prev_text) and prev_text[-1] in ".?!…"
            cur_dur = cur_end - cur_start

            should_split = (
                gap >= 0.45
                or (ends_sentence and gap >= 0.22 and cur_dur >= 0.55)
                or (ends_sentence and cur_dur >= 6.0)
            )
            if should_split:
                joined = "".join(cur_words).strip()
                if joined:
                    chunks.append(
                        {
                            "start": round(cur_start, 2),
                            "end": round(cur_end, 2),
                            "text": joined,
                        }
                    )
                cur_words = []
                cur_start = None

        if cur_start is None:
            cur_start = w_start
        cur_words.append(w_text)
        cur_end = max(w_end, cur_start)

    if cur_words and cur_start is not None:
        joined = "".join(cur_words).strip()
        if joined:
            chunks.append(
                {
                    "start": round(cur_start, 2),
                    "end": round(cur_end, 2),
                    "text": joined,
                }
            )

    if not chunks:
        return [
            {
                "start": round(float(seg_start), 2),
                "end": round(float(seg_end), 2),
                "text": clean_text,
            }
        ]
    return chunks


def _weighted_centroid(embeddings: np.ndarray, weights: np.ndarray) -> np.ndarray:
    w = np.maximum(weights, 0.1).astype(np.float32)
    c = (embeddings * w[:, None]).sum(axis=0)
    return c / (float(np.linalg.norm(c)) + 1e-8)


def _agglomerative_cosine_cluster(
    embeddings: np.ndarray,
    weights: np.ndarray,
    *,
    num_speakers: int = 0,
    sim_threshold: float = DEFAULT_NEURAL_SIM_THRESHOLD,
    centroid_merge_threshold: float = NEURAL_CENTROID_MERGE_THRESHOLD,
    phantom_merge_sim: float = 0.28,
    max_speakers: int = MAX_AUTO_SPEAKERS,
) -> list[int]:
    """Duration-weighted agglomerative cosine clustering with centroid consolidation."""
    n = embeddings.shape[0]
    if n == 0:
        return []
    if n == 1:
        return [0]

    target_k = max(0, int(num_speakers))
    if target_k == 1:
        return [0] * n

    # Vectorized O(n^2) UPGMA (average-linkage) via Lance-Williams update
    sim = (embeddings @ embeddings.T).astype(np.float32, copy=True)
    np.fill_diagonal(sim, -2.0)
    active = np.ones(n, dtype=bool)
    sizes = np.ones(n, dtype=np.float32)
    members_map: list[list[int]] = [[i] for i in range(n)]
    n_active = n

    while n_active > 1:
        if target_k > 0 and n_active <= target_k:
            break

        flat_idx = int(np.argmax(sim))
        a, b = divmod(flat_idx, n)
        best_sim = float(sim[a, b])
        if a == b or best_sim <= -1.5:
            break

        if target_k == 0 and best_sim < sim_threshold and n_active <= max_speakers:
            break

        if a > b:
            a, b = b, a

        na = float(sizes[a])
        nb = float(sizes[b])
        new_row = (na * sim[a] + nb * sim[b]) / (na + nb)
        active[b] = False
        new_row[~active] = -2.0
        new_row[a] = -2.0
        sim[a, :] = new_row
        sim[:, a] = new_row
        sim[b, :] = -2.0
        sim[:, b] = -2.0
        sizes[a] = na + nb
        members_map[a].extend(members_map[b])
        members_map[b] = []
        n_active -= 1

    clusters: list[list[int]] = [m for i, m in enumerate(members_map) if active[i]]

    # In auto mode, merge clusters whose duration-weighted centroids represent the same speaker
    if target_k == 0 and len(clusters) > 1:
        while len(clusters) > 1:
            centroids = [
                _weighted_centroid(embeddings[c], weights[c]) for c in clusters
            ]
            best_csim = -2.0
            best_pair = (0, 1)
            for a in range(len(centroids)):
                for b in range(a + 1, len(centroids)):
                    csim = float(centroids[a] @ centroids[b])
                    if csim > best_csim:
                        best_csim = csim
                        best_pair = (a, b)
            if best_csim < centroid_merge_threshold:
                break
            a, b = best_pair
            clusters[a].extend(clusters[b])
            clusters.pop(b)

        # Guard against phantom single-blip speakers caused by laughter/coughs/intonation spikes
        total_w = float(weights.sum())
        if len(clusters) > 1 and total_w > 0:
            merged = True
            while merged and len(clusters) > 1:
                merged = False
                centroids = [
                    _weighted_centroid(embeddings[c], weights[c]) for c in clusters
                ]
                c_weights = [float(weights[c].sum()) for c in clusters]
                smallest_idx = int(np.argmin(c_weights))
                sm_members = clusters[smallest_idx]
                sm_w = c_weights[smallest_idx]
                if len(sm_members) == 1 and sm_w < 1.8 and (sm_w / total_w) < 0.15:
                    other_idxs = [i for i in range(len(clusters)) if i != smallest_idx]
                    best_other = max(
                        other_idxs,
                        key=lambda j: float(centroids[smallest_idx] @ centroids[j]),
                    )
                    if float(centroids[smallest_idx] @ centroids[best_other]) >= phantom_merge_sim:
                        clusters[best_other].extend(sm_members)
                        clusters.pop(smallest_idx)
                        merged = True

    labels = [0] * n
    for cid, members in enumerate(clusters):
        for idx in members:
            labels[idx] = cid

    # One duration-weighted centroid refinement pass for boundary segments
    if len(clusters) > 1:
        centroids = [_weighted_centroid(embeddings[c], weights[c]) for c in clusters]
        c_mat = np.stack(centroids, axis=0)
        sims = embeddings @ c_mat.T
        refined = [int(np.argmax(sims[i])) for i in range(n)]
        if target_k == 0 or len(set(refined)) == len(clusters):
            labels = refined

    return labels


class SpeakerDiarizer:
    """Offline speaker diarizer powered by WeSpeaker ResNet34-LM ONNX."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session: Any = None
        self._use_fallback = False

    def _ensure_session(
        self, on_status: Callable[[str], None] | None = None
    ) -> Any | None:
        with self._lock:
            if self._session is not None:
                return self._session
            if self._use_fallback:
                return None

            try:
                import onnxruntime as ort
                from huggingface_hub import hf_hub_download

                if on_status:
                    on_status("Загрузка модели разделения голосов (~25 МБ)...")

                model_path = hf_hub_download(WESPEAKER_REPO, WESPEAKER_FILE)
                sess_opts = ort.SessionOptions()
                sess_opts.intra_op_num_threads = 4
                sess_opts.inter_op_num_threads = 1
                self._session = ort.InferenceSession(
                    model_path,
                    sess_options=sess_opts,
                    providers=["CPUExecutionProvider"],
                )
                return self._session
            except Exception:
                # Offline before first download or runtime error -> graceful acoustic fallback
                self._use_fallback = True
                return None

    def _embed_window(self, audio_win: np.ndarray, session: Any | None) -> np.ndarray:
        if session is not None:
            feats = compute_kaldi_fbank(audio_win)
            emb = session.run(["embs"], {"feats": feats[None, :, :]})[0][0]
            emb = emb.astype(np.float32, copy=False)
            return emb / (float(np.linalg.norm(emb)) + 1e-8)
        return _fallback_acoustic_embedding(audio_win)

    def _extract_embedding(
        self, chunk: np.ndarray, session: Any | None
    ) -> tuple[np.ndarray, float]:
        active, active_dur = _extract_active_speech(chunk)
        win_len = 3 * SAMPLE_RATE  # 3.0 s windows for stable voiceprints

        if active.size <= int(4.5 * SAMPLE_RATE):
            return self._embed_window(active, session), active_dur

        # Multi-window averaging on long segments for lower-variance speaker voiceprint
        max_total = 9 * SAMPLE_RATE
        if active.size > max_total:
            offset = (active.size - max_total) // 2
            active = active[offset : offset + max_total]

        starts = np.linspace(0, max(0, active.size - win_len), num=3, dtype=int)
        embs = [self._embed_window(active[s : s + win_len], session) for s in starts]
        avg = np.mean(np.stack(embs, axis=0), axis=0).astype(np.float32)
        return avg / (float(np.linalg.norm(avg)) + 1e-8), active_dur

    def diarize(
        self,
        audio_16k: np.ndarray,
        segments: list[dict[str, Any]],
        *,
        num_speakers: int = 0,
        sensitivity: int = 50,
        on_status: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, str]]:
        """Assign speaker IDs ('speaker_1', 'speaker_2', ...) to segments.

        Returns (updated_segments, speakers_map) where speakers_map maps
        speaker_id -> default Russian label ('Человек 1', 'Человек 2', ...).
        """
        if not segments:
            return segments, {}

        # Explicit 1-speaker monologue mode: skip clustering completely
        if int(num_speakers or 0) == 1:
            updated = [{**seg, "speaker": "speaker_1"} for seg in segments]
            return updated, {"speaker_1": "Человек 1"}

        session = self._ensure_session(on_status=on_status)
        if on_status:
            on_status("Определение собеседников...")

        sim_threshold, centroid_merge_threshold, phantom_merge_sim = (
            resolve_diarization_thresholds(sensitivity, is_neural=session is not None)
        )

        # Compute embeddings and active speech durations for segments
        total_samples = audio_16k.size
        seg_embs: list[np.ndarray | None] = [None] * len(segments)
        seg_active_durs: list[float] = [0.0] * len(segments)
        long_indices: list[int] = []
        medium_indices: list[int] = []
        short_indices: list[int] = []

        total_segs = len(segments)
        last_pct = -1
        for idx, seg in enumerate(segments):
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Расшифровка отменена")
            s0 = max(0, int(round(float(seg.get("start", 0.0)) * SAMPLE_RATE)))
            s1 = min(total_samples, int(round(float(seg.get("end", 0.0)) * SAMPLE_RATE)))
            if s1 <= s0:
                continue
            raw_dur = (s1 - s0) / SAMPLE_RATE
            if raw_dur < 0.25:
                continue
            chunk = audio_16k[s0:s1]
            emb, active_dur = self._extract_embedding(chunk, session)
            seg_embs[idx] = emb
            seg_active_durs[idx] = max(active_dur, raw_dur * 0.5)
            if active_dur >= 1.2:
                long_indices.append(idx)
            elif active_dur >= 0.65:
                medium_indices.append(idx)
            else:
                short_indices.append(idx)
            if on_status and total_segs >= 20:
                pct = int((idx + 1) * 100 / total_segs)
                if pct >= last_pct + 5:
                    last_pct = pct
                    on_status(f"Определение собеседников... {pct}%")

        # Prefer >= 1.2s anchors to avoid noisy short-clip false splits
        if len(long_indices) >= 2:
            anchor_indices = long_indices
            assign_indices = medium_indices + short_indices
        elif long_indices or medium_indices:
            anchor_indices = long_indices + medium_indices
            assign_indices = short_indices
        else:
            anchor_indices = list(short_indices)
            assign_indices = []

        raw_labels: list[int | None] = [None] * len(segments)
        centroids: dict[int, np.ndarray] = {}

        if anchor_indices:
            emb_mat = np.stack([seg_embs[i] for i in anchor_indices], axis=0)  # type: ignore[arg-type]
            w_arr = np.array([seg_active_durs[i] for i in anchor_indices], dtype=np.float32)
            cluster_ids = _agglomerative_cosine_cluster(
                emb_mat,
                w_arr,
                num_speakers=num_speakers,
                sim_threshold=sim_threshold,
                centroid_merge_threshold=centroid_merge_threshold,
                phantom_merge_sim=phantom_merge_sim,
            )
            cluster_members: dict[int, list[int]] = {}
            for seg_i, cid in zip(anchor_indices, cluster_ids):
                raw_labels[seg_i] = cid
                cluster_members.setdefault(cid, []).append(seg_i)

            for cid, idxs in cluster_members.items():
                vecs = np.stack([seg_embs[i] for i in idxs], axis=0)  # type: ignore[arg-type]
                ws = np.array([seg_active_durs[i] for i in idxs], dtype=np.float32)
                centroids[cid] = _weighted_centroid(vecs, ws)

            # Assign shorter segments to best-matching cluster centroid
            for idx in assign_indices:
                emb = seg_embs[idx]
                if emb is None or not centroids:
                    continue
                best_cid = max(centroids, key=lambda c: float(emb @ centroids[c]))
                best_sim = float(emb @ centroids[best_cid])
                if best_sim >= 0.28:
                    raw_labels[idx] = best_cid

        # Fill any unassigned (tiny) segments from temporally nearest assigned neighbor
        assigned_indices = [i for i, lbl in enumerate(raw_labels) if lbl is not None]
        if not assigned_indices:
            raw_labels = [0] * len(segments)
        else:
            for i, lbl in enumerate(raw_labels):
                if lbl is not None:
                    continue
                mid_i = 0.5 * (float(segments[i]["start"]) + float(segments[i]["end"]))
                nearest = min(
                    assigned_indices,
                    key=lambda j: abs(
                        0.5 * (float(segments[j]["start"]) + float(segments[j]["end"])) - mid_i
                    ),
                )
                raw_labels[i] = raw_labels[nearest]

        # Anti-flicker smoothing for short isolated middle turns (< 1.0s)
        if len(raw_labels) >= 3 and len(centroids) > 1:
            for i in range(1, len(raw_labels) - 1):
                if (
                    seg_active_durs[i] < 1.0
                    and raw_labels[i - 1] == raw_labels[i + 1]
                    and raw_labels[i] != raw_labels[i - 1]
                ):
                    emb = seg_embs[i]
                    neighbor_cid = raw_labels[i - 1]
                    cur_cid = raw_labels[i]
                    if (
                        emb is None
                        or neighbor_cid is None
                        or cur_cid is None
                        or neighbor_cid not in centroids
                        or cur_cid not in centroids
                    ):
                        raw_labels[i] = neighbor_cid
                    else:
                        sim_neighbor = float(emb @ centroids[neighbor_cid])
                        sim_cur = float(emb @ centroids[cur_cid])
                        if (sim_cur - sim_neighbor) < 0.10:
                            raw_labels[i] = neighbor_cid

        # Renumber speakers chronologically by first appearance: speaker_1, speaker_2, ...
        cid_to_speaker_id: dict[int, str] = {}
        speakers_map: dict[str, str] = {}
        next_num = 1
        updated_segments: list[dict[str, Any]] = []

        for seg, cid in zip(segments, raw_labels):
            cid_int = 0 if cid is None else int(cid)
            if cid_int not in cid_to_speaker_id:
                spk_id = f"speaker_{next_num}"
                cid_to_speaker_id[cid_int] = spk_id
                speakers_map[spk_id] = f"Человек {next_num}"
                next_num += 1
            new_seg = dict(seg)
            new_seg["speaker"] = cid_to_speaker_id[cid_int]
            updated_segments.append(new_seg)

        return updated_segments, speakers_map
