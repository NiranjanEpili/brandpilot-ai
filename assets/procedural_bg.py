"""
Procedural animated background video generator for offline / zero-API-key renders.
V2: Theme-aware (creator-lime, hormozi-gold, luxury-noir, cyber-neon, editorial-cream)
layered motion backdrops with moving cyber-grids, radial light sweeps,
glassmorphism wave bands, and warm editorial paper pulses via pure FFmpeg.
"""

from datetime import datetime, timezone
import os
import shutil
import subprocess
from typing import Dict, List, Optional


FFMPEG_BIN = (
    "/opt/homebrew/bin/ffmpeg"
    if os.path.exists("/opt/homebrew/bin/ffmpeg")
    else (shutil.which("ffmpeg") or "ffmpeg")
)

PROCEDURAL_STYLES: List[Dict] = [
    {
        "name": "dark_lime_grid",
        "theme": "creator-lime",
        "grad_type": "radial",
        "colors": ["0x0B0E11", "0x151D19", "0x1F2D19", "0x0E1217"],
        "speed": 0.036,
        "grid_minor": {"size": 72, "thickness": 1, "color": "0xC5F849@0.11", "vx": 18, "vy": 11},
        "grid_major": {"size": 216, "thickness": 2, "color": "0xFFFFFF@0.05", "vx": 18, "vy": 11},
        "accent": "0xC5F849",
        "band": "0xC5F849@0.04",
        "vignette": "PI/4.2",
        "grain": 3,
    },
    {
        "name": "lime_obsidian_sweep",
        "theme": "creator-lime",
        "grad_type": "linear",
        "colors": ["0x090C10", "0x121A14", "0x182417"],
        "speed": 0.032,
        "grid_minor": {"size": 64, "thickness": 1, "color": "0xC5F849@0.09", "vx": -16, "vy": 10},
        "grid_major": {"size": 256, "thickness": 2, "color": "0xC5F849@0.05", "vx": -16, "vy": 10},
        "accent": "0xC5F849",
        "band": "0xFFFFFF@0.03",
        "vignette": "PI/4.2",
        "grain": 3,
    },
    {
        "name": "hormozi_gold_pulse",
        "theme": "hormozi-gold",
        "grad_type": "radial",
        "colors": ["0x0E0B07", "0x231A0B", "0x2F220A", "0x120E08"],
        "speed": 0.04,
        "grid_minor": {"size": 80, "thickness": 1, "color": "0xFACC15@0.10", "vx": -16, "vy": 12},
        "grid_major": {"size": 240, "thickness": 2, "color": "0xF97316@0.06", "vx": -16, "vy": 12},
        "accent": "0xFACC15",
        "band": "0xFACC15@0.04",
        "vignette": "PI/4.2",
        "grain": 3,
    },
    {
        "name": "hormozi_amber_sweep",
        "theme": "hormozi-gold",
        "grad_type": "linear",
        "colors": ["0x0B0906", "0x1C1509", "0x281B0B"],
        "speed": 0.034,
        "grid_minor": {"size": 68, "thickness": 1, "color": "0xF59E0B@0.09", "vx": 15, "vy": -10},
        "grid_major": {"size": 204, "thickness": 2, "color": "0xFACC15@0.05", "vx": 15, "vy": -10},
        "accent": "0xF59E0B",
        "band": "0xFEF08A@0.03",
        "vignette": "PI/4.2",
        "grain": 3,
    },
    {
        "name": "luxury_noir_sweep",
        "theme": "luxury-noir",
        "grad_type": "linear",
        "colors": ["0x07080A", "0x14151A", "0x1E1A13", "0x0B0C10"],
        "speed": 0.022,
        "grid_minor": {"size": 90, "thickness": 1, "color": "0xE5C17B@0.07", "vx": 10, "vy": -8},
        "grid_major": {"size": 270, "thickness": 2, "color": "0xFFFFFF@0.04", "vx": 10, "vy": -8},
        "accent": "0xE5C17B",
        "band": "0xE5C17B@0.03",
        "vignette": "PI/4.0",
        "grain": 2,
    },
    {
        "name": "luxury_graphite_radial",
        "theme": "luxury-noir",
        "grad_type": "radial",
        "colors": ["0x090A0D", "0x17181E", "0x211D17"],
        "speed": 0.025,
        "grid_minor": {"size": 76, "thickness": 1, "color": "0xFFFFFF@0.06", "vx": -10, "vy": 6},
        "grid_major": {"size": 228, "thickness": 2, "color": "0xE5C17B@0.05", "vx": -10, "vy": 6},
        "accent": "0xE5C17B",
        "band": "0xFFFFFF@0.03",
        "vignette": "PI/4.0",
        "grain": 2,
    },
    {
        "name": "cyber_neon_matrix",
        "theme": "cyber-neon",
        "grad_type": "radial",
        "colors": ["0x070B16", "0x13112B", "0x0B2430", "0x190E2B"],
        "speed": 0.045,
        "grid_minor": {"size": 64, "thickness": 1, "color": "0x22D3EE@0.11", "vx": 22, "vy": 14},
        "grid_major": {"size": 192, "thickness": 2, "color": "0xEC4899@0.07", "vx": 22, "vy": 14},
        "accent": "0x22D3EE",
        "band": "0x22D3EE@0.04",
        "vignette": "PI/4.2",
        "grain": 3,
    },
    {
        "name": "cyber_magenta_wave",
        "theme": "cyber-neon",
        "grad_type": "linear",
        "colors": ["0x080A18", "0x191032", "0x0B2235"],
        "speed": 0.038,
        "grid_minor": {"size": 72, "thickness": 1, "color": "0xEC4899@0.10", "vx": -20, "vy": 12},
        "grid_major": {"size": 216, "thickness": 2, "color": "0x22D3EE@0.06", "vx": -20, "vy": 12},
        "accent": "0xEC4899",
        "band": "0xEC4899@0.04",
        "vignette": "PI/4.2",
        "grain": 3,
    },
    {
        "name": "cream_studio_grid",
        "theme": "editorial-cream",
        "grad_type": "linear",
        "colors": ["0xF6F4EC", "0xEFECE0", "0xE5E9D6"],
        "speed": 0.025,
        "grid_minor": {"size": 64, "thickness": 1, "color": "0x1A1B18@0.08", "vx": 14, "vy": 4},
        "grid_major": {"size": 256, "thickness": 2, "color": "0x1A1B18@0.05", "vx": 14, "vy": 4},
        "accent": "0x65A30D",
        "band": "0x1A1B18@0.03",
        "vignette": None,
        "grain": 2,
    },
    {
        "name": "warm_amber_paper",
        "theme": "editorial-cream",
        "grad_type": "radial",
        "colors": ["0xF3EFE4", "0xEAE2CE", "0xE4DCC4"],
        "speed": 0.024,
        "grid_minor": {"size": 72, "thickness": 1, "color": "0x2B2923@0.07", "vx": -12, "vy": 8},
        "grid_major": {"size": 216, "thickness": 2, "color": "0x2B2923@0.04", "vx": -12, "vy": 8},
        "accent": "0xD97706",
        "band": "0x2B2923@0.03",
        "vignette": None,
        "grain": 2,
    },
]

