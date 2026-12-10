"""V2 Multi-Frame Animated Motion Graphics & Kinetic Caption Renderer.

Renders smooth frame-by-frame transparent RGBA animations (word-by-word karaoke
captions, progressive checklists, counting stat rings/bars, spring-bounce emojis,
split before/after comparisons, kinetic highlighter quotes, browser mockups,
floating UI pills, and viewfinder brackets) via headless Chrome CDP (`--remote-debugging-pipe`)
streamed over `image2pipe` directly into FFmpeg `overlay` at 15fps onto 30fps video.

Supports 5 studio brand themes (`creator-lime`, `hormozi-gold`, `luxury-noir`,
`cyber-neon`, `editorial-cream`), beat-pulse camera micro-motion from
`reference.beat_times`, full duration-preserving FFmpeg `xfade` transitions,
themed bottom retention progress bar, `assets_audio.mix_timeline_audio`,
H.264/AAC MP4 export, and 3x3 `motion-sheet.png` storyboard generation.
"""

from __future__ import annotations

import base64
import gc
import hashlib
import inspect
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from typing import Any, Callable, Dict, List, Optional, Tuple

FFMPEG_BIN = "/opt/homebrew/bin/ffmpeg" if os.path.exists("/opt/homebrew/bin/ffmpeg") else "ffmpeg"
FFPROBE_BIN = "/opt/homebrew/bin/ffprobe" if os.path.exists("/opt/homebrew/bin/ffprobe") else "ffprobe"
FFMPEG_THREADS = os.environ.get("FFMPEG_THREADS", "1" if sys.platform.startswith("linux") else "4")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ASSETS_DIR = os.path.join(BASE_DIR, "assets")
SFX_DIR = os.path.join(ASSETS_DIR, "sfx")
MUSIC_DIR = os.path.join(ASSETS_DIR, "music")

OVERLAY_FPS = 15

CHROME_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
)

THEME_CONFIGS: Dict[str, Dict[str, str]] = {
    "creator-lime": {
        "dark_bg": "#0D0F12",
        "light_bg": "#F6F4EC",
        "accent": "#C5F849",
        "accent2": "#84CC16",
        "accent_ink": "#0D0F12",
        "glow": "rgba(197, 248, 73, 0.42)",
        "ff_accent": "0xC5F849",
        "stroke": "#0D0F12",
        "prefer_light_cards": "0",
    },
    "hormozi-gold": {
        "dark_bg": "#0B0B0E",
        "light_bg": "#FAF6E8",
        "accent": "#FACC15",
        "accent2": "#F59E0B",
        "accent_ink": "#0A0A0A",
        "glow": "rgba(250, 204, 21, 0.45)",
        "ff_accent": "0xFACC15",
        "stroke": "#000000",
        "prefer_light_cards": "0",
    },
    "luxury-noir": {
        "dark_bg": "#09090B",
        "light_bg": "#F4F1EA",
        "accent": "#E2B857",
        "accent2": "#F3D999",
        "accent_ink": "#09090B",
        "glow": "rgba(226, 184, 87, 0.38)",
        "ff_accent": "0xE2B857",
        "stroke": "#08090C",
        "prefer_light_cards": "0",
    },
    "cyber-neon": {
        "dark_bg": "#070B19",
        "light_bg": "#ECFEFF",
        "accent": "#22D3EE",
        "accent2": "#F472B6",
        "accent_ink": "#050814",
        "glow": "rgba(34, 211, 238, 0.45)",
        "ff_accent": "0x22D3EE",
        "stroke": "#050814",
        "prefer_light_cards": "0",
    },
    "editorial-cream": {
        "dark_bg": "#151619",
        "light_bg": "#F6F4EC",
        "accent": "#FF5A36",
        "accent2": "#1F2937",
        "accent_ink": "#FFFFFF",
        "glow": "rgba(255, 90, 54, 0.35)",
        "ff_accent": "0xFF5A36",
        "stroke": "#111317",
        "prefer_light_cards": "1",
    },
}

THEMES: Dict[str, Dict[str, str]] = {
    k: {
        "accent": v["accent"],
        "bg": v["dark_bg"],
        "text": "#FFFFFF" if k != "editorial-cream" else "#1A1A1A",
        "secondary": v["light_bg"],
    }
    for k, v in THEME_CONFIGS.items()
}

VALID_XFADE_TRANSITIONS = {
    "fade", "dissolve", "wipeleft", "wiperight", "wipeup", "wipedown",
    "slideleft", "slideright", "slideup", "slidedown", "smoothleft",
    "smoothright", "smoothup", "smoothdown", "circleopen", "circleclose",
    "radial", "zoomin", "pixelize", "hblur", "coverleft", "revealleft",
}
XFADE_MAP: Dict[str, Optional[str]] = {
    **{name: name for name in sorted(VALID_XFADE_TRANSITIONS)},
    "flash": "fadewhite",
    "filmburn": "dissolve",
    "tear": "wipeleft",
    "cut": None,
}
_AUTO_TRANSITIONS = ("smoothleft", "circleopen", "slideup", "radial", "wipeleft", "zoomin")


