"""
asr_engine.py — V4 Real MVP Engine:
- Real speech transcription via Whisper (FreeLLMAPI /v1/audio/transcriptions + local whisper CLI fallback)
- Real shot boundary detection via PySceneDetect (scenedetect 0.7.3 ContentDetector + FFmpeg scdet fallback)
- After Effects-style .ass (Advanced SubStation Alpha) subtitle generator with kinetic word tags
- Grammar/copy polish via LanguageTool (public free API or self-hosted URL)
- Open-source provider probes & adapters (aileak.zip/free: ComfyUI, ChatTTS, AudioCraft, Wan, Open-Sora, LanguageTool)
"""

from __future__ import annotations

import base64
import copy
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from xml.sax.saxutils import escape as xml_escape
from typing import Any, Dict, List, Optional, Tuple


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FFMPEG_BIN = "/opt/homebrew/bin/ffmpeg" if os.path.exists("/opt/homebrew/bin/ffmpeg") else (shutil.which("ffmpeg") or "ffmpeg")
FFPROBE_BIN = "/opt/homebrew/bin/ffprobe" if os.path.exists("/opt/homebrew/bin/ffprobe") else (shutil.which("ffprobe") or "ffprobe")

_FFMPEG_CAPS_CACHE: Optional[Dict[str, Any]] = None


def probe_ffmpeg_capabilities() -> Dict[str, Any]:
    """
    Inspect available FFmpeg text/scene filters cleanly.
    Homebrew FFmpeg on macOS typically lacks drawtext and libass (ass/subtitles),
    in which case Chromium/SVG burn-in handles visual captions while .ass files are exported.
    """
    global _FFMPEG_CAPS_CACHE
    if _FFMPEG_CAPS_CACHE is not None:
        return dict(_FFMPEG_CAPS_CACHE)

    caps: Dict[str, Any] = {
        "ffmpeg_available": bool(shutil.which(FFMPEG_BIN) or os.path.exists(FFMPEG_BIN)),
        "has_drawtext": False,
        "has_libass": False,
        "has_scdet": False,
        "subtitle_burn_engine": "chrome_cdp_svg",
    }
    try:
        res = subprocess.run([FFMPEG_BIN, "-hide_banner", "-filters"], capture_output=True, text=True, timeout=8)
        txt = res.stdout or ""
        caps["has_drawtext"] = bool(re.search(r"\bdrawtext\b", txt))
        caps["has_libass"] = bool(re.search(r"\b(?:ass|subtitles)\b", txt))
        caps["has_scdet"] = bool(re.search(r"\bscdet\b", txt))
        if caps["has_libass"]:
            caps["subtitle_burn_engine"] = "libass"
    except Exception:
        pass

    _FFMPEG_CAPS_CACHE = caps
    return dict(caps)


def _load_env(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    env: Dict[str, Any] = {}
    env_path = os.path.join(BASE_DIR, ".env")
    if os.path.exists(env_path):
        try:
            with open(env_path, "r", encoding="utf-8") as fh:
                for line in fh:
                    s = line.strip()
                    if not s or s.startswith("#") or "=" not in s:
                        continue
                    k, v = s.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
        except Exception:
            pass
    for k, v in os.environ.items():
        if v:
            env[k] = v
    if isinstance(config, dict):
        env.update({k: v for k, v in config.items() if v is not None})
    env.setdefault("LLM_BASE_URL", "http://127.0.0.1:31415/v1")
    env.setdefault("LANGUAGETOOL_URL", "https://api.languagetool.org/v2/check")
    return env


def _get_decodable_audio_idx(media_path: str) -> Optional[int]:
    """Return first audio stream index excluding unreadable Apple spatial audio (apple_apac)."""
    try:
        res = subprocess.run(
            [FFPROBE_BIN, "-v", "quiet", "-print_format", "json", "-show_streams", media_path],
            capture_output=True, text=True, check=True, timeout=12,
        )
        streams = json.loads(res.stdout).get("streams", [])
        for s in streams:
            if s.get("codec_type") != "audio":
                continue
            cname = str(s.get("codec_name") or "").lower()
            ctag = str(s.get("codec_tag_string") or "").lower()
            if "apac" in cname or "apac" in ctag:
                continue
            return int(s["index"])
    except Exception:
        pass
    return None


def _media_duration(media_path: str) -> float:
    try:
        res = subprocess.run(
            [FFPROBE_BIN, "-v", "quiet", "-print_format", "json", "-show_format", media_path],
            capture_output=True, text=True, check=True, timeout=10,
        )
        return float((json.loads(res.stdout).get("format") or {}).get("duration") or 0.0)
    except Exception:
        return 0.0


# ---------------------------------------------------------------------------
# 1. Whisper ASR Engine
# ---------------------------------------------------------------------------

_ISO_LANG_MAP = {
    "hinglish": "hi",
    "english": "en",
    "english-in": "en",
    "english-us": "en",
    "english-uk": "en",
    "hindi": "hi",
    "marathi": "mr",
    "tamil": "ta",
    "telugu": "te",
    "gujarati": "gu",
    "bengali": "bn",
    "punjabi": "pa",
    "spanish": "es",
    "french": "fr",
    "arabic": "ar",
    "japanese": "ja",
}


def _distribute_words_in_segment(text: str, seg_start: float, seg_end: float, seg_idx: int = 0) -> List[Dict[str, Any]]:
    words = [w.strip() for w in str(text or "").split() if w.strip()]
    if not words:
        return []
    span = max(0.15, float(seg_end) - float(seg_start))
    weights: List[float] = []
    for w in words:
        core = re.sub(r"[^\w\u0900-\u097F]", "", w)
        wt = max(2.0, len(core) + 1.4)
        if w.endswith((",", ";", ":")):
            wt += 1.2
        elif w.endswith((".", "!", "?", "।")):
            wt += 2.0
        weights.append(wt)
    total_w = sum(weights) or float(len(words))
    cursor = float(seg_start)
    out: List[Dict[str, Any]] = []
    for idx, w in enumerate(words):
        dur = span * (weights[idx] / total_w)
        nxt = float(seg_end) if idx == len(words) - 1 else min(float(seg_end), cursor + max(0.05, dur))
        out.append({
            "word": w,
            "start": round(cursor, 3),
            "end": round(max(cursor + 0.04, nxt), 3),
            "segment_id": seg_idx,
        })
        cursor = nxt
    return out


def _extract_16k_mono_wav(media_path: str, out_wav: str) -> bool:
    audio_idx = _get_decodable_audio_idx(media_path)
    if audio_idx is None:
        return False
    cmd = [
        FFMPEG_BIN, "-y", "-i", media_path,
        "-map", f"0:{audio_idx}",
        "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le",
        out_wav,
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=180)
        return os.path.exists(out_wav) and os.path.getsize(out_wav) > 1024
    except Exception:
        return False


def _split_wav_chunks(wav_path: str, chunk_dir: str, chunk_sec: int = 120) -> List[Tuple[str, float]]:
    """Split a long WAV into <= ~4MB 120s segments paired with exact cumulative start offsets."""
    dur = _media_duration(wav_path)
    size_bytes = os.path.getsize(wav_path) if os.path.exists(wav_path) else 0
    if dur <= chunk_sec and size_bytes <= 14 * 1024 * 1024:
        return [(wav_path, 0.0)]

    os.makedirs(chunk_dir, exist_ok=True)
    pattern = os.path.join(chunk_dir, "chunk_%03d.wav")
    cmd = [
        FFMPEG_BIN, "-y", "-i", wav_path,
        "-f", "segment", "-segment_time", str(chunk_sec),
        "-c", "copy", pattern,
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=120)
    except Exception:
        return [(wav_path, 0.0)]

    files = sorted(
        os.path.join(chunk_dir, fn)
        for fn in os.listdir(chunk_dir)
        if fn.startswith("chunk_") and fn.endswith(".wav")
    )
    if not files:
        return [(wav_path, 0.0)]

    chunks: List[Tuple[str, float]] = []
    offset = 0.0
    for fpath in files:
        cdur = _media_duration(fpath)
        if os.path.getsize(fpath) > 1024 and cdur > 0.05:
            chunks.append((fpath, round(offset, 3)))
            offset += cdur
    return chunks or [(wav_path, 0.0)]


def _transcribe_single_chunk_freellm(
    wav_path: str,
    base_url: str,
    api_key: str,
    iso_lang: Optional[str],
    language: Optional[str],
) -> Tuple[Optional[Dict[str, Any]], str]:
    if not base_url or not api_key:
        return None, "FreeLLMAPI credentials missing"
    boundary = "----WhisperBoundary98a71b"
    with open(wav_path, "rb") as fh:
        wav_bytes = fh.read()
    parts: List[bytes] = [
        (
            f'--{boundary}\r\n'
            f'Content-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
            f'Content-Type: audio/wav\r\n\r\n'
        ).encode("utf-8") + wav_bytes + b"\r\n",
        f'--{boundary}\r\nContent-Disposition: form-data; name="model"\r\n\r\nwhisper-1\r\n'.encode("utf-8"),
        f'--{boundary}\r\nContent-Disposition: form-data; name="response_format"\r\n\r\nverbose_json\r\n'.encode("utf-8"),
        f'--{boundary}\r\nContent-Disposition: form-data; name="timestamp_granularities[]"\r\n\r\nword\r\n'.encode("utf-8"),
    ]
    if iso_lang and str(language or "").lower() != "hinglish":
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="language"\r\n\r\n{iso_lang}\r\n'.encode("utf-8")
        )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    req = urllib.request.Request(
        f"{base_url}/audio/transcriptions",
        data=b"".join(parts),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=75) as resp:
            return json.loads(resp.read().decode("utf-8")), ""
    except urllib.error.HTTPError as exc:
        try:
            err_body = exc.read().decode("utf-8", errors="ignore")[:220]
        except Exception:
            err_body = ""
        return None, f"HTTP {exc.code}: {err_body or exc.reason}"
    except Exception as exc:
        return None, str(exc)


