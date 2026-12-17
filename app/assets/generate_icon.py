"""Generate a crisp, completely flat blue AM-wave icon (.ico, .png, .svg).
No glows, no gradients, no text, no extra effects."""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

import numpy as np

ASSETS_DIR = Path(__file__).resolve().parent


def _encode_png(rgba: np.ndarray) -> bytes:
    h, w, _ = rgba.shape
    raw = b"".join(b"\x00" + rgba[y].tobytes() for y in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, level=9))
        + chunk(b"IEND", b"")
    )


def _downsample(rgba: np.ndarray, target: int) -> np.ndarray:
    h, w, _ = rgba.shape
    factor = h // target
    if factor <= 1:
        return rgba
    reshaped = rgba[: target * factor, : target * factor].reshape(
        target, factor, target, factor, 4
    )
    return np.clip(np.round(reshaped.mean(axis=(1, 3))), 0, 255).astype(np.uint8)


def _am_wave_y(t: np.ndarray) -> np.ndarray:
    """Iconic AM amplitude-modulated waveform centered at y=0.5."""
    # Smooth bell envelope with clean taper to flat horizontal tails
    dist = np.abs(t - 0.5)
    env = np.where(dist < 0.34, np.cos(math.pi * dist / 0.68) ** 2.1, 0.0)
    # 5 full cycles across the envelope -> recognizable AM double-peak silhouette
    return 0.50 - 0.27 * env * np.cos(2.0 * math.pi * 6.0 * (t - 0.5))


def _render_icon(size: int = 512) -> np.ndarray:
    # 2x supersampling for clean geometric edges
    s = size * 2
    yy, xx = np.mgrid[0:s, 0:s].astype(np.float32)
    u = (xx + 0.5) / s
    v = (yy + 0.5) / s

    # Flat rounded square background (#080c14)
    cx, cy = u - 0.5, v - 0.5
    half = 0.47
    rad = 0.14
    qx = np.abs(cx) - (half - rad)
    qy = np.abs(cy) - (half - rad)
    sdf = (
        np.sqrt(np.maximum(qx, 0.0) ** 2 + np.maximum(qy, 0.0) ** 2)
        + np.minimum(np.maximum(qx, qy), 0.0)
        - rad
    )
    px = 1.0 / s
    bg_alpha = np.clip(0.5 - sdf / (1.5 * px), 0.0, 1.0)

    # Solid flat colors: deep slate #080c14 and cobalt blue #3b82f6
    bg_r, bg_g, bg_b = 8.0, 12.0, 20.0
    fg_r, fg_g, fg_b = 59.0, 130.0, 246.0

    # Sample AM wave curve densely
    num_pts = 560
    t = np.linspace(0.09, 0.91, num_pts, dtype=np.float32)
    y_curve = _am_wave_y(t)

    # Exact 2D distance to polyline inside bounding box
    y0, y1 = int(0.18 * s), int(0.82 * s)
    x0, x1 = int(0.06 * s), int(0.94 * s)
    sub_u = u[y0:y1, x0:x1]
    sub_v = v[y0:y1, x0:x1]
    sub_d2 = np.full(sub_u.shape, 1e9, dtype=np.float32)

    for i in range(num_pts - 1):
        ax, ay = t[i], y_curve[i]
        bx, by = t[i + 1], y_curve[i + 1]
        abx, aby = bx - ax, by - ay
        ab_len2 = abx * abx + aby * aby + 1e-12
        proj = np.clip(((sub_u - ax) * abx + (sub_v - ay) * aby) / ab_len2, 0.0, 1.0)
        dx = sub_u - (ax + proj * abx)
        dy = sub_v - (ay + proj * aby)
        np.minimum(sub_d2, dx * dx + dy * dy, out=sub_d2)

    min_d = np.full((s, s), 1e9, dtype=np.float32)
    min_d[y0:y1, x0:x1] = np.sqrt(sub_d2)

    # Thick, crisp, flat stroke (clearly legible even at 16x16 taskbar size)
    stroke_r = 0.026
    wave_mask = np.clip((stroke_r - min_d) / (1.5 * px) + 0.5, 0.0, 1.0)

    r = bg_r * (1.0 - wave_mask) + fg_r * wave_mask
    g = bg_g * (1.0 - wave_mask) + fg_g * wave_mask
    b = bg_b * (1.0 - wave_mask) + fg_b * wave_mask

    rgba = np.zeros((s, s, 4), dtype=np.uint8)
    rgba[..., 0] = np.clip(np.round(r), 0, 255).astype(np.uint8)
    rgba[..., 1] = np.clip(np.round(g), 0, 255).astype(np.uint8)
    rgba[..., 2] = np.clip(np.round(b), 0, 255).astype(np.uint8)
    rgba[..., 3] = np.clip(np.round(bg_alpha * 255.0), 0, 255).astype(np.uint8)
    return _downsample(rgba, size)


def build_ico(base_512: np.ndarray, sizes: list[int]) -> bytes:
    frames: list[tuple[int, bytes]] = []
    for sz in sizes:
        img = _downsample(base_512, sz)
        frames.append((sz, _encode_png(img)))

    header = struct.pack("<HHH", 0, 1, len(frames))
    offset = 6 + 16 * len(frames)
    entries = []
    blobs = []
    for sz, png_bytes in frames:
        w_byte = 0 if sz >= 256 else sz
        h_byte = 0 if sz >= 256 else sz
        entries.append(
            struct.pack("<BBBBHHII", w_byte, h_byte, 0, 0, 1, 32, len(png_bytes), offset)
        )
        blobs.append(png_bytes)
        offset += len(png_bytes)

    return header + b"".join(entries) + b"".join(blobs)


def build_svg() -> str:
    t = np.linspace(0.09, 0.91, 220, dtype=np.float32)
    y = _am_wave_y(t)
    poly = " ".join(f"{float(tx) * 256:.2f},{float(ty) * 256:.2f}" for tx, ty in zip(t, y))
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="256" height="256">
  <rect x="8" y="8" width="240" height="240" rx="36" fill="#080c14"/>
  <polyline points="{poly}" fill="none" stroke="#3b82f6" stroke-width="13.5" stroke-linecap="round" stroke-linejoin="round"/>
</svg>
"""


def main() -> None:
    base_512 = _render_icon(512)
    (ASSETS_DIR / "icon.png").write_bytes(_encode_png(_downsample(base_512, 256)))
    ico_bytes = build_ico(base_512, [16, 24, 32, 48, 64, 128, 256])
    (ASSETS_DIR / "icon.ico").write_bytes(ico_bytes)
    (ASSETS_DIR / "icon.svg").write_text(build_svg(), encoding="utf-8")
    print("Generated flat AM-wave icon.ico, icon.png, icon.svg")


if __name__ == "__main__":
    main()