_STYLE_BY_NAME = {s["name"]: s for s in PROCEDURAL_STYLES}

_THEME_STYLE_MAP = {
    "creator-lime": ["dark_lime_grid", "lime_obsidian_sweep"],
    "hormozi-gold": ["hormozi_gold_pulse", "hormozi_amber_sweep"],
    "luxury-noir": ["luxury_noir_sweep", "luxury_graphite_radial"],
    "cyber-neon": ["cyber_neon_matrix", "cyber_magenta_wave"],
    "editorial-cream": ["cream_studio_grid", "warm_amber_paper"],
}


def pick_procedural_style(
    scene_index: int = 0,
    beat_role: str = "value",
    vibe: str = "energetic",
    explicit_style: Optional[str] = None,
    theme: Optional[str] = None,
) -> Dict:
    """Selects a visually distinct preset matching theme, vibe, beat_role, and scene_index."""
    if explicit_style and explicit_style in _STYLE_BY_NAME:
        return _STYLE_BY_NAME[explicit_style]

    theme_norm = (theme or "").strip().lower()
    if theme_norm in _THEME_STYLE_MAP:
        order = _THEME_STYLE_MAP[theme_norm]
        role_offset = {"hook": 0, "value": 1, "proof": 0, "cta": 1}.get((beat_role or "value").lower(), 0)
        return _STYLE_BY_NAME[order[(scene_index + role_offset) % len(order)]]

    vibe_norm = (vibe or "energetic").strip().lower()
    if vibe_norm == "premium":
        order = ["luxury_noir_sweep", "cream_studio_grid", "luxury_graphite_radial", "warm_amber_paper"]
    elif vibe_norm == "funny":
        order = ["cream_studio_grid", "hormozi_gold_pulse", "cyber_neon_matrix", "warm_amber_paper"]
    else:
        order = ["dark_lime_grid", "cyber_neon_matrix", "lime_obsidian_sweep", "hormozi_gold_pulse"]

    offset = {"hook": 0, "value": 1, "proof": 2, "cta": 3}.get((beat_role or "value").lower(), 0)
    return _STYLE_BY_NAME[order[(scene_index + offset) % len(order)]]