def _merge_whisper_chunk_payload(
    raw_data: Dict[str, Any],
    offset_sec: float,
    chunk_dur: float,
    language: Optional[str],
    seg_id_start: int,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], str]:
    raw_segs = raw_data.get("segments") or []
    clean_segs: List[Dict[str, Any]] = []
    words: List[Dict[str, Any]] = []
    for w in (raw_data.get("words") or []):
        wt = str(w.get("word") or "").strip()
        if wt:
            wst = round(offset_sec + float(w.get("start") or 0.0), 3)
            wen = round(max(wst + 0.04, offset_sec + float(w.get("end") or 0.0)), 3)
            words.append({"word": wt, "start": wst, "end": wen})
    cur_id = seg_id_start
    for sg in raw_segs:
        st = round(offset_sec + float(sg.get("start") or 0.0), 3)
        en = round(max(st + 0.15, offset_sec + float(sg.get("end") or (float(sg.get("start") or 0.0) + 1.0))), 3)
        txt = re.sub(r"\s+", " ", str(sg.get("text") or "")).strip()
        if not txt:
            continue
        clean_segs.append({"id": cur_id, "start": st, "end": en, "text": txt})
        if not raw_data.get("words"):
            words.extend(_distribute_words_in_segment(txt, st, en, cur_id))
        cur_id += 1
    full_txt = re.sub(r"\s+", " ", str(raw_data.get("text") or "")).strip()
    if full_txt and not clean_segs:
        end_t = round(offset_sec + max(1.0, chunk_dur), 3)
        clean_segs = [{"id": cur_id, "start": round(offset_sec, 3), "end": end_t, "text": full_txt}]
    if full_txt and not words:
        words = _distribute_words_in_segment(full_txt, round(offset_sec, 3), round(offset_sec + max(1.0, chunk_dur), 3), cur_id)
    return clean_segs, words, (full_txt or " ".join(s["text"] for s in clean_segs))