def _find_chrome_bin() -> Optional[str]:
    """Return path to local headless Chromium/Chrome binary if present."""
    for candidate in CHROME_CANDIDATES:
        if os.path.exists(candidate) and os.access(candidate, os.X_OK):
            return candidate
    for name in ("google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _resolve_repo_path(path_value: Optional[str]) -> Optional[str]:
    """Resolve an absolute, web-relative (/uploads/...), or data/repo-relative path safely if it exists on disk."""
    if not path_value or not isinstance(path_value, str):
        return None
    raw = path_value.strip().split("?", 1)[0]
    if not raw or raw.startswith(("http://", "https://")):
        return None
    base_real = os.path.realpath(BASE_DIR)
    data_real = os.path.realpath(os.path.join(BASE_DIR, "data"))
    if os.path.isabs(raw):
        cand_abs = os.path.realpath(raw)
        if (cand_abs.startswith(base_real + os.sep) or cand_abs.startswith(data_real + os.sep)) and os.path.isfile(cand_abs):
            return cand_abs
    rel = raw.lstrip("/")
    for root in (data_real, base_real):
        cand = os.path.realpath(os.path.join(root, rel))
        if cand.startswith(root + os.sep) and os.path.isfile(cand):
            return cand
    return None


def _notify_progress(progress_cb: Optional[Callable[..., Any]], pct: int, stage: str) -> None:
    """Safely invoke optional progress callback with (pct, stage) or single dict."""
    if progress_cb is None:
        return
    try:
        sig = inspect.signature(progress_cb)
        params = list(sig.parameters.values())
        positional = [
            p for p in params
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
        if has_varargs or len(positional) >= 2:
            progress_cb(int(pct), str(stage))
        elif len(positional) == 1:
            progress_cb({"progress": int(pct), "stage": str(stage)})
        else:
            progress_cb()
    except Exception:
        try:
            progress_cb(int(pct), str(stage))
        except Exception:
            pass


def _even(value: float, minimum: int = 2) -> int:
    """Round a number to the nearest even integer >= minimum."""
    iv = max(minimum, int(round(value)))
    return iv if iv % 2 == 0 else iv + 1


def _resolve_theme_key(brief: Dict[str, Any]) -> str:
    """Resolve brief.theme to one of the 5 canonical studio palettes."""
    raw = str((brief or {}).get("theme") or "creator-lime").strip().lower().replace("_", "-")
    if raw in THEME_CONFIGS:
        return raw
    for key in THEME_CONFIGS:
        if key in raw or raw in key:
            return key
    if "gold" in raw or "hormozi" in raw:
        return "hormozi-gold"
    if "noir" in raw or "lux" in raw:
        return "luxury-noir"
    if "cyber" in raw or "neon" in raw:
        return "cyber-neon"
    if "cream" in raw or "edit" in raw:
        return "editorial-cream"
    return "creator-lime"


def _probe_media(media_path: str) -> Dict[str, Any]:
    """Probe media dimensions (rotation-aware), duration, fps, and audio availability."""
    info: Dict[str, Any] = {
        "duration": 0.0,
        "width": 1080,
        "height": 1920,
        "fps": 30.0,
        "has_video": False,
        "has_audio": False,
        "audio_index": None,
    }
    if not media_path or not os.path.exists(media_path):
        return info

    cmd = [
        FFPROBE_BIN, "-v", "quiet",
        "-print_format", "json",
        "-show_format", "-show_streams",
        media_path,
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=15)
        data = json.loads(res.stdout)
    except Exception:
        return info

    info["duration"] = float(data.get("format", {}).get("duration") or 0.0)
    for stream in data.get("streams", []):
        ctype = stream.get("codec_type")
        if ctype == "video" and not info["has_video"]:
            info["has_video"] = True
            w = int(stream.get("width") or 1080)
            h = int(stream.get("height") or 1920)
            rotation = 0
            for sd in stream.get("side_data_list", []) or []:
                if "rotation" in sd:
                    try:
                        rotation = int(round(float(sd["rotation"])))
                    except (TypeError, ValueError):
                        pass
            if abs(rotation) in (90, 270):
                w, h = h, w
            info["width"] = w
            info["height"] = h
            rate_str = str(stream.get("r_frame_rate") or "30/1")
            if "/" in rate_str:
                num, den = rate_str.split("/", 1)
                info["fps"] = float(num) / max(float(den), 1.0)
            else:
                info["fps"] = float(rate_str)
            if info["duration"] <= 0 and stream.get("duration"):
                info["duration"] = float(stream["duration"])
        elif ctype == "audio":
            codec = str(stream.get("codec_name") or "").lower()
            if "apac" not in codec and info["audio_index"] is None:
                info["has_audio"] = True
                info["audio_index"] = int(stream.get("index", 1))
    return info


# ---------------------------------------------------------------------------
# Master V2 Deterministic Time-Stepped HTML/CSS/SVG Studio Stage
# ---------------------------------------------------------------------------

_STUDIO_STAGE_V2_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<style>
  :root {
    --accent: #C5F849;
    --accent2: #84CC16;
    --accent-ink: #0D0F12;
    --glow: rgba(197, 248, 73, 0.42);
    --stroke: #0D0F12;
    --dark-bg: #0D0F12;
    --light-bg: #F6F4EC;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    width: 100%;
    height: 100%;
    background: transparent;
    overflow: hidden;
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "Avenir Next", "Helvetica Neue", "Kohinoor Devanagari", "Noto Sans Tamil", "Noto Sans Telugu", "Apple Color Emoji", sans-serif;
    -webkit-font-smoothing: antialiased;
  }
  #stage {
    position: relative;
    width: 100%;
    height: 100%;
    overflow: hidden;
  }
  .cinema-scrim-top {
    position: absolute;
    top: 0; left: 0; right: 0; height: 34%;
    background: linear-gradient(to bottom, rgba(6, 8, 12, 0.62) 0%, rgba(6, 8, 12, 0.18) 55%, transparent 100%);
    pointer-events: none;
  }
  .cinema-scrim-bot {
    position: absolute;
    bottom: 0; left: 0; right: 0; height: 42%;
    background: linear-gradient(to top, rgba(6, 8, 12, 0.84) 0%, rgba(6, 8, 12, 0.34) 48%, transparent 100%);
    pointer-events: none;
  }

  /* Architectural Grid Backgrounds (motion_card base) */
  .bg-canvas { position: absolute; inset: 0; }
  .bg-cream {
    background-color: var(--light-bg);
    background-image:
      radial-gradient(circle at 82% 16%, var(--glow), transparent 46%),
      radial-gradient(circle at 16% 84%, rgba(17, 24, 39, 0.06), transparent 44%),
      linear-gradient(to right, rgba(17, 24, 39, 0.065) 1.5px, transparent 1.5px),
      linear-gradient(to bottom, rgba(17, 24, 39, 0.065) 1.5px, transparent 1.5px);
    background-size: 100% 100%, 100% 100%, 54px 54px, 54px 54px;
  }
  .bg-dark {
    background-color: var(--dark-bg);
    background-image:
      radial-gradient(circle at 50% 34%, var(--glow), transparent 54%),
      radial-gradient(circle at 18% 84%, rgba(255, 255, 255, 0.04), transparent 45%),
      linear-gradient(to right, rgba(255, 255, 255, 0.048) 1px, transparent 1px),
      linear-gradient(to bottom, rgba(255, 255, 255, 0.048) 1px, transparent 1px);
    background-size: 100% 100%, 100% 100%, 54px 54px, 54px 54px;
  }
  .studio-micro-header {
    position: absolute;
    top: 46px;
    left: 60px;
    right: 60px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-family: ui-monospace, "SF Mono", Menlo, monospace;
    font-size: 20px;
    font-weight: 700;
    letter-spacing: 0.12em;
    text-transform: uppercase;
  }
  .bg-cream .studio-micro-header { color: rgba(17, 24, 39, 0.36); }
  .bg-dark .studio-micro-header { color: rgba(255, 255, 255, 0.34); }
  .is-landscape .studio-micro-header { top: 28px; left: 96px; right: 96px; font-size: 17px; }

  /* Viewfinder Corner Brackets [ ] */
  .vf-layer { position: absolute; pointer-events: none; }
  .vf-corner {
    position: absolute;
    width: 66px;
    height: 66px;
    border-color: var(--accent);
    border-style: solid;
    filter: drop-shadow(0 0 10px var(--glow));
  }
  .vf-tl { top: 0; left: 0; border-width: 7px 0 0 7px; border-top-left-radius: 10px; }
  .vf-tr { top: 0; right: 0; border-width: 7px 7px 0 0; border-top-right-radius: 10px; }
  .vf-bl { bottom: 0; left: 0; border-width: 0 0 7px 7px; border-bottom-left-radius: 10px; }
  .vf-br { bottom: 0; right: 0; border-width: 0 7px 7px 0; border-bottom-right-radius: 10px; }
  .vf-rec {
    position: absolute;
    top: 18px;
    right: 26px;
    display: flex;
    align-items: center;
    gap: 10px;
    background: rgba(13, 15, 18, 0.80);
    border: 1.5px solid var(--accent);
    color: var(--accent);
    font-family: ui-monospace, "SF Mono", Menlo, monospace;
    font-size: 21px;
    font-weight: 800;
    padding: 8px 18px;
    border-radius: 999px;
    letter-spacing: 0.08em;
  }
  .vf-dot {
    width: 12px;
    height: 12px;
    border-radius: 50%;
    background: var(--accent);
    box-shadow: 0 0 10px var(--accent);
  }

  /* Floating Charcoal UI Callout Pill */
  .ui-pill {
    position: absolute;
    top: 222px;
    left: 60px;
    max-width: 820px;
    display: inline-flex;
    align-items: center;
    gap: 14px;
    background: rgba(24, 28, 35, 0.93);
    border: 2px solid rgba(255, 255, 255, 0.16);
    color: #FFFFFF;
    padding: 16px 30px;
    border-radius: 999px;
    font-size: 32px;
    font-weight: 700;
    letter-spacing: -0.01em;
    box-shadow: 0 18px 42px rgba(0, 0, 0, 0.42);
  }
  .is-landscape .ui-pill {
    top: 74px;
    left: 100px;
    font-size: 26px;
    padding: 12px 24px;
  }
  .ui-pill-dot {
    width: 16px;
    height: 16px;
    border-radius: 50%;
    background: var(--accent);
    box-shadow: 0 0 12px var(--accent);
    flex-shrink: 0;
  }

  /* Motion Card Stage */
  .card-stage {
    position: absolute;
    top: 290px;
    bottom: 575px;
    left: 72px;
    right: 72px;
    display: flex;
    justify-content: center;
    align-items: center;
  }
  .is-landscape .card-stage {
    top: 130px;
    bottom: 290px;
    left: 180px;
    right: 180px;
  }
  .card-anim {
    width: 100%;
    display: flex;
    justify-content: center;
    transform-origin: center center;
  }

  .card-tag {
    display: inline-block;
    background: var(--accent);
    color: var(--accent-ink);
    font-family: ui-monospace, "SF Mono", Menlo, monospace;
    font-size: 22px;
    font-weight: 900;
    padding: 6px 18px;
    border-radius: 999px;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    margin-bottom: 16px;
  }

  /* 1. Big Emoji Card */
  .emoji-card {
    width: 100%;
    max-width: 820px;
    background: #FFFFFF;
    border-radius: 44px;
    padding: 60px 52px;
    border: 2px solid rgba(17, 24, 39, 0.08);
    box-shadow: 0 36px 90px rgba(0, 0, 0, 0.25);
    text-align: center;
  }
  .is-landscape .emoji-card { max-width: 880px; padding: 40px 48px; }
  .emoji-glyph { font-size: 164px; line-height: 1.08; margin-bottom: 16px; display: inline-block; }
  .is-landscape .emoji-glyph { font-size: 126px; margin-bottom: 10px; }
  .emoji-title {
    font-size: 62px;
    font-weight: 900;
    color: #111317;
    letter-spacing: -0.03em;
    line-height: 1.12;
    display: inline-block;
  }
  .is-landscape .emoji-title { font-size: 52px; }
  .emoji-underline {
    height: 10px;
    border-radius: 999px;
    background: var(--accent);
    margin: 14px auto 0;
    box-shadow: 0 4px 16px var(--glow);
  }
  .emoji-sub {
    display: inline-block;
    margin-top: 22px;
    background: var(--accent);
    color: var(--accent-ink);
    font-size: 30px;
    font-weight: 800;
    padding: 10px 26px;
    border-radius: 999px;
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }

  /* 2. Checklist Card */
  .checklist-card {
    width: 100%;
    max-width: 850px;
    border-radius: 38px;
    padding: 46px 44px;
  }
  .theme-light {
    background: #FFFFFF;
    color: #111317;
    border: 2px solid rgba(17, 24, 39, 0.09);
    box-shadow: 0 32px 84px rgba(17, 24, 39, 0.16);
  }
  .theme-dark {
    background: rgba(12, 15, 22, 0.72);
    backdrop-filter: blur(18px);
    color: #F8FAFC;
    border: 2px solid var(--accent);
    box-shadow: 0 32px 88px rgba(0, 0, 0, 0.55);
  }
  .is-landscape .checklist-card { max-width: 980px; padding: 34px 42px; }
  .checklist-title {
    font-size: 46px;
    font-weight: 900;
    letter-spacing: -0.025em;
    margin-bottom: 26px;
    line-height: 1.15;
  }
  .is-landscape .checklist-title { font-size: 38px; margin-bottom: 18px; }
  .check-items { display: flex; flex-direction: column; gap: 16px; }
  .is-landscape .check-items { gap: 12px; }
  .check-row {
    display: flex;
    align-items: center;
    gap: 20px;
    padding: 18px 22px;
    border-radius: 22px;
  }
  .theme-light .check-row { background: #F5F4EE; border: 1.5px solid rgba(17,24,39,0.06); }
  .theme-dark .check-row { background: rgba(255, 255, 255, 0.05); border: 1.5px solid rgba(255,255,255,0.08); }
  .check-row.is-checked.theme-row-light { background: rgba(197, 248, 73, 0.20); border-color: var(--accent); }
  .check-row.is-checked.theme-row-dark { background: rgba(255, 255, 255, 0.08); border-color: var(--accent); }
  .check-badge {
    width: 46px;
    height: 46px;
    border-radius: 50%;
    display: flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
  }
  .check-badge.on {
    background: var(--accent);
    box-shadow: 0 0 18px var(--glow);
  }
  .check-badge.off {
    border: 3px solid rgba(148, 163, 184, 0.45);
    background: transparent;
  }
  .check-text { font-size: 34px; font-weight: 700; line-height: 1.25; }
  .is-landscape .check-text { font-size: 28px; }

  /* 3. Stat Counter Card (with Ring + Bar) */
  .stat-card {
    width: 100%;
    max-width: 840px;
    background: rgba(12, 15, 22, 0.72);
    backdrop-filter: blur(18px);
    border: 2px solid var(--accent);
    border-radius: 42px;
    padding: 52px 50px;
    text-align: center;
    box-shadow: 0 36px 96px rgba(0, 0, 0, 0.58);
  }
  .is-landscape .stat-card { max-width: 920px; padding: 36px 48px; }
  .stat-value {
    font-size: 146px;
    font-weight: 900;
    color: var(--accent);
    letter-spacing: -0.04em;
    line-height: 1.0;
    font-variant-numeric: tabular-nums;
    text-shadow: 0 0 36px var(--glow);
  }
  .is-landscape .stat-value { font-size: 112px; }
  .stat-label {
    margin-top: 16px;
    font-size: 42px;
    font-weight: 800;
    color: #FFFFFF;
    letter-spacing: -0.01em;
  }
  .is-landscape .stat-label { font-size: 34px; }
  .stat-meter-track {
    margin: 30px auto 0;
    width: 86%;
    height: 16px;
    border-radius: 999px;
    background: rgba(255, 255, 255, 0.12);
    overflow: hidden;
  }
  .stat-meter-fill {
    height: 100%;
    border-radius: 999px;
    background: linear-gradient(90deg, var(--accent2), var(--accent));
    box-shadow: 0 0 18px var(--glow);
  }

  /* 4. Progress Ring Card (NEW V2) */
  .ring-card {
    width: 100%;
    max-width: 820px;
    background: rgba(12, 15, 22, 0.72);
    backdrop-filter: blur(18px);
    -webkit-backdrop-filter: blur(18px);
    border: 2px solid var(--accent);
    border-radius: 44px;
    padding: 48px 46px;
    display: flex;
    flex-direction: column;
    align-items: center;
    text-align: center;
    box-shadow: 0 36px 96px rgba(0, 0, 0, 0.58);
  }
  .ring-card.light {
    background: #FFFFFF;
    color: #111317;
    box-shadow: 0 32px 84px rgba(17, 24, 39, 0.16);
  }
  .is-landscape .ring-card { max-width: 880px; padding: 32px 46px; }
  .ring-wrap { position: relative; width: 280px; height: 280px; margin: 10px 0 22px; }
  .is-landscape .ring-wrap { width: 220px; height: 220px; margin: 4px 0 14px; }
  .ring-center {
    position: absolute;
    inset: 0;
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 76px;
    font-weight: 900;
    color: var(--accent);
    font-variant-numeric: tabular-nums;
  }
  .ring-card.light .ring-center { color: #111317; }
  .is-landscape .ring-center { font-size: 62px; }
  .ring-label { font-size: 42px; font-weight: 900; color: #FFFFFF; line-height: 1.15; }
  .ring-card.light .ring-label { color: #111317; }
  .is-landscape .ring-label { font-size: 34px; }
  .ring-sub { margin-top: 10px; font-size: 28px; font-weight: 700; color: #94A3B8; }

  /* 5. Split Compare Card (NEW V2) */
  .split-card {
    width: 100%;
    max-width: 880px;
    background: rgba(12, 15, 22, 0.72);
    backdrop-filter: blur(18px);
    -webkit-backdrop-filter: blur(18px);
    border: 2px solid rgba(255, 255, 255, 0.14);
    border-radius: 40px;
    padding: 38px 36px;
    box-shadow: 0 36px 96px rgba(0, 0, 0, 0.56);
  }
  .is-landscape .split-card { max-width: 1040px; padding: 30px 38px; }
  .split-title {
    text-align: center;
    font-size: 42px;
    font-weight: 900;
    color: #FFFFFF;
    margin-bottom: 26px;
  }
  .is-landscape .split-title { font-size: 34px; margin-bottom: 18px; }
  .split-cols {
    position: relative;
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 32px;
    align-items: stretch;
  }
  .split-pane {
    border-radius: 28px;
    padding: 30px 26px;
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
  .split-before {
    background: rgba(244, 63, 94, 0.12);
    border: 2px solid rgba(244, 63, 94, 0.40);
    padding-right: 36px;
  }
  .split-after {
    background: rgba(197, 248, 73, 0.12);
    border: 2px solid var(--accent);
    box-shadow: 0 16px 40px rgba(0, 0, 0, 0.35);
    padding-left: 36px;
  }
  .split-badge {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    font-family: ui-monospace, "SF Mono", Menlo, monospace;
    font-size: 22px;
    font-weight: 900;
    padding: 6px 14px;
    border-radius: 999px;
    width: fit-content;
    text-transform: uppercase;
  }
  .split-before .split-badge { background: rgba(244, 63, 94, 0.24); color: #FDA4AF; }
  .split-after .split-badge { background: var(--accent); color: var(--accent-ink); }
  .split-body { font-size: 32px; font-weight: 800; color: #FFFFFF; line-height: 1.25; }
  .is-landscape .split-body { font-size: 26px; }
  .split-vs {
    position: absolute;
    left: 50%;
    top: 50%;
    width: 56px;
    height: 56px;
    border-radius: 50%;
    background: var(--accent);
    color: var(--accent-ink);
    font-weight: 900;
    font-size: 22px;
    display: flex;
    align-items: center;
    justify-content: center;
    box-shadow: 0 8px 26px rgba(0, 0, 0, 0.55);
    z-index: 2;
  }

  /* 6. Kinetic Quote Card (NEW V2) */
  .quote-card {
    width: 100%;
    max-width: 850px;
    background: #FFFFFF;
    color: #111317;
    border-radius: 42px;
    padding: 50px 48px;
    border: 2px solid rgba(17, 24, 39, 0.08);
    box-shadow: 0 36px 90px rgba(0, 0, 0, 0.25);
  }
  .is-landscape .quote-card { max-width: 980px; padding: 36px 46px; }
  .quote-mark {
    font-size: 96px;
    line-height: 0.6;
    font-weight: 900;
    color: var(--accent);
    -webkit-text-stroke: 2px #111317;
    margin-bottom: 18px;
  }
  .quote-text {
    font-size: 52px;
    font-weight: 900;
    line-height: 1.22;
    letter-spacing: -0.025em;
    color: #111317;
  }
  .is-landscape .quote-text { font-size: 42px; }
  .quote-hi {
    display: inline;
    padding: 2px 10px;
    border-radius: 10px;
    background-image: linear-gradient(var(--accent), var(--accent));
    background-repeat: no-repeat;
    color: var(--accent-ink);
  }
  .quote-author {
    margin-top: 26px;
    display: inline-block;
    font-family: ui-monospace, "SF Mono", Menlo, monospace;
    font-size: 24px;
    font-weight: 800;
    color: #475569;
    text-transform: uppercase;
    letter-spacing: 0.08em;
  }

  /* 7. Browser Mockup */
  .browser-card {
    width: 100%;
    max-width: 860px;
    background: #141820;
    border: 2px solid rgba(255, 255, 255, 0.14);
    border-radius: 34px;
    overflow: hidden;
    box-shadow: 0 36px 96px rgba(0, 0, 0, 0.55);
  }
  .is-landscape .browser-card { max-width: 1020px; }
  .browser-top {
    background: #1C212C;
    padding: 20px 26px;
    display: flex;
    align-items: center;
    gap: 18px;
    border-bottom: 1.5px solid rgba(255, 255, 255, 0.08);
  }
  .dots { display: flex; gap: 10px; }
  .dot { width: 16px; height: 16px; border-radius: 50%; }
  .d-r { background: #FF5F56; }
  .d-y { background: #FFBD2E; }
  .d-g { background: #27C93F; }
  .url-bar {
    flex: 1;
    background: #0F1218;
    border: 1px solid rgba(255, 255, 255, 0.10);
    border-radius: 999px;
    padding: 10px 22px;
    color: #94A3B8;
    font-family: ui-monospace, "SF Mono", Menlo, monospace;
    font-size: 22px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .browser-body { padding: 40px 42px; color: #F8FAFC; }
  .is-landscape .browser-body { padding: 28px 36px; }
  .browser-title { font-size: 46px; font-weight: 900; letter-spacing: -0.025em; margin-bottom: 24px; }
  .is-landscape .browser-title { font-size: 36px; margin-bottom: 16px; }
  .browser-bullets { display: flex; flex-direction: column; gap: 14px; }
  .browser-row {
    background: rgba(255, 255, 255, 0.05);
    border: 1.5px solid rgba(255, 255, 255, 0.08);
    padding: 16px 22px;
    border-radius: 18px;
    font-size: 30px;
    font-weight: 700;
    display: flex;
    align-items: center;
    gap: 14px;
  }
  .browser-row.active {
    background: rgba(255, 255, 255, 0.09);
    border-color: var(--accent);
    color: #FFFFFF;
  }
  .is-landscape .browser-row { font-size: 25px; padding: 12px 18px; }

  /* 8. Title Card */
  .title-card {
    width: 100%;
    max-width: 860px;
    text-align: center;
    padding: 46px 40px;
    border-radius: 40px;
    background: rgba(12, 15, 22, 0.72);
    backdrop-filter: blur(18px);
    -webkit-backdrop-filter: blur(18px);
    border: 2px solid var(--accent);
    box-shadow: 0 36px 96px rgba(0, 0, 0, 0.55);
  }
  .is-landscape .title-card { max-width: 1060px; padding: 36px 48px; }
  .title-main {
    font-size: 72px;
    font-weight: 900;
    color: #FFFFFF;
    line-height: 1.08;
    letter-spacing: -0.03em;
    text-transform: uppercase;
  }
  .is-landscape .title-main { font-size: 60px; }
  .title-sub {
    margin-top: 20px;
    font-size: 36px;
    font-weight: 800;
    color: var(--accent);
    letter-spacing: 0.02em;
  }
  .is-landscape .title-sub { font-size: 30px; }

  /* Kinetic Hook Headline Banner (fills hook scene over real B-roll) */
  .hook-hero-wrap {
    position: absolute;
    top: 320px;
    left: 68px;
    right: 68px;
    text-align: center;
    pointer-events: none;
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 18px;
  }
  .is-landscape .hook-hero-wrap { top: 170px; left: 120px; right: 120px; }
  .hook-eyebrow {
    display: inline-flex;
    align-items: center;
    gap: 10px;
    background: rgba(10, 12, 16, 0.76);
    backdrop-filter: blur(12px);
    border: 1.5px solid var(--accent);
    color: var(--accent);
    padding: 8px 22px;
    border-radius: 999px;
    font-family: ui-monospace, "SF Mono", Menlo, monospace;
    font-size: 22px;
    font-weight: 900;
    letter-spacing: 0.1em;
    text-transform: uppercase;
    box-shadow: 0 12px 28px rgba(0, 0, 0, 0.45);
  }
  .hook-title {
    font-size: 78px;
    font-weight: 900;
    line-height: 1.04;
    letter-spacing: -0.03em;
    text-transform: uppercase;
    color: #FFFFFF;
    -webkit-text-stroke: 10px rgba(8, 10, 14, 0.92);
    paint-order: stroke fill;
    filter: drop-shadow(0 14px 34px rgba(0, 0, 0, 0.86));
  }
  .is-landscape .hook-title { font-size: 64px; }
  .hook-title-kw {
    color: var(--accent);
    text-shadow: 0 0 28px var(--glow);
  }
  .hook-underline {
    height: 10px;
    border-radius: 999px;
    background: linear-gradient(90deg, var(--accent), var(--accent2));
    box-shadow: 0 0 22px var(--glow);
    margin: 2px auto 0;
  }

  /* Behind-Subject Hero Layer */
  .behind-subject-wrap {
    position: absolute;
    top: 520px;
    left: 72px;
    right: 72px;
    text-align: center;
    pointer-events: none;
  }
  .is-landscape .behind-subject-wrap { top: 240px; left: 110px; right: 110px; }
  .behind-subject-text {
    font-size: 114px;
    font-weight: 900;
    text-transform: uppercase;
    letter-spacing: -0.04em;
    line-height: 0.96;
    color: rgba(255, 255, 255, 0.94);
    -webkit-text-stroke: 8px rgba(13, 15, 18, 0.92);
    paint-order: stroke fill;
    filter: drop-shadow(0 18px 42px rgba(0, 0, 0, 0.72));
  }
  .is-landscape .behind-subject-text { font-size: 96px; }
  .behind-subject-kw { color: var(--accent); }

  /* Kinetic Captions (Safe Area Lower Third) */
  .caption-zone {
    position: absolute;
    bottom: 385px;
    left: 72px;
    right: 72px;
    text-align: center;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: flex-end;
    gap: 8px;
  }
  .is-landscape .caption-zone { bottom: 148px; left: 120px; right: 120px; }

  /* Word-by-Word Karaoke (V2 Flagship) */
  .karaoke-bar {
    display: inline-flex;
    flex-wrap: wrap;
    justify-content: center;
    align-items: center;
    gap: 12px 16px;
    max-width: 900px;
    background: rgba(10, 12, 16, 0.70);
    backdrop-filter: blur(16px);
    -webkit-backdrop-filter: blur(16px);
    border: 1.5px solid rgba(255, 255, 255, 0.16);
    border-radius: 28px;
    padding: 18px 28px;
    box-shadow: 0 22px 54px rgba(0, 0, 0, 0.58);
  }
  .is-landscape .karaoke-bar { max-width: 1420px; padding: 14px 30px; gap: 12px 20px; }
  .k-word {
    display: inline-block;
    font-size: 56px;
    font-weight: 900;
    line-height: 1.14;
    padding: 4px 12px;
    border-radius: 14px;
    color: rgba(255, 255, 255, 0.68);
    text-shadow: 0 2px 10px rgba(0, 0, 0, 0.65);
    transform-origin: center center;
  }
  .is-landscape .k-word { font-size: 46px; }
  .k-word.spoken { color: #FFFFFF; }
  .k-word.active {
    background: var(--accent);
    color: var(--accent-ink);
    box-shadow: 0 6px 24px var(--glow);
  }

  /* Two-Tier Neon Accent */
  .cap-top-pill {
    display: inline-block;
    font-size: 42px;
    font-weight: 800;
    color: #FFFFFF;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    line-height: 1.2;
    -webkit-text-stroke: 5px rgba(13, 15, 18, 0.92);
    paint-order: stroke fill;
    filter: drop-shadow(0 4px 12px rgba(0, 0, 0, 0.85));
  }
  .cap-top-pill.on-cream {
    background: #14171E;
    color: #FFFFFF;
    padding: 8px 26px;
    border-radius: 14px;
    -webkit-text-stroke: 0;
    filter: drop-shadow(0 8px 20px rgba(0, 0, 0, 0.2));
  }
  .is-landscape .cap-top-pill { font-size: 36px; }
  .cap-kw-lime {
    font-size: 86px;
    font-weight: 900;
    color: var(--accent);
    text-transform: uppercase;
    letter-spacing: -0.02em;
    line-height: 1.04;
    -webkit-text-stroke: 11px var(--stroke);
    paint-order: stroke fill;
    filter: drop-shadow(0 10px 24px rgba(0, 0, 0, 0.78));
  }
  .is-landscape .cap-kw-lime { font-size: 72px; -webkit-text-stroke: 9px var(--stroke); }

  /* Creator Editing OS Effects & 5 Flagship Caption Styles */
  .fx-flash {
    position: absolute; inset: 0; pointer-events: none; z-index: 95;
    background: radial-gradient(circle at 50% 45%, rgba(255,255,255,0.98), rgba(255,255,255,0.88));
  }
  .fx-filmburn {
    position: absolute; inset: 0; pointer-events: none; z-index: 94;
    background: radial-gradient(circle at 82% 18%, rgba(255,196,92,0.88) 0%, rgba(255,112,36,0.58) 38%, rgba(255,235,195,0.20) 68%, transparent 86%);
    mix-blend-mode: screen;
  }
  .fx-tear {
    position: absolute; inset: 0; pointer-events: none; z-index: 94;
    background: linear-gradient(102deg, transparent 42%, #F6F4EC 43%, #E2DED2 48%, #111318 49%, transparent 51%);
    box-shadow: 0 0 42px rgba(0,0,0,0.45);
  }
  .fx-circle-svg {
    position: absolute; bottom: 215px; left: 50%; transform: translateX(-50%);
    width: 440px; height: 150px; pointer-events: none; z-index: 45;
  }
  .is-landscape .fx-circle-svg { bottom: 130px; width: 520px; }
  .fx-ring-wrap {
    position: absolute; top: 280px; left: 50%; width: 780px; height: 420px;
    transform: translateX(-50%); pointer-events: none; z-index: 42;
  }
  .fx-ring-card {
    position: absolute; width: 156px; height: 248px; border-radius: 22px;
    background: linear-gradient(155deg, rgba(22,26,35,0.92), rgba(14,17,24,0.88));
    border: 2.5px solid var(--accent); box-shadow: 0 18px 36px rgba(0,0,0,0.48), 0 0 22px var(--glow);
    display: flex; flex-direction: column; align-items: center; justify-content: center;
    padding: 14px; text-align: center; color: #FFFFFF; font-size: 20px; font-weight: 800;
  }
  .fx-highlight-sweep {
    position: absolute; inset: 0; pointer-events: none; z-index: 92;
    background: linear-gradient(115deg, transparent 28%, rgba(250,204,21,0.46) 46%, rgba(255,243,176,0.72) 50%, rgba(250,204,21,0.46) 54%, transparent 72%);
    mix-blend-mode: screen;
  }
  .fx-highlight-tag {
    position: absolute; top: 240px; right: 76px; z-index: 48; pointer-events: none;
    background: rgba(13,16,22,0.86); color: #FEF08A; border: 2px solid #FACC15;
    border-radius: 999px; padding: 8px 20px; font-size: 22px; font-weight: 800;
    box-shadow: 0 10px 28px rgba(0,0,0,0.45);
  }
  .fx-burst-frame {
    position: absolute; width: 320px; height: 380px; border-radius: 16px;
    background: #F6F4EC; border: 14px solid #F6F4EC; border-bottom-width: 52px;
    box-shadow: 0 24px 60px rgba(0,0,0,0.55); pointer-events: none; z-index: 43;
    display: flex; align-items: center; justify-content: center; overflow: hidden;
  }
  .fx-burst-inner {
    width: 100%; height: 100%; border-radius: 8px;
    background: linear-gradient(135deg, #1E2430, #11141C);
    color: var(--accent); font-size: 32px; font-weight: 900; padding: 20px; text-align: center;
    display: flex; align-items: center; justify-content: center;
  }

  /* 1. Duo: clean bold sans + italic serif accent */
  .duo-wrap {
    display: flex; flex-direction: column; align-items: center; text-align: center; gap: 6px;
    max-width: 900px; padding: 14px 24px;
    background: rgba(11,13,18,0.46); border-radius: 22px; backdrop-filter: blur(10px);
  }
  .duo-top { font-size: 46px; font-weight: 800; color: #FFFFFF; letter-spacing: -0.01em; line-height: 1.15; }
  .duo-word { display: inline-block; margin: 0 7px; transition: none; }
  .duo-serif {
    font-family: 'Georgia', 'Times New Roman', serif; font-style: italic; font-weight: 700;
    font-size: 74px; color: var(--accent); line-height: 1.05;
    text-shadow: 0 8px 26px rgba(0,0,0,0.65);
  }

  /* 2. Stack: oversized hero keyword + blur-in surrounding words */
  .stack-wrap {
    display: flex; flex-direction: column; align-items: center; text-align: center; gap: 4px; max-width: 900px;
  }
  .stack-small {
    font-size: 40px; font-weight: 800; color: rgba(255,255,255,0.88);
    letter-spacing: 0.02em; text-shadow: 0 4px 14px rgba(0,0,0,0.85);
  }
  .stack-hero {
    font-size: 98px; font-weight: 900; color: var(--accent); text-transform: uppercase;
    letter-spacing: -0.03em; line-height: 0.98;
    -webkit-text-stroke: 10px var(--stroke); paint-order: stroke fill;
    filter: drop-shadow(0 0 28px var(--glow)) drop-shadow(0 12px 24px rgba(0,0,0,0.82));
  }

  /* 3. Marker: blur-in line + sweeping hand-drawn highlighter behind key phrase */
  .marker-wrap {
    display: inline-flex; flex-wrap: wrap; justify-content: center; align-items: center; gap: 10px 14px;
    max-width: 900px; padding: 14px 24px;
    background: rgba(12,14,18,0.52); border-radius: 20px;
  }
  .marker-w { font-size: 52px; font-weight: 800; color: #FFFFFF; line-height: 1.18; }
  .marker-kw {
    position: relative; display: inline-block; padding: 2px 14px; z-index: 1;
    color: var(--accent-ink); font-weight: 900;
  }
  .marker-bg {
    position: absolute; left: 0; top: 4px; bottom: 4px; background: var(--accent);
    border-radius: 10px; transform: skewX(-8deg); z-index: -1;
    box-shadow: 0 6px 22px var(--glow);
  }

  /* 4. Live Word: calm full-line karaoke with dimmed upcoming & glowing active word */
  .liveword-wrap {
    display: inline-flex; flex-wrap: wrap; justify-content: center; gap: 10px 16px;
    max-width: 900px; padding: 14px 26px; border-radius: 22px;
    background: rgba(10,12,16,0.62); border: 1px solid rgba(255,255,255,0.12);
  }
  .lw-word { font-size: 50px; font-weight: 800; color: rgba(255,255,255,0.38); line-height: 1.18; }
  .lw-word.spoken { color: rgba(255,255,255,0.92); }
  .lw-word.active { color: var(--accent); text-shadow: 0 0 22px var(--glow); transform: translateY(-4px); }

  /* 5. Kinetic: shifting asymmetric layout every 2.4s */
  .kinetic-wrap {
    display: flex; flex-wrap: wrap; justify-content: center; align-items: baseline; gap: 10px 18px;
    max-width: 900px; padding: 12px 20px;
  }
  .kin-w {
    font-size: 54px; font-weight: 900; color: #FFFFFF; text-transform: uppercase;
    -webkit-text-stroke: 7px var(--stroke); paint-order: stroke fill;
    filter: drop-shadow(0 8px 18px rgba(0,0,0,0.8));
  }
  .kin-w.hero { font-size: 84px; color: var(--accent); }

  /* Hormozi Pop */
  .hormozi-line {
    display: flex;
    flex-wrap: wrap;
    justify-content: center;
    align-items: center;
    gap: 20px 30px;
    max-width: 880px;
  }
  .is-landscape .hormozi-line { max-width: 1420px; gap: 18px 28px; }
  .h-word {
    display: inline-block;
    padding: 2px 8px;
    font-size: 70px;
    font-weight: 900;
    text-transform: uppercase;
    color: #FFFFFF;
    letter-spacing: -0.02em;
    line-height: 1.08;
    -webkit-text-stroke: 10px var(--stroke);
    paint-order: stroke fill;
    filter: drop-shadow(0 8px 18px rgba(0, 0, 0, 0.82));
    transform-origin: center center;
  }
  .is-landscape .h-word { font-size: 62px; }
  .h-word.active { color: #FFD60A; }
  .h-word.active.is-accent { color: var(--accent); }

  /* Slide-Up Caption Bar */
  .slide-up-box {
    display: inline-block;
    background: rgba(15, 18, 24, 0.90);
    border: 2px solid rgba(255, 255, 255, 0.14);
    border-radius: 26px;
    padding: 20px 36px;
    box-shadow: 0 18px 46px rgba(0, 0, 0, 0.55);
    max-width: 860px;
  }
  .is-landscape .slide-up-box { max-width: 1280px; padding: 16px 32px; }
  .slide-up-text { font-size: 48px; font-weight: 800; color: #FFFFFF; line-height: 1.22; }
  .is-landscape .slide-up-text { font-size: 40px; }
  .slide-up-kw { color: var(--accent); }

  /* After Effects Style: Pop Bounce */
  .ae-pop-wrap {
    display: flex;
    flex-wrap: wrap;
    justify-content: center;
    align-items: center;
    gap: 14px 20px;
    max-width: 900px;
  }
  .is-landscape .ae-pop-wrap { max-width: 1440px; }
  .ae-word {
    display: inline-block;
    font-size: 68px;
    font-weight: 900;
    text-transform: uppercase;
    color: rgba(255, 255, 255, 0.96);
    padding: 5px 14px;
    border-radius: 16px;
    -webkit-text-stroke: 10px rgba(6, 8, 12, 0.96);
    paint-order: stroke fill;
    filter: drop-shadow(0 12px 26px rgba(0, 0, 0, 0.90));
    transform-origin: center center;
  }
  .is-landscape .ae-word { font-size: 58px; }
  .ae-word.active {
    background: var(--accent);
    color: var(--accent-ink);
    -webkit-text-stroke: 0;
    box-shadow: 0 10px 30px var(--glow), 0 8px 20px rgba(0,0,0,0.55);
  }
  .ae-word.future { opacity: 0.48; }

  /* After Effects Style: Typewriter Neon Glow */
  .ae-tw-box {
    display: inline-flex;
    flex-wrap: wrap;
    justify-content: center;
    align-items: center;
    gap: 10px 16px;
    max-width: 900px;
    background: rgba(8, 11, 18, 0.78);
    backdrop-filter: blur(14px);
    -webkit-backdrop-filter: blur(14px);
    border: 2px solid var(--accent);
    border-radius: 24px;
    padding: 18px 32px;
    box-shadow: 0 0 36px var(--glow), 0 20px 50px rgba(0,0,0,0.62);
  }
  .is-landscape .ae-tw-box { max-width: 1420px; padding: 14px 28px; }
  .ae-tw-word {
    font-size: 54px;
    font-weight: 900;
    color: #FFFFFF;
    letter-spacing: -0.01em;
  }
  .is-landscape .ae-tw-word { font-size: 46px; }
  .ae-tw-word.active {
    color: var(--accent);
    text-shadow: 0 0 24px var(--glow);
  }
  .ae-tw-cursor {
    display: inline-block;
    width: 6px;
    height: 52px;
    background: var(--accent);
    border-radius: 4px;
    box-shadow: 0 0 14px var(--glow);
  }
  .is-landscape .ae-tw-cursor { height: 44px; }

  /* After Effects Style: Slide Box */
  .ae-slide-box {
    display: inline-flex;
    flex-wrap: wrap;
    justify-content: center;
    align-items: center;
    gap: 12px 18px;
    max-width: 900px;
    background: rgba(12, 15, 22, 0.74);
    backdrop-filter: blur(16px);
    -webkit-backdrop-filter: blur(16px);
    border: 1.5px solid rgba(255, 255, 255, 0.16);
    border-radius: 26px;
    padding: 18px 30px;
    box-shadow: 0 22px 54px rgba(0,0,0,0.58);
  }
  .is-landscape .ae-slide-box { max-width: 1420px; padding: 14px 28px; }
  .ae-sb-word {
    display: inline-block;
    font-size: 54px;
    font-weight: 900;
    color: rgba(255, 255, 255, 0.70);
    padding: 6px 14px;
    border-radius: 14px;
  }
  .is-landscape .ae-sb-word { font-size: 46px; }
  .ae-sb-word.spoken { color: #FFFFFF; }
  .ae-sb-word.active {
    background: linear-gradient(135deg, var(--accent), var(--accent2));
    color: var(--accent-ink);
    box-shadow: 0 6px 22px var(--glow);
  }

  /* 9. Paper Board / Vox Collage Card */
  .paper-board-card {
    width: 100%;
    max-width: 860px;
    background-color: #F7F3E9;
    background-image:
      repeating-linear-gradient(0deg, rgba(17, 24, 39, 0.028) 0px, rgba(17, 24, 39, 0.028) 1px, transparent 1px, transparent 28px),
      radial-gradient(circle at 86% 14%, rgba(250, 204, 21, 0.16), transparent 44%);
    color: #111317;
    border-radius: 28px;
    padding: 46px 46px 42px;
    border: 3px solid #111317;
    box-shadow: 14px 14px 0 rgba(17, 24, 39, 0.85), 0 34px 90px rgba(0, 0, 0, 0.42);
    position: relative;
  }
  .is-landscape .paper-board-card { max-width: 1020px; padding: 34px 44px; }
  .paper-tape {
    position: absolute;
    top: -16px;
    left: 50%;
    transform: translateX(-50%) rotate(-1.8deg);
    background: var(--accent);
    color: var(--accent-ink);
    font-family: ui-monospace, "SF Mono", Menlo, monospace;
    font-size: 20px;
    font-weight: 900;
    padding: 6px 24px;
    border: 2px solid #111317;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    box-shadow: 0 6px 14px rgba(0, 0, 0, 0.25);
  }
  .paper-title {
    font-size: 56px;
    font-weight: 900;
    line-height: 1.12;
    letter-spacing: -0.03em;
    color: #0F172A;
    margin-top: 8px;
    margin-bottom: 24px;
  }
  .is-landscape .paper-title { font-size: 44px; margin-bottom: 16px; }
  .paper-hi {
    display: inline;
    padding: 2px 10px;
    border-radius: 8px;
    background-image: linear-gradient(var(--accent), var(--accent));
    background-repeat: no-repeat;
    color: var(--accent-ink);
  }
  .paper-bullets { display: flex; flex-direction: column; gap: 14px; }
  .paper-row {
    display: flex;
    align-items: center;
    gap: 16px;
    background: #FFFFFF;
    border: 2px solid rgba(17, 24, 39, 0.18);
    border-left: 8px solid var(--accent);
    border-radius: 14px;
    padding: 16px 22px;
    font-size: 32px;
    font-weight: 800;
    color: #111317;
    box-shadow: 0 6px 16px rgba(17, 24, 39, 0.08);
  }
  .is-landscape .paper-row { font-size: 26px; padding: 12px 18px; }
  .paper-num {
    font-family: ui-monospace, "SF Mono", Menlo, monospace;
    font-size: 22px;
    font-weight: 900;
    background: #111317;
    color: var(--accent);
    padding: 4px 12px;
    border-radius: 8px;
    flex-shrink: 0;
  }

  /* Lapoz / Orion Skill-Specific Visual Polish */
  .skill-billboard .hook-title,
  .skill-billboard .title-main {
    letter-spacing: -0.04em;
    text-shadow: 0 10px 28px rgba(0, 0, 0, 0.72);
  }
  .skill-billboard .title-card {
    border-width: 3px;
    border-radius: 26px;
    box-shadow: 0 28px 80px rgba(0, 0, 0, 0.65), inset 0 0 0 2px rgba(255, 255, 255, 0.08);
  }
  .skill-aurora .checklist-card,
  .skill-aurora .stat-card,
  .skill-aurora .ring-card,
  .skill-aurora .title-card,
  .skill-aurora .karaoke-bar,
  .skill-aurora .ae-slide-box {
    background: linear-gradient(135deg, rgba(16, 24, 48, 0.66), rgba(30, 22, 54, 0.62));
    backdrop-filter: blur(26px);
    -webkit-backdrop-filter: blur(26px);
    border-color: rgba(165, 180, 252, 0.42);
    box-shadow: 0 24px 72px rgba(15, 23, 42, 0.62), 0 0 42px var(--glow);
  }
  .skill-eclipse .cinema-scrim-top {
    background: linear-gradient(to bottom, rgba(3, 3, 5, 0.78) 0%, rgba(3, 3, 5, 0.25) 60%, transparent 100%);
  }
  .skill-eclipse .cinema-scrim-bot {
    background: linear-gradient(to top, rgba(3, 3, 5, 0.92) 0%, rgba(3, 3, 5, 0.42) 52%, transparent 100%);
  }
  .skill-eclipse .title-card,
  .skill-eclipse .stat-card,
  .skill-eclipse .checklist-card.theme-dark {
    background: rgba(5, 5, 8, 0.84);
    border-width: 1.5px;
  }
  .skill-retro .cinema-scrim-bot {
    background: linear-gradient(to top, rgba(22, 14, 8, 0.86) 0%, rgba(28, 18, 10, 0.32) 50%, transparent 100%);
  }
  .skill-retro .title-card,
  .skill-retro .quote-card,
  .skill-retro .slide-up-box {
    border-radius: 20px;
    border-color: rgba(251, 191, 36, 0.45);
  }
  .skill-explainer .bg-dark {
    background-image:
      radial-gradient(circle at 50% 30%, var(--glow), transparent 52%),
      linear-gradient(to right, rgba(56, 189, 248, 0.08) 1px, transparent 1px),
      linear-gradient(to bottom, rgba(56, 189, 248, 0.08) 1px, transparent 1px);
    background-size: 100% 100%, 44px 44px, 44px 44px;
  }
  .skill-explainer .checklist-card,
  .skill-explainer .browser-card {
    border-radius: 26px;
    border-width: 2px;
  }
  .skill-onetake_continuity .cinema-scrim-top {
    background: linear-gradient(to bottom, rgba(8, 10, 16, 0.56) 0%, transparent 100%);
  }
  .skill-onetake_continuity .slide-up-box,
  .skill-onetake_continuity .title-card {
    border-color: rgba(167, 139, 250, 0.48);
    box-shadow: 0 24px 68px rgba(15, 10, 36, 0.62);
  }
  .skill-papercut_shorts .paper-board-card,
  .skill-papercut_shorts .checklist-card {
    border: 3px solid #111317;
    box-shadow: 12px 12px 0 rgba(17, 24, 39, 0.84), 0 28px 72px rgba(0, 0, 0, 0.34);
  }
  .skill-guizang_launch .stat-card,
  .skill-guizang_launch .browser-card,
  .skill-guizang_launch .title-card {
    border-width: 2.5px;
    box-shadow: 0 0 44px var(--glow), 0 28px 80px rgba(0, 0, 0, 0.64);
  }
  .skill-chatcut_acid_motion .bg-dark {
    background-image:
      radial-gradient(circle at 50% 28%, var(--glow), transparent 48%),
      linear-gradient(to right, rgba(34, 211, 238, 0.09) 1.5px, transparent 1.5px),
      linear-gradient(to bottom, rgba(34, 211, 238, 0.09) 1.5px, transparent 1.5px);
    background-size: 100% 100%, 42px 42px, 42px 42px;
  }
  .skill-chatcut_acid_motion .title-card,
  .skill-chatcut_acid_motion .stat-card,
  .skill-chatcut_acid_motion .karaoke-bar {
    border-width: 2.5px;
    border-color: var(--accent);
    box-shadow: 0 0 46px var(--glow), 0 26px 74px rgba(0, 0, 0, 0.68);
  }
  .skill-chatcut_whiteboard .paper-board-card,
  .skill-chatcut_whiteboard .checklist-card {
    background-color: #FAF7F0;
    border: 2.5px solid #1E293B;
    box-shadow: 10px 10px 0 rgba(30, 41, 59, 0.78), 0 26px 68px rgba(0, 0, 0, 0.25);
  }
  .skill-chatcut_ugc_ad .hook-title,
  .skill-chatcut_ugc_ad .h-word {
    letter-spacing: -0.03em;
    filter: drop-shadow(0 12px 26px rgba(0, 0, 0, 0.88));
  }
  .skill-chatcut_app_promo .browser-card,
  .skill-chatcut_app_promo .checklist-card,
  .skill-chatcut_app_promo .stat-card {
    border-radius: 30px;
    border-width: 2.5px;
    box-shadow: 0 30px 84px rgba(15, 23, 42, 0.42), 0 0 32px var(--glow);
  }
  .skill-chatcut_talking_head .cinema-scrim-bot {
    background: linear-gradient(to top, rgba(6, 8, 14, 0.86) 0%, rgba(6, 8, 14, 0.30) 46%, transparent 100%);
  }
  .skill-chatcut_short_film .cinema-scrim-top {
    height: 36%;
    background: linear-gradient(to bottom, rgba(4, 4, 7, 0.82) 0%, rgba(4, 4, 7, 0.24) 58%, transparent 100%);
  }
  .skill-chatcut_short_film .cinema-scrim-bot {
    height: 44%;
    background: linear-gradient(to top, rgba(4, 4, 7, 0.90) 0%, rgba(4, 4, 7, 0.38) 50%, transparent 100%);
  }

  /* 10. Diagram Flow Card (iart-ai/explainer-video-skills) */
  .diagram-card {
    width: 100%;
    max-width: 880px;
    background: rgba(11, 15, 24, 0.86);
    backdrop-filter: blur(20px);
    -webkit-backdrop-filter: blur(20px);
    border: 2px solid var(--accent);
    border-radius: 34px;
    padding: 42px 40px;
    box-shadow: 0 32px 92px rgba(0, 0, 0, 0.58), 0 0 36px var(--glow);
  }
  .is-landscape .diagram-card { max-width: 1060px; padding: 32px 42px; }
  .diagram-title {
    font-size: 46px;
    font-weight: 900;
    color: #FFFFFF;
    letter-spacing: -0.025em;
    margin-bottom: 28px;
    text-align: center;
  }
  .is-landscape .diagram-title { font-size: 38px; margin-bottom: 20px; }
  .diagram-flow {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 10px;
  }
  .is-landscape .diagram-flow { flex-direction: row; justify-content: center; gap: 12px; }
  .diagram-node {
    width: 100%;
    max-width: 680px;
    display: flex;
    align-items: center;
    gap: 18px;
    padding: 20px 26px;
    border-radius: 22px;
    background: rgba(255, 255, 255, 0.05);
    border: 2px solid rgba(255, 255, 255, 0.14);
    color: rgba(255, 255, 255, 0.65);
  }
  .diagram-node.lit {
    background: rgba(197, 248, 73, 0.14);
    border-color: var(--accent);
    color: #FFFFFF;
    box-shadow: 0 12px 32px var(--glow);
  }
  .diagram-step-num {
    width: 44px; height: 44px; border-radius: 12px;
    background: rgba(255,255,255,0.10); color: var(--accent);
    font-family: ui-monospace, "SF Mono", Menlo, monospace;
    font-size: 22px; font-weight: 900;
    display: flex; align-items: center; justify-content: center; flex-shrink: 0;
  }
  .diagram-node.lit .diagram-step-num {
    background: var(--accent); color: var(--accent-ink);
  }
  .diagram-node-txt { font-size: 34px; font-weight: 800; line-height: 1.2; }
  .is-landscape .diagram-node-txt { font-size: 26px; }
  .diagram-arrow {
    font-size: 30px; font-weight: 900; color: rgba(255, 255, 255, 0.25);
    line-height: 1;
  }
  .diagram-arrow.lit { color: var(--accent); text-shadow: 0 0 16px var(--glow); }
  .is-landscape .diagram-arrow { transform: rotate(-90deg); }

  /* 11. Wrapped Card (Spotify Wrapped Style) */
  .wrapped-card {
    width: 100%;
    max-width: 840px;
    background: linear-gradient(145deg, #1E1B4B 0%, #581C87 48%, #BE185D 100%);
    border: 3px solid rgba(255, 255, 255, 0.24);
    border-radius: 42px;
    padding: 52px 46px;
    text-align: center;
    position: relative;
    overflow: hidden;
    box-shadow: 0 36px 96px rgba(0, 0, 0, 0.62), 0 0 48px rgba(190, 24, 93, 0.35);
  }
  .is-landscape .wrapped-card { max-width: 960px; padding: 36px 46px; }
  .wrapped-badge {
    display: inline-block;
    background: var(--accent);
    color: var(--accent-ink);
    font-family: ui-monospace, "SF Mono", Menlo, monospace;
    font-size: 22px;
    font-weight: 900;
    padding: 8px 22px;
    border-radius: 999px;
    letter-spacing: 0.1em;
    text-transform: uppercase;
    margin-bottom: 18px;
  }
  .wrapped-metric {
    font-size: 152px;
    font-weight: 900;
    color: #FFFFFF;
    letter-spacing: -0.04em;
    line-height: 0.98;
    text-shadow: 0 12px 32px rgba(0, 0, 0, 0.45);
  }
  .is-landscape .wrapped-metric { font-size: 118px; }
  .wrapped-head {
    margin-top: 18px;
    font-size: 46px;
    font-weight: 900;
    color: var(--accent);
    line-height: 1.12;
  }
  .is-landscape .wrapped-head { font-size: 36px; }
  .wrapped-sub {
    margin-top: 12px;
    font-size: 28px;
    font-weight: 700;
    color: rgba(255, 255, 255, 0.86);
  }

  /* 12. Collage Assemble Card (pyang5166/gbro-collage-broll) */
  .collage-card {
    width: 100%;
    max-width: 860px;
    border-radius: 34px;
    padding: 46px 42px;
    border: 4px solid #111317;
    background-image: radial-gradient(rgba(17, 24, 39, 0.22) 2px, transparent 2px);
    background-size: 20px 20px;
    box-shadow: 16px 16px 0 #111317, 0 34px 90px rgba(0, 0, 0, 0.45);
  }
  .is-landscape .collage-card { max-width: 1020px; padding: 34px 42px; }
  .collage-title {
    display: inline-block;
    background: #111317;
    color: #FFFFFF;
    font-size: 46px;
    font-weight: 900;
    padding: 12px 24px;
    border-radius: 14px;
    margin-bottom: 24px;
    transform: rotate(-1.2deg);
    box-shadow: 8px 8px 0 var(--accent);
  }
  .is-landscape .collage-title { font-size: 36px; margin-bottom: 16px; }
  .collage-cutouts { display: flex; flex-direction: column; gap: 14px; }
  .collage-cutout {
    background: #FFFDF7;
    color: #111317;
    border: 3px solid #111317;
    border-radius: 14px;
    padding: 18px 24px;
    font-size: 34px;
    font-weight: 900;
    box-shadow: 8px 8px 0 rgba(17, 24, 39, 0.85);
    display: flex;
    align-items: center;
    gap: 14px;
  }
  .is-landscape .collage-cutout { font-size: 28px; padding: 14px 20px; }
  .collage-tag {
    background: var(--accent);
    color: var(--accent-ink);
    border: 2px solid #111317;
    border-radius: 8px;
    padding: 4px 12px;
    font-family: ui-monospace, "SF Mono", Menlo, monospace;
    font-size: 20px;
    font-weight: 900;
  }

  /* Creator Editing OS Devices (CommentBox, NotificationDrop, TypeBox, DataLine, DepthText, Around) */
  .ceos-comment-card {
    width: 100%; max-width: 780px; background: rgba(255,255,255,0.96); color: #111317;
    border-radius: 26px; padding: 28px 34px; box-shadow: 0 28px 70px rgba(0,0,0,0.48);
    border: 2px solid rgba(17,19,23,0.10); display: flex; flex-direction: column; gap: 12px;
  }
  .ceos-comment-head { display: flex; align-items: center; gap: 14px; font-size: 24px; font-weight: 800; color: #374151; }
  .ceos-avatar { width: 44px; height: 44px; border-radius: 999px; background: var(--accent); color: var(--accent-ink); display: flex; align-items: center; justify-content: center; font-weight: 900; }
  .ceos-comment-body { font-size: 36px; font-weight: 800; line-height: 1.24; color: #111317; }
  .ceos-notif-card {
    width: 100%; max-width: 800px; background: rgba(18,21,28,0.92); color: #FFFFFF;
    border-radius: 28px; padding: 26px 32px; border: 2px solid rgba(255,255,255,0.16);
    backdrop-filter: blur(14px); box-shadow: 0 26px 64px rgba(0,0,0,0.58);
    display: flex; align-items: center; gap: 22px;
  }
  .ceos-notif-ico { width: 64px; height: 64px; border-radius: 18px; background: var(--accent); color: var(--accent-ink); display: flex; align-items: center; justify-content: center; font-size: 30px; font-weight: 900; flex-shrink: 0; }
  .ceos-type-box {
    width: 100%; max-width: 840px; background: #141821; color: #FFFFFF;
    border-radius: 24px; padding: 28px 32px; border: 2.5px solid var(--accent);
    box-shadow: 0 26px 70px rgba(0,0,0,0.58), 0 0 32px var(--glow);
  }
  .ceos-type-bar {
    background: rgba(255,255,255,0.06); border: 1.5px solid rgba(255,255,255,0.14);
    border-radius: 16px; padding: 20px 24px; font-size: 34px; font-weight: 700; color: #FFFFFF;
  }
  .ceos-depth-hero {
    font-size: 136px; font-weight: 900; line-height: 0.94; letter-spacing: -0.04em;
    color: var(--accent); text-align: center; text-transform: uppercase;
    -webkit-text-stroke: 12px var(--stroke); paint-order: stroke fill;
    filter: drop-shadow(0 0 34px var(--glow)) drop-shadow(0 18px 34px rgba(0,0,0,0.75));
  }
  .ceos-around-wrap {
    display: flex; flex-wrap: wrap; justify-content: center; gap: 18px 26px; max-width: 880px;
  }
  .ceos-around-word {
    font-size: 56px; font-weight: 900; color: #FFFFFF;
    background: rgba(14,17,24,0.78); padding: 12px 26px; border-radius: 18px;
    border: 2px solid rgba(255,255,255,0.14); box-shadow: 0 14px 32px rgba(0,0,0,0.45);
  }
  .ceos-around-word.accent {
    font-size: 72px; color: var(--accent-ink); background: var(--accent); border-color: #111317;
  }
  .ceos-char-wrap {
    width: 820px; display: flex; flex-direction: column; align-items: center; gap: 18px;
  }
  .ceos-char-bubble {
    background: rgba(15, 19, 26, 0.90);
    border: 2.5px solid var(--accent);
    border-radius: 26px; padding: 20px 30px; max-width: 780px;
    text-align: center; box-shadow: 0 20px 54px rgba(0, 0, 0, 0.58), 0 0 28px var(--glow);
  }
  .ceos-char-badge {
    display: inline-block; font-family: var(--mono); font-size: 20px; font-weight: 800;
    letter-spacing: 0.08em; text-transform: uppercase;
    padding: 5px 14px; border-radius: 999px;
    background: var(--accent); color: var(--accent-ink); margin-bottom: 10px;
  }
  .ceos-char-line {
    font-size: 38px; font-weight: 900; line-height: 1.18; color: #FFFFFF;
  }
  .ceos-char-hi {
    color: var(--accent);
  }
  .ceos-char-stage {
    width: 300px; height: 300px; display: flex; align-items: center; justify-content: center;
    background: radial-gradient(circle at 50% 45%, rgba(197,248,73,0.16), rgba(13,16,22,0.82) 72%);
    border: 2px solid rgba(255,255,255,0.14); border-radius: 999px;
    box-shadow: 0 22px 54px rgba(0,0,0,0.55);
  }

  /* Beat-Reactive Shimmer Polish (howseen_motion & winhao_music_mv) */
  .skill-howseen_motion .title-card,
  .skill-howseen_motion .stat-card,
  .skill-winhao_music_mv .karaoke-bar,
  .skill-winhao_music_mv .ae-slide-box {
    box-shadow: 0 0 42px var(--glow), 0 24px 68px rgba(0, 0, 0, 0.65);
    border-color: var(--accent);
  }
  .skill-winhao_music_mv .cinema-scrim-top {
    background: linear-gradient(to bottom, rgba(16, 10, 34, 0.68) 0%, transparent 100%);
  }
  .skill-winhao_music_mv .cinema-scrim-bot {
    background: linear-gradient(to top, rgba(16, 10, 34, 0.88) 0%, rgba(16, 10, 34, 0.34) 50%, transparent 100%);
  }
</style>
</head>
<body>
<div id="stage"></div>
<script>
const THEMES = __THEMES_JSON__;

function clamp01(x) { return Math.max(0, Math.min(1, x)); }
function easeOutCubic(p) { const u = 1 - clamp01(p); return 1 - u * u * u; }
function springOvershoot(p) {
  const x = clamp01(p);
  if (x <= 0) return 0.01;
  if (x >= 1) return 1.0;
  return 1 + Math.exp(-6.5 * x) * (-Math.cos(11.5 * x) - 0.15 * Math.sin(11.5 * x));
}
function esc(s) {
  return String(s || '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}
function applyTheme(themeKey) {
  const th = THEMES[themeKey] || THEMES['creator-lime'];
  const r = document.documentElement.style;
  r.setProperty('--accent', th.accent);
  r.setProperty('--accent2', th.accent2);
  r.setProperty('--accent-ink', th.accent_ink);
  r.setProperty('--glow', th.glow);
  r.setProperty('--stroke', th.stroke);
  r.setProperty('--dark-bg', th.dark_bg);
  r.setProperty('--light-bg', th.light_bg);
}
function parseStat(raw) {
  const s = String(raw || '3x').trim();
  const m = s.match(/(-?\d+(?:,\d+)*(?:\.\d+)?)/);
  if (!m) return { pre: '', val: 100, dec: 0, suf: s };
  const idx = m.index;
  const numStr = m[1].replace(/,/g, '');
  const dec = numStr.includes('.') ? numStr.split('.')[1].length : 0;
  return { pre: s.slice(0, idx), val: parseFloat(numStr), dec, suf: s.slice(idx + m[1].length) };
}
function fmtStat(p, val) {
  if (p.dec > 0) return `${p.pre}${val.toFixed(p.dec)}${p.suf}`;
  return `${p.pre}${Math.round(val).toLocaleString()}${p.suf}`;
}
function highlightMarkup(text, kw, cls, extraStyle='') {
  const cleanText = String(text || '').trim();
  const cleanKw = String(kw || '').trim();
  if (!cleanKw) return esc(cleanText);
  const idx = cleanText.toLowerCase().indexOf(cleanKw.toLowerCase());
  if (idx === -1) return esc(cleanText);
  return `${esc(cleanText.slice(0, idx))}<span class="${cls}" style="${extraStyle}">${esc(cleanText.slice(idx, idx + cleanKw.length))}</span>${esc(cleanText.slice(idx + cleanKw.length))}`;
}

window.renderBg = function(bgSpec) {
  applyTheme(bgSpec.theme);
  const stage = document.getElementById('stage');
  const skillCls = bgSpec.skill_id ? `skill-${String(bgSpec.skill_id).replace(/[^a-z0-9_-]/gi, '')}` : '';
  stage.className = [bgSpec.landscape ? 'is-landscape' : '', skillCls].filter(Boolean).join(' ');
  const cls = bgSpec.bg_theme === 'cream' ? 'bg-cream' : 'bg-dark';
  stage.innerHTML = `<div class="bg-canvas ${cls}"></div>`;
  return new Promise(r => requestAnimationFrame(() => r(true)));
};

window.renderAtTime = function(t, dur, scene) {
  applyTheme(scene.theme);
  const stage = document.getElementById('stage');
  const isLand = !!scene.landscape;
  const skillCls = scene.skill_id ? `skill-${String(scene.skill_id).replace(/[^a-z0-9_-]/gi, '')}` : '';
  stage.className = [isLand ? 'is-landscape' : '', skillCls].filter(Boolean).join(' ');

  const keyParts = [scene.id || 0];

  // Subtle beat-pulse micro-motion (1.0 -> 1.03 -> 1.0 over 0.10s) on beat hits
  let beatScale = 1.0;
  if (scene.beat_pulse && Array.isArray(scene.beats) && scene.beats.length > 0) {
    for (let i = 0; i < scene.beats.length; i++) {
      const dist = Math.abs(t - Number(scene.beats[i]));
      if (dist <= 0.05) {
        beatScale = Math.max(beatScale, 1.0 + 0.03 * (1.0 - dist / 0.05));
      }
    }
  }
  stage.style.transform = beatScale > 1.0005 ? `scale(${beatScale.toFixed(4)})` : '';
  if (beatScale > 1.0005) {
    keyParts.push(`bp:${beatScale.toFixed(3)}`);
  }

  let html = '';
  if (!scene.on_cream) {
    html += `<div class="cinema-scrim-top"></div><div class="cinema-scrim-bot"></div>`;
  }

  // 0. Creator Editing OS Standout Effects (Flash / FilmBurn / Tear / Drawn Circle)
  const fx = String(scene.effect || 'none').toLowerCase();
  if (fx === 'flash' && t < 0.28) {
    const flOp = Math.max(0, 1 - easeOutCubic(t / 0.28)).toFixed(3);
    keyParts.push(`fxf:${flOp}`);
    html += `<div class="fx-flash" style="opacity:${flOp};"></div>`;
  } else if (fx === 'filmburn' && t < 0.48) {
    const fbP = clamp01(t / 0.48);
    const fbOp = Math.sin(fbP * Math.PI).toFixed(3);
    keyParts.push(`fxb:${fbOp}`);
    html += `<div class="fx-filmburn" style="opacity:${fbOp};transform:scale(${(1.0 + 0.14 * fbP).toFixed(3)});"></div>`;
  } else if (fx === 'tear' && t < 0.36) {
    const trP = easeOutCubic(t / 0.36);
    const txPct = Math.round(-60 + trP * 165);
    keyParts.push(`fxt:${txPct}`);
    html += `<div class="fx-tear" style="transform:translateX(${txPct}%);"></div>`;
  } else if (fx === 'circle') {
    const crP = clamp01((t - 0.12) / 0.45);
    const dashOff = Math.round(920 * (1 - easeOutCubic(crP)));
    keyParts.push(`fxc:${dashOff}`);
    html += `<svg class="fx-circle-svg" viewBox="0 0 440 150" fill="none">
      <ellipse cx="220" cy="75" rx="196" ry="56" stroke="var(--accent)" stroke-width="7" stroke-linecap="round"
        stroke-dasharray="920" stroke-dashoffset="${dashOff}" transform="rotate(-2 220 75)"
        style="filter:drop-shadow(0 4px 14px var(--glow));"/>
    </svg>`;
  } else if (fx === 'ring') {
    const rP = easeOutCubic(Math.min(1, t / 0.9));
    keyParts.push(`fxr:${rP.toFixed(2)}`);
    const labels = ['HOOK', 'SCRIPT', 'CLIPS', 'EDIT', 'SCALE'];
    const cardsHtml = labels.map((lb, idx) => {
      const ang = (idx / labels.length) * Math.PI * 2 + rP * 1.65;
      const x = Math.round(280 + Math.cos(ang) * 265);
      const y = Math.round(90 + Math.sin(ang) * 58);
      const sc = (0.76 + 0.28 * ((Math.sin(ang) + 1) * 0.5)).toFixed(2);
      const z = Math.round((Math.sin(ang) + 1) * 10);
      return `<div class="fx-ring-card" style="left:${x}px;top:${y}px;transform:scale(${sc});z-index:${z};opacity:${(0.55 + 0.45 * ((Math.sin(ang) + 1) * 0.5)).toFixed(2)};">${esc(lb)}</div>`;
    }).join('');
    html += `<div class="fx-ring-wrap">${cardsHtml}</div>`;
  } else if (fx === 'highlight') {
    const hP = clamp01(t / 1.1);
    const swX = Math.round(-75 + hP * 165);
    keyParts.push(`fxh:${swX}`);
    html += `<div class="fx-highlight-sweep" style="transform:translateX(${swX}%);"></div>`;
    if (scene.hook_keyword) {
      html += `<div class="fx-highlight-tag">✦ ${esc(scene.hook_keyword)}</div>`;
    }
  } else if (fx === 'burst') {
    const count = Math.min(3, Math.floor(t / 0.24) + 1);
    keyParts.push(`fxbu:${count}`);
    const bWords = (scene.caption && scene.caption.words ? scene.caption.words.slice(0, 3).map(w => w.word) : ['SHOT 01', 'SHOT 02', 'SHOT 03']);
    for (let bi = 0; bi < count; bi++) {
      const rot = (bi - 1) * 7;
      const left = 220 + bi * 140;
      const top = 360 + (bi % 2) * 55;
      html += `<div class="fx-burst-frame" style="left:${left}px;top:${top}px;transform:rotate(${rot}deg);"><div class="fx-burst-inner">${esc(bWords[bi] || 'MOMENT')}</div></div>`;
    }
  }

  // 1. Viewfinder Brackets [ ]
  if (scene.viewfinder) {
    const vfP = easeOutCubic(t / 0.22);
    const pad = Math.round(24 * (1 - vfP));
    const topB = (isLand ? 44 : 140) - pad;
    const sideB = (isLand ? 54 : 44) - pad;
    const botB = (isLand ? 96 : 235) - pad;
    const dotOn = (Math.floor(t * 2.5) % 2 === 0) ? 1.0 : 0.35;
    keyParts.push(`vf:${pad}:${dotOn}`);
    html += `<div class="vf-layer" style="top:${topB}px;left:${sideB}px;right:${sideB}px;bottom:${botB}px;">
      <div class="vf-corner vf-tl"></div>
      <div class="vf-corner vf-tr"></div>
      <div class="vf-corner vf-bl"></div>
      <div class="vf-corner vf-br"></div>
      <div class="vf-rec"><span class="vf-dot" style="opacity:${dotOn};"></span><span>${esc(scene.vf_label || 'REC • ZOOM')}</span></div>
    </div>`;
  }

  // 2. Floating Charcoal UI Pill
  if (scene.ui_callout) {
    const pP = easeOutCubic(t / 0.26);
    const tx = Math.round(-28 * (1 - pP));
    const op = Math.round(pP * 100) / 100;
    const dotSc = (1.0 + 0.14 * Math.sin(t * 5.2)).toFixed(2);
    keyParts.push(`pill:${tx}:${op}:${dotSc}`);
    html += `<div class="ui-pill" style="transform:translateX(${tx}px);opacity:${op};">
      <span class="ui-pill-dot" style="transform:scale(${dotSc});"></span>
      <span>${esc(scene.ui_callout)}</span>
    </div>`;
  }

  // 2.5 Kinetic Hook Headline Banner (fills upper-middle on Hook scene over real B-roll)
  if (scene.hook_headline && (!scene.card || !scene.card.type || scene.card.type === 'none')) {
    const hP = easeOutCubic(t / 0.35);
    const hTy = Math.round(32 * (1 - hP));
    const hSc = (0.90 + 0.10 * springOvershoot(clamp01(t / 0.35))).toFixed(3);
    const hOp = Math.round(hP * 100) / 100;
    const ulW = Math.round(easeOutCubic((t - 0.10) / 0.32) * 100);
    keyParts.push(`hh:${hTy}:${hSc}:${ulW}`);
    html += `<div class="hook-hero-wrap" style="transform:translateY(${hTy}px) scale(${hSc});opacity:${hOp};">
      ${scene.hook_eyebrow ? `<div class="hook-eyebrow">${esc(scene.hook_eyebrow)}</div>` : ''}
      <div class="hook-title">${highlightMarkup(scene.hook_headline, scene.hook_keyword || '', 'hook-title-kw')}</div>
      <div class="hook-underline" style="width:${ulW}%;max-width:360px;"></div>
    </div>`;
  }

  // 3. Animated Motion Card
  const card = scene.card;
  if (card && card.type && card.type !== 'none') {
    const cP = easeOutCubic(t / 0.25);
    const cTy = Math.round(26 * (1 - cP));
    const cOp = Math.round(cP * 100) / 100;
    const cSc = (0.94 + 0.06 * cP).toFixed(3);
    let cardHtml = '';

    if (card.type === 'big_emoji') {
      const eP = clamp01((t - 0.04) / 0.40);
      const eSc = springOvershoot(eP);
      const bob = eP >= 1 ? Math.round(Math.sin((t - 0.44) * 3.2) * 5) : 0;
      const ulW = Math.round(easeOutCubic((t - 0.18) / 0.45) * 100);
      keyParts.push(`emoji:${cTy}:${eSc.toFixed(2)}:${bob}:${ulW}`);
      cardHtml = `<div class="emoji-card">
        <div class="emoji-glyph" style="transform:translateY(${bob}px) scale(${eSc.toFixed(3)});">${esc(card.emoji || '🚀')}</div>
        <div><div class="emoji-title">${esc(card.title || '')}</div>
          <div class="emoji-underline" style="width:${ulW}%;max-width:340px;"></div>
        </div>
        ${card.subtitle ? `<div class="emoji-sub">${esc(card.subtitle)}</div>` : ''}
      </div>`;
    } else if (card.type === 'checklist') {
      const items = card.items || [];
      const light = !!card.light;
      const revealSpan = Math.min(1.5, dur * 0.65);
      const stepDt = revealSpan / Math.max(items.length + 0.3, 1);
      const rowsHtml = items.map((item, idx) => {
        const rowStart = 0.08 + idx * stepDt;
        const rP = easeOutCubic((t - rowStart) / 0.20);
        const rTx = Math.round(-36 * (1 - rP));
        const rOp = Math.round(rP * 100) / 100;
        const chkStart = rowStart + stepDt * 0.42;
        const chkP = clamp01((t - chkStart) / 0.22);
        const isOn = chkP > 0.05;
        const bSc = isOn ? springOvershoot(chkP).toFixed(3) : '1';
        const dashOff = Math.round(28 * (1 - easeOutCubic(chkP)));
        keyParts.push(`r${idx}:${rTx}:${isOn ? dashOff : -1}`);
        const rowCls = isOn ? (light ? 'is-checked theme-row-light' : 'is-checked theme-row-dark') : '';
        return `<div class="check-row ${rowCls}" style="transform:translateX(${rTx}px);opacity:${rOp};">
          <div class="check-badge ${isOn ? 'on' : 'off'}" style="transform:scale(${bSc});">
            ${isOn ? `<svg width="24" height="24" viewBox="0 0 24 24" fill="none"><path d="M5 13l4 4L19 7" stroke="var(--accent-ink)" stroke-width="3.6" stroke-linecap="round" stroke-linejoin="round" stroke-dasharray="28" stroke-dashoffset="${dashOff}"/></svg>` : ''}
          </div>
          <div class="check-text">${esc(item)}</div>
        </div>`;
      }).join('');
      cardHtml = `<div class="checklist-card ${light ? 'theme-light' : 'theme-dark'}">
        <div class="card-tag">${esc(card.tag || 'CHECKLIST')}</div>
        <div class="checklist-title">${esc(card.title || 'Creator Checklist')}</div>
        <div class="check-items">${rowsHtml}</div>
      </div>`;
    } else if (card.type === 'stat_counter') {
      const parsed = parseStat(card.value);
      const countSpan = Math.min(1.20, dur * 0.55);
      const p = easeOutCubic((t - 0.06) / countSpan);
      const disp = fmtStat(parsed, parsed.val * p);
      const pct = Math.max(4, Math.min(100, Math.round(p * 100)));
      keyParts.push(`stat:${disp}:${pct}`);
      cardHtml = `<div class="stat-card">
        <div class="card-tag">${esc(card.tag || 'PROOF')}</div>
        <div class="stat-value">${esc(disp)}</div>
        <div class="stat-label">${esc(card.label || '')}</div>
        <div class="stat-meter-track"><div class="stat-meter-fill" style="width:${pct}%"></div></div>
      </div>`;
    } else if (card.type === 'progress_ring') {
      const targetPct = Math.max(0, Math.min(100, Number(card.percent || 85)));
      const ringSpan = Math.min(1.50, dur * 0.65);
      const p = easeOutCubic((t - 0.08) / ringSpan);
      const curPct = Math.round(targetPct * p);
      const r = 108;
      const circ = 2 * Math.PI * r;
      const dashOff = (circ * (1 - (curPct / 100))).toFixed(1);
      const ringPulse = p >= 0.99 ? (1.0 + 0.022 * Math.sin((t - ringSpan) * 4.5)).toFixed(3) : '1';
      keyParts.push(`ring:${curPct}:${ringPulse}`);
      const lightCls = card.light ? 'light' : '';
      cardHtml = `<div class="ring-card ${lightCls}">
        <div class="card-tag">${esc(card.tag || 'SCORE')}</div>
        <div class="ring-wrap" style="transform:scale(${ringPulse});">
          <svg width="100%" height="100%" viewBox="0 0 260 260" style="transform:rotate(-90deg);">
            <circle cx="130" cy="130" r="${r}" fill="none" stroke="rgba(148,163,184,0.22)" stroke-width="22"/>
            <circle cx="130" cy="130" r="${r}" fill="none" stroke="var(--accent)" stroke-width="22" stroke-linecap="round" stroke-dasharray="${circ.toFixed(1)}" stroke-dashoffset="${dashOff}" style="filter:drop-shadow(0 0 12px var(--glow));"/>
          </svg>
          <div class="ring-center">${curPct}%</div>
        </div>
        <div class="ring-label">${esc(card.label || 'Retention Score')}</div>
        ${card.subtitle ? `<div class="ring-sub">${esc(card.subtitle)}</div>` : ''}
      </div>`;
    } else if (card.type === 'split_compare') {
      const lP = easeOutCubic((t - 0.04) / 0.28);
      const rP = easeOutCubic((t - 0.20) / 0.30);
      const vsP = clamp01((t - 0.14) / 0.28);
      const lTx = Math.round(-64 * (1 - lP));
      const rTx = Math.round(64 * (1 - rP));
      const vsSc = springOvershoot(vsP).toFixed(2);
      keyParts.push(`split:${lTx}:${rTx}:${vsSc}`);
      cardHtml = `<div class="split-card">
        <div class="split-title">${esc(card.title || 'Before vs After')}</div>
        <div class="split-cols">
          <div class="split-pane split-before" style="transform:translateX(${lTx}px);opacity:${lP.toFixed(2)};">
            <div class="split-badge">✕ ${esc(card.before_label || 'BEFORE')}</div>
            <div class="split-body">${esc(card.before_text || '')}</div>
          </div>
          <div class="split-vs" style="transform:translate(-50%,-50%) scale(${vsSc});">VS</div>
          <div class="split-pane split-after" style="transform:translateX(${rTx}px);opacity:${rP.toFixed(2)};">
            <div class="split-badge">✓ ${esc(card.after_label || 'AFTER')}</div>
            <div class="split-body">${esc(card.after_text || '')}</div>
          </div>
        </div>
      </div>`;
    } else if (card.type === 'kinetic_quote') {
      const sweepPct = Math.round(easeOutCubic((t - 0.22) / Math.min(0.85, dur * 0.5)) * 100);
      keyParts.push(`quote:${cTy}:${sweepPct}`);
      const hiStyle = `background-size:${sweepPct}% 100%;`;
      const qHtml = card.highlight
        ? highlightMarkup(card.quote || '', card.highlight, 'quote-hi', hiStyle)
        : esc(card.quote || '');
      cardHtml = `<div class="quote-card">
        <div class="quote-mark">“</div>
        <div class="quote-text">${qHtml}</div>
        ${card.author ? `<div class="quote-author">— ${esc(card.author)}</div>` : ''}
      </div>`;
    } else if (card.type === 'browser_mockup') {
      const bullets = card.bullets || [];
      const revSpan = Math.min(1.1, dur * 0.55);
      const stepDt = revSpan / Math.max(bullets.length, 1);
      const activeIdx = Math.floor((t - 0.12) / Math.max(stepDt, 0.1));
      keyParts.push(`br:${cTy}:${Math.min(bullets.length, Math.max(-1, activeIdx))}`);
      const bHtml = bullets.map((b, idx) => {
        const isAct = idx <= activeIdx;
        return `<div class="browser-row ${isAct ? 'active' : ''}">
          <span style="color:var(--accent)">${isAct ? '✓' : '○'}</span><span>${esc(b)}</span>
        </div>`;
      }).join('');
      cardHtml = `<div class="browser-card">
        <div class="browser-top">
          <div class="dots"><span class="dot d-r"></span><span class="dot d-y"></span><span class="dot d-g"></span></div>
          <div class="url-bar">🔒 ${esc(card.url || 'studio.local/workflow')}</div>
        </div>
        <div class="browser-body">
          <div class="browser-title">${esc(card.title || '')}</div>
          <div class="browser-bullets">${bHtml}</div>
        </div>
      </div>`;
    } else if (card.type === 'paper_board') {
      const bullets = card.bullets || [];
      const hiPct = Math.round(easeOutCubic((t - 0.14) / 0.55) * 100);
      const revSpan = Math.min(1.2, dur * 0.6);
      const stepDt = revSpan / Math.max(bullets.length + 0.2, 1);
      keyParts.push(`pb:${cTy}:${hiPct}:${Math.min(bullets.length, Math.floor(t / Math.max(stepDt, 0.1)))}`);
      const titleHtml = card.highlight
        ? highlightMarkup(card.title || '', card.highlight, 'paper-hi', `background-size:${hiPct}% 100%;`)
        : esc(card.title || '');
      const bHtml = bullets.map((b, idx) => {
        const rowP = easeOutCubic((t - (0.08 + idx * stepDt)) / 0.22);
        const rTx = Math.round(-28 * (1 - rowP));
        return `<div class="paper-row" style="transform:translateX(${rTx}px);opacity:${rowP.toFixed(2)};">
          <span class="paper-num">${String(idx + 1).padStart(2, '0')}</span>
          <span>${esc(b)}</span>
        </div>`;
      }).join('');
      cardHtml = `<div class="paper-board-card">
        <div class="paper-tape">${esc(card.stamp || card.tag || 'VOX BOARD')}</div>
        <div class="paper-title">${titleHtml}</div>
        <div class="paper-bullets">${bHtml}</div>
      </div>`;
    } else if (card.type === 'diagram_flow') {
      const nodes = card.nodes || [];
      const revSpan = Math.min(1.4, dur * 0.68);
      const stepDt = revSpan / Math.max(nodes.length, 1);
      const litIdx = Math.floor((t - 0.06) / Math.max(stepDt, 0.1));
      keyParts.push(`df:${cTy}:${Math.min(nodes.length, Math.max(-1, litIdx))}`);
      const nodesHtml = nodes.map((n, idx) => {
        const isLit = idx <= litIdx;
        const nP = easeOutCubic((t - (0.04 + idx * stepDt * 0.7)) / 0.22);
        const scN = isLit ? (0.98 + 0.03 * springOvershoot(clamp01((t - idx * stepDt) / 0.25))).toFixed(3) : '1';
        const arrow = idx < nodes.length - 1
          ? `<div class="diagram-arrow ${idx < litIdx ? 'lit' : ''}">↓</div>`
          : '';
        return `<div class="diagram-node ${isLit ? 'lit' : ''}" style="opacity:${nP.toFixed(2)};transform:scale(${scN});">
          <div class="diagram-step-num">${String(idx + 1).padStart(2, '0')}</div>
          <div class="diagram-node-txt">${esc(n)}</div>
        </div>${arrow}`;
      }).join('');
      cardHtml = `<div class="diagram-card">
        <div class="diagram-title">${esc(card.title || 'System Flow')}</div>
        <div class="diagram-flow">${nodesHtml}</div>
      </div>`;
    } else if (card.type === 'wrapped_card') {
      const mP = clamp01((t - 0.06) / 0.42);
      const mSc = springOvershoot(mP).toFixed(3);
      keyParts.push(`wr:${cTy}:${mSc}`);
      cardHtml = `<div class="wrapped-card">
        <div class="wrapped-badge">${esc(card.badge || 'TOP RESULT')}</div>
        <div class="wrapped-metric" style="transform:scale(${mSc});">${esc(card.metric || '3.4x')}</div>
        <div class="wrapped-head">${esc(card.headline || '')}</div>
        ${card.subtext ? `<div class="wrapped-sub">${esc(card.subtext)}</div>` : ''}
      </div>`;
    } else if (card.type === 'collage_assemble') {
      const elems = card.elements || [];
      const bgCol = card.accent_color || '#7A6BFF';
      const stepDt = Math.min(1.1, dur * 0.58) / Math.max(elems.length, 1);
      keyParts.push(`col:${cTy}:${Math.min(elems.length, Math.floor(t / Math.max(stepDt, 0.1)))}`);
      const cutsHtml = elems.map((el, idx) => {
        const startT = 0.05 + idx * stepDt;
        const p = easeOutCubic((t - startT) / 0.20);
        const dir = idx % 2 === 0 ? -1 : 1;
        const tx = Math.round(dir * 54 * (1 - p));
        const rot = (dir * (1.8 - 0.4 * idx) * p).toFixed(2);
        return `<div class="collage-cutout" style="transform:translateX(${tx}px) rotate(${rot}deg);opacity:${p.toFixed(2)};">
          <span class="collage-tag">#${idx + 1}</span>
          <span>${esc(el)}</span>
        </div>`;
      }).join('');
      cardHtml = `<div class="collage-card" style="background-color:${esc(bgCol)};">
        <div class="collage-title">${esc(card.title || 'Visual Breakdown')}</div>
        <div class="collage-cutouts">${cutsHtml}</div>
      </div>`;
    } else if (card.type === 'comment_pop') {
      keyParts.push('cm:pop');
      cardHtml = `<div class="ceos-comment-card">
        <div class="ceos-comment-head"><div class="ceos-avatar">💬</div><span>${esc(card.handle || '@creator_feedback')}</span></div>
        <div class="ceos-comment-body">"${esc(card.comment || '')}"</div>
      </div>`;
    } else if (card.type === 'notification_drop') {
      const ny = Math.round(-60 * (1 - easeOutCubic(t / 0.24)));
      keyParts.push(`nf:${ny}`);
      cardHtml = `<div class="ceos-notif-card" style="transform:translateY(${ny}px);">
        <div class="ceos-notif-ico">🔔</div>
        <div>
          <div style="font-size:20px;font-weight:800;color:var(--accent);text-transform:uppercase;letter-spacing:.08em;">${esc(card.app || 'BrandPilot Alert')}</div>
          <div style="font-size:32px;font-weight:900;margin-top:4px;">${esc(card.title || '')}</div>
          ${card.subtitle ? `<div style="font-size:22px;color:#9CA3AF;margin-top:4px;">${esc(card.subtitle)}</div>` : ''}
        </div>
      </div>`;
    } else if (card.type === 'type_box') {
      const txt = String(card.prompt || '');
      const chars = Math.max(1, Math.min(txt.length, Math.round(easeOutCubic(t / Math.min(1.2, dur * 0.65)) * txt.length)));
      keyParts.push(`tb:${chars}`);
      cardHtml = `<div class="ceos-type-box">
        <div style="font-size:18px;font-weight:800;color:var(--accent);letter-spacing:.12em;margin-bottom:12px;">⌨️ ${esc(card.tag || 'PROMPT')}</div>
        <div class="ceos-type-bar">${esc(txt.slice(0, chars))}<span style="color:var(--accent);">|</span> <span style="opacity:0.35;">${esc(txt.slice(chars))}</span></div>
      </div>`;
    } else if (card.type === 'graph_draw') {
      const gP = clamp01((t - 0.08) / Math.min(0.9, dur * 0.55));
      const dashOff = Math.round(520 * (1 - easeOutCubic(gP)));
      keyParts.push(`gd:${dashOff}`);
      cardHtml = `<div class="stat-card" style="width:100%;max-width:780px;text-align:left;">
        <div class="card-tag">${esc(card.metric || '+3.2x')} GROWTH</div>
        <div style="font-size:40px;font-weight:900;color:#FFFFFF;margin-bottom:18px;">${esc(card.title || 'Trajectory')}</div>
        <svg viewBox="0 0 460 170" style="width:100%;height:170px;" fill="none">
          <path d="M 16 145 Q 130 135 215 92 T 444 22" stroke="var(--accent)" stroke-width="10" stroke-linecap="round"
            stroke-dasharray="520" stroke-dashoffset="${dashOff}" style="filter:drop-shadow(0 0 16px var(--glow));"/>
        </svg>
      </div>`;
    } else if (card.type === 'depth_text') {
      keyParts.push('dt:1');
      cardHtml = `<div>
        ${card.lead ? `<div style="text-align:center;font-size:32px;font-weight:800;color:#FFFFFF;letter-spacing:.12em;margin-bottom:8px;">${esc(card.lead)}</div>` : ''}
        <div class="ceos-depth-hero">${esc(card.headline || '')}</div>
      </div>`;
    } else if (card.type === 'around_words') {
      const words = card.words || [];
      const shown = Math.max(1, Math.min(words.length, Math.floor(t / Math.max(0.18, dur / Math.max(words.length + 1, 2))) + 1));
      keyParts.push(`aw:${shown}`);
      cardHtml = `<div class="ceos-around-wrap">${words.slice(0, shown).map((w, idx) =>
        `<div class="ceos-around-word ${idx === words.length - 1 ? 'accent' : ''}">${esc(w)}</div>`
      ).join('')}</div>`;
    } else if (card.type === 'character_host') {
      const bobY = Math.round(Math.sin(t * 3.1) * 7);
      const waveDeg = Math.round(Math.sin(t * 5.2) * 14);
      const blink = (t % 3.2) > 3.04;
      const mouthH = Math.round(4 + Math.abs(Math.sin(t * 14.5)) * 13);
      const eyeRy = blink ? 1.5 : 8;
      const mood = String(card.mood || 'excited');
      const hiText = String(card.highlight || '');
      const lineText = String(card.line || '');
      const escapedLine = esc(lineText);
      const highlightedHtml = hiText && lineText.toLowerCase().includes(hiText.toLowerCase())
        ? escapedLine.replace(new RegExp(esc(hiText).replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'i'), (m) => `<span class="ceos-char-hi">${m}</span>`)
        : escapedLine;
      const browTilt = mood === 'curious' ? -5 : (mood === 'serious' ? 5 : 0);
      keyParts.push(`ch:${bobY}:${mouthH}:${blink ? 1 : 0}:${waveDeg}`);
      cardHtml = `<div class="ceos-char-wrap">
        <div class="ceos-char-bubble">
          <div class="ceos-char-badge">${esc(card.badge || 'AI HOST · LIVE 2026')}</div>
          <div class="ceos-char-line">${highlightedHtml}</div>
        </div>
        <div class="ceos-char-stage" style="transform:translateY(${bobY}px)">
          <svg width="240" height="240" viewBox="0 0 240 240" fill="none">
            <ellipse cx="120" cy="212" rx="64" ry="12" fill="rgba(0,0,0,0.45)"/>
            <path d="M58 206 C62 156 178 156 182 206 Z" fill="var(--accent)"/>
            <path d="M96 156 L120 176 L144 156" fill="#0D1016"/>
            <g transform="rotate(${waveDeg} 182 172)">
              <rect x="172" y="128" width="22" height="52" rx="11" fill="#F4C7A1"/>
              <circle cx="183" cy="124" r="13" fill="#F4C7A1"/>
            </g>
            <rect x="108" y="138" width="24" height="24" rx="10" fill="#E8B48A"/>
            <circle cx="120" cy="96" r="50" fill="#F4C7A1"/>
            <path d="M70 88 C72 48 168 44 170 88 C158 64 134 58 120 62 C98 58 80 68 70 88 Z" fill="#171923"/>
            <rect x="78" y="84" width="32" height="24" rx="7" stroke="#111317" stroke-width="4" fill="rgba(255,255,255,0.18)"/>
            <rect x="130" y="84" width="32" height="24" rx="7" stroke="#111317" stroke-width="4" fill="rgba(255,255,255,0.18)"/>
            <line x1="110" y1="95" x2="130" y2="95" stroke="#111317" stroke-width="4"/>
            <line x1="82" y1="${78 + browTilt}" x2="106" y2="78" stroke="#171923" stroke-width="4" stroke-linecap="round"/>
            <line x1="134" y1="78" x2="158" y2="${78 - browTilt}" stroke="#171923" stroke-width="4" stroke-linecap="round"/>
            <ellipse cx="94" cy="96" rx="6" ry="${eyeRy}" fill="#111317"/>
            <ellipse cx="146" cy="96" rx="6" ry="${eyeRy}" fill="#111317"/>
            <rect x="107" y="${120 - Math.round(mouthH / 2)}" width="26" height="${mouthH}" rx="${Math.max(3, Math.round(mouthH / 2))}" fill="#171923"/>
          </svg>
        </div>
      </div>`;
    } else if (card.type === 'title_card') {
      const ulW = Math.round(easeOutCubic((t - 0.14) / 0.40) * 100);
      keyParts.push(`tc:${cTy}:${ulW}`);
      cardHtml = `<div class="title-card">
        <div class="card-tag">${esc(card.tag || 'CREATOR OS')}</div>
        <div class="title-main">${esc(card.title || '')}</div>
        <div class="emoji-underline" style="width:${ulW}%;max-width:300px;"></div>
        ${card.subtitle ? `<div class="title-sub">${esc(card.subtitle)}</div>` : ''}
      </div>`;
    }

    html += `<div class="card-stage">
      <div class="card-anim" style="transform:translateY(${cTy}px) scale(${cSc});opacity:${cOp};">${cardHtml}</div>
    </div>`;
  }

  // 4. Animated Kinetic Captions
  const cap = scene.caption;
  if (cap && cap.style) {
    const words = cap.words || [];
    if (cap.style === 'word-karaoke' && words.length > 0) {
      // Find active word index at timestamp t
      let activeGlobal = -1;
      for (let i = 0; i < words.length; i++) {
        if (t >= words[i].start && t <= words[i].end) { activeGlobal = i; break; }
      }
      if (activeGlobal === -1) {
        for (let i = words.length - 1; i >= 0; i--) {
          if (t >= words[i].start) { activeGlobal = i; break; }
        }
        if (activeGlobal === -1) activeGlobal = 0;
      }
      const chunkSize = 3;
      const chunkIdx = Math.floor(activeGlobal / chunkSize);
      const chunk = words.slice(chunkIdx * chunkSize, (chunkIdx + 1) * chunkSize);
      const actInChunk = activeGlobal - chunkIdx * chunkSize;
      const wStart = words[activeGlobal].start || 0;
      const popP = clamp01((t - wStart) / 0.14);
      const popSc = (1.0 + 0.16 * springOvershoot(popP)).toFixed(2);
      keyParts.push(`kar:${chunkIdx}:${actInChunk}:${popSc}`);
      const wHtml = chunk.map((w, idx) => {
        if (idx === actInChunk) {
          return `<span class="k-word active" style="transform:scale(${popSc});">${esc(w.word)}</span>`;
        }
        const cls = idx < actInChunk ? 'k-word spoken' : 'k-word';
        return `<span class="${cls}">${esc(w.word)}</span>`;
      }).join('');
      html += `<div class="caption-zone"><div class="karaoke-bar">${wHtml}</div></div>`;
    } else if ((cap.style === 'ae-pop-bounce' || cap.style === 'ae-typewriter-glow' || cap.style === 'ae-slide-box') && words.length > 0) {
      let activeGlobal = -1;
      for (let i = 0; i < words.length; i++) {
        if (t >= words[i].start && t <= words[i].end) { activeGlobal = i; break; }
      }
      if (activeGlobal === -1) {
        for (let i = words.length - 1; i >= 0; i--) {
          if (t >= words[i].start) { activeGlobal = i; break; }
        }
        if (activeGlobal === -1) activeGlobal = 0;
      }
      const chunkSize = 3;
      const chunkIdx = Math.floor(activeGlobal / chunkSize);
      const chunk = words.slice(chunkIdx * chunkSize, (chunkIdx + 1) * chunkSize);
      const actInChunk = activeGlobal - chunkIdx * chunkSize;
      const wStart = words[activeGlobal].start || 0;
      const popP = clamp01((t - wStart) / 0.16);
      const popSc = (1.0 + 0.18 * springOvershoot(popP)).toFixed(2);
      const tilt = ((activeGlobal % 2 === 0 ? 1 : -1) * 2.2 * (1 - popP)).toFixed(2);
      keyParts.push(`${cap.style}:${chunkIdx}:${actInChunk}:${popSc}`);

      if (cap.style === 'ae-typewriter-glow') {
        const visible = chunk.slice(0, actInChunk + 1);
        const wHtml = visible.map((w, idx) =>
          `<span class="ae-tw-word ${idx === actInChunk ? 'active' : ''}">${esc(w.word)}</span>`
        ).join('');
        const blinkOp = (Math.floor(t * 4) % 2 === 0) ? 1.0 : 0.25;
        html += `<div class="caption-zone"><div class="ae-tw-box">${wHtml}<span class="ae-tw-cursor" style="opacity:${blinkOp};"></span></div></div>`;
      } else if (cap.style === 'ae-slide-box') {
        const slideY = Math.round(14 * (1 - easeOutCubic(popP)));
        const wHtml = chunk.map((w, idx) => {
          if (idx === actInChunk) {
            return `<span class="ae-sb-word active" style="transform:translateY(${slideY}px) scale(${popSc});">${esc(w.word)}</span>`;
          }
          return `<span class="ae-sb-word ${idx < actInChunk ? 'spoken' : ''}">${esc(w.word)}</span>`;
        }).join('');
        html += `<div class="caption-zone"><div class="ae-slide-box">${wHtml}</div></div>`;
      } else {
        const wHtml = chunk.map((w, idx) => {
          if (idx === actInChunk) {
            return `<span class="ae-word active" style="transform:scale(${popSc}) rotate(${tilt}deg);">${esc(w.word)}</span>`;
          }
          return `<span class="ae-word ${idx > actInChunk ? 'future' : ''}">${esc(w.word)}</span>`;
        }).join('');
        html += `<div class="caption-zone"><div class="ae-pop-wrap">${wHtml}</div></div>`;
      }
    } else if (cap.style === 'duo' && words.length > 0) {
      let activeGlobal = 0;
      for (let i = words.length - 1; i >= 0; i--) { if (t >= words[i].start) { activeGlobal = i; break; } }
      const chunkIdx = Math.floor(activeGlobal / 5);
      const chunk = words.slice(chunkIdx * 5, (chunkIdx + 1) * 5);
      const kwLower = String(cap.keyword || '').toLowerCase();
      let serifIdx = chunk.findIndex(w => kwLower && w.word.toLowerCase().includes(kwLower));
      if (serifIdx < 0) serifIdx = chunk.length - 1;
      const topWords = chunk.filter((_, i) => i !== serifIdx);
      const keyPhrase = chunk[serifIdx] ? chunk[serifIdx].word : '';
      const pTop = chunk.map((w, i) => i !== serifIdx ? `<span class="duo-word" style="opacity:${t >= w.start ? 1 : 0.28};">${esc(w.word)}</span>` : '').join('');
      const kpStart = chunk[serifIdx] ? chunk[serifIdx].start : 0;
      const kOp = clamp01((t - kpStart) / 0.16).toFixed(2);
      keyParts.push(`duo:${chunkIdx}:${activeGlobal}:${kOp}`);
      html += `<div class="caption-zone"><div class="duo-wrap">
        ${topWords.length ? `<div class="duo-top">${pTop}</div>` : ''}
        <div class="duo-serif" style="opacity:${kOp};transform:translateY(${Math.round(12 * (1 - Number(kOp)))}px);">${esc(keyPhrase)}</div>
      </div></div>`;
    } else if (cap.style === 'stack' && words.length > 0) {
      let activeGlobal = 0;
      for (let i = words.length - 1; i >= 0; i--) { if (t >= words[i].start) { activeGlobal = i; break; } }
      const chunkIdx = Math.floor(activeGlobal / 4);
      const chunk = words.slice(chunkIdx * 4, (chunkIdx + 1) * 4);
      const kwLower = String(cap.keyword || '').toLowerCase();
      let heroIdx = chunk.findIndex(w => kwLower && w.word.toLowerCase().includes(kwLower));
      if (heroIdx < 0) heroIdx = Math.min(chunk.length - 1, 1);
      const smalls = chunk.filter((_, i) => i !== heroIdx).map(w => `<span style="opacity:${t >= w.start ? 1 : 0.45};margin:0 6px;">${esc(w.word)}</span>`).join('');
      const heroW = chunk[heroIdx] || chunk[0];
      const hP = clamp01((t - (heroW ? heroW.start : 0)) / 0.16);
      const hSc = (1.0 + 0.15 * springOvershoot(hP)).toFixed(3);
      keyParts.push(`stk:${chunkIdx}:${activeGlobal}:${hSc}`);
      html += `<div class="caption-zone"><div class="stack-wrap">
        ${smalls ? `<div class="stack-small">${smalls}</div>` : ''}
        <div class="stack-hero" style="transform:scale(${hSc});">${esc(heroW ? heroW.word : '')}</div>
      </div></div>`;
    } else if (cap.style === 'marker' && words.length > 0) {
      let activeGlobal = 0;
      for (let i = words.length - 1; i >= 0; i--) { if (t >= words[i].start) { activeGlobal = i; break; } }
      const chunkIdx = Math.floor(activeGlobal / 5);
      const chunk = words.slice(chunkIdx * 5, (chunkIdx + 1) * 5);
      const kwLower = String(cap.keyword || '').toLowerCase();
      let kwIdx = chunk.findIndex(w => kwLower && w.word.toLowerCase().includes(kwLower));
      if (kwIdx < 0) kwIdx = chunk.length - 1;
      const kwStart = chunk[kwIdx] ? chunk[kwIdx].start : 0;
      const sweepPct = Math.round(easeOutCubic(clamp01((t - kwStart) / 0.24)) * 100);
      keyParts.push(`mrk:${chunkIdx}:${activeGlobal}:${sweepPct}`);
      const wHtml = chunk.map((w, i) => {
        const op = t >= w.start ? 1 : 0.32;
        if (i === kwIdx) {
          return `<span class="marker-w marker-kw"><span class="marker-bg" style="width:${sweepPct}%;"></span>${esc(w.word)}</span>`;
        }
        return `<span class="marker-w" style="opacity:${op};">${esc(w.word)}</span>`;
      }).join('');
      html += `<div class="caption-zone"><div class="marker-wrap">${wHtml}</div></div>`;
    } else if (cap.style === 'live-word' && words.length > 0) {
      let activeGlobal = 0;
      for (let i = words.length - 1; i >= 0; i--) { if (t >= words[i].start) { activeGlobal = i; break; } }
      const chunkIdx = Math.floor(activeGlobal / 5);
      const chunk = words.slice(chunkIdx * 5, (chunkIdx + 1) * 5);
      const actInChunk = activeGlobal - chunkIdx * 5;
      keyParts.push(`lw:${chunkIdx}:${actInChunk}`);
      const wHtml = chunk.map((w, i) => {
        const cls = i === actInChunk ? 'lw-word active' : (i < actInChunk ? 'lw-word spoken' : 'lw-word');
        return `<span class="${cls}">${esc(w.word)}</span>`;
      }).join('');
      html += `<div class="caption-zone"><div class="liveword-wrap">${wHtml}</div></div>`;
    } else if (cap.style === 'kinetic' && words.length > 0) {
      let activeGlobal = 0;
      for (let i = words.length - 1; i >= 0; i--) { if (t >= words[i].start) { activeGlobal = i; break; } }
      const chunkIdx = Math.floor(activeGlobal / 3);
      const chunk = words.slice(chunkIdx * 3, (chunkIdx + 1) * 3);
      const actInChunk = activeGlobal - chunkIdx * 3;
      const wStart = words[activeGlobal] ? words[activeGlobal].start : 0;
      const popSc = (1.0 + 0.16 * springOvershoot(clamp01((t - wStart) / 0.14))).toFixed(2);
      const posShift = (chunkIdx % 2 === 0) ? 0 : -110;
      keyParts.push(`kin:${chunkIdx}:${actInChunk}:${popSc}`);
      const wHtml = chunk.map((w, i) => {
        const isHero = i === actInChunk;
        return `<span class="kin-w ${isHero ? 'hero' : ''}" style="${isHero ? `transform:scale(${popSc});` : 'opacity:0.86;'}">${esc(w.word)}</span>`;
      }).join('');
      html += `<div class="caption-zone" style="transform:translateY(${posShift}px);"><div class="kinetic-wrap">${wHtml}</div></div>`;
    } else if (cap.style === 'hormozi-pop' && words.length > 0) {
      let activeGlobal = 0;
      for (let i = words.length - 1; i >= 0; i--) {
        if (t >= words[i].start) { activeGlobal = i; break; }
      }
      const chunkSize = 3;
      const chunkIdx = Math.floor(activeGlobal / chunkSize);
      const chunk = words.slice(chunkIdx * chunkSize, (chunkIdx + 1) * chunkSize);
      const actInChunk = activeGlobal - chunkIdx * chunkSize;
      const wStart = words[activeGlobal].start || 0;
      const popSc = (1.0 + 0.16 * springOvershoot((t - wStart) / 0.15)).toFixed(2);
      const kwLower = String(cap.keyword || '').toLowerCase();
      keyParts.push(`horm:${chunkIdx}:${actInChunk}:${popSc}`);
      const wHtml = chunk.map((w, idx) => {
        const isAct = idx === actInChunk;
        const isAcc = kwLower && String(w.word).toLowerCase().includes(kwLower);
        const st = isAct ? `transform:scale(${popSc});` : '';
        return `<span class="h-word ${isAct ? 'active' : ''} ${isAcc ? 'is-accent' : ''}" style="${st}">${esc(w.word)}</span>`;
      }).join('');
      html += `<div class="caption-zone"><div class="hormozi-line">${wHtml}</div></div>`;
    } else if (cap.style === 'behind-subject') {
      const p = easeOutCubic(t / 0.25);
      const sc = (0.88 + 0.12 * p).toFixed(3);
      const op = p.toFixed(2);
      keyParts.push(`bs:${sc}`);
      html += `<div class="behind-subject-wrap" style="transform:scale(${sc});opacity:${op};">
        <div class="behind-subject-text">${highlightMarkup(cap.full_text || '', cap.keyword || '', 'behind-subject-kw')}</div>
      </div>`;
      if (cap.sub_line) {
        html += `<div class="caption-zone" style="opacity:${op};">
          <div class="slide-up-box"><div class="slide-up-text">${esc(cap.sub_line)}</div></div>
        </div>`;
      }
    } else if (cap.style === 'slide-up') {
      const phrases = cap.phrases || [{ start: 0, end: dur, text: cap.full_text || '' }];
      let ph = phrases[0];
      let phIdx = 0;
      for (let i = 0; i < phrases.length; i++) {
        if (t >= phrases[i].start) { ph = phrases[i]; phIdx = i; }
      }
      const p = easeOutCubic((t - ph.start) / 0.20);
      const ty = Math.round(44 * (1 - p));
      const op = p.toFixed(2);
      keyParts.push(`su:${phIdx}:${ty}`);
      html += `<div class="caption-zone" style="transform:translateY(${ty}px);opacity:${op};">
        <div class="slide-up-box">
          <div class="slide-up-text">${highlightMarkup(ph.text || '', cap.keyword || '', 'slide-up-kw')}</div>
        </div>
      </div>`;
    } else {
      // two-tier-lime
      const phrases = cap.phrases || [{ start: 0, end: dur, top_line: cap.top_line || '', keyword: cap.keyword || '' }];
      let ph = phrases[0];
      let phIdx = 0;
      for (let i = 0; i < phrases.length; i++) {
        if (t >= phrases[i].start) { ph = phrases[i]; phIdx = i; }
      }
      const p = clamp01((t - ph.start) / 0.20);
      const sc = springOvershoot(p).toFixed(2);
      const ty = Math.round(20 * (1 - easeOutCubic(p)));
      const onCreamClass = scene.on_cream ? 'on-cream' : '';
      keyParts.push(`ttl:${phIdx}:${sc}:${ty}`);
      html += `<div class="caption-zone" style="transform:translateY(${ty}px) scale(${sc});opacity:${easeOutCubic(p).toFixed(2)};">
        ${ph.top_line ? `<div class="cap-top-pill ${onCreamClass}">${esc(ph.top_line)}</div>` : ''}
        ${ph.keyword ? `<div class="cap-kw-lime">${esc(ph.keyword)}</div>` : ''}
      </div>`;
    }
  }

  stage.innerHTML = html;
  return keyParts.join('|');
};
</script>
</body>
</html>
"""


class ChromeOverlayRenderer:
    """Persistent thread-safe headless Chrome renderer using CDP anonymous pipes."""

    def __init__(self, width: int, height: int, work_dir: str) -> None:
        self.width = int(width)
        self.height = int(height)
        self.work_dir = work_dir
        self.chrome_bin = _find_chrome_bin()
        self.proc: Optional[subprocess.Popen] = None
        self.profile_dir: Optional[str] = None
        self.session_id: Optional[str] = None
        self.frame_id: Optional[str] = None
        self._msg_id = 0
        self._buf = bytearray()
        self._png_cache: Dict[str, bytes] = {}

    def __enter__(self) -> "ChromeOverlayRenderer":
        if not self.chrome_bin:
            return self
        self.profile_dir = tempfile.mkdtemp(prefix="chrome_cdp_", dir=self.work_dir)
        quoted_bin = self.chrome_bin.replace('"', '\\"')
        quoted_prof = self.profile_dir.replace('"', '\\"')
        extra_flags = (
            "--no-sandbox --disable-dev-shm-usage --renderer-process-limit=1 "
            "--disable-extensions --disable-background-networking --js-flags=--max-old-space-size=192 "
            if sys.platform.startswith("linux")
            else ""
        )
        sh_cmd = (
            f'exec "{quoted_bin}" --headless=new --disable-gpu --hide-scrollbars {extra_flags}'
            f'--remote-debugging-pipe --no-first-run --no-default-browser-check '
            f'--user-data-dir="{quoted_prof}" about:blank 3<&0 4>&1 1>/dev/null 2>/dev/null'
        )
        self.proc = subprocess.Popen(
            ["/bin/sh", "-c", sh_cmd],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        self._init_cdp()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self.proc is not None:
            try:
                if self.proc.stdin:
                    self.proc.stdin.close()
            except Exception:
                pass
            try:
                self.proc.terminate()
                self.proc.wait(timeout=3)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            self.proc = None
        if self.profile_dir:
            shutil.rmtree(self.profile_dir, ignore_errors=True)
            self.profile_dir = None

    @property
    def available(self) -> bool:
        return self.proc is not None and self.session_id is not None

    def _send(self, method: str, params: Optional[Dict[str, Any]] = None, session_id: Optional[str] = None) -> int:
        assert self.proc is not None and self.proc.stdin is not None
        self._msg_id += 1
        mid = self._msg_id
        msg: Dict[str, Any] = {"id": mid, "method": method, "params": params or {}}
        if session_id:
            msg["sessionId"] = session_id
        self.proc.stdin.write(json.dumps(msg).encode("utf-8") + b"\0")
        self.proc.stdin.flush()
        return mid

    def _recv_until(self, target_id: int) -> Dict[str, Any]:
        assert self.proc is not None and self.proc.stdout is not None
        fd = self.proc.stdout.fileno()
        while True:
            while b"\0" in self._buf:
                idx = self._buf.index(b"\0")
                raw = bytes(self._buf[:idx])
                del self._buf[: idx + 1]
                obj = json.loads(raw.decode("utf-8"))
                if obj.get("id") == target_id:
                    if "error" in obj:
                        raise RuntimeError(f"Chrome CDP error: {obj['error']}")
                    return obj
            chunk = os.read(fd, 65536)
            if not chunk:
                raise RuntimeError("Chrome CDP pipe closed unexpectedly")
            self._buf.extend(chunk)

    def _call(self, method: str, params: Optional[Dict[str, Any]] = None, session_id: Optional[str] = None) -> Dict[str, Any]:
        mid = self._send(method, params, session_id)
        return self._recv_until(mid)

    def _init_cdp(self) -> None:
        targets = self._call("Target.getTargets")["result"]["targetInfos"]
        page_target = next((t for t in targets if t.get("type") == "page"), None)
        if not page_target:
            tid = self._call("Target.createTarget", {"url": "about:blank"})["result"]["targetId"]
        else:
            tid = page_target["targetId"]
        self.frame_id = tid
        self.session_id = self._call(
            "Target.attachToTarget",
            {"targetId": tid, "flatten": True},
        )["result"]["sessionId"]

        self._call(
            "Emulation.setDeviceMetricsOverride",
            {"width": self.width, "height": self.height, "deviceScaleFactor": 1, "mobile": False},
            self.session_id,
        )
        self._call(
            "Emulation.setDefaultBackgroundColorOverride",
            {"color": {"r": 0, "g": 0, "b": 0, "a": 0}},
            self.session_id,
        )
        stage_html = _STUDIO_STAGE_V2_HTML.replace("__THEMES_JSON__", json.dumps(THEME_CONFIGS))
        self._call(
            "Page.setDocumentContent",
            {"frameId": self.frame_id, "html": stage_html},
            self.session_id,
        )

    def render_bg_png(self, bg_spec: Dict[str, Any], out_png: str) -> str:
        """Render a themed architectural grid PNG for motion_card backgrounds."""
        if not self.available:
            _write_fallback_png(out_png, self.width, self.height, bg_spec.get("bg_theme"))
            return out_png

        spec_json = json.dumps(bg_spec, ensure_ascii=False)
        self._call(
            "Runtime.evaluate",
            {
                "expression": f"window.renderBg({spec_json})",
                "awaitPromise": True,
                "returnByValue": True,
            },
            self.session_id,
        )
        shot = self._call(
            "Page.captureScreenshot",
            {"format": "png", "fromSurface": True, "optimizeForSpeed": True},
            self.session_id,
        )
        with open(out_png, "wb") as f:
            f.write(base64.b64decode(shot["result"]["data"]))
        return out_png

    def render_frame_at_time(self, t: float, dur: float, scene_payload_json: str) -> bytes:
        """Render animated overlay frame at timestamp t, caching identical visual states."""
        if not self.available:
            key = "fallback_transparent"
            if key not in self._png_cache:
                self._png_cache[key] = _build_fallback_png_bytes(self.width, self.height, None)
            return self._png_cache[key]

        eval_res = self._call(
            "Runtime.evaluate",
            {
                "expression": f"window.renderAtTime({t:.4f}, {dur:.4f}, {scene_payload_json})",
                "returnByValue": True,
            },
            self.session_id,
        )
        state_key = str(eval_res.get("result", {}).get("result", {}).get("value") or f"t_{t:.3f}")
        cached = self._png_cache.get(state_key)
        if cached is not None:
            return cached

        # Flush one animation frame before screenshot capture
        self._call(
            "Runtime.evaluate",
            {
                "expression": "new Promise(r => requestAnimationFrame(() => r(true)))",
                "awaitPromise": True,
                "returnByValue": True,
            },
            self.session_id,
        )
        shot = self._call(
            "Page.captureScreenshot",
            {"format": "png", "fromSurface": True, "optimizeForSpeed": True},
            self.session_id,
        )
        png_bytes = base64.b64decode(shot["result"]["data"])
        if len(self._png_cache) > 36:
            self._png_cache.clear()
        self._png_cache[state_key] = png_bytes
        return png_bytes

    def render_scene_frames_to_disk(self, dur: float, scene_payload_json: str, out_dir: str) -> List[str]:
        """Render deduplicated overlay PNGs for a whole scene to out_dir so Chrome can exit before FFmpeg runs."""
        os.makedirs(out_dir, exist_ok=True)
        n_ov_frames = max(1, int(math.ceil(dur * OVERLAY_FPS)))
        frame_paths: List[str] = []

        if not self.available:
            fb_path = os.path.join(out_dir, "fallback.png")
            with open(fb_path, "wb") as f:
                f.write(_build_fallback_png_bytes(self.width, self.height, None))
            return [fb_path] * n_ov_frames

        state_files: Dict[str, str] = {}
        uniq_idx = 0
        for k in range(n_ov_frames):
            t = min(dur - 0.001, k / float(OVERLAY_FPS))
            eval_res = self._call(
                "Runtime.evaluate",
                {
                    "expression": f"window.renderAtTime({t:.4f}, {dur:.4f}, {scene_payload_json})",
                    "returnByValue": True,
                },
                self.session_id,
            )
            state_key = str(eval_res.get("result", {}).get("result", {}).get("value") or f"t_{t:.3f}")
            existing = state_files.get(state_key)
            if existing is not None:
                frame_paths.append(existing)
                continue

            self._call(
                "Runtime.evaluate",
                {
                    "expression": "new Promise(r => requestAnimationFrame(() => r(true)))",
                    "awaitPromise": True,
                    "returnByValue": True,
                },
                self.session_id,
            )
            shot = self._call(
                "Page.captureScreenshot",
                {"format": "png", "fromSurface": True, "optimizeForSpeed": True},
                self.session_id,
            )
            uniq_idx += 1
            png_path = os.path.join(out_dir, f"u_{uniq_idx:04d}.png")
            with open(png_path, "wb") as f:
                f.write(base64.b64decode(shot["result"]["data"]))
            state_files[state_key] = png_path
            frame_paths.append(png_path)
        return frame_paths


def _build_fallback_png_bytes(width: int, height: int, bg_theme: Optional[str]) -> bytes:
    """Minimal pure-Python RGBA PNG generator used only if Chrome is unavailable."""
    if bg_theme == "cream":
        rgba = bytes((246, 244, 236, 255))
    elif bg_theme == "dark":
        rgba = bytes((13, 15, 18, 255))
    else:
        rgba = bytes((0, 0, 0, 0))

    row = b"\x00" + (rgba * width)
    compressed = zlib.compress(row * height, level=1)

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", compressed) + chunk(b"IEND", b"")


def _write_fallback_png(out_png: str, width: int, height: int, bg_theme: Optional[str]) -> None:
    with open(out_png, "wb") as f:
        f.write(_build_fallback_png_bytes(width, height, bg_theme))


# ---------------------------------------------------------------------------
# Scene Data & Timing Builders
# ---------------------------------------------------------------------------

def _pick_motion_bg_theme(scene: Dict[str, Any], brief: Dict[str, Any], theme_key: str, scene_idx: int) -> str:
    """Choose 'cream' or 'dark' architectural grid backdrop for motion_card scenes."""
    skill_id = str((brief or {}).get("skill_id") or scene.get("skill_id") or "").strip().lower()
    card_type = str(scene.get("card_type") or "title_card").lower()
    if theme_key == "editorial-cream" or card_type in ("paper_board", "collage_assemble") or skill_id in ("vox_collage", "papercut_shorts", "chatcut_whiteboard", "gbro_collage"):
        return "cream"
    vibe = str(brief.get("vibe") or "").lower()
    if card_type == "big_emoji" and theme_key in ("creator-lime", "luxury-noir"):
        return "cream"
    if card_type == "kinetic_quote" and theme_key == "creator-lime":
        return "cream"
    if card_type == "checklist" and theme_key == "creator-lime":
        return "cream" if ("calm" in vibe or "premium" in vibe or scene_idx % 2 == 1) else "dark"
    return "dark"


def _extract_scene_words(
    scene: Dict[str, Any],
    scene_start: float,
    scene_end: float,
    global_word_timestamps: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Return scene-relative word timing dicts [{'word', 'start', 'end'}]."""
    dur = max(0.1, scene_end - scene_start)
    sid = scene.get("id")

    matched: List[Dict[str, Any]] = []
    scene_caps = scene.get("captions") if isinstance(scene.get("captions"), dict) else {}
    scene_word_ts = (
        scene.get("word_timestamps")
        if isinstance(scene.get("word_timestamps"), list) and scene.get("word_timestamps")
        else scene_caps.get("word_timestamps")
    )
    if isinstance(scene_word_ts, list) and scene_word_ts:
        for item in scene_word_ts:
            w = str(item.get("word") if item.get("word") is not None else item.get("text") or "").strip()
            if not w:
                continue
            st = max(0.0, min(dur, float(item.get("start") or 0.0)))
            en = max(st + 0.05, min(dur, float(item.get("end") or (st + 0.25))))
            matched.append({"word": w, "start": st, "end": en})
    elif global_word_timestamps:
        by_sid = [
            item for item in global_word_timestamps
            if sid is not None and item.get("scene_id") == sid
        ]
        source_list = by_sid if by_sid else [
            item for item in global_word_timestamps
            if float(item.get("end", 0.0)) > scene_start + 0.01
            and float(item.get("start", 0.0)) < scene_end - 0.01
        ]
        for item in source_list:
            w = str(item.get("word") if item.get("word") is not None else item.get("text") or "").strip()
            if not w:
                continue
            st = max(0.0, min(dur - 0.05, float(item.get("start", scene_start)) - scene_start))
            en = max(st + 0.06, min(dur, float(item.get("end", scene_start + 0.3)) - scene_start))
            matched.append({"word": w, "start": st, "end": en})

    if matched:
        return matched

    raw_text = str(scene.get("voiceover_text") or scene.get("on_screen_text") or "").strip()
    words = [w for w in raw_text.split() if w]
    if not words:
        return []
    weights = [max(len(re.sub(r"\W", "", w)), 2) for w in words]
    total_w = float(sum(weights))
    usable = max(0.2, dur - 0.12)
    cur = 0.04
    out: List[Dict[str, Any]] = []
    for w, wt in zip(words, weights):
        span = usable * (wt / total_w)
        out.append({"word": w, "start": round(cur, 3), "end": round(min(dur, cur + span), 3)})
        cur += span
    return out


def _split_two_tier(text: str, keyword: str) -> Tuple[str, str]:
    """Split scene caption into (top_line, bottom_keyword) cleanly."""
    clean_text = re.sub(r"\s+", " ", str(text or "")).strip()
    clean_kw = re.sub(r"\s+", " ", str(keyword or "")).strip()

    if not clean_text and not clean_kw:
        return "", ""
    if not clean_text:
        return "", clean_kw
    if not clean_kw:
        words = clean_text.split()
        if len(words) == 1:
            return "", words[0]
        if len(words) <= 3:
            return " ".join(words[:-1]), words[-1]
        return " ".join(words[:-2]), " ".join(words[-2:])

    pattern = re.compile(re.escape(clean_kw), re.IGNORECASE)
    m = pattern.search(clean_text)
    if m:
        punct = " -,:;.!?\"'"
        before = clean_text[: m.start()].strip(punct)
        after = clean_text[m.end() :].strip(punct)
        trailing = clean_text[m.end() :].strip()
        kw_out = clean_kw + trailing if (trailing in ("!", ".", "?") and not after) else clean_kw
        if before and not after:
            return before, kw_out
        if after and not before:
            return after, kw_out
        if before and after:
            return f"{before} {after}".strip(), kw_out
        return "", kw_out

    return clean_text, clean_kw


def _build_card_spec(scene: Dict[str, Any], bg_theme: Optional[str]) -> Optional[Dict[str, Any]]:
    """Normalize any of the 8 V2 motion card types into a clean renderable payload."""
    card_type = str(scene.get("card_type") or "none").strip().lower()
    if card_type == "none":
        return None

    data = scene.get("card_data") if isinstance(scene.get("card_data"), dict) else {}
    on_screen = str(scene.get("on_screen_text") or "").strip()
    keyword = str(scene.get("keyword_highlight") or "").strip()
    role = str(scene.get("beat_role") or "value").upper()

    if card_type == "big_emoji":
        return {
            "type": "big_emoji",
            "emoji": str(data.get("emoji") or "🚀"),
            "title": str(data.get("title") or on_screen or "Key Takeaway"),
            "subtitle": str(data.get("subtitle") or keyword or ""),
        }
    if card_type == "checklist":
        raw_items = data.get("items") if isinstance(data.get("items"), list) else []
        items = [str(x).strip() for x in raw_items if str(x).strip()][:5]
        if not items:
            items = [on_screen or "Hook in <3s", "Kinetic captions", "Loudness -14 LUFS"]
        return {
            "type": "checklist",
            "tag": str(data.get("tag") or role),
            "title": str(data.get("title") or on_screen or "Creator Checklist"),
            "items": items,
            "light": (bg_theme == "cream"),
        }
    if card_type == "stat_counter":
        raw_val = data.get("value") if data.get("value") is not None else data.get("number", "3.2x")
        return {
            "type": "stat_counter",
            "tag": str(data.get("tag") or role),
            "value": str(raw_val),
            "label": str(data.get("label") or on_screen or "Higher Retention"),
        }
    if card_type == "progress_ring":
        raw_pct = data.get("percent", data.get("value", 85))
        m = re.search(r"(\d+(?:\.\d+)?)", str(raw_pct))
        pct = max(0, min(100, int(round(float(m.group(1)))))) if m else 85
        return {
            "type": "progress_ring",
            "tag": str(data.get("tag") or role),
            "percent": pct,
            "label": str(data.get("label") or data.get("title") or on_screen or "Retention Score"),
            "subtitle": str(data.get("subtitle") or keyword or ""),
            "light": (bg_theme == "cream"),
        }
    if card_type == "split_compare":
        return {
            "type": "split_compare",
            "title": str(data.get("title") or on_screen or "Before vs After"),
            "before_label": str(data.get("before_label") or data.get("before_title") or "BEFORE"),
            "before_text": str(data.get("before_text") or data.get("before") or "Slow cuts & no captions"),
            "after_label": str(data.get("after_label") or data.get("after_title") or "AFTER"),
            "after_text": str(data.get("after_text") or data.get("after") or "Hook <3s + kinetic graphics"),
        }
    if card_type == "kinetic_quote":
        return {
            "type": "kinetic_quote",
            "quote": str(data.get("quote") or data.get("text") or on_screen or "Clarity beats complexity."),
            "author": str(data.get("author") or data.get("attribution") or "Creator OS"),
            "highlight": str(data.get("highlight") or keyword or ""),
        }
    if card_type == "browser_mockup":
        raw_bullets = data.get("bullets") or data.get("items") or []
        bullets = [str(b).strip() for b in raw_bullets if str(b).strip()][:4]
        if not bullets:
            bullets = ["1. Brief -> Script", "2. Motion Cards + Captions", "3. Master MP4 Export"]
        return {
            "type": "browser_mockup",
            "url": str(data.get("url") or "studio.local/workflow"),
            "title": str(data.get("title") or on_screen or "Brief -> Render"),
            "bullets": bullets,
        }
    if card_type == "diagram_flow":
        raw_nodes = data.get("nodes") or data.get("items") or data.get("bullets") or []
        nodes = [str(n).strip() for n in raw_nodes if str(n).strip()][:4]
        if not nodes:
            nodes = ["Trigger", "Process", "Output"]
        return {
            "type": "diagram_flow",
            "title": str(data.get("title") or on_screen or "Workflow Diagram"),
            "nodes": nodes,
            "highlight": str(data.get("highlight") or keyword or ""),
        }
    if card_type == "wrapped_card":
        return {
            "type": "wrapped_card",
            "badge": str(data.get("badge") or data.get("tag") or "TOP RESULT"),
            "metric": str(data.get("metric") or data.get("value") or "3.4x"),
            "headline": str(data.get("headline") or data.get("title") or on_screen or "Creator Milestone"),
            "subtext": str(data.get("subtext") or data.get("subtitle") or keyword or ""),
        }
    if card_type == "collage_assemble":
        raw_elems = data.get("elements") or data.get("items") or data.get("bullets") or []
        elements = [str(e).strip() for e in raw_elems if str(e).strip()][:4]
        if not elements:
            elements = ["Core Idea", "Visual Proof", "Takeaway"]
        return {
            "type": "collage_assemble",
            "title": str(data.get("title") or on_screen or "Collage Breakdown"),
            "accent_color": str(data.get("accent_color") or "#7A6BFF"),
            "elements": elements,
        }
    if card_type == "paper_board":
        raw_bullets = data.get("bullets") or data.get("items") or []
        bullets = [str(b).strip() for b in raw_bullets if str(b).strip()][:4]
        if not bullets:
            bullets = [str(data.get("subtitle") or keyword or "Visual Breakdown")]
        return {
            "type": "paper_board",
            "tag": str(data.get("tag") or role),
            "stamp": str(data.get("stamp") or data.get("kicker") or "VOX EDIT"),
            "title": str(data.get("title") or on_screen or "Key Insight"),
            "highlight": str(data.get("highlight") or keyword or ""),
            "bullets": bullets,
        }
    if card_type == "comment_pop":
        return {
            "type": "comment_pop",
            "handle": str(data.get("handle") or "@creator_feedback"),
            "comment": str(data.get("comment") or on_screen or "Game changer for our Reels!"),
        }
    if card_type == "notification_drop":
        return {
            "type": "notification_drop",
            "app": str(data.get("app") or "BrandPilot Alert"),
            "title": str(data.get("title") or on_screen or "Milestone Reached"),
            "subtitle": str(data.get("subtitle") or keyword or ""),
        }
    if card_type == "type_box":
        return {
            "type": "type_box",
            "tag": str(data.get("tag") or "PROMPT"),
            "prompt": str(data.get("prompt") or on_screen or "Create viral Hinglish reel"),
        }
    if card_type == "graph_draw":
        return {
            "type": "graph_draw",
            "title": str(data.get("title") or on_screen or "Retention Growth"),
            "metric": str(data.get("metric") or "+3.2x"),
        }
    if card_type == "depth_text":
        return {
            "type": "depth_text",
            "headline": str(data.get("headline") or on_screen or keyword or "TRUTH TRIGGERS"),
            "lead": str(data.get("lead") or ""),
        }
    if card_type == "around_words":
        raw_w = data.get("words") if isinstance(data.get("words"), list) else []
        words = [str(w).strip() for w in raw_w if str(w).strip()][:5]
        if not words:
            words = [w for w in (on_screen or "Hook Script Edit").split() if w][:4]
        return {"type": "around_words", "words": words}
    if card_type == "character_host":
        ref_ent = str(scene.get("reference_entity") or "").strip()
        return {
            "type": "character_host",
            "mood": str(data.get("mood") or "excited"),
            "line": str(data.get("line") or on_screen or str(scene.get("voiceover_text") or "")[:64] or "Live 2026 Breakdown"),
            "badge": str(data.get("badge") or (f"HOST · {ref_ent}" if ref_ent else "AI HOST · LIVE")),
            "highlight": str(data.get("highlight") or ref_ent or keyword or ""),
        }
    return {
        "type": "title_card",
        "tag": str(data.get("tag") or data.get("kicker") or role),
        "title": str(data.get("title") or on_screen or "Creator Studio"),
        "subtitle": str(data.get("subtitle") or keyword or ""),
    }


def _build_caption_spec(
    scene: Dict[str, Any],
    dur: float,
    text_anim: str,
    captions_enabled: bool,
    scene_start: float,
    global_word_timestamps: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Build deterministic time-driven caption payload for window.renderAtTime."""
    if not captions_enabled:
        return None

    on_screen = str(scene.get("on_screen_text") or "").strip()
    keyword = str(scene.get("keyword_highlight") or "").strip()
    voiceover = str(scene.get("voiceover_text") or "").strip()
    card_type = str(scene.get("card_type") or "none").strip().lower()
    card_data = scene.get("card_data") if isinstance(scene.get("card_data"), dict) else {}
    card_title = str(card_data.get("title") or card_data.get("quote") or "").strip()
    words_timed = _extract_scene_words(scene, scene_start, scene_start + dur, global_word_timestamps)

    if card_type != "none" and text_anim == "behind-subject":
        text_anim = "two-tier-lime"

    if card_type in ("title_card", "big_emoji", "kinetic_quote") and card_title and on_screen.lower() == card_title.lower():
        if voiceover and voiceover.lower() != card_title.lower():
            on_screen = ""
        elif text_anim not in ("hormozi-pop", "word-karaoke", "ae-pop-bounce", "ae-typewriter-glow", "ae-slide-box"):
            return None

    if not on_screen and not keyword and not voiceover and not words_timed:
        return None

    if text_anim in ("word-karaoke", "hormozi-pop", "ae-pop-bounce", "ae-typewriter-glow", "ae-slide-box", "duo", "kinetic", "live-word", "marker", "stack"):
        if not words_timed:
            words_timed = [{"word": w, "start": 0.0, "end": dur} for w in (on_screen or keyword).split()]
        if not words_timed:
            return None
        return {
            "style": text_anim,
            "words": words_timed,
            "keyword": keyword,
        }

    if text_anim == "behind-subject":
        hero = on_screen or keyword or " ".join(w["word"] for w in words_timed[:4])
        sub = voiceover if (voiceover and voiceover.lower() != hero.lower() and len(voiceover) <= 72) else ""
        return {
            "style": "behind-subject",
            "full_text": hero,
            "keyword": keyword,
            "sub_line": sub,
        }

    if text_anim == "slide-up":
        phrases: List[Dict[str, Any]] = []
        if words_timed and (not on_screen or len(on_screen.split()) > 6):
            for i in range(0, len(words_timed), 6):
                grp = words_timed[i : i + 6]
                t0 = grp[0]["start"] if i > 0 else 0.0
                t1 = words_timed[i + 6]["start"] if (i + 6 < len(words_timed)) else dur
                phrases.append({"start": round(t0, 3), "end": round(t1, 3), "text": " ".join(x["word"] for x in grp)})
        else:
            phrases.append({"start": 0.0, "end": dur, "text": on_screen or voiceover or keyword})
        return {
            "style": "slide-up",
            "phrases": phrases,
            "keyword": keyword,
        }

    # Default: two-tier-lime
    if on_screen and len(on_screen.split()) <= 7:
        top_line, kw = _split_two_tier(on_screen, keyword)
        return {
            "style": "two-tier-lime",
            "phrases": [{"start": 0.0, "end": dur, "top_line": top_line, "keyword": kw}],
        }

    phrases_ttl: List[Dict[str, Any]] = []
    if words_timed:
        for i in range(0, len(words_timed), 4):
            grp = words_timed[i : i + 4]
            t0 = grp[0]["start"] if i > 0 else 0.0
            t1 = words_timed[i + 4]["start"] if (i + 4 < len(words_timed)) else dur
            p_text = " ".join(x["word"] for x in grp)
            kw_ph = keyword if (keyword and keyword.lower() in p_text.lower()) else ""
            tl, kw_out = _split_two_tier(p_text, kw_ph)
            phrases_ttl.append({"start": round(t0, 3), "end": round(t1, 3), "top_line": tl, "keyword": kw_out})
    else:
        tl, kw_out = _split_two_tier(on_screen or voiceover, keyword)
        phrases_ttl.append({"start": 0.0, "end": dur, "top_line": tl, "keyword": kw_out})

    return {
        "style": "two-tier-lime",
        "phrases": phrases_ttl,
    }


# ---------------------------------------------------------------------------
# Scene Base Video Prep + Streaming Overlay Compositing
# ---------------------------------------------------------------------------

def _build_beat_zoom_expr(
    base_zoom: float,
    pulse_amp: float,
    local_beats: List[float],
    fps: int,
    ramp_zoom: float = 0.0,
    total_frames: int = 90,
) -> str:
    """Build an FFmpeg zoompan z expression with optional music beat-hit micro-pulses."""
    parts = [f"{base_zoom:.3f}"]
    if ramp_zoom > 0.0:
        parts.append(f"{ramp_zoom:.3f}*min(on/{max(total_frames - 1, 1)},1)")
    for bt in local_beats[:6]:
        parts.append(f"{pulse_amp:.3f}*max(0,1-abs(on/{fps}-{bt:.3f})*9)")
    return "+".join(parts)


def _render_motion_card_base(
    bg_png: str,
    out_mp4: str,
    dur: float,
    width: int,
    height: int,
    fps: int,
    motion: str,
    accent_hex: str,
    local_beats: List[float],
) -> None:
    """Turn a themed architectural grid PNG into a 30fps subtly breathing studio backdrop."""
    low_mem = sys.platform.startswith("linux") or bool(os.environ.get("LOW_MEM_FFMPEG"))
    if low_mem:
        in_args = ["-loop", "1", "-framerate", str(fps), "-t", f"{dur:.4f}", "-i", bg_png]
        vf = (
            f"scale={width}:{height}:flags=bilinear,"
            f"drawbox=x=0:y='ih*(0.15+0.68*abs(sin(t*0.65)))':w=iw:h=3:color={accent_hex}@0.16:t=fill,"
            f"scale=out_range=tv,setsar=1,format=yuv420p"
        )
    else:
        zw = _even(width * 2.0, width)
        zh = _even(height * 2.0, height)
        frames = max(1, int(round(dur * fps)))
        if local_beats or motion == "punch-in":
            base_z = 1.04 if motion == "punch-in" else 1.00
            z_expr = _build_beat_zoom_expr(base_z, 0.028, local_beats, fps, ramp_zoom=0.04, total_frames=frames)
        else:
            z_expr = f"1+0.05*min(on/{max(frames - 1, 1)},1)"

        in_args = ["-i", bg_png]
        vf = (
            f"scale={zw}:{zh}:flags=bilinear,"
            f"zoompan=z='{z_expr}':"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d={frames}:s={width}x{height}:fps={fps},"
            f"drawbox=x=0:y='ih*(0.15+0.68*abs(sin(t*0.65)))':w=iw:h=3:color={accent_hex}@0.16:t=fill,"
            f"scale=out_range=tv,setsar=1,trim=duration={dur:.4f},setpts=PTS-STARTPTS,format=yuv420p"
        )
    cmd = [
        FFMPEG_BIN, "-y",
        "-threads", FFMPEG_THREADS, "-filter_threads", "1",
        *in_args,
        "-vf", vf,
        "-c:v", "libx264", "-preset", "ultrafast", "-threads", FFMPEG_THREADS, "-crf", "21", "-pix_fmt", "yuv420p", "-color_range", "tv",
        out_mp4,
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)


def _render_scene_streaming(
    scene: Dict[str, Any],
    scene_idx: int,
    dur: float,
    width: int,
    height: int,
    fps: int,
    raw_footage: Optional[str],
    bg_png: Optional[str],
    accent_hex: str,
    local_beats: List[float],
    renderer: Optional[ChromeOverlayRenderer],
    scene_payload: Dict[str, Any],
    scene_work_dir: str,
    out_mp4: str,
    pre_rendered_frames: Optional[List[str]] = None,
    scene_start: float = 0.0,
    total_dur: float = 0.0,
    progress_bar: bool = False,
) -> None:
    """Prepare 30fps base footage and pipe 15fps animated Chrome RGBA frames into FFmpeg overlay."""
    asset_type = str(scene.get("asset_type") or "stock_video").strip().lower()
    motion = str(scene.get("motion") or "static").strip().lower()
    frames = max(1, int(round(dur * fps)))

    clip_path = _resolve_repo_path(scene.get("clip"))
    if not clip_path and asset_type == "user_clip":
        clip_path = _resolve_repo_path(raw_footage)
    image_path = _resolve_repo_path(scene.get("image"))
    if clip_path and clip_path.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif")):
        image_path = clip_path
        clip_path = None

    base_input_args: List[str] = []
    base_vf = ""

    grade = scene_payload.get("color_grade") if isinstance(scene_payload.get("color_grade"), dict) else None
    skill_id = str(scene_payload.get("skill_id") or "").strip().lower()
    if grade and asset_type != "motion_card":
        c_val = max(0.85, min(1.35, float(grade.get("contrast") or 1.08)))
        s_val = max(0.70, min(1.45, float(grade.get("saturation") or 1.12)))
        b_val = max(-0.18, min(0.18, float(grade.get("brightness") or -0.01)))
        grade_eq = f"eq=contrast={c_val:.2f}:saturation={s_val:.2f}:brightness={b_val:.3f}:gamma=0.97"
    elif skill_id in ("eclipse", "chatcut_short_film"):
        grade_eq = "eq=contrast=1.14:saturation=0.92:brightness=-0.03:gamma=0.95"
    elif skill_id == "chatcut_acid_motion":
        grade_eq = "eq=contrast=1.15:saturation=1.22:brightness=-0.01:gamma=0.96"
    elif skill_id == "retro":
        grade_eq = "eq=contrast=1.06:saturation=0.88:brightness=0.01:gamma=1.02"
    else:
        grade_eq = "eq=contrast=1.08:saturation=1.12:gamma=0.97"

    low_mem = sys.platform.startswith("linux") or bool(os.environ.get("LOW_MEM_FFMPEG"))
    zw = _even(width * (1.25 if low_mem else 2.0), width)
    zh = _even(height * (1.25 if low_mem else 2.0), height)
    scale_flags = "bilinear" if low_mem else "lanczos"

    retro_grain = ",noise=alls=7:allf=t+u" if (not low_mem and skill_id == "retro" and asset_type != "motion_card") else ""
    beat_role = str(scene.get("beat_role") or "value").strip().lower()
    cut_flash = (
        ",eq=brightness='0.12*max(0,1-t/0.12)':eval=frame"
        if (asset_type != "motion_card" and (motion == "punch-in" or beat_role in ("hook", "proof")))
        else ""
    )
    film_curves = "" if low_mem else ",curves=all='0/0 0.25/0.22 0.78/0.82 1/0.97'"
    sharp_fx = "" if low_mem else ",unsharp=5:5:0.48:5:5:0.0"
    blur_fx = "boxblur=4:1" if low_mem else "gblur=sigma=6:steps=1"
    card_bg_fx = (
        f",{blur_fx},eq=brightness=-0.14:contrast=1.10:saturation=0.92,vignette=angle=PI/4.2"
        if asset_type == "motion_card"
        else f",{grade_eq}{film_curves}{cut_flash}{retro_grain}{sharp_fx},vignette=angle=PI/4.6"
    )

    temp_base_mp4: Optional[str] = None
    if (asset_type == "motion_card" and not clip_path and not image_path) or (not clip_path and not image_path):
        assert bg_png is not None
        base_mp4 = os.path.join(scene_work_dir, f"base_{scene_idx}.mp4")
        temp_base_mp4 = base_mp4
        _render_motion_card_base(bg_png, base_mp4, dur, width, height, fps, motion, accent_hex, local_beats)
        base_input_args = ["-i", base_mp4]
        base_vf = f"[0:v]fps={fps},setsar=1,format=yuv420p[base]"
    elif clip_path:
        clip_info = _probe_media(clip_path)
        src_start = max(0.0, float(scene.get("source_start") or 0.0))
        clip_dur = clip_info["duration"]
        if clip_dur > 0 and src_start >= clip_dur - 0.1:
            src_start = 0.0

        remaining = max(0.0, clip_dur - src_start) if clip_dur > 0 else dur
        if clip_dur > 0 and remaining + 0.05 < dur:
            base_input_args = ["-stream_loop", "-1", "-an", "-i", clip_path]
        else:
            if src_start > 0.02:
                base_input_args = ["-ss", f"{src_start:.3f}", "-t", f"{dur + 0.25:.3f}", "-an", "-i", clip_path]
            else:
                base_input_args = ["-t", f"{dur + 0.25:.3f}", "-an", "-i", clip_path]

        if low_mem:
            if motion == "punch-in":
                base_vf = (
                    f"[0:v]fps={fps},scale={zw}:{zh}:force_original_aspect_ratio=increase:flags=bilinear,"
                    f"crop={width}:{height}{card_bg_fx},"
                    f"scale=out_range=tv,setsar=1,trim=duration={dur:.4f},setpts=PTS-STARTPTS,format=yuv420p[base]"
                )
            else:
                base_vf = (
                    f"[0:v]fps={fps},scale={width}:{height}:force_original_aspect_ratio=increase:flags=bilinear,"
                    f"crop={width}:{height}{card_bg_fx},"
                    f"scale=out_range=tv,setsar=1,trim=duration={dur:.4f},setpts=PTS-STARTPTS,format=yuv420p[base]"
                )
        elif motion == "punch-in":
            # Crisp 0.20s impact whip snap-zoom (1.30 -> 1.18 settle) for talking-head / hook / proof cuts
            z_expr = _build_beat_zoom_expr(1.18, 0.032, local_beats, fps) + f"+0.12*max(0,1-on/{max(int(round(0.20 * fps)), 1)})"
            base_vf = (
                f"[0:v]fps={fps},scale={zw}:{zh}:force_original_aspect_ratio=increase:flags={scale_flags},"
                f"crop={zw}:{zh},"
                f"zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                f"d=1:s={width}x{height}:fps={fps}{card_bg_fx},"
                f"scale=out_range=tv,setsar=1,trim=duration={dur:.4f},setpts=PTS-STARTPTS,format=yuv420p[base]"
            )
        elif motion == "static":
            if skill_id == "onetake_continuity":
                # Seamless continuous motif slow dolly push
                z_expr = _build_beat_zoom_expr(1.00, 0.020, local_beats, fps, ramp_zoom=0.07, total_frames=frames)
                base_vf = (
                    f"[0:v]fps={fps},scale={zw}:{zh}:force_original_aspect_ratio=increase:flags={scale_flags},"
                    f"crop={zw}:{zh},"
                    f"zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                    f"d=1:s={width}x{height}:fps={fps}{card_bg_fx},"
                    f"scale=out_range=tv,setsar=1,trim=duration={dur:.4f},setpts=PTS-STARTPTS,format=yuv420p[base]"
                )
            elif local_beats:
                z_expr = _build_beat_zoom_expr(1.00, 0.025, local_beats, fps)
                base_vf = (
                    f"[0:v]fps={fps},scale={zw}:{zh}:force_original_aspect_ratio=increase:flags={scale_flags},"
                    f"crop={zw}:{zh},"
                    f"zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                    f"d=1:s={width}x{height}:fps={fps}{card_bg_fx},"
                    f"scale=out_range=tv,setsar=1,trim=duration={dur:.4f},setpts=PTS-STARTPTS,format=yuv420p[base]"
                )
            else:
                base_vf = (
                    f"[0:v]fps={fps},scale={width}:{height}:force_original_aspect_ratio=increase:flags={scale_flags},"
                    f"crop={width}:{height}{card_bg_fx},"
                    f"scale=out_range=tv,setsar=1,trim=duration={dur:.4f},setpts=PTS-STARTPTS,format=yuv420p[base]"
                )
        else:
            # Smooth Cinema Dolly Push + subtle gimbal handheld float on slow-zoom-in
            z_expr = _build_beat_zoom_expr(1.00, 0.028, local_beats, fps, ramp_zoom=0.11, total_frames=frames)
            base_vf = (
                f"[0:v]fps={fps},scale={zw}:{zh}:force_original_aspect_ratio=increase:flags={scale_flags},"
                f"crop={zw}:{zh},"
                f"zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)+3.5*sin(on*0.04)':y='ih/2-(ih/zoom/2)+2.0*cos(on*0.035)':"
                f"d=1:s={width}x{height}:fps={fps}{card_bg_fx},"
                f"scale=out_range=tv,setsar=1,trim=duration={dur:.4f},setpts=PTS-STARTPTS,format=yuv420p[base]"
            )
    else:
        assert image_path is not None
        base_input_args = ["-i", image_path]
        if low_mem:
            base_input_args = ["-loop", "1", "-framerate", str(fps), "-t", f"{dur:.4f}", "-i", image_path]
            if motion == "punch-in":
                base_vf = (
                    f"[0:v]scale={zw}:{zh}:force_original_aspect_ratio=increase:flags=bilinear,"
                    f"crop={width}:{height}{card_bg_fx},"
                    f"scale=out_range=tv,setsar=1,format=yuv420p[base]"
                )
            else:
                base_vf = (
                    f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase:flags=bilinear,"
                    f"crop={width}:{height}{card_bg_fx},"
                    f"scale=out_range=tv,setsar=1,format=yuv420p[base]"
                )
        elif motion == "punch-in":
            z_expr = _build_beat_zoom_expr(1.18, 0.030, local_beats, fps) + f"+0.10*max(0,1-on/{max(int(round(0.22 * fps)), 1)})"
            base_vf = (
                f"[0:v]scale={zw}:{zh}:force_original_aspect_ratio=increase:flags={scale_flags},crop={zw}:{zh},"
                f"zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                f"d={frames}:s={width}x{height}:fps={fps}{card_bg_fx},"
                f"scale=out_range=tv,setsar=1,trim=duration={dur:.4f},setpts=PTS-STARTPTS,format=yuv420p[base]"
            )
        elif motion == "static" and not local_beats:
            base_input_args = ["-loop", "1", "-framerate", str(fps), "-t", f"{dur:.4f}", "-i", image_path]
            base_vf = (
                f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase:flags={scale_flags},crop={width}:{height}{card_bg_fx},"
                f"scale=out_range=tv,setsar=1,format=yuv420p[base]"
            )
        else:
            z_expr = _build_beat_zoom_expr(1.00, 0.025, local_beats, fps, ramp_zoom=0.09, total_frames=frames)
            base_vf = (
                f"[0:v]scale={zw}:{zh}:force_original_aspect_ratio=increase:flags={scale_flags},crop={zw}:{zh},"
                f"zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                f"d={frames}:s={width}x{height}:fps={fps}{card_bg_fx},"
                f"scale=out_range=tv,setsar=1,trim=duration={dur:.4f},setpts=PTS-STARTPTS,format=yuv420p[base]"
            )

    post_fx_parts: List[str] = []
    if low_mem and total_dur > 0:
        if scene_idx > 0 and _resolve_xfade_name(str(scene.get("transition") or "cut"), scene_idx) != "cut":
            post_fx_parts.append("fade=t=in:st=0:d=0.12")
        if progress_bar:
            post_fx_parts.append("drawbox=x=0:y=ih-12:w=iw:h=12:color=0x000000@0.38:t=fill")
            post_fx_parts.append(
                f"drawbox=x=0:y=ih-12:w='iw*min((t+{scene_start:.4f})/{total_dur:.4f},1)':h=12:color={accent_hex}@0.98:t=fill"
            )
    post_fx = ("," + ",".join(post_fx_parts)) if post_fx_parts else ""

    filter_complex = (
        f"{base_vf};"
        f"[1:v]fps={fps},format=rgba,trim=duration={dur:.4f},setpts=PTS-STARTPTS[ov];"
        f"[base][ov]overlay=0:0:eof_action=pass:shortest=0,fps={fps},scale=out_range=tv,setsar=1,"
        f"trim=duration={dur:.4f},setpts=PTS-STARTPTS{post_fx},settb=1/{fps},format=yuv420p[vout]"
    )

    err_log_path = os.path.join(scene_work_dir, f"ffmpeg_s{scene_idx}.log")
    cmd = [
        FFMPEG_BIN, "-y",
        "-threads", FFMPEG_THREADS, "-filter_complex_threads", "1",
        *base_input_args,
        "-f", "image2pipe", "-vcodec", "png", "-framerate", str(OVERLAY_FPS), "-i", "-",
        "-filter_complex", filter_complex,
        "-map", "[vout]",
        "-c:v", "libx264", "-preset", "ultrafast", "-threads", FFMPEG_THREADS, "-crf", "20",
        "-r", str(fps), "-g", str(fps), "-video_track_timescale", "90000",
        "-pix_fmt", "yuv420p", "-color_range", "tv",
        "-t", f"{dur:.4f}",
        out_mp4,
    ]

    scene_payload_json = json.dumps(scene_payload, ensure_ascii=False)
    n_ov_frames = max(1, int(math.ceil(dur * OVERLAY_FPS)))

    with open(err_log_path, "wb") as err_f:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=err_f)
        try:
            assert proc.stdin is not None
            if pre_rendered_frames:
                last_p: Optional[str] = None
                last_b: bytes = b""
                for p in pre_rendered_frames:
                    if p != last_p:
                        with open(p, "rb") as pf:
                            last_b = pf.read()
                        last_p = p
                    proc.stdin.write(last_b)
            else:
                assert renderer is not None
                for k in range(n_ov_frames):
                    t = min(dur - 0.001, k / float(OVERLAY_FPS))
                    png_bytes = renderer.render_frame_at_time(t, dur, scene_payload_json)
                    proc.stdin.write(png_bytes)
            proc.stdin.close()
        except BrokenPipeError:
            pass
        rc = proc.wait()

    if temp_base_mp4 and os.path.exists(temp_base_mp4):
        try:
            os.remove(temp_base_mp4)
        except OSError:
            pass

    if rc != 0:
        err_tail = ""
        try:
            with open(err_log_path, "r", encoding="utf-8", errors="ignore") as ef:
                err_tail = ef.read()[-1000:]
        except Exception:
            pass
        raise RuntimeError(f"FFmpeg scene {scene_idx} failed (rc={rc}): {err_tail}")


def _fallback_mix_audio(timeline: Dict[str, Any], output_wav: str, work_dir: str) -> str:
    """Standalone FFmpeg audio mixer fallback when assets_audio.py is not used."""
    scenes = timeline.get("scenes") or []
    total_dur = max(0.5, sum(max(0.1, float(sc.get("duration") or 3.0)) for sc in scenes))
    raw_footage = _resolve_repo_path(timeline.get("raw_footage"))

    inputs: List[str] = []
    filter_chains: List[str] = []
    vocal_labels: List[str] = []
    sfx_events: List[Tuple[float, str]] = []
    cursor = 0.0

    for idx, sc in enumerate(scenes):
        dur = max(0.1, float(sc.get("duration") or 3.0))
        vo_path = _resolve_repo_path(sc.get("voiceover_audio"))
        if vo_path:
            in_idx = len(inputs) // 2
            inputs.extend(["-i", vo_path])
            filter_chains.append(
                f"[{in_idx}:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                f"apad=whole_dur={dur:.4f},atrim=0:{dur:.4f},asetpts=PTS-STARTPTS[va{idx}]"
            )
            vocal_labels.append(f"[va{idx}]")
        elif sc.get("asset_type") == "user_clip":
            clip_path = _resolve_repo_path(sc.get("clip")) or raw_footage
            info = _probe_media(clip_path) if clip_path else {"has_audio": False}
            if clip_path and info.get("has_audio"):
                in_idx = len(inputs) // 2
                st = max(0.0, float(sc.get("source_start") or 0.0))
                inputs.extend(["-ss", f"{st:.3f}", "-t", f"{dur:.3f}", "-i", clip_path])
                a_idx = info["audio_index"] if info["audio_index"] is not None else 1
                filter_chains.append(
                    f"[{in_idx}:{a_idx}]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                    f"apad=whole_dur={dur:.4f},atrim=0:{dur:.4f},asetpts=PTS-STARTPTS[va{idx}]"
                )
                vocal_labels.append(f"[va{idx}]")
            else:
                filter_chains.append(
                    f"anullsrc=r=48000:cl=stereo:d={dur:.4f},aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[va{idx}]"
                )
                vocal_labels.append(f"[va{idx}]")
        else:
            filter_chains.append(
                f"anullsrc=r=48000:cl=stereo:d={dur:.4f},aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[va{idx}]"
            )
            vocal_labels.append(f"[va{idx}]")

        sfx_name = str(sc.get("sfx") or "none").lower()
        sfx_path = os.path.join(SFX_DIR, f"{sfx_name}.wav")
        if sfx_name != "none" and os.path.exists(sfx_path):
            sfx_events.append((cursor, sfx_path))
        cursor += dur

    if len(vocal_labels) == 1:
        filter_chains.append(f"{vocal_labels[0]}acopy[vocal]")
    else:
        filter_chains.append(f"{''.join(vocal_labels)}concat=n={len(vocal_labels)}:v=0:a=1,atrim=0:{total_dur:.4f}[vocal]")

    mix_buses = ["[vocal]"]
    music = timeline.get("music") if isinstance(timeline.get("music"), dict) else {}
    m_choice = str(music.get("choice") or "lofi").lower()
    m_file = _resolve_repo_path(music.get("file"))
    if not m_file and m_choice == "lofi":
        m_file = _resolve_repo_path(os.path.join(MUSIC_DIR, "lofi_chill.wav"))
    elif not m_file and m_choice == "phonk":
        m_file = _resolve_repo_path(os.path.join(MUSIC_DIR, "phonk_hustle.wav"))

    m_vol = float(music.get("volume", 0.15))
    if m_choice != "none" and m_file and m_vol > 0.001:
        m_idx = len(inputs) // 2
        inputs.extend(["-i", m_file])
        filter_chains.append(
            f"[{m_idx}:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"aloop=loop=-1:size=2000000000,atrim=0:{total_dur:.4f},volume={m_vol:.3f}[bgm]"
        )
        mix_buses.append("[bgm]")

    for s_i, (ts, spath) in enumerate(sfx_events):
        s_idx = len(inputs) // 2
        inputs.extend(["-i", spath])
        delay_ms = max(0, int(round(ts * 1000)))
        filter_chains.append(
            f"[{s_idx}:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"adelay={delay_ms}|{delay_ms},volume=0.55[sfx{s_i}]"
        )
        mix_buses.append(f"[sfx{s_i}]")

    if len(mix_buses) == 1:
        filter_chains.append("[vocal]acopy[amixout]")
    else:
        filter_chains.append(f"{''.join(mix_buses)}amix=inputs={len(mix_buses)}:duration=first:normalize=0[amixout]")

    norm = bool((timeline.get("render_options") or {}).get("normalize_audio", True))
    if norm:
        filter_chains.append("[amixout]loudnorm=I=-14:TP=-1.5:LRA=11[aout]")
        final_a = "[aout]"
    else:
        final_a = "[amixout]"

    cmd = [
        FFMPEG_BIN, "-y",
        *inputs,
        "-filter_complex", ";".join(filter_chains),
        "-map", final_a,
        "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
        "-t", f"{total_dur:.4f}",
        output_wav,
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    return output_wav


def _resolve_xfade_name(raw_trans: str, scene_idx: int) -> str:
    """Resolve scene transition string to a valid FFmpeg xfade name or 'cut'."""
    t = str(raw_trans or "cut").strip().lower().replace("_", "").replace("-", "")
    if t in ("", "cut", "none", "hard"):
        return "cut"
    if t in ("auto", "dynamic", "mix"):
        return _AUTO_TRANSITIONS[(scene_idx - 1) % len(_AUTO_TRANSITIONS)]
    if t in ("zoom", "circle"):
        return "circleopen"
    if t in VALID_XFADE_TRANSITIONS:
        return t
    return "fade"


def _join_scenes_and_export(
    scene_mp4s: List[str],
    scenes: List[Dict[str, Any]],
    master_wav: str,
    output_mp4: str,
    fps: int,
    progress_bar: bool,
    accent_hex: str,
) -> float:
    """Join scene MP4 clips using duration-preserving xfade/concat, add progress bar, and mux H.264/AAC."""
    durations = [max(0.1, float(sc.get("duration") or 3.0)) for sc in scenes]
    total_dur = sum(durations)
    low_mem = sys.platform.startswith("linux") or bool(os.environ.get("LOW_MEM_FFMPEG"))

    if low_mem and len(scene_mp4s) > 2:
        concat_txt = os.path.join(os.path.dirname(os.path.abspath(scene_mp4s[0])), "concat.txt")
        with open(concat_txt, "w", encoding="utf-8") as cf:
            for p in scene_mp4s:
                escaped = os.path.abspath(p).replace("'", "'\\''")
                cf.write(f"file '{escaped}'\n")
        copy_cmd = [
            FFMPEG_BIN, "-y",
            "-threads", FFMPEG_THREADS,
            "-f", "concat", "-safe", "0", "-i", concat_txt,
            "-i", master_wav,
            "-map", "0:v", "-map", "1:a",
            "-c:v", "copy",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-movflags", "+faststart",
            "-t", f"{total_dur:.4f}",
            output_mp4,
        ]
        try:
            subprocess.run(copy_cmd, check=True, capture_output=True, text=True)
            return total_dur
        except subprocess.CalledProcessError:
            reenc_cmd = [
                FFMPEG_BIN, "-y",
                "-threads", FFMPEG_THREADS,
                "-f", "concat", "-safe", "0", "-i", concat_txt,
                "-i", master_wav,
                "-map", "0:v", "-map", "1:a",
                "-c:v", "libx264", "-crf", "21", "-preset", "ultrafast", "-threads", FFMPEG_THREADS,
                "-pix_fmt", "yuv420p", "-color_range", "tv",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-movflags", "+faststart",
                "-t", f"{total_dur:.4f}",
                output_mp4,
            ]
            subprocess.run(reenc_cmd, check=True, capture_output=True, text=True)
            return total_dur

    inputs: List[str] = []
    filter_chains: List[str] = []
    for i, path in enumerate(scene_mp4s):
        inputs.extend(["-i", path])
        filter_chains.append(f"[{i}:v]fps={fps},settb=1/{fps},setsar=1,format=yuv420p[sv{i}]")

    cur_label = "[sv0]"
    cur_dur = durations[0]

    for i in range(1, len(scene_mp4s)):
        trans = _resolve_xfade_name(str(scenes[i].get("transition") or "cut"), i)
        d_prev = durations[i - 1]
        d_curr = durations[i]
        if trans != "cut":
            td = round(min(0.22, d_prev * 0.25, d_curr * 0.25), 3)
            if td >= 0.08:
                filter_chains.append(f"{cur_label}tpad=stop_mode=clone:stop_duration={td:.3f}[pad{i}]")
                filter_chains.append(
                    f"[pad{i}][sv{i}]xfade=transition={trans}:duration={td:.3f}:offset={cur_dur:.4f},"
                    f"fps={fps},settb=1/{fps},format=yuv420p[jn{i}]"
                )
                cur_label = f"[jn{i}]"
                cur_dur = round(cur_dur + d_curr, 4)
                continue
        filter_chains.append(
            f"{cur_label}[sv{i}]concat=n=2:v=1:a=0,fps={fps},settb=1/{fps},format=yuv420p[jn{i}]"
        )
        cur_label = f"[jn{i}]"
        cur_dur = round(cur_dur + d_curr, 4)

    if progress_bar:
        filter_chains.append(
            f"{cur_label}"
            f"drawbox=x=0:y=ih-12:w=iw:h=12:color=0x000000@0.38:t=fill,"
            f"drawbox=x=0:y=ih-12:w='iw*min(t/{total_dur:.4f},1)':h=12:color={accent_hex}@0.98:t=fill,"
            f"scale=out_range=tv,format=yuv420p[vfinal]"
        )
        final_v = "[vfinal]"
    else:
        filter_chains.append(f"{cur_label}scale=out_range=tv,format=yuv420p[vfinal]")
        final_v = "[vfinal]"

    audio_idx = len(scene_mp4s)
    inputs.extend(["-i", master_wav])

    cmd = [
        FFMPEG_BIN, "-y",
        "-threads", FFMPEG_THREADS, "-filter_complex_threads", "1",
        *inputs,
        "-filter_complex", ";".join(filter_chains),
        "-map", final_v,
        "-map", f"{audio_idx}:a",
        "-c:v", "libx264", "-crf", "21", "-preset", "veryfast", "-threads", FFMPEG_THREADS, "-pix_fmt", "yuv420p", "-color_range", "tv",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart",
        "-t", f"{total_dur:.4f}",
        output_mp4,
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    return total_dur


def render_animated_overlay(
    scene: dict,
    theme: str,
    work_dir: str,
    fps: int = OVERLAY_FPS,
    width: int = 1080,
    height: int = 1920,
) -> str:
    """Render animated RGBA overlay PNG sequence (`frame_%04d.png`) via Chrome CDP.

    Args:
        scene: Resolved scene dict.
        theme: Theme key (e.g. 'creator-lime', 'hormozi-gold', 'luxury-noir', 'cyber-neon', 'editorial-cream').
        work_dir: Working directory where overlay frame PNGs will be written.
        fps: Frame rate for the overlay sequence (default: 15).
        width: Target overlay width (default: 1080).
        height: Target overlay height (default: 1920).

    Returns:
        FFmpeg `-i` compatible sequence pattern string (e.g. `<work_dir>/frame_%04d.png`).
    """
    os.makedirs(work_dir, exist_ok=True)
    dur = max(0.2, float(scene.get("duration") or 3.0))
    theme_key = _resolve_theme_key({"theme": theme})
    is_landscape = width > height
    bg_theme = _pick_motion_bg_theme(scene, {}, theme_key, int(scene.get("id") or 1) - 1)
    motion = str(scene.get("motion") or "static").strip().lower()
    beat_role = str(scene.get("beat_role") or "value").strip().lower()
    text_anim = str(scene.get("textAnim") or "word-karaoke").strip()
    local_beats = [float(b) for b in (scene.get("beat_times") or []) if isinstance(b, (int, float))]

    card_spec = _build_card_spec(scene, bg_theme)
    cap_spec = _build_caption_spec(scene, dur, text_anim, True, 0.0, [])
    ui_callout = str(scene.get("ui_callout") or "").strip()
    is_dev_callout = bool(re.search(r"(lufs|punch-in|exported|hook\s*lock|cut\s*gaps|1\.15x|b-roll:|visual\s*checklist|ready\s*to\s*export|\d+\.\d+s\s*(hook|value|proof|cta))", ui_callout, re.I))
    scene_payload = {
        "id": scene.get("id", 1),
        "landscape": is_landscape,
        "theme": theme_key,
        "on_cream": (bg_theme == "cream"),
        "viewfinder": bool(scene.get("force_viewfinder", False)) and (motion == "punch-in" or beat_role == "hook"),
        "vf_label": "1.15× ZOOM" if motion == "punch-in" else "REC • HOOK",
        "ui_callout": ("" if is_dev_callout else ui_callout) if bool(scene.get("show_chapter_pills", False)) else "",
        "effect": str(scene.get("effect") or "none").strip().lower(),
        "card": card_spec,
        "caption": cap_spec,
        "beats": local_beats,
        "beat_pulse": bool(local_beats and (motion == "punch-in" or card_spec is not None)),
    }
    payload_json = json.dumps(scene_payload, ensure_ascii=False)
    n_frames = max(1, int(math.ceil(dur * max(1, int(fps)))))

    with ChromeOverlayRenderer(width, height, work_dir) as renderer:
        for k in range(n_frames):
            t = min(dur - 0.001, k / float(max(1, int(fps))))
            png_bytes = renderer.render_frame_at_time(t, dur, payload_json)
            with open(os.path.join(work_dir, f"frame_{k + 1:04d}.png"), "wb") as f:
                f.write(png_bytes)

    return os.path.join(work_dir, "frame_%04d.png")


# ---------------------------------------------------------------------------
# Motion Sheet (3x3 Storyboard Verification Sheet)
# ---------------------------------------------------------------------------

def generate_motion_sheet(video_path: str, output_png_path: str, num_tiles: int = 9) -> Optional[str]:
    """Generate a 3x3 storyboard contact sheet from the FINAL rendered MP4."""
    info = _probe_media(video_path)
    dur = info["duration"]
    if dur <= 0:
        return None

    os.makedirs(os.path.dirname(os.path.abspath(output_png_path)), exist_ok=True)
    w, h = info["width"], info["height"]
    tile_w = 480 if w > h else 320
    tile_h = int(round(tile_w * (h / max(w, 1))))
    tile_h = tile_h if tile_h % 2 == 0 else tile_h + 1

    cols = 3
    rows = max(1, math.ceil(num_tiles / cols))
    step = max(dur / float(num_tiles), 0.15)
    vf = (
        f"fps=1/{step:.4f},"
        f"scale={tile_w}:{tile_h}:force_original_aspect_ratio=decrease,"
        f"pad={tile_w}:{tile_h}:(ow-iw)/2:(oh-ih)/2:color=0x0D0F12,"
        f"tile={cols}x{rows}:nb_frames={num_tiles}:padding=12:margin=12:color=0x161920"
    )
    cmd = [
        FFMPEG_BIN, "-y",
        "-i", video_path,
        "-vf", vf,
        "-frames:v", "1",
        output_png_path,
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True)
        return output_png_path if os.path.exists(output_png_path) else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Main Public Entry Point
# ---------------------------------------------------------------------------

def render_timeline(
    timeline: dict,
    output_mp4: str,
    work_dir: str,
    progress_cb: Optional[Callable[..., Any]] = None,
) -> dict:
    """Render a resolved timeline dict into an H.264/AAC MP4 with animated motion graphics and captions.

    Args:
        timeline: Resolved timeline JSON dict following `timeline_schema.py`.
        output_mp4: Destination path for the exported MP4.
        work_dir: Scratch directory for intermediate frames, audio mix, and scene clips.
        progress_cb: Optional progress callback `progress_cb(pct: int, stage: str)`.

    Returns:
        `{"output_mp4": output_mp4, "motion_sheet": sheet_path, "duration": float}`.
    """
    if not isinstance(timeline, dict):
        raise TypeError("timeline must be a dict")

    resolved = timeline
    try:
        from timeline_schema import validate_timeline  # type: ignore
        resolved = validate_timeline(timeline)
    except Exception:
        pass

    scenes = resolved.get("scenes") or []
    if not scenes:
        raise ValueError("timeline contains no scenes to render")

    fmt = resolved.get("format") if isinstance(resolved.get("format"), dict) else {}
    width = _even(float(fmt.get("width") or 1080), 320)
    height = _even(float(fmt.get("height") or 1920), 320)
    fps = max(15, min(60, int(round(float(fmt.get("fps") or 30)))))
    is_landscape = width > height

    brief = resolved.get("brief") if isinstance(resolved.get("brief"), dict) else {}
    skill_id = str(brief.get("skill_id") or resolved.get("skill_id") or "").strip().lower()
    theme_key = _resolve_theme_key(brief)
    theme_cfg = THEME_CONFIGS[theme_key]
    accent_hex = theme_cfg["ff_accent"]

    captions_cfg = resolved.get("captions") if isinstance(resolved.get("captions"), dict) else {}
    captions_enabled = bool(captions_cfg.get("enabled", True))
    default_text_anim = str(captions_cfg.get("style") or "word-karaoke").strip()
    global_word_ts = captions_cfg.get("word_timestamps") if isinstance(captions_cfg.get("word_timestamps"), list) else []

    ref_cfg = resolved.get("reference") if isinstance(resolved.get("reference"), dict) else {}
    raw_beats = ref_cfg.get("beat_times") if isinstance(ref_cfg.get("beat_times"), list) else []
    beat_times = [float(b) for b in raw_beats if isinstance(b, (int, float))]

    render_opts = resolved.get("render_options") if isinstance(resolved.get("render_options"), dict) else {}
    export_quality = str(render_opts.get("export_quality") or "1080p").strip().lower()
    if export_quality == "720p" and min(width, height) > 720:
        scale_r = 720.0 / float(min(width, height))
        width = _even(round(width * scale_r), 320)
        height = _even(round(height * scale_r), 320)
        resolved["format"]["width"] = width
        resolved["format"]["height"] = height
    show_progress_bar = bool(render_opts.get("progress_bar", True))
    show_viewfinder = bool(render_opts.get("viewfinder_brackets", True))
    raw_footage = resolved.get("raw_footage")

    os.makedirs(work_dir, exist_ok=True)
    out_dir = os.path.dirname(os.path.abspath(output_mp4))
    os.makedirs(out_dir, exist_ok=True)
    ov_dir = os.path.join(work_dir, "overlays")
    scene_dir = os.path.join(work_dir, "scenes")
    os.makedirs(ov_dir, exist_ok=True)
    os.makedirs(scene_dir, exist_ok=True)

    # 1. Master Audio Mix
    _notify_progress(progress_cb, 8, "Mixing voiceover, music & SFX")
    premixed_audio = (
        _resolve_repo_path(timeline.get("master_audio"))
        or _resolve_repo_path(render_opts.get("audio_path"))
    )
    if premixed_audio:
        master_wav = premixed_audio
    else:
        master_wav = os.path.join(work_dir, "master_audio.wav")
        try:
            from assets_audio import mix_timeline_audio  # type: ignore
            master_wav = mix_timeline_audio(resolved, master_wav, work_dir)
        except Exception:
            master_wav = _fallback_mix_audio(resolved, master_wav, work_dir)

    # 2a. Render animated Chrome overlays to disk first, then exit Chromium to free ~250MB RAM before FFmpeg runs
    _notify_progress(progress_cb, 18, "Rendering animated motion graphics & captions")
    scene_mp4s: List[str] = []
    scene_jobs: List[Dict[str, Any]] = []
    timeline_cursor = 0.0
    total_scenes = len(scenes)

    with ChromeOverlayRenderer(width, height, work_dir) as renderer:
        for idx, sc in enumerate(scenes):
            dur = max(0.2, float(sc.get("duration") or 3.0))
            scene_start = timeline_cursor
            scene_end = scene_start + dur
            timeline_cursor = scene_end

            asset_type = str(sc.get("asset_type") or "stock_video").strip().lower()
            motion = str(sc.get("motion") or "static").strip().lower()
            beat_role = str(sc.get("beat_role") or "value").strip().lower()
            ui_callout = str(sc.get("ui_callout") or "").strip()
            text_anim = str(sc.get("textAnim") or default_text_anim).strip()

            local_beats = [
                round(bt - scene_start, 3)
                for bt in beat_times
                if (scene_start + 0.06) <= bt <= (scene_end - 0.06)
            ]

            bg_theme: Optional[str] = None
            bg_png: Optional[str] = None
            has_backdrop = bool(
                _resolve_repo_path(sc.get("clip"))
                or _resolve_repo_path(sc.get("image"))
                or (asset_type == "user_clip" and _resolve_repo_path(raw_footage))
            )
            if not has_backdrop:
                bg_theme = _pick_motion_bg_theme(sc, brief, theme_key, idx)
                bg_png = os.path.join(ov_dir, f"bg_scene_{idx}.png")
                renderer.render_bg_png(
                    {
                        "landscape": is_landscape,
                        "theme": theme_key,
                        "skill_id": skill_id,
                        "bg_theme": bg_theme,
                        "beat_tag": f"BEAT {idx + 1:02d} · {beat_role.upper()}",
                    },
                    bg_png,
                )

            # Pro editorial look: disable camcorder debug viewfinder unless force_viewfinder=True, and hide dev telemetry pills
            vf_active = bool(render_opts.get("force_viewfinder", False)) and show_viewfinder and (motion == "punch-in" or beat_role == "hook")
            vf_label = ""
            is_dev_callout = bool(re.search(r"(lufs|punch-in|exported|hook\s*lock|cut\s*gaps|1\.15x|b-roll:|visual\s*checklist|ready\s*to\s*export|\d+\.\d+s\s*(hook|value|proof|cta))", ui_callout, re.I))
            clean_callout = "" if is_dev_callout else ui_callout

            card_spec = _build_card_spec(sc, bg_theme)
            cap_spec = _build_caption_spec(
                sc, dur, text_anim, captions_enabled, scene_start, global_word_ts
            )

            hook_headline = ""
            hook_kw = ""
            hook_eyebrow = ""
            effective_callout = clean_callout if bool(render_opts.get("show_chapter_pills", False)) else ""
            if beat_role == "hook" and card_spec is None and text_anim != "behind-subject":
                hook_headline = str(sc.get("on_screen_text") or "").strip()
                hook_kw = str(sc.get("keyword_highlight") or "").strip()
                hook_eyebrow = clean_callout.lstrip("⚡✓ ").strip() if (clean_callout and bool(render_opts.get("show_chapter_pills", False))) else ""
                effective_callout = ""

            clone_style = bool(ref_cfg.get("clone_style", True))
            style_prof = ref_cfg.get("style_profile") if isinstance(ref_cfg.get("style_profile"), dict) else None
            scene_payload = {
                "id": sc.get("id", idx + 1),
                "landscape": is_landscape,
                "theme": theme_key,
                "skill_id": skill_id,
                "on_cream": (bg_theme == "cream"),
                "viewfinder": vf_active,
                "vf_label": vf_label,
                "ui_callout": effective_callout,
                "hook_headline": hook_headline,
                "hook_keyword": hook_kw,
                "hook_eyebrow": hook_eyebrow,
                "effect": str(sc.get("effect") or "none").strip().lower(),
                "card": card_spec,
                "caption": cap_spec,
                "beats": local_beats,
                "beat_pulse": bool(local_beats and (motion == "punch-in" or card_spec is not None or skill_id in ("howseen_motion", "winhao_music_mv"))),
                "color_grade": style_prof.get("color_grade") if (style_prof and clone_style) else None,
            }

            ov_scene_dir = os.path.join(ov_dir, f"s_{idx}")
            ov_frames = renderer.render_scene_frames_to_disk(
                dur=dur,
                scene_payload_json=json.dumps(scene_payload, ensure_ascii=False),
                out_dir=ov_scene_dir,
            )
            scene_jobs.append({
                "idx": idx,
                "sc": sc,
                "dur": dur,
                "scene_start": scene_start,
                "bg_png": bg_png,
                "local_beats": local_beats,
                "scene_payload": scene_payload,
                "ov_frames": ov_frames,
                "ov_scene_dir": ov_scene_dir,
                "scene_out": os.path.join(scene_dir, f"scene_{idx}.mp4"),
            })
            pct = 18 + int(round(((idx + 1) / total_scenes) * 26))
            _notify_progress(progress_cb, pct, f"Prepared graphics {idx + 1}/{total_scenes}")

    gc.collect()

    total_timeline_dur = max(0.5, timeline_cursor)

    # 2b. Composite each scene MP4 cleanly with Chromium completely closed
    for job in scene_jobs:
        idx = job["idx"]
        _render_scene_streaming(
            scene=job["sc"],
            scene_idx=idx,
            dur=job["dur"],
            width=width,
            height=height,
            fps=fps,
            raw_footage=raw_footage,
            bg_png=job["bg_png"],
            accent_hex=accent_hex,
            local_beats=job["local_beats"],
            renderer=None,
            scene_payload=job["scene_payload"],
            scene_work_dir=scene_dir,
            out_mp4=job["scene_out"],
            pre_rendered_frames=job["ov_frames"],
            scene_start=job["scene_start"],
            total_dur=total_timeline_dur,
            progress_bar=show_progress_bar,
        )
        shutil.rmtree(job["ov_scene_dir"], ignore_errors=True)
        if job["bg_png"] and os.path.exists(job["bg_png"]):
            try:
                os.remove(job["bg_png"])
            except OSError:
                pass
        scene_mp4s.append(job["scene_out"])
        pct = 45 + int(round(((idx + 1) / total_scenes) * 35))
        _notify_progress(progress_cb, pct, f"Composited scene {idx + 1}/{total_scenes}")

    # 3. Join Scenes with Transitions + Progress Bar + Audio Mix + Master H.264 Export
    _notify_progress(progress_cb, 84, "Joining transitions & encoding master MP4")
    expected_duration = _join_scenes_and_export(
        scene_mp4s=scene_mp4s,
        scenes=scenes,
        master_wav=master_wav,
        output_mp4=output_mp4,
        fps=fps,
        progress_bar=show_progress_bar,
        accent_hex=accent_hex,
    )

    # 4. Generate 3x3 Verification Storyboard Sheet from FINAL MP4
    _notify_progress(progress_cb, 94, "Generating motion-sheet.png storyboard")
    stem = os.path.splitext(os.path.basename(output_mp4))[0]
    sheet_name = "motion-sheet.png" if stem in ("output", "final", "render") else f"{stem}_motion-sheet.png"
    sheet_path = os.path.join(out_dir, sheet_name)
    generate_motion_sheet(output_mp4, sheet_path, num_tiles=9)

    canonical_sheet = os.path.join(out_dir, "motion-sheet.png")
    if sheet_path and os.path.exists(sheet_path) and os.path.abspath(sheet_path) != os.path.abspath(canonical_sheet):
        try:
            shutil.copyfile(sheet_path, canonical_sheet)
        except Exception:
            pass

    ass_path: Optional[str] = None
    ass_words = list(global_word_ts)
    if captions_enabled and not ass_words:
        cur_t = 0.0
        for sc in scenes:
            sc_dur = max(0.2, float(sc.get("duration") or 3.0))
            for w in _extract_scene_words(sc, cur_t, cur_t + sc_dur, []):
                ass_words.append({
                    "word": w["word"],
                    "start": round(cur_t + float(w["start"]), 3),
                    "end": round(cur_t + float(w["end"]), 3),
                    "scene_id": sc.get("id"),
                })
            cur_t += sc_dur

    if captions_enabled and ass_words and bool(captions_cfg.get("generate_ass", True)):
        try:
            from asr_engine import generate_ass_subtitles  # type: ignore
            ass_name = "subtitles.ass" if stem in ("output", "final", "render") else f"{stem}_subtitles.ass"
            ass_out = os.path.join(out_dir, ass_name)
            ass_path = generate_ass_subtitles(
                ass_words,
                ass_out,
                width=width,
                height=height,
                style=default_text_anim,
                theme=theme_key,
            )
            resolved.setdefault("captions", {})["ass_path"] = ass_path
        except Exception:
            ass_path = None

    srt_path: Optional[str] = None
    if captions_enabled and ass_words and bool(captions_cfg.get("generate_srt", True)):
        srt_name = "subtitles.srt" if stem in ("output", "final", "render") else f"{stem}_subtitles.srt"
        srt_out = os.path.join(out_dir, srt_name)
        try:
            from asr_engine import generate_srt_subtitles  # type: ignore
            srt_res = generate_srt_subtitles(ass_words, srt_out)
            if isinstance(srt_res, dict) and srt_res.get("path"):
                srt_path = str(srt_res["path"])
            elif isinstance(srt_res, str) and os.path.exists(srt_res):
                srt_path = srt_res
            elif os.path.exists(srt_out):
                srt_path = srt_out
        except ImportError:
            def _srt_ts(sec: float) -> str:
                ms = max(0, int(round(sec * 1000)))
                h, rem = divmod(ms, 3600000)
                m, rem = divmod(rem, 60000)
                s, ms_part = divmod(rem, 1000)
                return f"{h:02d}:{m:02d}:{s:02d},{ms_part:03d}"

            cues = []
            for idx_c in range(0, len(ass_words), 4):
                grp = ass_words[idx_c : idx_c + 4]
                st_c = float(grp[0].get("start") or 0.0)
                en_c = max(st_c + 0.15, float(grp[-1].get("end") or (st_c + 0.4)))
                txt_c = " ".join(str(x.get("word") or "").strip() for x in grp if str(x.get("word") or "").strip())
                if txt_c:
                    cues.append(f"{len(cues) + 1}\n{_srt_ts(st_c)} --> {_srt_ts(en_c)}\n{txt_c}\n")
            if cues:
                with open(srt_out, "w", encoding="utf-8") as sf:
                    sf.write("\n".join(cues))
                srt_path = srt_out
        except Exception:
            srt_path = None
        if srt_path and os.path.exists(srt_path):
            resolved.setdefault("captions", {})["srt_path"] = srt_path

    final_info = _probe_media(output_mp4)
    final_duration = round(final_info["duration"] if final_info["duration"] > 0 else expected_duration, 3)

    _notify_progress(progress_cb, 100, "Render complete")
    return {
        "output_mp4": os.path.abspath(output_mp4),
        "motion_sheet": os.path.abspath(sheet_path) if sheet_path and os.path.exists(sheet_path) else None,
        "ass_path": os.path.abspath(ass_path) if ass_path and os.path.exists(ass_path) else None,
        "srt_path": os.path.abspath(srt_path) if srt_path and os.path.exists(srt_path) else None,
        "duration": final_duration,
    }
