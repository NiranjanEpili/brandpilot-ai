"""
Reference Audio/Video Extractor (V2):
- Downloads social media / direct reference links via yt-dlp (or loads local video/audio)
- Detects viral hook / peak energy drop window
- Estimates BPM and beat timestamps for beat-synced editing
- Optional stereo vocal reduction (preserving kick/bass) for clean BGM extraction
- Analyzes reference video scene cut pacing via FFmpeg scdet
"""

from datetime import datetime, timezone
import glob
import json
import math
import os
import re
import shutil
import struct
import subprocess
import wave
from typing import Any, Dict, List, Optional, Tuple


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FFMPEG_BIN = (
    "/opt/homebrew/bin/ffmpeg"
    if os.path.exists("/opt/homebrew/bin/ffmpeg")
    else (shutil.which("ffmpeg") or "ffmpeg")
)
FFPROBE_BIN = (
    "/opt/homebrew/bin/ffprobe"
    if os.path.exists("/opt/homebrew/bin/ffprobe")
    else (shutil.which("ffprobe") or "ffprobe")
)
YTDLP_BIN = (
    "/opt/homebrew/bin/yt-dlp"
    if os.path.exists("/opt/homebrew/bin/yt-dlp")
    else shutil.which("yt-dlp")
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _resolve_path(path_str: str) -> Optional[str]:
    if not path_str:
        return None
    if os.path.exists(path_str):
        return os.path.abspath(path_str)
    candidate = os.path.join(BASE_DIR, path_str)
    if os.path.exists(candidate):
        return os.path.abspath(candidate)
    return None


def _probe_media(media_path: str) -> Dict[str, Any]:
    """Probes media streams, skipping iPhone apple_apac spatial audio."""
    info = {
        "duration": 0.0,
        "has_video": False,
        "has_audio": False,
        "audio_stream_index": None,
    }
    if not media_path or not os.path.exists(media_path):
        return info
    cmd = [
        FFPROBE_BIN,
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        media_path,
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=15)
        data = json.loads(res.stdout or "{}")
    except Exception:
        return info

    info["duration"] = float(data.get("format", {}).get("duration") or 0.0)
    for stream in data.get("streams", []):
        ctype = stream.get("codec_type")
        if ctype == "video" and not info["has_video"]:
            codec = str(stream.get("codec_name") or "").lower()
            # Ignore embedded cover-art thumbnails on MP3/M4A files
            disp = stream.get("disposition") or {}
            if disp.get("attached_pic") == 1 or codec in ("mjpeg", "png", "webp"):
                continue
            info["has_video"] = True
        elif ctype == "audio" and not info["has_audio"]:
            codec = str(stream.get("codec_name") or "").lower()
            tag = str(stream.get("codec_tag_string") or "").lower()
            if "apac" in codec or "apac" in tag:
                continue
            if int(stream.get("channels") or 0) <= 0:
                continue
            info["has_audio"] = True
            info["audio_stream_index"] = int(stream.get("index", 0))
            if info["duration"] <= 0 and stream.get("duration"):
                info["duration"] = float(stream["duration"])
    return info


def _classify_download_error(url: str, raw_err: str) -> str:
    """Turn raw yt-dlp/network errors into clear, actionable guidance."""
    low_url = str(url or "").lower()
    low_err = str(raw_err or "").lower()
    is_instagram = ("instagram.com" in low_url) or ("instagr.am" in low_url)
    is_youtube = ("youtube.com" in low_url) or ("youtu.be" in low_url)
    is_tiktok = "tiktok.com" in low_url

    auth_tokens = (
        "login",
        "cookies",
        "cookie",
        "sign in",
        "empty media response",
        "not granting access",
        "checkpoint",
        "rate-limit",
        "rate limit",
        "401",
        "403",
        "private",
        "restricted",
        "confirm you’re not a bot",
        "confirm you're not a bot",
    )
    net_tokens = (
        "timed out",
        "timeout",
        "name or service not known",
        "nodename nor servname",
        "temporary failure in name resolution",
        "failed to resolve",
        "connection refused",
        "network is unreachable",
        "unable to download webpage",
    )

    if is_instagram and any(t in low_err for t in ("no video in this post", "no video formats found", "unable to extract video")):
        return (
            "This Instagram post does not contain a video track (photo or image-only post). "
            "Paste an Instagram Reel (/reel/...) or video link, a public YouTube/Shorts link, or upload an .mp4/.mov/.mp3 file directly."
        )
    if is_instagram and any(t in low_err for t in auth_tokens):
        return (
            "Instagram blocked unauthenticated download for this Reel/post (login or cookies required from this server). "
            "Tip: download the Reel and upload the .mp4/.mov file directly above, or paste a public YouTube/Shorts link."
        )
    if is_youtube and any(t in low_err for t in auth_tokens):
        return (
            "YouTube blocked unauthenticated download for this link. "
            "Tip: try another public YouTube/Shorts URL or upload the reference .mp4/.mov/.mp3 file directly above."
        )
    if is_tiktok and any(t in low_err for t in auth_tokens):
        return (
            "TikTok blocked unauthenticated download for this link. "
            "Tip: upload the reference .mp4/.mov file directly above or paste a public YouTube/Shorts link."
        )
    if any(t in low_err for t in net_tokens):
        return (
            "Could not reach reference URL (network/DNS error or timeout). "
            "Check your internet connection or upload a reference .mp4/.mov/.mp3 file directly above."
        )

    short_err = raw_err.strip() or "Download failed."
    if len(short_err) > 200:
        short_err = short_err[:200] + "..."
    return (
        f"Could not fetch reference URL ({short_err}). "
        "Tip: upload a reference .mp4/.mov/.mp3 file directly or paste a public YouTube/Reel link."
    )


def _download_instagram_direct(url: str, work_dir: str, cookies_file: Optional[str] = None) -> Tuple[Optional[str], str, Optional[str]]:
    """
    Fallback Instagram downloader using the public embed/graphql endpoint.
    Returns (downloaded_path, title, error_message).
    """
    import urllib.request
    import urllib.error

    # Extract shortcode from URL
    m = re.search(r'/(?:reel|p|tv)/([A-Za-z0-9_-]+)', url)
    if not m:
        return None, "", "Could not extract Instagram shortcode from URL."
    shortcode = m.group(1)

    # Build cookie header from cookies.txt
    cookie_header = ""
    if cookies_file and os.path.isfile(cookies_file):
        try:
            with open(cookies_file, "r", encoding="utf-8") as fh:
                cookies = []
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        # Handle #HttpOnly_ lines
                        if line.startswith("#HttpOnly_"):
                            line = line[len("#HttpOnly_"):]
                        else:
                            continue
                    parts = line.split("\t")
                    if len(parts) >= 7:
                        cookies.append(f"{parts[5]}={parts[6]}")
                cookie_header = "; ".join(cookies)
        except Exception:
            pass

    headers = {
        "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.4 Mobile/15E148 Safari/604.1",
        "Accept": "*/*",
        "X-IG-App-ID": "936619743392459",
    }
    if cookie_header:
        headers["Cookie"] = cookie_header

    # Try the media info API endpoint
    api_url = f"https://i.instagram.com/api/v1/media/{_shortcode_to_media_id(shortcode)}/info/"
    req = urllib.request.Request(api_url, headers=headers)
    video_url = None
    title = "Instagram Reference"

    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            items = data.get("items", [])
            if items:
                item = items[0]
                title = (item.get("caption", {}) or {}).get("text", title) or title
                if len(title) > 80:
                    title = title[:80] + "..."
                # Get video URL from video_versions
                vv = item.get("video_versions", [])
                if vv:
                    video_url = vv[0].get("url")
                else:
                    # Try carousel
                    carousel = item.get("carousel_media", [])
                    for cm in carousel:
                        vv2 = cm.get("video_versions", [])
                        if vv2:
                            video_url = vv2[0].get("url")
                            break
    except Exception:
        pass

    if not video_url:
        # Fallback: try graphql endpoint
        gql_url = f"https://www.instagram.com/graphql/query/?query_hash=b3055c01b4b222b8a47dc12b090e4e64&variables=%7B%22shortcode%22%3A%22{shortcode}%22%7D"
        req2 = urllib.request.Request(gql_url, headers=headers)
        try:
            with urllib.request.urlopen(req2, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                media = data.get("data", {}).get("shortcode_media", {})
                video_url = media.get("video_url")
                title = (media.get("edge_media_to_caption", {}).get("edges", [{}])[0].get("node", {}).get("text") or title)
                if len(title) > 80:
                    title = title[:80] + "..."
        except Exception:
            pass

    if not video_url:
        return None, "", None  # Signal caller to use original error

    # Download the video
    out_path = os.path.join(work_dir, f"ref_download.mp4")
    dl_req = urllib.request.Request(video_url, headers={
        "User-Agent": headers["User-Agent"],
    })
    try:
        with urllib.request.urlopen(dl_req, timeout=30) as resp:
            with open(out_path, "wb") as fout:
                while True:
                    chunk = resp.read(1024 * 64)
                    if not chunk:
                        break
                    fout.write(chunk)
    except Exception as exc:
        return None, "", f"Instagram direct download failed: {exc}"

    if os.path.isfile(out_path) and os.path.getsize(out_path) > 1000:
        return out_path, title, None
    return None, "", "Instagram direct download produced empty file."


def _shortcode_to_media_id(shortcode: str) -> int:
    """Convert Instagram shortcode to numeric media ID."""
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    media_id = 0
    for char in shortcode:
        media_id = media_id * 64 + alphabet.index(char)
    return media_id


def _download_with_ytdlp(url: str, work_dir: str) -> Tuple[Optional[str], str, Optional[str]]:
    """
    Downloads a social/media URL via yt-dlp into work_dir.
    Returns (downloaded_path, title, error_message).
    """
    if not YTDLP_BIN:
        return None, "", "yt-dlp is not installed on this system. Upload a local reference .mp4/.mov/.mp3 file instead."

    out_tpl = os.path.join(work_dir, "ref_download.%(ext)s")
    ffmpeg_dir = os.path.dirname(FFMPEG_BIN) if os.path.isabs(FFMPEG_BIN) else "/opt/homebrew/bin"

    cmd = [
        YTDLP_BIN,
        "--no-playlist",
        "--no-warnings",
        "--max-filesize",
        "120M",
        "--socket-timeout",
        "12",
        "--retries",
        "1",
        "--write-info-json",
        "--ffmpeg-location",
        ffmpeg_dir,
        "-f",
        "bv*[height<=720][ext=mp4]+ba[ext=m4a]/b[height<=720][ext=mp4]/ba/b",
        "-o",
        out_tpl,
    ]

    def _get_setting(key: str) -> str:
        val = os.environ.get(key, "").strip()
        if val:
            return val
        env_path = os.path.join(BASE_DIR, ".env")
        if os.path.isfile(env_path):
            try:
                with open(env_path, "r", encoding="utf-8") as fh:
                    for raw_line in fh:
                        line = raw_line.strip()
                        if not line or line.startswith("#") or "=" not in line:
                            continue
                        k, v = line.split("=", 1)
                        if k.strip() == key:
                            return v.strip().strip('"').strip("'")
            except OSError:
                pass
        return ""

    cookies_file = _get_setting("YTDLP_COOKIES_FILE")
    if not cookies_file:
        default_cookies = os.path.join(BASE_DIR, "cookies.txt")
        if os.path.isfile(default_cookies):
            cookies_file = default_cookies
    cookies_browser = _get_setting("YTDLP_COOKIES_FROM_BROWSER")

    if cookies_file and os.path.isfile(cookies_file):
        cmd.extend(["--cookies", cookies_file])
    elif cookies_browser:
        cmd.extend(["--cookies-from-browser", cookies_browser])

    cmd.append(url)
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return None, "", _classify_download_error(url, "timed out")
    except Exception as exc:
        return None, "", f"yt-dlp execution failed: {exc}"

    if res.returncode != 0:
        combined_err = "\n".join(
            ln.strip() for ln in (res.stderr or res.stdout or "").splitlines() if ln.strip()
        )
        last_line = combined_err.splitlines()[-1] if combined_err else "Download failed."

        # Instagram fallback: try direct API download before giving up
        low_url = str(url or "").lower()
        if ("instagram.com" in low_url) or ("instagr.am" in low_url):
            fb_path, fb_title, fb_err = _download_instagram_direct(url, work_dir, cookies_file=cookies_file)
            if fb_path:
                return fb_path, fb_title, None
            # If fallback also failed, use original classified error

        return None, "", _classify_download_error(url, combined_err or last_line)

    title = "Reference Media"
    info_files = glob.glob(os.path.join(work_dir, "ref_download*.info.json"))
    if info_files:
        try:
            with open(info_files[0], "r", encoding="utf-8") as fh:
                meta = json.load(fh)
            title = str(meta.get("title") or meta.get("fulltitle") or title).strip()
        except Exception:
            pass

    media_candidates = [
        p
        for p in sorted(glob.glob(os.path.join(work_dir, "ref_download.*")))
        if not p.endswith(".info.json") and not p.endswith(".part")
    ]
    if not media_candidates:
        return None, title, "yt-dlp completed but produced no media file."

    return media_candidates[0], title, None


def _extract_full_audio(media_path: str, audio_idx: int, out_wav: str) -> float:
    """Extracts decodable audio stream to 48kHz stereo PCM16 WAV."""
    cmd = [
        FFMPEG_BIN,
        "-y",
        "-i",
        media_path,
        "-map",
        f"0:{audio_idx}",
        "-vn",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-c:a",
        "pcm_s16le",
        out_wav,
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=90)
    return _probe_media(out_wav)["duration"]


def _detect_video_shots(media_path: str, duration: float) -> Tuple[float, int, List[Tuple[float, float]]]:
    """Analyzes video stream with PySceneDetect (falling back to FFmpeg scdet) returning (avg_cut, count, intervals)."""
    if duration <= 0.5:
        return 0.0, 0, []
    try:
        from asr_engine import detect_scenes_pyscenedetect  # type: ignore
        sc_res = detect_scenes_pyscenedetect(media_path, threshold=24.0, min_scene_len_sec=0.45)
        if sc_res.get("ok") and sc_res.get("scenes"):
            scs = sc_res["scenes"]
            shot_intervals = [(round(float(s["start"]), 3), round(float(s["end"]), 3)) for s in scs]
            intervals = [max(0.3, float(s["duration"])) for s in scs]
            return round(sum(intervals) / max(len(intervals), 1), 2), len(scs), shot_intervals
    except Exception:
        pass

    cmd = [
        FFMPEG_BIN,
        "-i",
        media_path,
        "-vf",
        "fps=10,scale=320:-2,scdet=threshold=10",
        "-an",
        "-f",
        "null",
        "-",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
    except Exception:
        return 0.0, 0, []

    raw_cuts: List[float] = []
    for line in res.stderr.splitlines():
        if "lavfi.scd.time:" in line:
            m = re.search(r"lavfi\.scd\.time:\s*([\d\.]+)", line)
            if m:
                t_val = float(m.group(1))
                if 0.35 < t_val < duration - 0.25:
                    if not raw_cuts or (t_val - raw_cuts[-1]) >= 0.45:
                        raw_cuts.append(t_val)

    scene_count = len(raw_cuts) + 1
    if not raw_cuts:
        return round(duration, 2), 1, [(0.0, round(duration, 3))]

    boundaries = [0.0] + raw_cuts + [duration]
    shot_intervals = [(round(boundaries[i], 3), round(boundaries[i + 1], 3)) for i in range(len(boundaries) - 1)]
    intervals = [b - a for a, b in shot_intervals]
    avg_cut = sum(intervals) / max(len(intervals), 1)
    return round(avg_cut, 2), scene_count, shot_intervals


def _detect_video_cuts(media_path: str, duration: float) -> Tuple[float, int]:
    """Analyzes video stream with PySceneDetect (falling back to FFmpeg scdet) to estimate cut cadence."""
    avg_cut, scene_count, _ = _detect_video_shots(media_path, duration)
    return avg_cut, scene_count


def _analyze_reference_edit_style(
    media_path: str,
    has_video: bool,
    duration: float,
    avg_cut_sec: float,
    bpm: float,
    scene_count: int,
) -> Dict[str, Any]:
    """
    Analyze a reference Instagram Reel / YouTube Short's visual color palette, luminance,
    saturation, pacing, and BPM to produce a clonable style_profile.
    """
    luma_mean = 0.42
    sat_mean = 0.30
    warm_bias = 0.0
    contrast_est = 1.08

    if has_video and duration > 0.2:
        try:
            sample_span = min(duration, 30.0)
            sample_fps = 1.0 if sample_span <= 15.0 else round(15.0 / sample_span, 3)
            cmd = [
                FFMPEG_BIN, "-y", "-t", f"{sample_span:.2f}", "-i", media_path,
                "-vf", f"fps={sample_fps},scale=48:48:flags=area,format=rgb24",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
            ]
            res = subprocess.run(cmd, capture_output=True, timeout=20)
            raw = res.stdout or b""
            n_px = len(raw) // 3
            if n_px > 0:
                step = max(1, n_px // 2400)
                lumas: List[float] = []
                sats: List[float] = []
                warms: List[float] = []
                for idx in range(0, n_px * 3 - 2, 3 * step):
                    r_v = raw[idx] / 255.0
                    g_v = raw[idx + 1] / 255.0
                    b_v = raw[idx + 2] / 255.0
                    mx = max(r_v, g_v, b_v)
                    mn = min(r_v, g_v, b_v)
                    lumas.append(0.299 * r_v + 0.587 * g_v + 0.114 * b_v)
                    sats.append((mx - mn) / mx if mx > 0.01 else 0.0)
                    warms.append(r_v - b_v)
                if lumas:
                    luma_mean = sum(lumas) / len(lumas)
                    sat_mean = sum(sats) / len(sats)
                    warm_bias = sum(warms) / len(warms)
                    var = sum((x - luma_mean) ** 2 for x in lumas) / len(lumas)
                    std = math.sqrt(var)
                    contrast_est = round(min(1.18, max(1.02, 0.96 + std * 0.65)), 2)
        except Exception:
            pass

    has_multi_cuts = scene_count > 1 and avg_cut_sec > 0
    fast_cuts = has_multi_cuts and avg_cut_sec <= 2.3
    mid_cuts = has_multi_cuts and 2.3 < avg_cut_sec <= 3.8
    fast_pace = fast_cuts or (bpm >= 115.0 and (not has_multi_cuts or avg_cut_sec <= 4.5))
    mid_pace = (not fast_pace) and (mid_cuts or bpm >= 90.0)

    # Map measured visual tone & pacing -> Studio theme + caption animation + color grade
    if luma_mean >= 0.62 and sat_mean < 0.34:
        theme = "editorial-cream"
        tone_label = "Bright Editorial"
    elif luma_mean < 0.32 and sat_mean < 0.28:
        theme = "luxury-noir"
        tone_label = "Luxury Dark Noir"
    elif warm_bias > 0.06 or (sat_mean >= 0.38 and warm_bias > 0.01):
        theme = "hormozi-gold"
        tone_label = "High-Contrast Warm Gold"
    elif warm_bias < -0.04 or (luma_mean < 0.45 and sat_mean >= 0.32):
        theme = "cyber-neon"
        tone_label = "Moody Neon Contrast"
    else:
        theme = "creator-lime"
        tone_label = "Modern Creator Crisp"

    if fast_pace:
        if theme == "hormozi-gold":
            cap_style = "hormozi-pop"
        elif not fast_cuts and bpm >= 120.0:
            cap_style = "word-karaoke"
        else:
            cap_style = "ae-pop-bounce"
        trans_mode = "dynamic"
        vibe = "energetic"
        if fast_cuts:
            pace_label = f"Fast Cuts ({avg_cut_sec:.1f}s)"
        elif bpm >= 115.0:
            pace_label = f"High Energy ({int(round(bpm))} BPM)"
        else:
            pace_label = "Fast Flow"
    elif mid_pace:
        cap_style = "ae-typewriter-glow" if theme == "cyber-neon" else "ae-slide-box"
        trans_mode = "wipe"
        vibe = "premium" if theme in ("luxury-noir", "editorial-cream") else "energetic"
        if mid_cuts:
            pace_label = f"Crisp Cuts ({avg_cut_sec:.1f}s)"
        elif bpm >= 90.0:
            pace_label = f"Groove Flow ({int(round(bpm))} BPM)"
        else:
            pace_label = "Balanced Flow"
    else:
        cap_style = "ae-slide-box" if theme != "editorial-cream" else "slide-up"
        trans_mode = "fade"
        vibe = "calm" if theme == "editorial-cream" else "premium"
        pace_label = "Smooth Cinema Flow"

    grade_sat = round(min(1.22, max(0.88, 0.98 + (sat_mean - 0.28) * 0.65)), 2)
    grade_bright = round(min(0.04, max(-0.08, (luma_mean - 0.42) * 0.14)), 3)

    matched_skill_id = "layercut"
    matched_skill_name = "Layercut"
    try:
        from timeline_schema import get_pro_edit_skills  # type: ignore

        skills = get_pro_edit_skills()
        best_score = -1.0
        for sk in skills:
            score = 0.0
            if sk.get("theme") == theme:
                score += 4.0
            if sk.get("caption_style") == cap_style:
                score += 3.0
            if sk.get("vibe") == vibe:
                score += 2.0
            if sk.get("transition_mode") == trans_mode:
                score += 2.0
            if avg_cut_sec > 0:
                diff = abs(float(sk.get("cut_pace_sec") or 2.5) - avg_cut_sec)
                if diff <= 0.8:
                    score += 2.0
                elif diff <= 1.6:
                    score += 1.0
            if score > best_score:
                best_score = score
                matched_skill_id = str(sk["id"])
                matched_skill_name = str(sk["name"])
    except Exception:
        fallback_map = {
            "hormozi-gold": ("billboard", "Billboard"),
            "editorial-cream": ("vox_collage", "Vox Collage"),
            "luxury-noir": ("eclipse", "Eclipse"),
            "cyber-neon": ("spiral" if fast_pace else "aurora", "Spiral" if fast_pace else "Aurora"),
            "creator-lime": ("hinglish_viral" if cap_style == "word-karaoke" else "layercut", "Hinglish Viral" if cap_style == "word-karaoke" else "Layercut"),
        }
        matched_skill_id, matched_skill_name = fallback_map.get(theme, ("layercut", "Layercut"))

    return {
        "recommended_theme": theme,
        "recommended_caption_style": cap_style,
        "recommended_transition_mode": trans_mode,
        "recommended_vibe": vibe,
        "recommended_skill_id": matched_skill_id,
        "recommended_skill_name": matched_skill_name,
        "skill_id": matched_skill_id,
        "avg_cut_sec": round(avg_cut_sec, 2),
        "scene_count": int(scene_count),
        "bpm": round(bpm, 1),
        "color_grade": {
            "contrast": contrast_est,
            "saturation": grade_sat,
            "brightness": grade_bright,
        },
        "visual_metrics": {
            "luma_mean": round(luma_mean, 3),
            "saturation_mean": round(sat_mean, 3),
            "warm_bias": round(warm_bias, 3),
        },
        "summary": f"{tone_label} · {pace_label} · {cap_style}",
    }


def _read_wav_frames_mono_and_side(
    wav_path: str,
    step_sec: float = 0.20,
) -> Tuple[List[float], float, float]:
    """
    Reads PCM16 WAV in fixed step_sec chunks, returning:
    - rms_env: list of per-chunk RMS amplitudes [0..1]
    - stereo_side_ratio: RMS(L-R) / RMS(L+R) to check true stereo width
    - duration: exact WAV duration in seconds
    """
    with wave.open(wav_path, "rb") as wf:
        n_ch = wf.getnchannels()
        sw = wf.getsampwidth()
        sr = wf.getframerate()
        n_frames = wf.getnframes()
        if sw != 2 or sr <= 0 or n_frames <= 0:
            return [], 0.0, 0.0

        chunk_frames = max(1, int(round(sr * step_sec)))
        rms_env: List[float] = []
        mid_sq = 0.0
        side_sq = 0.0
        total_samples = 0

        while True:
            raw = wf.readframes(chunk_frames)
            if not raw:
                break
            count = len(raw) // 2
            samples = struct.unpack(f"<{count}h", raw)
            if n_ch >= 2:
                left = samples[0::n_ch]
                right = samples[1::n_ch]
                # Downsample by 4 for fast energy scanning (12kHz effective)
                l_ds = left[::4]
                r_ds = right[::4]
                chunk_sq = 0.0
                for lv, rv in zip(l_ds, r_ds):
                    mid = (lv + rv) * 0.5
                    side = (lv - rv) * 0.5
                    chunk_sq += mid * mid
                    mid_sq += mid * mid
                    side_sq += side * side
                    total_samples += 1
                n_ds = max(1, len(l_ds))
                rms_env.append(math.sqrt(chunk_sq / n_ds) / 32768.0)
            else:
                s_ds = samples[::4]
                chunk_sq = sum(float(v) * float(v) for v in s_ds)
                n_ds = max(1, len(s_ds))
                rms_env.append(math.sqrt(chunk_sq / n_ds) / 32768.0)
                mid_sq += chunk_sq
                total_samples += n_ds

        side_ratio = math.sqrt(side_sq / max(1.0, mid_sq)) if mid_sq > 0 else 0.0
        duration = n_frames / float(sr)
        return rms_env, side_ratio, duration


def _find_viral_drop_start(
    rms_env: List[float],
    step_sec: float,
    full_duration: float,
    slice_duration: float,
) -> float:
    """
    Finds the highest-energy / drop-impact window of length slice_duration,
    skipping dead intros and rewarding strong drop transitions.
    """
    if not rms_env or full_duration <= slice_duration + 0.35:
        return 0.0

    win_bins = max(1, int(round(slice_duration / step_sec)))
    if win_bins >= len(rms_env):
        return 0.0

    hook_bins = max(1, min(win_bins, int(round(2.0 / step_sec))))
    lookback_bins = max(1, int(round(1.5 / step_sec)))
    peak_rms = max(rms_env)
    silence_floor = max(0.01, peak_rms * 0.12)

    best_idx = 0
    best_score = -1.0
    max_start_idx = len(rms_env) - win_bins

    for idx in range(0, max_start_idx + 1):
        # Skip silent / near-silent starts unless the entire track is quiet
        if rms_env[idx] < silence_floor and idx + 1 < len(rms_env) and rms_env[idx + 1] < silence_floor:
            continue

        window_slice = rms_env[idx : idx + win_bins]
        avg_energy = sum(window_slice) / len(window_slice)
        opening_energy = sum(window_slice[:hook_bins]) / hook_bins

        # Reward an upward energy step right at window start (drop impact)
        if idx >= lookback_bins:
            prev_energy = sum(rms_env[idx - lookback_bins : idx]) / lookback_bins
            drop_jump = max(0.0, opening_energy - prev_energy)
        else:
            drop_jump = 0.0

        score = (0.60 * avg_energy) + (0.25 * opening_energy) + (0.35 * drop_jump)
        if score > best_score:
            best_score = score
            best_idx = idx

    return round(min(max(0.0, best_idx * step_sec), max(0.0, full_duration - slice_duration)), 3)


def _slice_and_process_bgm(
    full_wav: str,
    out_wav: str,
    start_sec: float,
    duration_sec: float,
    reduce_vocals: bool,
    stereo_side_ratio: float,
) -> bool:
    """Slices [start_sec, start_sec + duration_sec] and optionally attenuates center vocals."""
    end_sec = start_sec + duration_sec
    fade_in = min(0.12, duration_sec * 0.1)
    fade_out = min(0.25, duration_sec * 0.15)
    fade_out_st = max(0.0, duration_sec - fade_out)

    filters = [
        f"atrim=start={start_sec:.4f}:end={end_sec:.4f},asetpts=PTS-STARTPTS",
    ]
    if reduce_vocals:
        if stereo_side_ratio >= 0.08:
            # Keep sub-bass/kick (<180Hz) intact + extract stereo side instruments (>=180Hz)
            filter_complex = (
                f"[0:a]{filters[0]},asplit=2[m_in][s_in];"
                "[m_in]pan=stereo|c0=0.5*c0+0.5*c1|c1=0.5*c0+0.5*c1,lowpass=f=185,volume=0.85[low_bass];"
                "[s_in]pan=stereo|c0=0.75*c0-0.75*c1|c1=0.75*c1-0.75*c0,highpass=f=185,"
                "equalizer=f=1200:t=q:w=1.0:g=-3.0,volume=1.15[side_inst];"
                "[low_bass][side_inst]amix=inputs=2:duration=first:normalize=0,"
                f"afade=t=in:st=0:d={fade_in:.4f},afade=t=out:st={fade_out_st:.4f}:d={fade_out:.4f}[out]"
            )
            cmd = [
                FFMPEG_BIN, "-y", "-i", full_wav,
                "-filter_complex", filter_complex,
                "-map", "[out]",
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", out_wav,
            ]
            subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=60)
            return True
        else:
            # Mono or narrow-stereo source: carve vocal formants while keeping bass & groove
            filters.extend([
                "equalizer=f=1100:t=q:w=0.9:g=-8.0",
                "equalizer=f=2800:t=q:w=1.0:g=-7.0",
                "equalizer=f=95:t=q:w=0.9:g=2.5",
            ])

    filters.append(f"afade=t=in:st=0:d={fade_in:.4f}")
    filters.append(f"afade=t=out:st={fade_out_st:.4f}:d={fade_out:.4f}")

    cmd = [
        FFMPEG_BIN, "-y", "-i", full_wav,
        "-af", ",".join(filters),
        "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", out_wav,
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=60)
    return True


def _detect_bpm_and_beats(wav_path: str) -> Tuple[float, List[float]]:
    """
    Pure-Python onset-flux + autocorrelation BPM & beat grid detector on 48kHz PCM16 WAV.
    Returns (bpm, beat_times_in_seconds).
    """
    try:
        with wave.open(wav_path, "rb") as wf:
            n_ch = wf.getnchannels()
            sw = wf.getsampwidth()
            sr = wf.getframerate()
            n_frames = wf.getnframes()
            if sw != 2 or sr <= 0 or n_frames <= sr // 2:
                return 0.0, []

            hop_sec = 0.01  # 100 Hz onset resolution
            hop_frames = max(1, int(round(sr * hop_sec)))
            bass_lp = 0.0
            energies: List[float] = []

            while True:
                raw = wf.readframes(hop_frames)
                if not raw:
                    break
                count = len(raw) // 2
                samples = struct.unpack(f"<{count}h", raw)
                mono = samples[0::n_ch] if n_ch > 1 else samples
                # Stride by 4 -> 12kHz effective sample rate for speed
                step_samples = mono[::4]
                if not step_samples:
                    continue
                e_full = 0.0
                e_bass = 0.0
                for v in step_samples:
                    fv = v / 32768.0
                    bass_lp = 0.88 * bass_lp + 0.12 * fv
                    e_full += fv * fv
                    e_bass += bass_lp * bass_lp
                n_s = len(step_samples)
                energies.append(math.sqrt(e_full / n_s) + 1.5 * math.sqrt(e_bass / n_s))

            duration = n_frames / float(sr)
    except Exception:
        return 0.0, []

    if len(energies) < 60:
        return 0.0, []

    # Half-wave rectified onset strength
    onsets = [0.0] + [max(0.0, energies[i] - energies[i - 1]) for i in range(1, len(energies))]
    max_o = max(onsets)
    if max_o <= 0.008:
        return 0.0, []
    onsets = [o / max_o for o in onsets]

    # Autocorrelation across 68..172 BPM (lags 35..88 frames at 100Hz)
    best_lag = 50
    best_corr = -1.0
    for lag in range(35, min(89, len(onsets) // 2)):
        corr = 0.0
        n_pairs = len(onsets) - lag
        for i in range(n_pairs):
            corr += onsets[i] * onsets[i + lag]
        # Slight preference for typical Reels/music groove tempo 90-145 BPM
        bpm_cand = 60.0 / (lag * hop_sec)
        tempo_prior = 1.08 if 88.0 <= bpm_cand <= 148.0 else 0.96
        score = (corr / max(1, n_pairs)) * tempo_prior
        if score > best_corr:
            best_corr = score
            best_lag = lag

    bpm = 60.0 / (best_lag * hop_sec)
    # Normalize octave into friendly 78-156 BPM range if extreme
    if bpm < 76.0 and bpm * 2.0 <= 156.0:
        bpm *= 2.0
    elif bpm > 158.0 and bpm / 2.0 >= 76.0:
        bpm /= 2.0
    bpm = round(bpm, 1)

    beat_period = 60.0 / bpm
    period_frames = beat_period / hop_sec

    # Phase alignment maximizing onset sum on beat grid
    best_phase_frames = 0
    best_phase_score = -1.0
    max_phase = max(1, int(round(period_frames)))
    for ph in range(max_phase):
        ph_score = 0.0
        pos = float(ph)
        while pos < len(onsets):
            idx = int(round(pos))
            # Check +-20ms tolerance window around grid point
            lo = max(0, idx - 2)
            hi = min(len(onsets), idx + 3)
            ph_score += max(onsets[lo:hi])
            pos += period_frames
        if ph_score > best_phase_score:
            best_phase_score = ph_score
            best_phase_frames = ph

    beats: List[float] = []
    t = best_phase_frames * hop_sec
    while t < duration - 0.05:
        beats.append(round(t, 3))
        t += beat_period

    return bpm, beats


def _build_viral_decomposer_blueprint(
    shot_intervals: List[Tuple[float, float]],
    rms_env: List[float],
    step_sec: float,
    full_duration: float,
    bpm: float,
    trans_mode: str,
) -> Tuple[List[Dict[str, Any]], str, Dict[str, Any]]:
    """
    Decompose reference video/audio into a Viral Decomposer shot_breakdown +
    ReelMimic shot_blueprint + concise 1-line viral_mechanism formula.
    """
    dur = max(0.5, float(full_duration or 1.0))
    windows: List[Tuple[float, float]] = [
        (max(0.0, round(st, 3)), min(dur, round(en, 3)))
        for st, en in (shot_intervals or [])
        if en - st >= 0.35
    ]

    # For single-take talking heads or audio-only references, segment into clean energy/narrative beats
    if len(windows) <= 1:
        if dur <= 6.0:
            n_beats = 2
        elif dur <= 14.0:
            n_beats = 3
        else:
            n_beats = 4
        hook_end = round(min(2.6, max(1.5, dur * 0.20)), 3)
        rem = max(0.8, dur - hook_end)
        windows = [(0.0, hook_end)]
        cur = hook_end
        if n_beats == 2:
            windows.append((cur, round(dur, 3)))
        else:
            step = rem / float(n_beats - 1)
            for i in range(n_beats - 1):
                nxt = round(dur, 3) if i == n_beats - 2 else round(cur + step, 3)
                windows.append((cur, nxt))
                cur = nxt

    max_rms = max(rms_env) if rms_env else 1.0
    if max_rms <= 1e-5:
        max_rms = 1.0

    def _window_energy(st: float, en: float) -> float:
        if not rms_env or step_sec <= 0:
            return 0.65
        i0 = max(0, int(math.floor(st / step_sec)))
        i1 = min(len(rms_env), max(i0 + 1, int(math.ceil(en / step_sec))))
        seg = rms_env[i0:i1]
        if not seg:
            return 0.65
        mean_val = sum(seg) / len(seg)
        return round(min(1.0, max(0.05, mean_val / max_rms)), 3)

    total = len(windows)
    shot_breakdown: List[Dict[str, Any]] = []
    for idx, (st, en) in enumerate(windows):
        if idx == 0:
            fn = "Hook / Pattern Interrupt"
        elif idx == total - 1:
            fn = "Payoff / CTA"
        elif idx <= max(1, (total - 1) // 2):
            fn = "Setup / Tension"
        else:
            fn = "Proof / Value"
        s_dur = round(max(0.35, en - st), 2)
        shot_breakdown.append({
            "shot_id": idx + 1,
            "start": round(st, 3),
            "end": round(en, 3),
            "duration": s_dur,
            "function": fn,
            "energy": _window_energy(st, en),
        })

    durations = [s["duration"] for s in shot_breakdown]
    motions = [
        "punch-in" if (i == 0 or s["energy"] >= 0.70) else "slow-zoom-in"
        for i, s in enumerate(shot_breakdown)
    ]

    mode_key = str(trans_mode or "dynamic").strip().lower()
    dyn_cycle = ["wipeleft", "smoothleft", "cut"]
    transitions: List[str] = []
    for i in range(total):
        if i == 0:
            transitions.append("cut")
        elif mode_key == "wipe":
            transitions.append("wipeleft")
        elif mode_key == "circle":
            transitions.append("circleopen")
        elif mode_key == "fade":
            transitions.append("fade")
        elif mode_key == "cut":
            transitions.append("cut")
        else:
            transitions.append(dyn_cycle[(i - 1) % len(dyn_cycle)])

    shot_blueprint = {
        "durations": durations,
        "motions": motions,
        "transitions": transitions,
        "total_shots": total,
    }

    arc_short = " -> ".join(s["function"].split(" / ")[0] for s in shot_breakdown[:4])
    avg_d = sum(durations) / max(1, len(durations))
    bpm_tag = f" @ {int(round(bpm))} BPM" if bpm > 0 else ""
    viral_mechanism = (
        f"{total}-Shot Arc ({arc_short}) · {durations[0]:.1f}s Hook -> {avg_d:.1f}s Avg Beat{bpm_tag}"
    )

    return shot_breakdown, viral_mechanism, shot_blueprint


def extract_reference(
    source: str,
    work_dir: str,
    target_duration: float = 30.0,
    use_viral_drop: bool = True,
    start_offset: Optional[float] = None,
    reduce_vocals: bool = False,
) -> Dict[str, Any]:
    """
    Extracts reference audio/video from a URL (Instagram/YouTube/TikTok/direct) or local file,
    detects viral energy drop window, BPM & beat timestamps, optional vocal reduction, and video cut pacing.
    """
    os.makedirs(work_dir, exist_ok=True)
    src = str(source or "").strip()
    now_iso = _utc_now_iso()

    def _error_result(msg: str, src_type: str = "none", title: str = "") -> Dict[str, Any]:
        return {
            "ok": False,
            "title": title,
            "source_type": src_type,
            "audio_path": None,
            "full_audio_path": None,
            "duration": 0.0,
            "full_duration": 0.0,
            "viral_drop_start": 0.0,
            "bpm": 0.0,
            "beat_times": [],
            "detected_avg_cut_sec": 0.0,
            "detected_scene_count": 0,
            "vocal_reduced": bool(reduce_vocals),
            "style_profile": None,
            "shot_breakdown": [],
            "viral_mechanism": "",
            "shot_blueprint": {},
            "license_meta": {
                "source": "reference_media",
                "url": src if src_type == "url" else f"file://{os.path.basename(src)}",
                "license": "User-supplied reference media (personal/rights-cleared)",
                "recorded_at": now_iso,
            },
            "error": msg,
        }

    if not src:
        return _error_result("No reference URL or file path provided.")

    is_url = src.lower().startswith(("http://", "https://"))
    source_type = "url" if is_url else "file"

    if is_url:
        try:
            import security_utils
            safe_ok, safe_err = security_utils.is_safe_public_http_url(src)
            if not safe_ok:
                return _error_result(f"Blocked unsafe reference URL: {safe_err}", "url")
        except Exception as exc:
            return _error_result(f"URL validation failed: {exc}", "url")
        media_path, title, dl_err = _download_with_ytdlp(src, work_dir)
        if dl_err or not media_path:
            return _error_result(dl_err or "Failed to download reference URL.", "url", title)
    else:
        resolved = _resolve_path(src)
        if not resolved:
            return _error_result(f"Reference file not found: {src}", "file")
        media_path = resolved
        title = os.path.splitext(os.path.basename(media_path))[0]

    info = _probe_media(media_path)
    if not info["has_audio"] or info["audio_stream_index"] is None:
        return _error_result("Reference media contains no decodable audio stream.", source_type, title)

    full_wav = os.path.join(work_dir, "ref_full.wav")
    try:
        full_dur = _extract_full_audio(media_path, info["audio_stream_index"], full_wav)
    except Exception as exc:
        return _error_result(f"Audio extraction failed: {exc}", source_type, title)

    if full_dur <= 0.2:
        return _error_result("Extracted reference audio is empty or too short.", source_type, title)

    # Analyze video pacing if reference is a video
    detected_avg_cut_sec = 0.0
    detected_scene_count = 0
    raw_shot_intervals: List[Tuple[float, float]] = []
    if info["has_video"]:
        detected_avg_cut_sec, detected_scene_count, raw_shot_intervals = _detect_video_shots(media_path, full_dur)

    # Detect viral drop / high-energy hook window
    step_sec = 0.20
    rms_env, stereo_side_ratio, wav_dur = _read_wav_frames_mono_and_side(full_wav, step_sec=step_sec)
    effective_full_dur = wav_dur if wav_dur > 0 else full_dur
    slice_dur = min(effective_full_dur, max(1.0, float(target_duration or 30.0)))

    if start_offset is not None:
        try:
            explicit_start = float(start_offset)
        except (TypeError, ValueError):
            explicit_start = 0.0
        viral_drop_start = round(max(0.0, min(explicit_start, max(0.0, effective_full_dur - slice_dur))), 3)
    elif use_viral_drop:
        viral_drop_start = _find_viral_drop_start(rms_env, step_sec, effective_full_dur, slice_dur)
    else:
        viral_drop_start = 0.0

    bgm_wav = os.path.join(work_dir, "ref_bgm.wav")
    try:
        _slice_and_process_bgm(
            full_wav=full_wav,
            out_wav=bgm_wav,
            start_sec=viral_drop_start,
            duration_sec=slice_dur,
            reduce_vocals=bool(reduce_vocals),
            stereo_side_ratio=stereo_side_ratio,
        )
    except Exception as exc:
        return _error_result(f"Reference BGM slicing failed: {exc}", source_type, title)

    sliced_dur = _probe_media(bgm_wav)["duration"]
    bpm, beat_times = _detect_bpm_and_beats(bgm_wav)
    style_profile = _analyze_reference_edit_style(
        media_path=media_path,
        has_video=bool(info["has_video"]),
        duration=effective_full_dur,
        avg_cut_sec=detected_avg_cut_sec,
        bpm=bpm,
        scene_count=detected_scene_count,
    )
    shot_breakdown, viral_mechanism, shot_blueprint = _build_viral_decomposer_blueprint(
        shot_intervals=raw_shot_intervals,
        rms_env=rms_env,
        step_sec=step_sec,
        full_duration=effective_full_dur,
        bpm=bpm,
        trans_mode=style_profile.get("recommended_transition_mode", "dynamic"),
    )
    style_profile["shot_breakdown"] = shot_breakdown
    style_profile["viral_mechanism"] = viral_mechanism
    style_profile["shot_blueprint"] = shot_blueprint

    return {
        "ok": True,
        "title": title,
        "source_type": source_type,
        "audio_path": os.path.abspath(bgm_wav),
        "full_audio_path": os.path.abspath(full_wav),
        "duration": round(sliced_dur, 3),
        "full_duration": round(effective_full_dur, 3),
        "viral_drop_start": round(viral_drop_start, 3),
        "bpm": bpm,
        "beat_times": beat_times,
        "detected_avg_cut_sec": detected_avg_cut_sec,
        "detected_scene_count": detected_scene_count,
        "vocal_reduced": bool(reduce_vocals),
        "style_profile": style_profile,
        "shot_breakdown": shot_breakdown,
        "viral_mechanism": viral_mechanism,
        "shot_blueprint": shot_blueprint,
        "license_meta": {
            "source": "reference_url" if source_type == "url" else "reference_upload",
            "url": src if source_type == "url" else f"file://{os.path.basename(media_path)}",
            "license": "User-provided reference media",
            "recorded_at": now_iso,
        },
        "error": None,
    }