def transcribe_with_whisper(
    media_path: str,
    language: Optional[str] = None,
    config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Transcribe speech with chunked timestamps using Whisper:
    Tier 0: Groq Whisper (whisper-large-v3-turbo / v3) with auto 120s chunking for large videos
    Tier 1: FreeLLMAPI /v1/audio/transcriptions chunk fallback
    Tier 2: Local whisper / whisper-cpp CLI if installed
    Returns {ok, text, language, duration, segments, words, engine, chunks_total, chunks_ok, partial, error}.
    """
    if not media_path or not os.path.exists(media_path):
        return {"ok": False, "text": "", "language": "", "duration": 0.0, "segments": [], "words": [], "engine": "none", "chunks_total": 0, "chunks_ok": 0, "partial": False, "error": "Audio/video file not found"}

    cfg = _load_env(config)
    base_url = str(cfg.get("LLM_BASE_URL") or "").strip().rstrip("/")
    api_key = str(cfg.get("LLM_API_KEY") or "").strip()
    lang_norm = str(language or "").strip().lower()
    iso_lang = None if lang_norm == "hinglish" else _ISO_LANG_MAP.get(lang_norm, None)

    with tempfile.TemporaryDirectory(prefix="whisper_asr_") as tmp_dir:
        wav_path = os.path.join(tmp_dir, "asr_16k.wav")
        if not _extract_16k_mono_wav(media_path, wav_path):
            return {"ok": False, "text": "", "language": "", "duration": 0.0, "segments": [], "words": [], "engine": "none", "chunks_total": 0, "chunks_ok": 0, "partial": False, "error": "No decodable audio stream"}

        dur = _media_duration(wav_path)
        chunk_dir = os.path.join(tmp_dir, "chunks")
        os.makedirs(chunk_dir, exist_ok=True)
        chunks = _split_wav_chunks(wav_path, chunk_dir, chunk_sec=120)

        merged_segs: List[Dict[str, Any]] = []
        merged_words: List[Dict[str, Any]] = []
        merged_texts: List[str] = []
        engines_used: List[str] = []
        last_err = ""
        chunks_ok = 0

        try:
            import llm_router
        except Exception:
            llm_router = None  # type: ignore

        for ch_path, offset_sec in chunks:
            ch_dur = _media_duration(ch_path)
            chunk_payload: Optional[Dict[str, Any]] = None
            chunk_engine = ""

            if llm_router is not None:
                try:
                    groq_res = llm_router.transcribe_audio_groq(
                        ch_path,
                        language=("hinglish" if lang_norm == "hinglish" else iso_lang),
                        timeout=90.0,
                    )
                    if isinstance(groq_res, dict) and (groq_res.get("text") or groq_res.get("segments")):
                        chunk_payload = groq_res
                        chunk_engine = str(groq_res.get("_engine") or "groq/whisper-large-v3-turbo")
                    elif isinstance(groq_res, dict) and groq_res.get("_error"):
                        last_err = str(groq_res.get("_error"))
                except Exception as exc:
                    last_err = str(exc)

            if chunk_payload is None and base_url and api_key:
                fl_res, fl_err = _transcribe_single_chunk_freellm(ch_path, base_url, api_key, iso_lang, language)
                if isinstance(fl_res, dict) and (fl_res.get("text") or fl_res.get("segments")):
                    chunk_payload = fl_res
                    chunk_engine = "freellm_whisper"
                elif fl_err:
                    last_err = fl_err

            if chunk_payload is not None:
                c_segs, c_words, c_txt = _merge_whisper_chunk_payload(
                    chunk_payload,
                    offset_sec=offset_sec,
                    chunk_dur=ch_dur,
                    language=language,
                    seg_id_start=len(merged_segs) + 1,
                )
                merged_segs.extend(c_segs)
                merged_words.extend(c_words)
                if c_txt:
                    merged_texts.append(c_txt)
                if chunk_engine and chunk_engine not in engines_used:
                    engines_used.append(chunk_engine)
                chunks_ok += 1

        if chunks_ok > 0 and (merged_segs or merged_texts):
            return {
                "ok": True,
                "text": " ".join(merged_texts).strip(),
                "language": str(language or "auto"),
                "duration": round(dur, 3),
                "segments": merged_segs,
                "words": merged_words,
                "engine": "+".join(engines_used) or "groq/whisper",
                "chunks_total": len(chunks),
                "chunks_ok": chunks_ok,
                "partial": chunks_ok < len(chunks),
                "error": last_err if chunks_ok < len(chunks) else None,
            }

        # Tier 2: Local whisper / whisper-cpp CLI if present
        whisper_cli = shutil.which("whisper") or shutil.which("whisper-cli")
        if whisper_cli:
            try:
                out_json = os.path.join(tmp_dir, "asr_16k.json")
                if "whisper-cli" in os.path.basename(whisper_cli):
                    subprocess.run([whisper_cli, "-f", wav_path, "-oj", "-of", os.path.join(tmp_dir, "asr_16k")], capture_output=True, timeout=180)
                else:
                    subprocess.run([whisper_cli, wav_path, "--output_format", "json", "--output_dir", tmp_dir], capture_output=True, timeout=240)
                if os.path.exists(out_json):
                    with open(out_json, "r", encoding="utf-8") as fh:
                        jdata = json.load(fh)
                    txt = str(jdata.get("text") or "").strip()
                    segs = jdata.get("segments") or []
                    words = []
                    clean_segs = []
                    for i, s in enumerate(segs):
                        st = float(s.get("start") or 0.0)
                        en = float(s.get("end") or (st + 1.0))
                        stxt = str(s.get("text") or "").strip()
                        if stxt:
                            clean_segs.append({"id": i + 1, "start": round(st, 3), "end": round(en, 3), "text": stxt})
                            words.extend(_distribute_words_in_segment(stxt, st, en, i + 1))
                    return {
                        "ok": True,
                        "text": txt,
                        "language": str(jdata.get("language") or "auto"),
                        "duration": round(dur, 3),
                        "segments": clean_segs,
                        "words": words,
                        "engine": "local_whisper",
                        "chunks_total": 1,
                        "chunks_ok": 1,
                        "partial": False,
                        "error": None,
                    }
            except Exception as exc2:
                last_err = str(exc2)

        return {
            "ok": False,
            "text": "",
            "language": "",
            "duration": round(dur, 3),
            "segments": [],
            "words": [],
            "engine": "none",
            "chunks_total": len(chunks),
            "chunks_ok": chunks_ok,
            "partial": False,
            "error": last_err or "Transcription unavailable across configured providers",
        }


# ---------------------------------------------------------------------------
# 2. PySceneDetect Shot Cut Detection
# ---------------------------------------------------------------------------

def detect_scenes_pyscenedetect(
    video_path: str,
    threshold: float = 27.0,
    min_scene_len_sec: float = 0.7,
) -> Dict[str, Any]:
    """
    Detect visual shot boundaries using PySceneDetect (scenedetect 0.7.3 ContentDetector).
    Falls back to FFmpeg scdet filter if OpenCV/scenedetect cannot decode a codec.
    Returns {ok, engine, duration, scenes: [{index, start, end, duration}]}.
    """
    if not video_path or not os.path.exists(video_path):
        return {"ok": False, "engine": "none", "duration": 0.0, "scenes": [], "error": "Video not found"}

    dur = _media_duration(video_path)
    try:
        from scenedetect import ContentDetector, SceneManager, open_video  # type: ignore

        video = open_video(video_path)
        fps = float(video.frame_rate or 30.0)
        sm = SceneManager()
        sm.add_detector(ContentDetector(threshold=float(threshold), min_scene_len=max(6, int(round(min_scene_len_sec * fps)))))
        sm.detect_scenes(video, show_progress=False)
        scene_list = sm.get_scene_list()
        del video
        out_scenes: List[Dict[str, Any]] = []
        for idx, (st_tc, en_tc) in enumerate(scene_list):
            st = round(max(0.0, float(st_tc.get_seconds())), 3)
            en = round(float(en_tc.get_seconds()), 3)
            if en - st >= 0.25:
                out_scenes.append({"index": len(out_scenes) + 1, "start": st, "end": en, "duration": round(en - st, 3)})
        if not out_scenes and dur > 0.2:
            out_scenes = [{"index": 1, "start": 0.0, "end": round(dur, 3), "duration": round(dur, 3)}]
        return {
            "ok": True,
            "engine": "pyscenedetect",
            "duration": round(dur, 3),
            "scenes": out_scenes,
            "error": None,
        }
    except Exception:
        pass

    # Fallback: FFmpeg scdet filter
    try:
        res = subprocess.run(
            [FFMPEG_BIN, "-i", video_path, "-vf", "scdet=threshold=10", "-an", "-f", "null", "-"],
            capture_output=True, text=True, timeout=60,
        )
        cuts: List[float] = [0.0]
        for m in re.finditer(r"lavfi\.scd\.time[:=]\s*(\d+(?:\.\d+)?)", res.stderr or ""):
            t = round(float(m.group(1)), 3)
            if t - cuts[-1] >= min_scene_len_sec and t < max(0.0, dur - 0.3):
                cuts.append(t)
        if dur > 0.2:
            cuts.append(round(dur, 3))
        scenes_ff: List[Dict[str, Any]] = []
        for idx in range(len(cuts) - 1):
            st, en = cuts[idx], cuts[idx + 1]
            if en - st >= 0.25:
                scenes_ff.append({"index": len(scenes_ff) + 1, "start": st, "end": en, "duration": round(en - st, 3)})
        if not scenes_ff and dur > 0.2:
            scenes_ff = [{"index": 1, "start": 0.0, "end": round(dur, 3), "duration": round(dur, 3)}]
        return {
            "ok": True,
            "engine": "ffmpeg_scdet",
            "duration": round(dur, 3),
            "scenes": scenes_ff,
            "error": None,
        }
    except Exception as exc:
        return {"ok": False, "engine": "none", "duration": round(dur, 3), "scenes": [], "error": str(exc)}


# ---------------------------------------------------------------------------
# 3. LanguageTool Grammar & Polish
# ---------------------------------------------------------------------------

def polish_text_languagetool(
    text: str,
    language: str = "en-US",
    config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Run LanguageTool grammar/punctuation check (free hosted API or self-hosted URL).
    Safe no-op if offline or non-Latin/Hinglish script where English rules would over-correct.
    """
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return {"ok": True, "text": "", "applied": 0, "engine": "none"}

    norm_lang = str(language or "en-US").strip().lower()
    lt_lang_map = {
        "english": "en-US",
        "english-us": "en-US",
        "en-us": "en-US",
        "english-uk": "en-GB",
        "en-gb": "en-GB",
        "english-in": "en-US",
        "spanish": "es",
        "french": "fr",
    }
    lt_code = lt_lang_map.get(norm_lang)
    if not lt_code:
        # Don't mangle Hinglish or Indic scripts with English-only grammar rules
        return {"ok": True, "text": clean, "applied": 0, "engine": "skipped_multilingual"}

    cfg = _load_env(config)
    lt_url = str(cfg.get("LANGUAGETOOL_URL") or "https://api.languagetool.org/v2/check").strip()
    try:
        payload = urllib.parse.urlencode({"text": clean, "language": lt_code}).encode("utf-8")
        req = urllib.request.Request(lt_url, data=payload, headers={"User-Agent": "BriefSeVideo/4.0"}, method="POST")
        with urllib.request.urlopen(req, timeout=4.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        matches = sorted(data.get("matches") or [], key=lambda m: int(m.get("offset", 0)), reverse=True)
        out_chars = list(clean)
        applied = 0
        for m in matches:
            rule_cat = str(((m.get("rule") or {}).get("category") or {}).get("id") or "").upper()
            # Skip aggressive style/casing edits on short punchy hook copy; apply clear typos/grammar
            if rule_cat not in ("TYPOS", "GRAMMAR", "PUNCTUATION", "CASING"):
                continue
            reps = m.get("replacements") or []
            if not reps:
                continue
            off = int(m.get("offset", 0))
            length = int(m.get("length", 0))
            rep_val = str(reps[0].get("value") or "")
            if length > 0 and rep_val and off + length <= len(out_chars):
                out_chars[off : off + length] = list(rep_val)
                applied += 1
        return {"ok": True, "text": "".join(out_chars), "applied": applied, "engine": "languagetool"}
    except Exception:
        return {"ok": True, "text": clean, "applied": 0, "engine": "offline_passthrough"}


# ---------------------------------------------------------------------------
# 4. After Effects Style .ASS Subtitle Generator
# ---------------------------------------------------------------------------

def _ass_time(sec: float) -> str:
    s = max(0.0, float(sec))
    h = int(s // 3600)
    m = int((s % 3600) // 60)
    rem = s % 60.0
    return f"{h}:{m:02d}:{rem:05.2f}"


def _hex_to_ass_bgr(hex_rgb: str, alpha: str = "00") -> str:
    h = str(hex_rgb or "#C5F849").strip().lstrip("#")
    if len(h) != 6:
        h = "C5F849"
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha}{b}{g}{r}".upper()


_THEME_ACCENT_HEX = {
    "creator-lime": "#C5F849",
    "hormozi-gold": "#FACC15",
    "luxury-noir": "#E2B857",
    "cyber-neon": "#22D3EE",
    "editorial-cream": "#C5F849",
}


def _escape_ass_text(word: str) -> str:
    return str(word or "").replace("\\", "/").replace("{", "(").replace("}", ")")


def generate_ass_subtitles(
    word_timestamps: List[Dict[str, Any]],
    output_ass: str,
    width: int = 1080,
    height: int = 1920,
    style: str = "ae-pop-bounce",
    theme: str = "creator-lime",
) -> str:
    """
    Generate a full After Effects / Aegisub .ASS subtitle script with kinetic word pop,
    slide-box pill backing, typewriter glow, or smooth \\kf karaoke fill.
    """
    os.makedirs(os.path.dirname(os.path.abspath(output_ass)), exist_ok=True)
    accent_bgr = _hex_to_ass_bgr(_THEME_ACCENT_HEX.get(theme, "#C5F849"), "00")
    white_bgr = "&H00FFFFFF"
    outline_bgr = "&H00120F0A"
    back_bgr = "&H80000000"
    box_back_bgr = "&H990B0E14"
    font_size = 76 if height >= width else 64
    margin_v = 360 if height >= width else 130
    norm_style = str(style or "ae-pop-bounce").strip().lower()

    header = f"""[Script Info]
Title: Brief se Video — After Effects Style Subtitles
ScriptType: v4.00+
WrapStyle: 0
ScaledBorderAndShadow: yes
PlayResX: {int(width)}
PlayResY: {int(height)}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial Black,{font_size},{white_bgr},{accent_bgr},{outline_bgr},{back_bgr},-1,0,0,0,100,100,1,0,1,6,3,2,60,60,{margin_v},1
Style: SlideBox,Arial Black,{font_size},{white_bgr},{accent_bgr},{box_back_bgr},{box_back_bgr},-1,0,0,0,100,100,1,0,3,16,0,2,60,60,{margin_v},1
Style: Karaoke,Arial Black,{font_size},{accent_bgr},{white_bgr},{outline_bgr},{back_bgr},-1,0,0,0,100,100,1,0,1,6,3,2,60,60,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    clean_words: List[Dict[str, Any]] = []
    for w in (word_timestamps or []):
        wt = str(w.get("word") or "").strip()
        if not wt:
            continue
        st = max(0.0, float(w.get("start") or 0.0))
        en = max(st + 0.06, float(w.get("end") or (st + 0.25)))
        if clean_words and st < clean_words[-1]["start"]:
            st = clean_words[-1]["start"]
            en = max(st + 0.06, en)
        clean_words.append({"word": wt, "start": st, "end": en})

    raw_events: List[Tuple[float, float, str, str]] = []
    chunk_size = 4

    if norm_style == "word-karaoke":
        for c_start in range(0, len(clean_words), chunk_size):
            chunk = clean_words[c_start : c_start + chunk_size]
            if not chunk:
                continue
            chunk_st = chunk[0]["start"]
            chunk_en = max(chunk_st + 0.15, chunk[-1]["end"])
            if c_start + chunk_size < len(clean_words):
                next_st = clean_words[c_start + chunk_size]["start"]
                if next_st > chunk_st:
                    chunk_en = max(chunk_en, min(next_st, chunk_en))
            k_parts: List[str] = []
            for idx, w in enumerate(chunk):
                w_st = w["start"]
                w_en = chunk[idx + 1]["start"] if idx + 1 < len(chunk) else chunk_en
                dur_cs = max(6, int(round(max(0.06, w_en - w_st) * 100)))
                txt = _escape_ass_text(w["word"])
                k_parts.append(f"{{\\kf{dur_cs}}}{txt}")
            raw_events.append((chunk_st, chunk_en, "Karaoke", "{\\fad(45,35)}" + " ".join(k_parts)))
    else:
        ass_style_name = "SlideBox" if norm_style == "ae-slide-box" else "Default"
        for c_start in range(0, len(clean_words), chunk_size):
            chunk = clean_words[c_start : c_start + chunk_size]
            if not chunk:
                continue
            for active_i, active_w in enumerate(chunk):
                st = active_w["start"]
                if active_i + 1 < len(chunk):
                    en = max(st + 0.06, chunk[active_i + 1]["start"])
                else:
                    en = max(st + 0.12, active_w["end"])
                if en <= st:
                    en = st + 0.12

                parts: List[str] = []
                for j, w in enumerate(chunk):
                    txt = _escape_ass_text(w["word"])
                    if j == active_i:
                        if norm_style in ("ae-pop-bounce", "hormozi-pop", "two-tier-lime"):
                            parts.append(f"{{\\1c{accent_bgr}\\t(0,95,\\fscx118\\fscy118)\\t(95,200,\\fscx100\\fscy100)}}{txt}{{\\r{ass_style_name}}}")
                        elif norm_style == "ae-typewriter-glow":
                            parts.append(f"{{\\1c{accent_bgr}\\blur3}}{txt}{{\\r{ass_style_name}}}")
                        elif norm_style == "ae-slide-box":
                            parts.append(f"{{\\1c{accent_bgr}\\t(0,110,\\fscx108\\fscy108)\\t(110,210,\\fscx100\\fscy100)}}{txt}{{\\r{ass_style_name}}}")
                        else:
                            parts.append(f"{{\\1c{accent_bgr}}}{txt}{{\\r{ass_style_name}}}")
                    elif j < active_i:
                        parts.append(txt)
                    else:
                        if norm_style == "ae-typewriter-glow":
                            continue
                        parts.append(f"{{\\alpha&H55&}}{txt}{{\\alpha&H00&}}")

                if active_i == 0:
                    anim_prefix = "{\\fad(60,40)}" if norm_style == "ae-slide-box" else "{\\fad(45,35)}"
                else:
                    anim_prefix = ""
                raw_events.append((st, en, ass_style_name, f"{anim_prefix}{' '.join(parts)}"))

    # Clamp overlapping Dialogue end times so consecutive lines never stack on screen
    lines: List[str] = []
    for idx, (st, en, st_name, txt_body) in enumerate(raw_events):
        if idx + 1 < len(raw_events):
            nxt_st = raw_events[idx + 1][0]
            if en > nxt_st and nxt_st > st + 0.04:
                en = nxt_st
        lines.append(f"Dialogue: 0,{_ass_time(st)},{_ass_time(en)},{st_name},,0,0,0,,{txt_body}")

    with open(output_ass, "w", encoding="utf-8") as fh:
        fh.write(header + ("\n".join(lines) + "\n" if lines else ""))
    return os.path.abspath(output_ass)


# ---------------------------------------------------------------------------
# 5. Open-Source Provider Probes & Adapters (aileak.zip/free integrations)
# ---------------------------------------------------------------------------

def _http_probe(url: str, timeout: float = 0.45) -> bool:
    if not url or not str(url).startswith(("http://", "https://")):
        return False
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "BriefSeVideo/4.0"}, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 500
    except urllib.error.HTTPError as exc:
        return exc.code < 500
    except Exception:
        return False


def _probe_service(url: str, paths: Tuple[str, ...] = ("/health", ""), timeout: float = 0.45) -> bool:
    base = str(url or "").strip().rstrip("/")
    if not base:
        return False
    for suffix in paths:
        if _http_probe(f"{base}{suffix}", timeout=timeout):
            return True
    return False


def probe_open_providers(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Probe local/hosted open-source AI providers referenced from aileak.zip/free:
    ComfyUI, ChatTTS, AudioCraft, Wan, Open-Sora, LanguageTool + Whisper, PySceneDetect & FFmpeg text capabilities.
    """
    cfg = _load_env(config)
    pyscene_ok = False
    pyscene_ver = None
    try:
        import scenedetect  # type: ignore
        pyscene_ok = True
        pyscene_ver = getattr(scenedetect, "__version__", None)
    except Exception:
        pyscene_ok = False

    ff_caps = probe_ffmpeg_capabilities()

    comfy_url = str(cfg.get("COMFYUI_URL") or "").strip()
    chattts_url = str(cfg.get("CHATTTS_URL") or "").strip()
    audiocraft_url = str(cfg.get("AUDIOCRAFT_URL") or "").strip()
    wan_url = str(cfg.get("WAN_VIDEO_URL") or "").strip()
    opensora_url = str(cfg.get("OPENSORA_URL") or "").strip()
    lt_url = str(cfg.get("LANGUAGETOOL_URL") or "https://api.languagetool.org/v2/check").strip()

    freellm_base = str(cfg.get("LLM_BASE_URL") or "http://127.0.0.1:31415/v1").rstrip("/")
    freellm_up = _http_probe(f"{freellm_base}/models", timeout=0.5)
    whisper_cli = shutil.which("whisper") or shutil.which("whisper-cli")
    groq_whisper = False
    try:
        import llm_router
        groq_whisper = bool(llm_router.load_key_pool().get("groq"))
    except Exception:
        pass

    return {
        "whisper": {
            "active": groq_whisper or freellm_up or bool(whisper_cli),
            "backend": "groq_whisper" if groq_whisper else ("freellm_whisper" if freellm_up else ("local_whisper" if whisper_cli else "none")),
            "endpoint": "https://api.groq.com/openai/v1/audio/transcriptions" if groq_whisper else (f"{freellm_base}/audio/transcriptions" if freellm_up else None),
        },
        "pyscenedetect": {
            "active": pyscene_ok,
            "version": pyscene_ver,
            "fallback": "ffmpeg_scdet" if ff_caps["has_scdet"] else "none",
        },
        "ass_subtitles": {
            "active": True,
            "burn_engine": "libass" if ff_caps["has_libass"] else "chrome_cdp_and_ass_export",
            "ffmpeg_libass": ff_caps["has_libass"],
            "ffmpeg_drawtext": ff_caps["has_drawtext"],
            "styles": ["ae-pop-bounce", "ae-typewriter-glow", "ae-slide-box", "word-karaoke"],
            "note": (
                "FFmpeg libass filter available"
                if ff_caps["has_libass"]
                else "FFmpeg lacks drawtext/libass; Chromium SVG burn-in active with .ass export"
            ),
        },
        "srt_subtitles": {"active": True, "formats": ["srt", "ass"]},
        "ffmpeg_capabilities": ff_caps,
        "languagetool": {
            "active": bool(lt_url),
            "configured": bool(lt_url),
            "url": lt_url,
            "mode": "public_api" if "api.languagetool.org" in lt_url else "self_hosted",
        },
        "comfyui": {
            "active": bool(comfy_url and _probe_service(comfy_url, ("/system_stats", ""))),
            "configured": bool(comfy_url),
            "env_key": "COMFYUI_URL",
            "adapter": "generate_comfyui_image",
        },
        "chattts": {
            "active": bool(chattts_url and _probe_service(chattts_url)),
            "configured": bool(chattts_url),
            "env_key": "CHATTTS_URL",
            "adapter": "generate_chattts_speech",
        },
        "audiocraft": {
            "active": bool(audiocraft_url and _probe_service(audiocraft_url)),
            "configured": bool(audiocraft_url),
            "env_key": "AUDIOCRAFT_URL",
            "adapter": "generate_audiocraft_audio",
        },
        "wan_video": {
            "active": bool(wan_url and _probe_service(wan_url)),
            "configured": bool(wan_url),
            "env_key": "WAN_VIDEO_URL",
            "adapter": "generate_wan_or_opensora_video",
        },
        "open_sora": {
            "active": bool(opensora_url and _probe_service(opensora_url)),
            "configured": bool(opensora_url),
            "env_key": "OPENSORA_URL",
            "adapter": "generate_wan_or_opensora_video",
        },
        "catalog_source": "https://aileak.zip/free",
    }


def _is_valid_image_bytes(raw: bytes) -> bool:
    if not raw or len(raw) < 64:
        return False
    return (
        raw.startswith(b"\x89PNG\r\n\x1a\n")
        or raw.startswith(b"\xff\xd8\xff")
        or (raw[:4] == b"RIFF" and raw[8:12] == b"WEBP")
    )


def _download_bytes(url: str, timeout: float = 20.0) -> Optional[bytes]:
    if not url or not str(url).startswith(("http://", "https://")):
        return None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "BriefSeVideo/4.0"}, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except Exception:
        return None


def _convert_audio_to_wav(src_audio: str, out_wav: str) -> bool:
    try:
        subprocess.run(
            [FFMPEG_BIN, "-y", "-i", src_audio, "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", out_wav],
            check=True, capture_output=True, text=True, timeout=30,
        )
        return os.path.exists(out_wav) and os.path.getsize(out_wav) > 512
    except Exception:
        return False


def generate_comfyui_image(
    prompt: str,
    out_path: str,
    width: int = 768,
    height: int = 1344,
    config: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """Optional ComfyUI / SD-compatible REST image adapter when COMFYUI_URL is configured."""
    cfg = _load_env(config)
    base = str(cfg.get("COMFYUI_URL") or "").strip().rstrip("/")
    if not base:
        return None
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)

    # Try REST wrapper endpoints (/api/generate, /sdapi/v1/txt2img)
    for endpoint, payload in (
        (f"{base}/api/generate", {"prompt": prompt, "width": width, "height": height}),
        (f"{base}/sdapi/v1/txt2img", {"prompt": prompt, "width": width, "height": height, "steps": 20}),
    ):
        try:
            req = urllib.request.Request(
                endpoint,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw_resp = resp.read()
            if _is_valid_image_bytes(raw_resp):
                with open(out_path, "wb") as fh:
                    fh.write(raw_resp)
                return out_path
            d = json.loads(raw_resp.decode("utf-8"))
            b64 = (
                d.get("image_b64")
                or (d.get("images") or [None])[0]
                or (d.get("data") or [{}])[0].get("b64_json")
            )
            if b64:
                img_bytes = base64.b64decode(str(b64).split(",", 1)[-1])
                if _is_valid_image_bytes(img_bytes):
                    with open(out_path, "wb") as fh:
                        fh.write(img_bytes)
                    return out_path
            img_url = d.get("image_url") or d.get("url") or (d.get("data") or [{}])[0].get("url")
            if img_url:
                img_bytes = _download_bytes(str(img_url))
                if img_bytes and _is_valid_image_bytes(img_bytes):
                    with open(out_path, "wb") as fh:
                        fh.write(img_bytes)
                    return out_path
        except Exception:
            continue
    return None


def generate_chattts_speech(
    text: str,
    out_wav: str,
    voice: Optional[str] = None,
    speed: float = 1.0,
    config: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """Optional ChatTTS neural speech adapter when CHATTTS_URL is configured."""
    cfg = _load_env(config)
    base = str(cfg.get("CHATTTS_URL") or "").strip().rstrip("/")
    if not base or not str(text or "").strip():
        return None
    os.makedirs(os.path.dirname(os.path.abspath(out_wav)), exist_ok=True)

    payload: Dict[str, Any] = {"text": str(text).strip(), "speed": float(speed or 1.0)}
    if voice:
        payload["voice"] = str(voice)

    for endpoint in (f"{base}/tts", f"{base}/generate", f"{base}/v1/audio/speech"):
        try:
            req = urllib.request.Request(
                endpoint,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
            if raw[:4] in (b"RIFF", b"ID3", b"fLaC", b"OggS") or raw[:2] == b"\xff\xfb":
                with tempfile.NamedTemporaryFile(suffix=".audio", delete=False) as tf:
                    tf.write(raw)
                    tmp_in = tf.name
                try:
                    if _convert_audio_to_wav(tmp_in, out_wav):
                        return out_wav
                finally:
                    if os.path.exists(tmp_in):
                        os.remove(tmp_in)
            else:
                d = json.loads(raw.decode("utf-8"))
                b64 = d.get("audio_b64") or d.get("wav_b64") or d.get("audio")
                aud_bytes = base64.b64decode(str(b64).split(",", 1)[-1]) if b64 else _download_bytes(str(d.get("audio_url") or d.get("url") or ""))
                if aud_bytes and len(aud_bytes) > 128:
                    with tempfile.NamedTemporaryFile(suffix=".audio", delete=False) as tf:
                        tf.write(aud_bytes)
                        tmp_in = tf.name
                    try:
                        if _convert_audio_to_wav(tmp_in, out_wav):
                            return out_wav
                    finally:
                        if os.path.exists(tmp_in):
                            os.remove(tmp_in)
        except Exception:
            continue
    return None


def generate_audiocraft_audio(
    prompt: str,
    out_wav: str,
    duration: float = 10.0,
    config: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """Optional AudioCraft / MusicGen adapter when AUDIOCRAFT_URL is configured."""
    cfg = _load_env(config)
    base = str(cfg.get("AUDIOCRAFT_URL") or "").strip().rstrip("/")
    if not base or not str(prompt or "").strip():
        return None
    os.makedirs(os.path.dirname(os.path.abspath(out_wav)), exist_ok=True)

    payload = {"prompt": str(prompt).strip(), "duration": max(2.0, min(30.0, float(duration or 10.0)))}
    for endpoint in (f"{base}/generate", f"{base}/musicgen"):
        try:
            req = urllib.request.Request(
                endpoint,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=45) as resp:
                raw = resp.read()
            if raw[:4] in (b"RIFF", b"ID3", b"fLaC", b"OggS") or raw[:2] == b"\xff\xfb":
                with tempfile.NamedTemporaryFile(suffix=".audio", delete=False) as tf:
                    tf.write(raw)
                    tmp_in = tf.name
                try:
                    if _convert_audio_to_wav(tmp_in, out_wav):
                        return out_wav
                finally:
                    if os.path.exists(tmp_in):
                        os.remove(tmp_in)
            else:
                d = json.loads(raw.decode("utf-8"))
                b64 = d.get("audio_b64") or d.get("wav_b64") or d.get("audio")
                aud_bytes = base64.b64decode(str(b64).split(",", 1)[-1]) if b64 else _download_bytes(str(d.get("audio_url") or d.get("url") or ""))
                if aud_bytes and len(aud_bytes) > 128:
                    with tempfile.NamedTemporaryFile(suffix=".audio", delete=False) as tf:
                        tf.write(aud_bytes)
                        tmp_in = tf.name
                    try:
                        if _convert_audio_to_wav(tmp_in, out_wav):
                            return out_wav
                    finally:
                        if os.path.exists(tmp_in):
                            os.remove(tmp_in)
        except Exception:
            continue
    return None


def generate_wan_or_opensora_video(prompt: str, out_mp4: str, duration: float = 3.5, config: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Optional Wan / Open-Sora video server adapter when WAN_VIDEO_URL or OPENSORA_URL is configured."""
    cfg = _load_env(config)
    os.makedirs(os.path.dirname(os.path.abspath(out_mp4)), exist_ok=True)
    for key in ("WAN_VIDEO_URL", "OPENSORA_URL"):
        base = str(cfg.get(key) or "").strip().rstrip("/")
        if not base:
            continue
        for endpoint in (f"{base}/generate", f"{base}/api/generate"):
            try:
                req = urllib.request.Request(
                    endpoint,
                    data=json.dumps({"prompt": prompt, "duration": duration}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=45) as resp:
                    raw = resp.read()
                if b"ftyp" in raw[:32]:
                    with open(out_mp4, "wb") as fh:
                        fh.write(raw)
                    return out_mp4
                d = json.loads(raw.decode("utf-8"))
                b64 = d.get("video_b64") or (d.get("data") or [{}])[0].get("b64_json")
                vid_bytes = base64.b64decode(str(b64).split(",", 1)[-1]) if b64 else _download_bytes(str(d.get("video_url") or d.get("url") or ""))
                if vid_bytes and b"ftyp" in vid_bytes[:32]:
                    with open(out_mp4, "wb") as fh:
                        fh.write(vid_bytes)
                    return out_mp4
            except Exception:
                continue
    return None


# ---------------------------------------------------------------------------
# 6. Captik .SRT Subtitles & Auto Jump-Cut Silence Detection
# ---------------------------------------------------------------------------

def _srt_time(sec: float) -> str:
    ms_total = max(0, int(round(float(sec) * 1000.0)))
    h = ms_total // 3_600_000
    ms_total %= 3_600_000
    m = ms_total // 60_000
    ms_total %= 60_000
    s = ms_total // 1000
    ms = ms_total % 1000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def generate_srt_subtitles(
    word_timestamps: List[Dict[str, Any]],
    out_srt_path: str,
    words_per_cue: int = 4,
) -> Dict[str, Any]:
    """
    Generate clean, strictly non-overlapping .SRT subtitle cues from word timestamps.
    Returns {"ok": True, "path": out_srt_path, "cue_count": int}.
    """
    abs_out = os.path.abspath(out_srt_path)
    os.makedirs(os.path.dirname(abs_out), exist_ok=True)
    per_cue = max(1, int(words_per_cue or 4))

    clean_words: List[Dict[str, Any]] = []
    for w in (word_timestamps or []):
        if not isinstance(w, dict):
            continue
        wt = str(w.get("word") if w.get("word") is not None else w.get("text") or "").strip()
        if not wt:
            continue
        st = max(0.0, float(w.get("start") or 0.0))
        en = max(st + 0.08, float(w.get("end") or (st + 0.25)))
        if clean_words and st < clean_words[-1]["start"]:
            st = clean_words[-1]["start"]
            en = max(st + 0.08, en)
        clean_words.append({"word": wt, "start": st, "end": en})

    raw_cues: List[Tuple[float, float, str]] = []
    for idx in range(0, len(clean_words), per_cue):
        chunk = clean_words[idx : idx + per_cue]
        if not chunk:
            continue
        cue_st = chunk[0]["start"]
        cue_en = max(cue_st + 0.12, chunk[-1]["end"])
        cue_txt = " ".join(c["word"] for c in chunk)
        raw_cues.append((cue_st, cue_en, cue_txt))

    blocks: List[str] = []
    prev_end = 0.0
    for idx, (st, en, txt) in enumerate(raw_cues):
        if st < prev_end:
            st = prev_end
        if idx + 1 < len(raw_cues):
            nxt_st = raw_cues[idx + 1][0]
            if en > nxt_st and nxt_st > st + 0.08:
                en = nxt_st
        if en <= st:
            en = st + 0.10
        prev_end = en
        blocks.append(f"{idx + 1}\n{_srt_time(st)} --> {_srt_time(en)}\n{txt}\n")

    with open(abs_out, "w", encoding="utf-8") as fh:
        fh.write("\n".join(blocks))

    return {"ok": True, "path": abs_out, "cue_count": len(blocks)}


def detect_speech_silences(
    video_path: str,
    min_silence_sec: float = 0.45,
    noise_db: float = -32.0,
    word_timestamps: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Detect dead-air silences using FFmpeg silencedetect (plus optional Whisper word gaps)
    for auto jump-cut silence removal.
    Returns {"ok": True, "duration": float, "silences": [...], "speech_ranges": [{"start": float, "end": float}]}.
    """
    if not video_path or not os.path.exists(video_path):
        return {"ok": False, "duration": 0.0, "silences": [], "speech_ranges": [], "error": "Media file not found"}

    dur = _media_duration(video_path)
    audio_idx = _get_decodable_audio_idx(video_path)
    if audio_idx is None or dur <= 0.05:
        return {"ok": False, "duration": round(dur, 3), "silences": [], "speech_ranges": [], "error": "No decodable audio stream"}

    min_sil = max(0.15, float(min_silence_sec or 0.45))
    db_thresh = float(noise_db if noise_db is not None else -32.0)

    intervals: List[Tuple[float, float]] = []
    cmd = [
        FFMPEG_BIN, "-hide_banner", "-i", video_path,
        "-map", f"0:{audio_idx}", "-vn",
        "-af", f"silencedetect=noise={db_thresh:.1f}dB:d={min_sil:.3f}",
        "-f", "null", "-",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        cur_start: Optional[float] = None
        for line in (res.stderr or "").splitlines():
            m_st = re.search(r"silence_start:\s*([-\d\.]+)", line)
            if m_st:
                cur_start = max(0.0, float(m_st.group(1)))
                continue
            m_en = re.search(r"silence_end:\s*([-\d\.]+)", line)
            if m_en:
                s_en = min(dur, max(0.0, float(m_en.group(1))))
                s_st = cur_start if cur_start is not None else max(0.0, s_en - min_sil)
                if s_en - s_st >= min_sil * 0.9:
                    intervals.append((s_st, s_en))
                cur_start = None
        if cur_start is not None and dur - cur_start >= min_sil * 0.9:
            intervals.append((cur_start, dur))
    except Exception as exc:
        return {"ok": False, "duration": round(dur, 3), "silences": [], "speech_ranges": [], "error": str(exc)}

    # Supplement with Whisper word-gap silences when word timestamps are supplied
    if isinstance(word_timestamps, list) and len(word_timestamps) >= 2:
        pad = 0.05
        for i in range(len(word_timestamps) - 1):
            w_end = float(word_timestamps[i].get("end") or 0.0)
            nxt_st = float(word_timestamps[i + 1].get("start") or 0.0)
            gap = nxt_st - w_end
            if gap >= min_sil + 2 * pad:
                intervals.append((max(0.0, w_end + pad), min(dur, nxt_st - pad)))

    # Merge overlapping / adjacent silence intervals
    merged_silences: List[Tuple[float, float]] = []
    for st, en in sorted(intervals):
        st = max(0.0, min(dur, st))
        en = max(st, min(dur, en))
        if en - st < min_sil * 0.85:
            continue
        if merged_silences and st <= merged_silences[-1][1] + 0.05:
            prev_st, prev_en = merged_silences[-1]
            merged_silences[-1] = (prev_st, max(prev_en, en))
        else:
            merged_silences.append((st, en))

    silences_out = [
        {"start": round(st, 3), "end": round(en, 3), "duration": round(en - st, 3)}
        for st, en in merged_silences
    ]

    raw_speech: List[Tuple[float, float]] = []
    cursor = 0.0
    for st, en in merged_silences:
        if st - cursor >= 0.12:
            raw_speech.append((cursor, st))
        cursor = max(cursor, en)
    if dur - cursor >= 0.12:
        raw_speech.append((cursor, dur))
    if not raw_speech and dur > 0.12 and not merged_silences:
        raw_speech = [(0.0, dur)]

    # Apply ±45ms speech-edge safety padding and merge tiny gaps (<0.18s)
    edge_pad = 0.045
    merged_speech: List[Tuple[float, float]] = []
    for st, en in raw_speech:
        pad_st = max(0.0, st - edge_pad)
        pad_en = min(dur, en + edge_pad)
        if merged_speech and (pad_st - merged_speech[-1][1]) < 0.18:
            prev_st, prev_en = merged_speech[-1]
            merged_speech[-1] = (prev_st, max(prev_en, pad_en))
        else:
            merged_speech.append((pad_st, pad_en))

    speech_ranges: List[Dict[str, float]] = [
        {"start": round(st, 3), "end": round(en, 3)}
        for st, en in merged_speech
        if en - st >= 0.12
    ]

    return {
        "ok": True,
        "duration": round(dur, 3),
        "silences": silences_out,
        "speech_ranges": speech_ranges,
    }


# ---------------------------------------------------------------------------
# 7. ChatCut Filler Detection & Premiere/Resolve/FCP (.XML) Export
# ---------------------------------------------------------------------------

_UNCONDITIONAL_FILLERS = {
    "um", "umm", "uh", "uhh", "uhm", "er", "erm", "ah", "ahh", "hmm", "basically", "actually",
}


def detect_filler_words(word_timestamps: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Detect spoken filler words ('um', 'uh', 'er', 'ah', 'basically', 'actually', isolated 'like',
    and consecutive stutter repeats) from word timestamps.
    Returns {"ok": True, "filler_count": int, "fillers": [...], "cleaned_words": [...]}.
    """
    words_in = [copy.deepcopy(w) for w in (word_timestamps or []) if isinstance(w, dict)]
    fillers: List[Dict[str, Any]] = []
    cleaned_words: List[Dict[str, Any]] = []

    prev_core = ""
    prev_was_filler = False
    n = len(words_in)

    for idx, item in enumerate(words_in):
        raw_txt = str(item.get("word") if item.get("word") is not None else item.get("text") or "").strip()
        if not raw_txt:
            continue
        core = re.sub(r"^[^\w\u0900-\u097F]+|[^\w\u0900-\u097F]+$", "", raw_txt).lower()
        st = round(float(item.get("start") or 0.0), 3)
        en = round(float(item.get("end") or st), 3)

        is_filler = False
        if core in _UNCONDITIONAL_FILLERS:
            is_filler = True
        elif core == "like":
            gap_before = (st - float(words_in[idx - 1].get("end") or st)) if idx > 0 else 0.3
            gap_after = (float(words_in[idx + 1].get("start") or en) - en) if idx + 1 < n else 0.3
            has_pause_or_punct = (
                raw_txt.endswith((",", "...", ";", ":"))
                or raw_txt.startswith(",")
                or (gap_before >= 0.20 and gap_after >= 0.20)
                or prev_core == "like"
            )
            if has_pause_or_punct:
                is_filler = True
        elif core and core == prev_core and len(core) <= 12:
            # Consecutive stutter repeat (e.g., "the the", "I I")
            is_filler = True

        if is_filler:
            fillers.append({
                "index": idx,
                "word": raw_txt,
                "start": st,
                "end": en,
            })
            prev_was_filler = True
        else:
            cleaned_words.append(item)
            prev_was_filler = False
        prev_core = core

    return {
        "ok": True,
        "filler_count": len(fillers),
        "fillers": fillers,
        "cleaned_words": cleaned_words,
    }


def _path_to_file_url(path_str: Optional[str]) -> str:
    if not path_str:
        return ""
    abs_p = os.path.abspath(str(path_str))
    return "file://localhost" + urllib.parse.quote(abs_p)


def generate_fcpxml_timeline(timeline: Dict[str, Any], out_xml_path: str) -> Dict[str, Any]:
    """
    Generate a Premiere Pro / DaVinci Resolve / Final Cut compatible xmeml v5 XML
    timeline from timeline['scenes'], audio tracks, and beat/caption markers.
    Returns {"ok": True, "path": abs_path, "clip_count": int}.
    """
    abs_out = os.path.abspath(out_xml_path)
    os.makedirs(os.path.dirname(abs_out), exist_ok=True)

    tl = timeline if isinstance(timeline, dict) else {}
    brief = tl.get("brief") if isinstance(tl.get("brief"), dict) else {}
    fmt = tl.get("format") if isinstance(tl.get("format"), dict) else {}
    scenes = tl.get("scenes") if isinstance(tl.get("scenes"), list) else []
    music = tl.get("music") if isinstance(tl.get("music"), dict) else {}
    captions = tl.get("captions") if isinstance(tl.get("captions"), dict) else {}

    fps = max(1, int(round(float(fmt.get("fps") or 30))))
    width = max(2, int(fmt.get("width") or 1080))
    height = max(2, int(fmt.get("height") or 1920))
    seq_name = xml_escape(str(brief.get("topic") or "Brief se Video AI Director"))

    video_items_xml: List[str] = []
    vo_items_xml: List[str] = []
    markers_xml: List[str] = []
    file_defs: Dict[str, str] = {}

    def _register_file(media_path: str, file_id: str, total_frames: int, has_video: bool, has_audio: bool) -> str:
        if file_id in file_defs:
            return f'          <file id="{file_id}"/>'
        file_defs[file_id] = media_path
        fname = xml_escape(os.path.basename(media_path) or file_id)
        furl = xml_escape(_path_to_file_url(media_path))
        media_blocks: List[str] = []
        if has_video:
            media_blocks.append(
                f"            <video><samplecharacteristics><width>{width}</width><height>{height}</height></samplecharacteristics></video>"
            )
        if has_audio:
            media_blocks.append(
                "            <audio><samplecharacteristics><depth>16</depth><samplerate>48000</samplerate></samplecharacteristics></audio>"
            )
        return (
            f'          <file id="{file_id}">\n'
            f"            <name>{fname}</name>\n"
            f"            <pathurl>{furl}</pathurl>\n"
            f"            <rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate>\n"
            f"            <duration>{max(1, total_frames)}</duration>\n"
            f"            <media>\n" + "\n".join(media_blocks) + "\n            </media>\n"
            f"          </file>"
        )

    cursor_frames = 0
    raw_footage = tl.get("raw_footage")
    clip_count = 0

    for idx, sc in enumerate(scenes):
        if not isinstance(sc, dict):
            continue
        clip_count += 1
        sid = int(sc.get("id") or (idx + 1))
        dur_sec = max(0.2, float(sc.get("duration") or 2.5))
        dur_frames = max(1, int(round(dur_sec * fps)))
        src_start = max(0.0, float(sc.get("source_start") or 0.0))
        in_frame = max(0, int(round(src_start * fps)))
        out_frame = in_frame + dur_frames
        seq_start = cursor_frames
        seq_end = cursor_frames + dur_frames

        asset_type = str(sc.get("asset_type") or "stock_video")
        role = str(sc.get("beat_role") or "value")
        card_type = str(sc.get("card_type") or "none")
        on_screen = str(sc.get("on_screen_text") or "").strip()
        label = xml_escape(on_screen or f"Scene {sid} ({role})")

        media_ref = sc.get("clip") or sc.get("image") or (raw_footage if asset_type == "user_clip" else None)
        if media_ref:
            file_id = f"file-v-{abs(hash(str(media_ref))) % 10_000_000}"
            file_xml = _register_file(str(media_ref), file_id, max(out_frame, dur_frames), True, asset_type == "user_clip")
        else:
            file_id = f"file-card-{sid}"
            file_xml = _register_file(f"motion_card_{sid}_{card_type}.png", file_id, dur_frames, True, False)

        note = xml_escape(f"role={role} | type={asset_type} | card={card_type} | motion={sc.get('motion', 'static')} | text={on_screen}")
        video_items_xml.append(
            f'        <clipitem id="clip-v-{sid}">\n'
            f"          <name>{label}</name>\n"
            f"          <duration>{dur_frames}</duration>\n"
            f"          <rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate>\n"
            f"          <start>{seq_start}</start>\n"
            f"          <end>{seq_end}</end>\n"
            f"          <in>{in_frame}</in>\n"
            f"          <out>{out_frame}</out>\n"
            f"{file_xml}\n"
            f"          <comments><mastercomment1>{note}</mastercomment1></comments>\n"
            f"        </clipitem>"
        )

        vo_ref = sc.get("voiceover_audio") or (raw_footage if asset_type == "user_clip" else None)
        if vo_ref:
            vo_file_id = f"file-a-{abs(hash(str(vo_ref))) % 10_000_000}"
            vo_file_xml = _register_file(str(vo_ref), vo_file_id, max(out_frame, dur_frames), False, True)
            vo_items_xml.append(
                f'        <clipitem id="clip-a-vo-{sid}">\n'
                f"          <name>VO-{label}</name>\n"
                f"          <duration>{dur_frames}</duration>\n"
                f"          <rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate>\n"
                f"          <start>{seq_start}</start>\n"
                f"          <end>{seq_end}</end>\n"
                f"          <in>{in_frame}</in>\n"
                f"          <out>{out_frame}</out>\n"
                f"{vo_file_xml}\n"
                f"        </clipitem>"
            )

        markers_xml.append(
            f"    <marker>\n"
            f"      <comment>{xml_escape(f'[{role.upper()}] {on_screen or card_type}')}</comment>\n"
            f"      <name>{xml_escape(f'Beat {sid}')}</name>\n"
            f"      <in>{seq_start}</in>\n"
            f"      <out>{seq_end}</out>\n"
            f"    </marker>"
        )
        cursor_frames = seq_end

    total_frames = max(1, cursor_frames)

    # Caption markers (grouped by 4 words for clean NLE timeline navigation)
    word_ts = captions.get("word_timestamps") if isinstance(captions.get("word_timestamps"), list) else []
    for c_i in range(0, len(word_ts), 4):
        chunk = [w for w in word_ts[c_i : c_i + 4] if isinstance(w, dict) and str(w.get("word") or "").strip()]
        if not chunk:
            continue
        c_st = max(0, int(round(float(chunk[0].get("start") or 0.0) * fps)))
        c_en = max(c_st + 1, int(round(float(chunk[-1].get("end") or (chunk[0].get("start") or 0.0) + 0.3) * fps)))
        c_txt = xml_escape(" ".join(str(w.get("word") or "").strip() for w in chunk))
        markers_xml.append(
            f"    <marker>\n"
            f"      <comment>{c_txt}</comment>\n"
            f"      <name>CAP {c_i // 4 + 1}</name>\n"
            f"      <in>{c_st}</in>\n"
            f"      <out>{c_en}</out>\n"
            f"    </marker>"
        )

    bgm_track_xml = ""
    music_choice = str(music.get("choice") or "none").lower()
    music_file = music.get("file")
    if music_choice != "none" and music_file:
        m_id = f"file-bgm-{abs(hash(str(music_file))) % 10_000_000}"
        m_file_xml = _register_file(str(music_file), m_id, total_frames, False, True)
        bgm_track_xml = (
            "      <track>\n"
            f'        <clipitem id="clip-a-bgm">\n'
            f"          <name>{xml_escape(os.path.basename(str(music_file)))}</name>\n"
            f"          <duration>{total_frames}</duration>\n"
            f"          <rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate>\n"
            f"          <start>0</start>\n"
            f"          <end>{total_frames}</end>\n"
            f"          <in>0</in>\n"
            f"          <out>{total_frames}</out>\n"
            f"{m_file_xml}\n"
            f"        </clipitem>\n"
            "      </track>"
        )

    vo_track_xml = "      <track>\n" + "\n".join(vo_items_xml) + "\n      </track>" if vo_items_xml else "      <track/>"
    audio_tracks = vo_track_xml + ("\n" + bgm_track_xml if bgm_track_xml else "")

    xml_doc = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE xmeml>\n'
        '<xmeml version="5">\n'
        '  <sequence id="seq-1">\n'
        f"    <name>{seq_name}</name>\n"
        f"    <duration>{total_frames}</duration>\n"
        f"    <rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate>\n"
        "    <media>\n"
        "      <video>\n"
        "        <format>\n"
        "          <samplecharacteristics>\n"
        f"            <rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate>\n"
        f"            <width>{width}</width>\n"
        f"            <height>{height}</height>\n"
        "            <pixelaspectratio>square</pixelaspectratio>\n"
        "          </samplecharacteristics>\n"
        "        </format>\n"
        "        <track>\n"
        + "\n".join(video_items_xml) + "\n"
        "        </track>\n"
        "      </video>\n"
        "      <audio>\n"
        f"{audio_tracks}\n"
        "      </audio>\n"
        "    </media>\n"
        + ("\n".join(markers_xml) + "\n" if markers_xml else "") +
        "  </sequence>\n"
        "</xmeml>\n"
    )

    with open(abs_out, "w", encoding="utf-8") as fh:
        fh.write(xml_doc)

    return {"ok": True, "path": abs_out, "clip_count": clip_count}