def generate_procedural_background(
    output_mp4: str,
    width: int = 1080,
    height: int = 1920,
    duration: float = 3.0,
    fps: int = 30,
    style: Optional[str] = None,
    scene_index: int = 0,
    beat_role: str = "value",
    vibe: str = "energetic",
    ffmpeg_bin: Optional[str] = None,
    theme: Optional[str] = None,
) -> Dict:
    """
    Generates an animated procedural MP4 backdrop at exact width x height and duration.
    Returns metadata including CC0 license_meta.
    """
    ff_bin = ffmpeg_bin or FFMPEG_BIN
    w = max(64, int(width) - (int(width) % 2))
    h = max(64, int(height) - (int(height) % 2))
    dur = max(0.5, float(duration))
    fps_val = max(15, int(fps))

    preset = pick_procedural_style(
        scene_index=scene_index,
        beat_role=beat_role,
        vibe=vibe,
        explicit_style=style,
        theme=theme,
    )

    os.makedirs(os.path.dirname(os.path.abspath(output_mp4)), exist_ok=True)

    colors = preset["colors"]
    color_args = ":".join(f"c{i}={c}" for i, c in enumerate(colors))
    grad_src = (
        f"gradients=size={w}x{h}:rate={fps_val}:nb_colors={len(colors)}:"
        f"{color_args}:type={preset['grad_type']}:speed={preset['speed']}:"
        f"seed={101 + scene_index * 17}:duration={dur:.3f}"
    )

    g_min = preset["grid_minor"]
    g_maj = preset["grid_major"]
    accent = preset["accent"]
    band = preset["band"]

    vf_parts = [
        (
            f"drawgrid=width={g_min['size']}:height={g_min['size']}:"
            f"thickness={g_min['thickness']}:color={g_min['color']}:"
            f"x='t*{g_min['vx']}':y='t*{g_min['vy']}'"
        ),
        (
            f"drawgrid=width={g_maj['size']}:height={g_maj['size']}:"
            f"thickness={g_maj['thickness']}:color={g_maj['color']}:"
            f"x='t*{g_maj['vx']}':y='t*{g_maj['vy']}'"
        ),
        # Sleek full-width translucent glassmorphism wave band + kinetic light-sweep
        f"drawbox=x=0:y='ih*0.36+ih*0.08*sin(t*0.9)':w=iw:h='ih*0.18':color={band}:t=fill",
        f"drawbox=x=0:y='mod(t*160+ih*0.15,ih)':w=iw:h=3:color={accent}@0.22:t=fill",
        f"drawbox=x='iw*0.08+iw*0.04*sin(t*1.3)':y='ih*0.11':w='iw*0.18':h=3:color={accent}@0.30:t=fill",
    ]
    if preset.get("vignette"):
        vf_parts.append(f"vignette=angle={preset['vignette']}")
    vf_parts.append(f"noise=alls={preset['grain']}:allf=t")
    vf_parts.append("format=yuv420p")

    cmd = [
        ff_bin,
        "-y",
        "-f",
        "lavfi",
        "-i",
        grad_src,
        "-vf",
        ",".join(vf_parts),
        "-t",
        f"{dur:.3f}",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        "-an",
        output_mp4,
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)

    return {
        "path": output_mp4,
        "style": preset["name"],
        "theme": preset["theme"],
        "width": w,
        "height": h,
        "fps": fps_val,
        "duration": round(dur, 3),
        "license_meta": {
            "source": "studio_procedural",
            "url": "local://procedural",
            "license": "Generated locally (CC0)",
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        },
    }
