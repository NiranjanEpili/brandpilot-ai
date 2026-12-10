"""Brief-to-Storyboard pipeline supporting brief-only and raw-footage hybrid flows."""

from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

import asr_engine
import timeline_schema
from asr_engine import (
    detect_scenes_pyscenedetect,
    polish_text_languagetool,
    transcribe_with_whisper,
)
from timeline_schema import (
    FFMPEG_BIN,
    FFPROBE_BIN,
    VALID_ASSET_TYPES,
    VALID_BEAT_ROLES,
    VALID_CARD_TYPES,
    VALID_MOTIONS,
    VALID_SFX,
    VALID_TEXT_ANIMS,
    VALID_TRANSITIONS,
    create_empty_timeline,
    get_format_for_platform,
    make_license_meta,
    normalize_goal,
    normalize_language,
    normalize_platform,
    normalize_theme,
    normalize_vibe,
    normalize_voice_gender,
    parse_target_duration,
    run_qa_checks,
    utc_now_iso,
    validate_timeline,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ASSETS_DIR = os.path.join(BASE_DIR, "assets")
MUSIC_DIR = os.path.join(ASSETS_DIR, "music")
ENV_PATH = os.path.join(BASE_DIR, ".env")

_MUSIC_FILE_MAP = {
    "lofi": "lofi_chill.wav",
    "phonk": "phonk_hustle.wav",
}


def load_env_config(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Load FreeLLMAPI and studio config from .env, environment, and optional override dict."""
    loaded: Dict[str, Any] = {
        "LLM_BASE_URL": "http://127.0.0.1:31415/v1",
        "LLM_API_KEY": "",
        "FAST_MODEL": "qwen3.8-27b",
        "SMART_MODEL": "gemini-2.5-flash",
    }

    if os.path.exists(ENV_PATH):
        try:
            with open(ENV_PATH, "r", encoding="utf-8") as fh:
                for raw_line in fh:
                    line = raw_line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k = k.strip()
                    v = v.strip().strip('"').strip("'")
                    if k:
                        loaded[k] = v
        except OSError:
            pass

    for key in ("LLM_BASE_URL", "LLM_API_KEY", "FAST_MODEL", "SMART_MODEL", "PEXELS_API_KEY", "PIXABAY_API_KEY"):
        if os.environ.get(key):
            loaded[key] = os.environ[key]

    if isinstance(config, dict):
        for k, v in config.items():
            if v is not None:
                loaded[k] = v
        # Normalize lowercase convenience aliases
        if "llm_base_url" in config and config["llm_base_url"]:
            loaded["LLM_BASE_URL"] = config["llm_base_url"]
        if "llm_api_key" in config and config["llm_api_key"]:
            loaded["LLM_API_KEY"] = config["llm_api_key"]
        if "fast_model" in config and config["fast_model"]:
            loaded["FAST_MODEL"] = config["fast_model"]
        if "smart_model" in config and config["smart_model"]:
            loaded["SMART_MODEL"] = config["smart_model"]

    return loaded


def _parse_fps(rate_str: Any) -> float:
    raw = str(rate_str or "30/1")
    try:
        if "/" in raw:
            num, den = raw.split("/", 1)
            return round(float(num) / max(float(den), 1.0), 3)
        return round(float(raw), 3)
    except (TypeError, ValueError, ZeroDivisionError):
        return 30.0


def _extract_rotation(video_stream: Dict[str, Any]) -> int:
    for item in video_stream.get("side_data_list", []) or []:
        if isinstance(item, dict) and "rotation" in item:
            try:
                return int(round(float(item["rotation"])))
            except (TypeError, ValueError):
                pass
    tags = video_stream.get("tags") or {}
    if "rotate" in tags:
        try:
            return int(round(float(tags["rotate"])))
        except (TypeError, ValueError):
            pass
    return 0


def inspect_raw_video(raw_video_path: str) -> Dict[str, Any]:
    """Inspect video/audio streams via ffprobe, skipping iPhone apple_apac spatial audio."""
    if not raw_video_path or not os.path.exists(raw_video_path):
        raise FileNotFoundError(f"Raw video not found: {raw_video_path}")

    cmd = [
        FFPROBE_BIN,
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        raw_video_path,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=20)
    data = json.loads(res.stdout)

    fmt_info = data.get("format") or {}
    fmt_tags = fmt_info.get("tags") or {}
    duration = float(fmt_info.get("duration") or 0.0)

    coded_w, coded_h, fps, rotation = 1080, 1920, 30.0, 0
    for stream in data.get("streams", []):
        if stream.get("codec_type") == "video":
            coded_w = int(stream.get("width") or 1080)
            coded_h = int(stream.get("height") or 1920)
            fps = _parse_fps(stream.get("r_frame_rate") or stream.get("avg_frame_rate") or "30/1")
            rotation = _extract_rotation(stream)
            if duration <= 0.0 and stream.get("duration"):
                try:
                    duration = float(stream["duration"])
                except (TypeError, ValueError):
                    pass
            break

    if abs(rotation) % 180 == 90:
        disp_w, disp_h = coded_h, coded_w
    else:
        disp_w, disp_h = coded_w, coded_h

    audio_streams: List[Dict[str, Any]] = []
    selected_audio_idx: Optional[int] = None
    selected_audio_codec: Optional[str] = None
    skipped_apac_indices: List[int] = []

    for stream in data.get("streams", []):
        if stream.get("codec_type") != "audio":
            continue
        idx = int(stream.get("index", 1))
        codec = str(stream.get("codec_name") or "").lower()
        tag = str(stream.get("codec_tag_string") or "").lower()
        audio_streams.append({"index": idx, "codec": codec, "tag": tag})
        if "apac" in codec or "apac" in tag:
            skipped_apac_indices.append(idx)
            continue
        if selected_audio_idx is None:
            selected_audio_idx = idx
            selected_audio_codec = codec

    recorded_at = str(
        fmt_tags.get("com.apple.quicktime.creationdate")
        or fmt_tags.get("creation_time")
        or utc_now_iso()
    )

    return {
        "path": raw_video_path,
        "filename": os.path.basename(raw_video_path),
        "duration": round(duration, 3),
        "width": disp_w,
        "height": disp_h,
        "coded_width": coded_w,
        "coded_height": coded_h,
        "rotation": rotation,
        "fps": fps,
        "audio_stream_index": selected_audio_idx,
        "audio_codec": selected_audio_codec,
        "skipped_apac_indices": skipped_apac_indices,
        "audio_streams": audio_streams,
        "recorded_at": recorded_at,
    }


def detect_speech_segments(
    video_path: str,
    audio_stream_index: Optional[int] = None,
    noise_db: float = -30.0,
    min_silence: float = 0.28,
) -> List[Dict[str, float]]:
    """Run FFmpeg silencedetect on a decodable audio stream and return active speech intervals."""
    info = inspect_raw_video(video_path)
    total_duration = float(info.get("duration") or 0.0)
    if total_duration <= 0.0:
        return []

    audio_idx = audio_stream_index if audio_stream_index is not None else info.get("audio_stream_index")
    if audio_idx is None:
        return [{"start": 0.0, "end": round(total_duration, 3), "duration": round(total_duration, 3)}]

    cmd = [
        FFMPEG_BIN,
        "-i",
        video_path,
        "-map",
        f"0:{audio_idx}",
        "-af",
        f"silencedetect=noise={noise_db}dB:d={min_silence}",
        "-f",
        "null",
        "-",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    stderr = res.stderr or ""

    silences: List[Tuple[float, float]] = []
    cur_start: Optional[float] = None
    for line in stderr.splitlines():
        if "silence_start:" in line:
            m = re.search(r"silence_start:\s*([\d\.]+)", line)
            if m:
                cur_start = float(m.group(1))
        elif "silence_end:" in line and cur_start is not None:
            m = re.search(r"silence_end:\s*([\d\.]+)", line)
            if m:
                silences.append((cur_start, float(m.group(1))))
                cur_start = None

    if cur_start is not None and cur_start < total_duration:
        silences.append((cur_start, total_duration))

    speech_segments: List[Dict[str, float]] = []
    prev_end = 0.0
    for s_start, s_end in silences:
        if s_start > prev_end + 0.22:
            speech_segments.append(
                {
                    "start": round(prev_end, 3),
                    "end": round(s_start, 3),
                    "duration": round(s_start - prev_end, 3),
                }
            )
        prev_end = max(prev_end, s_end)

    if prev_end < total_duration - 0.22:
        speech_segments.append(
            {
                "start": round(prev_end, 3),
                "end": round(total_duration, 3),
                "duration": round(total_duration - prev_end, 3),
            }
        )

    if not speech_segments:
        speech_segments = [{"start": 0.0, "end": round(total_duration, 3), "duration": round(total_duration, 3)}]

    return speech_segments


def split_segments_for_pacing(
    segments: List[Dict[str, float]],
    max_hook_duration: float = 2.6,
    max_segment_duration: float = 3.6,
) -> List[Dict[str, float]]:
    """Ensure the hook is <= 3s and long continuous speech blocks split into kinetic beats."""
    if not segments:
        return []

    paced: List[Dict[str, float]] = []
    for idx, seg in enumerate(segments):
        start = float(seg["start"])
        end = float(seg["end"])
        dur = end - start
        if dur < 0.3:
            continue

        if idx == 0 and dur > max_hook_duration:
            hook_end = round(start + max_hook_duration, 3)
            paced.append({"start": round(start, 3), "end": hook_end, "duration": round(hook_end - start, 3)})
            start = hook_end
            dur = end - start

        if dur <= max_segment_duration + 0.6:
            if dur >= 0.3:
                paced.append({"start": round(start, 3), "end": round(end, 3), "duration": round(dur, 3)})
            continue

        num_chunks = max(2, int(round(dur / max_segment_duration)))
        chunk_len = dur / num_chunks
        cur = start
        for c in range(num_chunks):
            nxt = end if c == num_chunks - 1 else round(cur + chunk_len, 3)
            if nxt - cur >= 0.3:
                paced.append({"start": round(cur, 3), "end": round(nxt, 3), "duration": round(nxt - cur, 3)})
            cur = nxt

    if not paced:
        first = segments[0]
        paced = [
            {
                "start": round(float(first["start"]), 3),
                "end": round(min(float(first["end"]), float(first["start"]) + max_hook_duration), 3),
                "duration": round(min(float(first["duration"]), max_hook_duration), 3),
            }
        ]
    return paced


def _extract_json_object(text: str) -> Optional[Dict[str, Any]]:
    """Extract a JSON object from LLM output, handling <think> tags and code fences."""
    cleaned = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL).strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE | re.MULTILINE)
    cleaned = re.sub(r"```\s*$", "", cleaned, flags=re.MULTILINE).strip()
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        pass

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(cleaned[start : end + 1])
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            return None
    return None


def _call_freellm_json(
    system_prompt: str,
    user_prompt: str,
    cfg: Dict[str, Any],
    timeout: float = 12.0,
) -> Optional[Dict[str, Any]]:
    """Query unified multi-provider AI pool (Groq/Google/NVIDIA) or FreeLLMAPI proxy and return parsed JSON dict."""
    if cfg.get("offline") or cfg.get("disable_llm"):
        return None

    try:
        import llm_router
        pooled = llm_router.generate_json(
            system=system_prompt,
            user=user_prompt,
            temperature=0.35,
            timeout=max(timeout, 18.0),
            cfg=cfg,
        )
        if isinstance(pooled, dict) and pooled:
            return pooled
    except Exception:
        pass

    base_url = str(cfg.get("LLM_BASE_URL") or "").strip().rstrip("/")
    api_key = str(cfg.get("LLM_API_KEY") or "").strip()
    if not base_url or not api_key:
        return None

    candidate_models: List[str] = []
    for m in (cfg.get("model"), cfg.get("FAST_MODEL"), cfg.get("SMART_MODEL"), "auto"):
        if m and str(m).strip() and str(m).strip() not in candidate_models:
            candidate_models.append(str(m).strip())

    for model in candidate_models:
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.35,
        }
        req = urllib.request.Request(
            f"{base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                msg = (body.get("choices") or [{}])[0].get("message") or {}
                content = msg.get("content") or ""
                parsed = _extract_json_object(content)
                if parsed:
                    return parsed
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, KeyError, ValueError, TypeError):
            continue
    return None


def _resolve_music_defaults(vibe: str, brief: Dict[str, Any], cfg: Dict[str, Any]) -> Dict[str, Any]:
    explicit_choice = str(brief.get("music_choice") or cfg.get("music_choice") or "").strip().lower()
    if explicit_choice in ("lofi", "phonk", "none"):
        choice = explicit_choice
    elif vibe == "energetic":
        choice = "phonk"
    else:
        choice = "lofi"

    if choice == "none":
        return {
            "choice": "none",
            "file": None,
            "volume": 0.0,
            "license_meta": make_license_meta("none", "", "No background music", utc_now_iso()),
        }

    fname = _MUSIC_FILE_MAP.get(choice, "lofi_chill.wav")
    fpath = os.path.join(MUSIC_DIR, fname)
    now = utc_now_iso()
    if os.path.exists(fpath):
        return {
            "choice": choice,
            "file": fpath,
            "volume": 0.15,
            "license_meta": make_license_meta(
                source="studio_bundled_music",
                url=f"local://assets/music/{fname}",
                license_str="Royalty-free studio bundled audio",
                recorded_at=now,
            ),
        }
    return {
        "choice": choice,
        "file": None,
        "volume": 0.15,
        "license_meta": make_license_meta(
            source="pending_resolution",
            url="",
            license_str="pending",
            recorded_at=now,
        ),
    }


def _split_words_for_timing(text: str) -> List[str]:
    """Split text into timed tokens for space-delimited and CJK scripts."""
    stripped = (text or "").strip()
    if not stripped:
        return []
    words = [w for w in stripped.split() if w]
    if len(words) == 1 and len(stripped) > 8:
        # CJK / non-space text: split into readable 2-3 char phrases
        tokens: List[str] = []
        buf = ""
        for ch in stripped:
            buf += ch
            if ch in "。、！？!?.," or len(buf) >= 3:
                tokens.append(buf)
                buf = ""
        if buf:
            tokens.append(buf)
        return tokens
    return words


def build_word_timestamps(scenes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Estimate monotonically synced global word timestamps across scenes."""
    timestamps: List[Dict[str, Any]] = []
    cursor = 0.0
    for sc in scenes:
        dur = max(float(sc.get("duration") or 0.0), 0.1)
        scene_id = int(sc.get("id") or 1)
        vo = str(sc.get("voiceover_text") or "").strip()
        on_screen = str(sc.get("on_screen_text") or "").strip()
        keyword = str(sc.get("keyword_highlight") or "").strip().lower()
        text = vo or (on_screen if sc.get("asset_type") == "user_clip" else "")
        words = _split_words_for_timing(text)
        if not words:
            cursor += dur
            continue

        # Leave small breathing margins inside each scene
        usable = max(dur * 0.88, 0.2)
        start_offset = cursor + (dur - usable) * 0.35
        weights = [max(len(re.sub(r"\W+", "", w)), 2) for w in words]
        total_w = float(sum(weights))
        t = start_offset
        for w, wt in zip(words, weights):
            w_dur = usable * (wt / total_w)
            entry: Dict[str, Any] = {
                "word": w,
                "start": round(t, 3),
                "end": round(t + max(w_dur, 0.06), 3),
                "scene_id": scene_id,
            }
            if keyword and re.sub(r"\W+", "", w.lower()) in keyword:
                entry["highlight"] = True
            timestamps.append(entry)
            t += w_dur
        cursor += dur
    return timestamps


_VISUAL_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "from", "had",
    "has", "have", "here", "how", "i", "in", "into", "is", "it", "its", "of", "on",
    "or", "our", "out", "so", "that", "the", "their", "them", "they", "this", "to",
    "us", "was", "we", "what", "when", "where", "who", "why", "will", "with", "you",
    "your", "about", "after", "before", "came", "case", "client", "discuss", "doing",
    "going", "guessing", "hook", "issue", "issues", "just", "keep", "now", "problem",
    "problems", "proof", "right", "simple", "stop", "struggling", "study", "today",
    "try", "value", "watch", "cta",
}


def _coerce_bool(val: Any, default: bool = True) -> bool:
    """Parse boolean flags safely so None returns default and 'false'/'0' returns False."""
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    return default


def _topic_visual_keywords(text: str, limit: int = 4) -> str:
    """Extract clean ASCII visual keywords excluding stopwords and UI/beat filler."""
    out: List[str] = []
    for w in re.findall(r"[A-Za-z0-9]{3,}", str(text or "")):
        wl = w.lower()
        if wl in _VISUAL_STOPWORDS or wl in out:
            continue
        out.append(wl)
        if len(out) >= limit:
            break
    return " ".join(out)


def _short_topic_phrase(topic: str, max_words: int = 4) -> str:
    words = [w for w in re.split(r"\s+", topic.strip()) if w]
    if not words:
        return "AI Studio"
    return " ".join(words[:max_words])


def _trim_words(text: str, max_words: int) -> str:
    stripped = text.strip()
    words = [w for w in stripped.split() if w]
    if len(words) == 1 and len(stripped) > 12:
        # CJK safe trim
        return stripped[: max(6, max_words * 3)]
    return " ".join(words[:max_words])


def _trim_voiceover_clean(text: str, max_words: int) -> str:
    """Keep voiceover complete and punchy without chopping mid-sentence or mid-quote."""
    stripped = re.sub(r"\s+", " ", (text or "")).strip()
    if not stripped:
        return ""
    words = _split_words_for_timing(stripped)
    soft_cap = max(max_words + 4, int(round(max_words * 1.35)))
    if len(words) <= soft_cap:
        return stripped
    # Cut cleanly at last sentence punctuation within soft_cap
    sentences = re.split(r"(?<=[.!?।])\s+", stripped)
    acc: List[str] = []
    count = 0
    for s in sentences:
        sw = len(_split_words_for_timing(s))
        if count + sw <= soft_cap or not acc:
            acc.append(s)
            count += sw
        else:
            break
    joined = " ".join(acc).strip()
    if len(_split_words_for_timing(joined)) <= soft_cap + 6:
        return joined
    # Last resort: cut cleanly after a natural comma/clause break before soft_cap
    truncated = _trim_words(joined, soft_cap)
    if truncated and truncated[-1] not in ".!?।":
        truncated = truncated.rstrip(",;:-'\"") + "."
    return truncated


_LANGUAGE_SCRIPT_RULES = {
    "hinglish": "Romanized Hinglish (natural mix of Hindi + English words in Latin script, e.g. '3 second dekho')",
    "hindi": "Native Hindi in Devanagari script ONLY (हिन्दी, e.g. 'बस तीन सेकंड देखिए'), NO Romanized Hinglish",
    "marathi": "Native Marathi in Devanagari script ONLY (मराठी, e.g. 'फक्त तीन सेकंद थांबा'), NO Latin transliteration",
    "tamil": "Native Tamil in Tamil script ONLY (தமிழ், e.g. 'மூன்று விநாடிகள் பாருங்கள்')",
    "telugu": "Native Telugu in Telugu script ONLY (తెలుగు, e.g. 'మూడు సెకన్లు చూడండి')",
    "gujarati": "Native Gujarati in Gujarati script ONLY (ગુજરાતી, e.g. 'બસ ત્રણ સેકન્ડ જુઓ')",
    "bengali": "Native Bengali in Bengali script ONLY (বাংলা, e.g. 'মাত্র তিন সেকেন্ড দেখুন')",
    "punjabi": "Native Punjabi in Gurmukhi script ONLY (ਪੰਜਾਬੀ, e.g. 'ਬਸ ਤਿੰਨ ਸਕਿੰਟ ਰੁਕੋ')",
    "spanish": "Native Spanish (Español natural, con tildes correctas)",
    "french": "Native French (Français naturel, avec accents)",
    "arabic": "Native Arabic in Arabic script ONLY (العربية الفصحى المبسطة)",
    "japanese": "Native Japanese in Japanese script ONLY (日本語・ひらがな・カタカナ・漢字)",
    "english-in": "Crisp conversational Indian English",
    "english-us": "Punchy conversational US English",
    "english-uk": "Sharp modern British English",
    "english": "Crisp conversational English",
}

_TRANSITION_PALETTES = {
    "dynamic": ["wipeleft", "slideup", "circleopen", "smoothleft", "wiperight", "radial", "fade"],
    "wipe": ["wipeleft", "wiperight", "slideup", "slidedown", "smoothleft"],
    "circle": ["circleopen", "radial", "dissolve", "fade"],
    "fade": ["fade", "dissolve", "fade"],
    "cut": ["cut"],
}


def _choose_transition(idx: int, role: str, asset_type: str, mode: str = "dynamic") -> str:
    """Pick an expressive xfade transition for scene boundary."""
    if idx == 0:
        return "cut"
    palette = _TRANSITION_PALETTES.get(str(mode or "dynamic").lower(), _TRANSITION_PALETTES["dynamic"])
    if palette == ["cut"]:
        return "cut"
    if role == "cta":
        return "fade" if "fade" in palette else palette[0]
    if asset_type == "motion_card":
        return palette[idx % len(palette)]
    return palette[(idx + 1) % len(palette)]


def _build_card_data(
    card_type: str,
    short_topic: str,
    ost: str,
    kw: str,
    vibe: str,
    existing: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Populate rich card_data for any V1 or V2 motion_card type."""
    data = copy.deepcopy(existing) if isinstance(existing, dict) else {}
    if card_type == "checklist":
        data.setdefault("title", _trim_words(short_topic, 3) + " Checklist")
        if not isinstance(data.get("items"), list) or not data["items"]:
            data["items"] = [
                "Hook under 3 seconds",
                "Visual motion card breaks",
                "Captions + -14 LUFS mix",
            ]
    elif card_type == "big_emoji":
        data.setdefault("emoji", "⚡" if vibe == "energetic" else ("😂" if vibe == "funny" else "✨"))
        data.setdefault("title", ost)
        data.setdefault("subtitle", kw)
    elif card_type == "stat_counter":
        data.setdefault("value", "3.2x")
        data.setdefault("label", f"{short_topic} Retention")
    elif card_type == "browser_mockup":
        data.setdefault("url", "studio.local/brief-to-video")
        data.setdefault("title", f"{short_topic} Pipeline")
        if not isinstance(data.get("bullets"), list) or not data["bullets"]:
            data["bullets"] = ["1. Brief -> Script", "2. Storyboard QA", "3. Master MP4"]
    elif card_type == "title_card":
        data.setdefault("title", ost)
        data.setdefault("subtitle", kw)
    elif card_type == "progress_ring":
        data.setdefault("percent", 89)
        data.setdefault("label", ost or "Watch Completion")
        data.setdefault("subtitle", kw or "+3x Retention")
    elif card_type == "split_compare":
        data.setdefault("title", f"{short_topic}: Before vs After")
        data.setdefault("before_label", "BEFORE")
        data.setdefault("before_text", "Long pauses & plain text")
        data.setdefault("after_label", "AFTER")
        data.setdefault("after_text", "3s hook + kinetic cards")
    elif card_type == "kinetic_quote":
        data.setdefault("quote", f"Simple structure beats raw complexity in {short_topic}.")
        data.setdefault("author", "Creator OS")
        data.setdefault("highlight", kw or "SIMPLE")
    elif card_type == "paper_board":
        data.setdefault("title", ost or f"{short_topic} Notes")
        data.setdefault("note", f"Key shift in {short_topic}")
        if not isinstance(data.get("bullets"), list) or not data["bullets"]:
            data["bullets"] = ["Cut filler pauses", "Highlight key insight", "End with clear CTA"]
        data.setdefault("highlight", kw or "KEY SHIFT")
    elif card_type == "diagram_flow":
        data.setdefault("title", ost or f"{short_topic} Flow")
        if not isinstance(data.get("nodes"), list) or not data["nodes"]:
            data["nodes"] = ["Trigger", "Process", "Output"]
        data.setdefault("highlight", kw or "SYSTEM")
    elif card_type == "wrapped_card":
        data.setdefault("badge", "TOP RESULT")
        data.setdefault("metric", "3.4x")
        data.setdefault("headline", ost or short_topic)
        data.setdefault("subtext", kw or "Proven Growth")
    elif card_type == "collage_assemble":
        data.setdefault("title", ost or f"{short_topic} Collage")
        data.setdefault("accent_color", "#7A6BFF")
        if not isinstance(data.get("elements"), list) or not data["elements"]:
            data["elements"] = ["Core Idea", "Visual Proof", "Takeaway"]
    return data


_FALLBACK_PRO_EDIT_SKILLS: List[Dict[str, Any]] = [
    {
        "id": "billboard", "name": "Billboard", "tagline": "Bold split headlines & punchy cuts",
        "accent": "#C5F849", "theme": "creator-lime", "caption_style": "ae-pop-bounce",
        "transition_mode": "dynamic", "vibe": "energetic", "cut_pace_sec": 2.4,
        "preferred_cards": ["title_card", "stat_counter", "split_compare"],
        "skill_prompt": "Use punchy bold billboard headlines, rapid 2.4s cuts, high-contrast numbers, and energetic punch-in zooms.",
    },
    {
        "id": "vox_collage", "name": "Vox Collage", "tagline": "Editorial paper cutouts & visual explainers",
        "accent": "#F59E0B", "theme": "editorial-cream", "caption_style": "ae-slide-box",
        "transition_mode": "wipe", "vibe": "educational", "cut_pace_sec": 3.0,
        "preferred_cards": ["paper_board", "kinetic_quote", "split_compare"],
        "skill_prompt": "Editorial documentary explainer style with paper_board collage callouts, highlighter keywords, and smooth wipe transitions.",
    },
    {
        "id": "layercut", "name": "Layercut", "tagline": "Fast multi-layer B-roll & kinetic text",
        "accent": "#22D3EE", "theme": "cyber-neon", "caption_style": "ae-pop-bounce",
        "transition_mode": "dynamic", "vibe": "energetic", "cut_pace_sec": 2.2,
        "preferred_cards": ["split_compare", "progress_ring", "checklist"],
        "skill_prompt": "Fast rhythmic layer cuts alternating B-roll and kinetic graphics every 2.2s with snappy zoom punch-ins.",
    },
    {
        "id": "spiral", "name": "Spiral", "tagline": "Circular transitions & rhythmic momentum",
        "accent": "#A855F7", "theme": "cyber-neon", "caption_style": "word-karaoke",
        "transition_mode": "circle", "vibe": "energetic", "cut_pace_sec": 2.6,
        "preferred_cards": ["progress_ring", "big_emoji", "stat_counter"],
        "skill_prompt": "Hypnotic momentum with circular/radial transitions, word-karaoke sync, and progress_ring visual hooks.",
    },
    {
        "id": "eclipse", "name": "Eclipse", "tagline": "High-contrast luxury noir storytelling",
        "accent": "#E2B857", "theme": "luxury-noir", "caption_style": "ae-typewriter-glow",
        "transition_mode": "fade", "vibe": "premium", "cut_pace_sec": 3.4,
        "preferred_cards": ["kinetic_quote", "stat_counter", "title_card"],
        "skill_prompt": "Luxury minimal noir pacing with deliberate slow-zoom-ins, poetic kinetic_quote cards, and glowing typewriter captions.",
    },
    {
        "id": "aurora", "name": "Aurora", "tagline": "Calm frosted glass & modern SaaS glow",
        "accent": "#38BDF8", "theme": "cyber-neon", "caption_style": "slide-up",
        "transition_mode": "fade", "vibe": "calm", "cut_pace_sec": 3.2,
        "preferred_cards": ["progress_ring", "browser_mockup", "checklist"],
        "skill_prompt": "Clean calm frosted-glass aesthetic with smooth fades, structured checklists, and clarity-first pacing.",
    },
    {
        "id": "explainer", "name": "Explainer", "tagline": "Step-by-step clarity with checklists & stats",
        "accent": "#FACC15", "theme": "hormozi-gold", "caption_style": "ae-slide-box",
        "transition_mode": "wipe", "vibe": "educational", "cut_pace_sec": 3.0,
        "preferred_cards": ["checklist", "split_compare", "paper_board"],
        "skill_prompt": "Structured teacher-first breakdown using clear checklists, before/after split_compare, and paper_board visual summaries.",
    },
    {
        "id": "retro", "name": "Retro", "tagline": "35mm analog grain & warm nostalgia",
        "accent": "#FB923C", "theme": "editorial-cream", "caption_style": "ae-typewriter-glow",
        "transition_mode": "fade", "vibe": "calm", "cut_pace_sec": 3.2,
        "preferred_cards": ["kinetic_quote", "paper_board", "title_card"],
        "skill_prompt": "Warm 35mm candid storytelling with nostalgic paper_board notes, typewriter captions, and organic slow-zoom framing.",
    },
    {
        "id": "hinglish_viral", "name": "Hinglish Viral", "tagline": "Desi creator hook-first Hormozi energy",
        "accent": "#C5F849", "theme": "hormozi-gold", "caption_style": "hormozi-pop",
        "transition_mode": "dynamic", "vibe": "energetic", "cut_pace_sec": 2.3,
        "preferred_cards": ["big_emoji", "stat_counter", "checklist"],
        "source_repo": "Lapoz/Orion", "category": "Lapoz/Orion",
        "skill_prompt": "High-retention Indian creator reel pacing: 2s pattern-interrupt hook, Hinglish punchy pop captions, and high-energy B-roll cuts.",
    },
    {
        "id": "explainroo_fast", "name": "ExplainRoo Fast", "tagline": "Ultra-crisp 4-beat brief-to-film explainer pacing + SFX",
        "accent": "#38BDF8", "theme": "cyber-neon", "caption_style": "ae-pop-bounce",
        "transition_mode": "dynamic", "vibe": "energetic", "cut_pace_sec": 2.4,
        "preferred_cards": ["checklist", "paper_board", "stat_counter"],
        "source_repo": "vincentsch/explainroo", "category": "Awesome Video Skills",
        "skill_prompt": "Enforce crisp 4-beat Hook -> Problem/Proof -> Solution/Stat -> CTA structure with synced SFX cues and high-contrast clarity.",
    },
    {
        "id": "onetake_continuity", "name": "OneTake Motif", "tagline": "Unified continuous camera motif & smooth fade bridges",
        "accent": "#E2B857", "theme": "luxury-noir", "caption_style": "ae-typewriter-glow",
        "transition_mode": "fade", "vibe": "premium", "cut_pace_sec": 3.2,
        "preferred_cards": ["kinetic_quote", "title_card", "progress_ring"],
        "source_repo": "feitangyuan/onetake", "category": "Awesome Video Skills",
        "skill_prompt": "Keep one continuous visual motif flowing across every beat with smooth slow-zoom-in camera motion, fade/smoothleft bridges, and zero jarring hard cuts.",
    },
    {
        "id": "papercut_shorts", "name": "Papercut Shorts", "tagline": "Tactile cream papercut vertical explainer & highlights",
        "accent": "#F59E0B", "theme": "editorial-cream", "caption_style": "ae-slide-box",
        "transition_mode": "wipe", "vibe": "educational", "cut_pace_sec": 2.7,
        "preferred_cards": ["paper_board", "kinetic_quote", "split_compare"],
        "source_repo": "0xS4N4TG/papercut-explainer", "category": "Awesome Video Skills",
        "skill_prompt": "Use tactile paper_board cutouts, kinetic marker highlights, and clean editorial wipe transitions.",
    },
    {
        "id": "broll_loop_pro", "name": "B-Roll Loop Pro", "tagline": "Disciplined alternating A-roll/B-roll cadence + silence trim",
        "accent": "#C5F849", "theme": "creator-lime", "caption_style": "ae-pop-bounce",
        "transition_mode": "dynamic", "vibe": "energetic", "cut_pace_sec": 2.2,
        "preferred_cards": ["split_compare", "checklist", "stat_counter"],
        "source_repo": "erduo1998-cell/erduo-broll-loop-engineering", "category": "Awesome Video Skills",
        "skill_prompt": "Disciplined alternating A-roll and B-roll loop cadence with tight silence jump-cuts and concrete visual B-roll cutaways.",
    },
    {
        "id": "guizang_launch", "name": "Guizang Promo", "tagline": "High-impact 4-beat product/SaaS launch promo deck",
        "accent": "#FACC15", "theme": "hormozi-gold", "caption_style": "ae-pop-bounce",
        "transition_mode": "dynamic", "vibe": "energetic", "cut_pace_sec": 2.5,
        "preferred_cards": ["stat_counter", "split_compare", "browser_mockup"],
        "source_repo": "op7418/guizang-product-video-skill", "category": "Awesome Video Skills",
        "skill_prompt": "High-impact 4-beat product launch film (Hook -> Problem/Proof -> Solution/Stat -> CTA) with stat_counter, split_compare, and punchy SFX.",
    },
    {
        "id": "chatcut_talking_head", "name": "Talking-Head Polish", "tagline": "Filler/silence removal + dynamic punch-ins + contextual B-roll",
        "accent": "#C5F849", "theme": "creator-lime", "caption_style": "ae-pop-bounce",
        "transition_mode": "dynamic", "vibe": "energetic", "cut_pace_sec": 2.4,
        "preferred_cards": ["kinetic_quote", "stat_counter", "checklist"],
        "source_repo": "chatcut.io/skills", "category": "ChatCut Skills",
        "skill_prompt": "Polish talking-head footage with tight silence jump-cuts, zero filler words, energetic punch-ins, and contextual B-roll cutaways.",
    },
    {
        "id": "chatcut_ugc_ad", "name": "UGC Product Ad", "tagline": "Scroll-stop problem hook -> product demo -> social proof -> CTA",
        "accent": "#FACC15", "theme": "hormozi-gold", "caption_style": "hormozi-pop",
        "transition_mode": "dynamic", "vibe": "energetic", "cut_pace_sec": 2.2,
        "preferred_cards": ["stat_counter", "split_compare", "big_emoji"],
        "source_repo": "chatcut.io/skills", "category": "ChatCut Skills",
        "skill_prompt": "Follow a 4-beat UGC Product Ad arc: Scroll-Stop Problem Hook -> Product Reveal/Demo -> Social Proof Stat -> Direct Offer CTA.",
    },
    {
        "id": "chatcut_app_promo", "name": "SaaS / App Promo", "tagline": "Coral/acid kinetic titles + UI spotlight + feature checklist",
        "accent": "#22D3EE", "theme": "cyber-neon", "caption_style": "ae-slide-box",
        "transition_mode": "wipe", "vibe": "energetic", "cut_pace_sec": 2.5,
        "preferred_cards": ["checklist", "stat_counter", "browser_mockup"],
        "source_repo": "chatcut.io/skills", "category": "ChatCut Skills",
        "skill_prompt": "Structure a high-converting SaaS/App Promo: Kinetic Hook -> Feature Checklist -> Impact Stat -> Launch CTA with clean UI spotlight visuals.",
    },
    {
        "id": "chatcut_whiteboard", "name": "Whiteboard Doodle", "tagline": "Warm paper_board educational clarity + step-by-step pacing",
        "accent": "#F59E0B", "theme": "editorial-cream", "caption_style": "ae-slide-box",
        "transition_mode": "wipe", "vibe": "educational", "cut_pace_sec": 2.9,
        "preferred_cards": ["paper_board", "checklist", "split_compare"],
        "source_repo": "chatcut.io/skills", "category": "ChatCut Skills",
        "skill_prompt": "Teach with warm paper_board whiteboard clarity, simple step-by-step checklists, and clean wipe transitions.",
    },
    {
        "id": "chatcut_acid_motion", "name": "Acid Graphic Kinetic", "tagline": "High-energy neon contrast motion cards & word-karaoke",
        "accent": "#C5F849", "theme": "cyber-neon", "caption_style": "word-karaoke",
        "transition_mode": "circle", "vibe": "energetic", "cut_pace_sec": 1.9,
        "preferred_cards": ["stat_counter", "progress_ring", "kinetic_quote"],
        "source_repo": "chatcut.io/skills", "category": "ChatCut Skills",
        "skill_prompt": "High-voltage acid kinetic graphics with bold neon contrast, rapid cuts, and word-karaoke caption energy.",
    },
    {
        "id": "chatcut_short_film", "name": "AI Short Film", "tagline": "Cinematic vignette narrative beats + smooth fades + score",
        "accent": "#E2B857", "theme": "luxury-noir", "caption_style": "ae-typewriter-glow",
        "transition_mode": "fade", "vibe": "premium", "cut_pace_sec": 3.4,
        "preferred_cards": ["kinetic_quote", "title_card", "progress_ring"],
        "source_repo": "chatcut.io/skills", "category": "ChatCut Skills",
        "skill_prompt": "Craft an evocative cinematic short film with atmospheric vignette beats, slow-zoom-ins, kinetic_quote cards, and smooth fade transitions.",
    },
    {
        "id": "howseen_motion", "name": "Howseen Motion", "tagline": "Beat-locked deterministic motion graphics & SFX peak snaps",
        "accent": "#22D3EE", "theme": "cyber-neon", "caption_style": "ae-pop-bounce",
        "transition_mode": "dynamic", "vibe": "energetic", "cut_pace_sec": 2.2,
        "preferred_cards": ["stat_counter", "diagram_flow", "kinetic_quote"],
        "source_repo": "howseen-ai/claude-motion-design", "category": "Awesome Video Skills",
        "skill_prompt": "Beat-locked HTML motion graphics with crisp SFX peak snaps, high-energy punch-ins, and rhythmic diagram/stat cards.",
    },
    {
        "id": "iart_wrapped", "name": "Wrapped & Diagram", "tagline": "Progressive node/edge diagrams + Spotify Wrapped data cards",
        "accent": "#C5F849", "theme": "creator-lime", "caption_style": "ae-slide-box",
        "transition_mode": "wipe", "vibe": "educational", "cut_pace_sec": 2.7,
        "preferred_cards": ["diagram_flow", "wrapped_card", "progress_ring"],
        "source_repo": "iart-ai/explainer-video-skills", "category": "Awesome Video Skills",
        "skill_prompt": "Combine progressive connected diagram_flow steps with bold Spotify Wrapped-style wrapped_card data highlights.",
    },
    {
        "id": "reelmimic_clone", "name": "ReelMimic Skeleton", "tagline": "Clones exact shot structure, timing & vibe from reference reels",
        "accent": "#E2B857", "theme": "luxury-noir", "caption_style": "ae-pop-bounce",
        "transition_mode": "dynamic", "vibe": "energetic", "cut_pace_sec": 2.4,
        "preferred_cards": ["title_card", "stat_counter", "kinetic_quote"],
        "source_repo": "edenfunf/reelmimic", "category": "Awesome Video Skills",
        "skill_prompt": "Mirror the reference reel's exact shot count, beat durations, camera motions, and transition rhythm.",
    },
    {
        "id": "gbro_collage", "name": "Halftone Collage", "tagline": "Flat vivid color fields & stop-motion halftone cutout B-roll",
        "accent": "#7A6BFF", "theme": "editorial-cream", "caption_style": "hormozi-pop",
        "transition_mode": "wipe", "vibe": "energetic", "cut_pace_sec": 2.3,
        "preferred_cards": ["collage_assemble", "paper_board", "kinetic_quote"],
        "source_repo": "pyang5166/gbro-collage-broll", "category": "Awesome Video Skills",
        "skill_prompt": "Build tactile stop-motion collage_assemble cards with vivid color fields, halftone cutouts, and punchy editorial breaks.",
    },
    {
        "id": "viral_decomposer", "name": "Viral Blueprint", "tagline": "Structured Hook -> Friction -> Climax -> Takeaway decomposer",
        "accent": "#FACC15", "theme": "hormozi-gold", "caption_style": "ae-pop-bounce",
        "transition_mode": "dynamic", "vibe": "energetic", "cut_pace_sec": 2.4,
        "preferred_cards": ["split_compare", "stat_counter", "kinetic_quote"],
        "source_repo": "sharon-laicc/viral-video-decomposer", "category": "Awesome Video Skills",
        "skill_prompt": "Follow the Viral Decomposer blueprint: Hook -> Friction (split_compare) -> Climax (stat_counter) -> Takeaway (kinetic_quote).",
    },
    {
        "id": "winhao_music_mv", "name": "Music MV Stage", "tagline": "Beat-synced code-drawn lyric stage & smooth camera sweeps",
        "accent": "#A855F7", "theme": "cyber-neon", "caption_style": "word-karaoke",
        "transition_mode": "circle", "vibe": "energetic", "cut_pace_sec": 2.6,
        "preferred_cards": ["kinetic_quote", "progress_ring", "wrapped_card"],
        "source_repo": "Win-Hao/music-mv", "category": "Awesome Video Skills",
        "skill_prompt": "Stage beat-synced lyric flow with word-karaoke highlights, smooth camera sweeps, and expressive music-video visual framing.",
    },
]


def _list_pro_skills() -> List[Dict[str, Any]]:
    fn = getattr(timeline_schema, "get_pro_edit_skills", None)
    if callable(fn):
        try:
            skills = fn()
            if isinstance(skills, list) and skills:
                return skills
        except Exception:
            pass
    skills_const = getattr(timeline_schema, "PRO_EDIT_SKILLS", None)
    if isinstance(skills_const, list) and skills_const:
        return skills_const
    if isinstance(skills_const, dict) and skills_const:
        return list(skills_const.values())
    return _FALLBACK_PRO_EDIT_SKILLS


def _get_skill_by_id(skill_id: Optional[str]) -> Optional[Dict[str, Any]]:
    if not skill_id:
        return None
    needle = re.sub(r"[\s\-]+", "_", str(skill_id).strip().lower())
    for sk in _list_pro_skills():
        sid = re.sub(r"[\s\-]+", "_", str(sk.get("id") or "").strip().lower())
        sname = re.sub(r"[\s\-]+", "_", str(sk.get("name") or "").strip().lower())
        if needle == sid or needle == sname:
            return sk
    return None


def _valid_card_types() -> Tuple[str, ...]:
    return tuple(getattr(timeline_schema, "VALID_CARD_TYPES", VALID_CARD_TYPES))


def _get_speech_silences(
    video_path: str,
    min_silence_sec: float = 0.45,
    noise_db: float = -32.0,
    asr_res: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Use asr_engine.detect_speech_silences when available, with FFmpeg + Whisper fallback."""
    fn = getattr(asr_engine, "detect_speech_silences", None)
    if callable(fn):
        try:
            res = fn(
                video_path,
                min_silence_sec=min_silence_sec,
                noise_db=noise_db,
                word_timestamps=(asr_res or {}).get("words"),
            )
            if isinstance(res, dict) and res.get("ok"):
                return res
        except TypeError:
            try:
                res = fn(video_path, min_silence_sec=min_silence_sec, noise_db=noise_db)
                if isinstance(res, dict) and res.get("ok"):
                    return res
            except Exception:
                pass
        except Exception:
            pass

    info = inspect_raw_video(video_path)
    total_dur = float(info.get("duration") or 0.0)
    speech_ranges = detect_speech_segments(
        video_path,
        audio_stream_index=info.get("audio_stream_index"),
        noise_db=noise_db,
        min_silence=min_silence_sec,
    )
    silences: List[Dict[str, float]] = []
    prev_end = 0.0
    for seg in speech_ranges:
        st = float(seg["start"])
        if st - prev_end >= min_silence_sec:
            silences.append({"start": round(prev_end, 3), "end": round(st, 3), "duration": round(st - prev_end, 3)})
        prev_end = max(prev_end, float(seg["end"]))
    if total_dur - prev_end >= min_silence_sec:
        silences.append({"start": round(prev_end, 3), "end": round(total_dur, 3), "duration": round(total_dur - prev_end, 3)})
    return {
        "ok": True,
        "duration": round(total_dur, 3),
        "silences": silences,
        "speech_ranges": speech_ranges,
    }


def _native_script_templates(
    lang: str,
    short_topic: str,
    audience: str,
    goal: str,
) -> Dict[str, Any]:
    """Return authentic native-script voiceover & on-screen templates for all supported languages."""
    if lang == "hindi":
        return {
            "hook": (f"{short_topic} सीखना है? बस तीन सेकंड रुकिए।", "सिर्फ 3 सेकंड", "ध्यान दें!"),
            "cta": (
                f"अभी लिंक देखें और {short_topic} शुरू करें!"
                if goal == "sell"
                else f"इस रील को सेव करें और आज ही {short_topic} अपनाएं!"
            ),
            "cta_screen": ("अभी शुरू करें" if goal == "sell" else "सेव करें", "आज ही!"),
            "values": [
                (f"ज़्यादातर {audience} यहीं गलती करते हैं, पर तरीका बहुत आसान है।", "ज़्यादातर लोग", "यहीं अटकते हैं", "✓ आसान सिस्टम"),
                (f"पहले तीन सेकंड में हुक दें और बेकार पॉज़ हटा दें।", "3 सेकंड हुक", "पॉज़ हटाएं", "Cut gaps > 0.3s"),
                (f"मोशन कार्ड्स और कैप्शन से व्यूअर अंत तक जुड़ा रहता है।", "मोशन कार्ड्स", "फुल रिटेंशन", "✓ 3x जुड़ाव"),
                (f"साफ़ ऑडियो और सही पेसिंग से आपका वीडियो स्टूडियो जैसा दिखता है।", "स्टूडियो क्वालिटी", "3X तेज़", "↑ -14 LUFS मिक्स"),
            ],
        }
    if lang == "marathi":
        return {
            "hook": (f"{short_topic} सोपे करायचे? फक्त तीन सेकंद थांबा.", "फक्त 3 सेकंद", "बघाच!"),
            "cta": (
                f"आताच लिंकवर क्लिक करा आणि {short_topic} सुरू करा!"
                if goal == "sell"
                else f"ही रील सेव्ह करा आणि आजच {short_topic} वापरून पहा!"
            ),
            "cta_screen": ("आजच सुरू करा" if goal == "sell" else "सेव्ह करा", "आत्ताच!"),
            "values": [
                (f"बहुतेक {audience} हीच चूक करतात, पण योग्य पद्धत सोपी आहे.", "मोठी चूक", "सोपा उपाय", "✓ सोपी पद्धत"),
                (f"सुरुवातीचे तीन सेकंद दमदार ठेवा आणि मध्ये पॉज काढून टाका.", "3 सेकंद हुक", "फास्ट पेस", "Cut pauses"),
                (f"मोशन ग्राफिक्स आणि कॅप्शनमुळे प्रेक्षक शेवटपर्यंत पाहतात.", "मोशन कार्ड्स", "रिटेंशन", "✓ 3x वॉच टाइम"),
                (f"स्वच्छ ऑडिओ मिक्समुळे व्हिडिओ एकदम प्रोफेशनल वाटतो.", "प्रो एडिट", "स्टुडिओ", "↑ -14 LUFS"),
            ],
        }
    if lang == "tamil":
        return {
            "hook": (f"{short_topic} கற்க வேண்டுமா? மூன்று விநாடிகள் பாருங்கள்.", "3 விநாடிகள்", "கவனியுங்கள்!"),
            "cta": (
                f"இப்போதே லிங்கை கிளிக் செய்து {short_topic} தொடங்குங்கள்!"
                if goal == "sell"
                else f"இந்த வீடியோவை சேவ் செய்து இன்று {short_topic} முயற்சி செய்யுங்கள்!"
            ),
            "cta_screen": ("தொடங்குங்கள்" if goal == "sell" else "சேவ் செய்", "இப்போதே!"),
            "values": [
                (f"பல {audience} இதை கடினமாக்குகிறார்கள், ஆனால் இது மிகவும் எளிது.", "ரொம்ப சிம்பிள்", "எளிய வழி", "✓ எளிய முறை"),
                (f"முதல் மூன்று விநாடியில் கவர்ந்து தேவையற்ற இடைவெளியை நீக்குங்கள்.", "3s ஹுக்", "வேகமான கட்", "Cut pauses"),
                (f"மோஷன் கார்டுகளும் சப்டைட்டிலும் பார்வையாளர்களை இறுதிவரை நிறுத்தும்.", "மோஷன் கார்டு", "அதிக கவனம்", "✓ 3x பார்வை"),
                (f"தெளிவான ஆடியோ மிக்ஸ் உங்கள் வீடியோவை ஸ்டுடியோ தரத்திற்கு உயர்த்தும்.", "ஸ்டுடியோ தரம்", "3X வேகம்", "↑ -14 LUFS"),
            ],
        }
    if lang == "telugu":
        return {
            "hook": (f"{short_topic} సులభంగా నేర్చుకోవాలా? మూడు సెకన్లు చూడండి.", "3 సెకన్లు", "చూడండి!"),
            "cta": (
                f"ఇప్పుడే లింక్ క్లిక్ చేసి {short_topic} ప్రారంభించండి!"
                if goal == "sell"
                else f"ఈ రీల్ సేవ్ చేసి ఈరోజే {short_topic} ట్రై చేయండి!"
            ),
            "cta_screen": ("స్టార్ట్ చేయండి" if goal == "sell" else "సేవ్ చేయండి", "ఇప్పుడే!"),
            "values": [
                (f"చాలా మంది {audience} ఇక్కడే తప్పు చేస్తారు, కానీ మార్గం సులభం.", "చాలా సులభం", "సరైన పద్ధతి", "✓ సింపుల్ ఫ్లో"),
                (f"మొదటి మూడు సెకన్లలో బలమైన హుక్ ఇచ్చి ఖాళీలను కట్ చేయండి.", "3s హుక్", "ఫాస్ట్ పేస్", "Cut gaps"),
                (f"మోషన్ కార్డ్స్ మరియు క్యాప్షన్స్ వల్ల ప్రేక్షకులు చివరి వరకు చూస్తారు.", "మోషన్ కార్డ్స్", "ఫుల్ వ్యూస్", "✓ 3x రిటెన్షన్"),
                (f"క్లీన్ ఆడియో మిక్స్ తో మీ వీడియో స్టూడియో స్థాయిలో ఉంటుంది.", "స్టూడియో మిక్స్", "3X వేగం", "↑ -14 LUFS"),
            ],
        }
    if lang == "gujarati":
        return {
            "hook": (f"{short_topic} સરળ બનાવવું છે? બસ ત્રણ સેકન્ડ જુઓ.", "માત્ર 3 સેકન્ડ", "ધ્યાન આપો!"),
            "cta": (
                f"અત્યારે જ લિંક જુઓ અને {short_topic} શરૂ કરો!"
                if goal == "sell"
                else f"આ રીલ સેવ કરો અને આજે જ {short_topic} અજમાવો!"
            ),
            "cta_screen": ("શરૂ કરો" if goal == "sell" else "સેવ કરો", "અત્યારે જ!"),
            "values": [
                (f"મોટાભાગના {audience} આ ભૂલ કરે છે, પણ સાચો રસ્તો સરળ છે.", "સરળ સિસ્ટમ", "સાચી રીત", "✓ સરળ રીત"),
                (f"પહેલી ત્રણ સેકન્ડમાં હુક આપો અને નકામા પોઝ દૂર કરો.", "3s હુક", "ફાસ્ટ કટ", "Cut pauses"),
                (f"મોશન કાર્ડ્સ અને કેપ્શનથી દર્શકો અંત સુધી જોડાયેલા રહે છે.", "મોશન કાર્ડ્સ", "ફુલ વોચ", "✓ 3x રિટెన్શન"),
                (f"સાફ ઓડિયો મિક્સ તમારા વીડિયોને સ્ટુડિયો જેવો બનાવે છે.", "સ્ટુડિયો ગ્રેડ", "3X ઝડપી", "↑ -14 LUFS"),
            ],
        }
    if lang == "bengali":
        return {
            "hook": (f"{short_topic} সহজ করতে চান? মাত্র তিন সেকেন্ড দেখুন।", "মাত্র ৩ সেকেন্ড", "দেখুন!"),
            "cta": (
                f"এখনই লিঙ্কে ক্লিক করে {short_topic} শুরু করুন!"
                if goal == "sell"
                else f"এই রিলটি সেভ করুন এবং আজই {short_topic} চেষ্টা করুন!"
            ),
            "cta_screen": ("শুরু করুন" if goal == "sell" else "সেভ করুন", "এখনই!"),
            "values": [
                (f"বেশিরভাগ {audience} এখানেই ভুল করেন, অথচ সহজ সমাধান আছে।", "সহজ নিয়ম", "ভুল এড়ান", "✓ সহজ ধাপ"),
                (f"প্রথম তিন সেকেন্ডে হুক দিন এবং অপ্রয়োজনীয় বিরতি কেটে দিন।", "৩ সেকেন্ড হুক", "দ্রুত পেস", "Cut pauses"),
                (f"মোশন কার্ড ও ক্যাপশন দর্শকদের শেষ পর্যন্ত ধরে রাখে।", "মোশন কার্ড", "বেশি ভিউ", "✓ 3x রিটেনশন"),
                (f"সঠিক অডিও মিক্সিং আপনার ভিডিওকে স্টুডিও মানের করে তোলে।", "স্টুডিও মান", "৩ গুণ দ্রুত", "↑ -14 LUFS"),
            ],
        }
    if lang == "punjabi":
        return {
            "hook": (f"{short_topic} ਆਸਾਨ ਬਣਾਉਣਾ ਹੈ? ਬਸ ਤਿੰਨ ਸਕਿੰਟ ਰੁਕੋ।", "ਬਸ 3 ਸਕਿੰਟ", "ਦੇਖੋ!"),
            "cta": (
                f"ਹੁਣੇ ਲਿੰਕ ਚੈੱਕ ਕਰੋ ਅਤੇ {short_topic} ਸ਼ੁਰੂ ਕਰੋ!"
                if goal == "sell"
                else f"ਇਹ ਰੀਲ ਸੇਵ ਕਰੋ ਅਤੇ ਅੱਜ ਹੀ {short_topic} ਅਜ਼ਮਾਓ!"
            ),
            "cta_screen": ("ਸ਼ੁਰੂ ਕਰੋ" if goal == "sell" else "ਸੇਵ ਕਰੋ", "ਹੁਣੇ!"),
            "values": [
                (f"ਜ਼ਿਆਦਾਤਰ {audience} ਇੱਥੇ ਗਲਤੀ ਕਰਦੇ ਹਨ, ਪਰ ਸਿਸਟਮ ਬੜਾ ਆਸਾਨ ਹੈ।", "ਆਸਾਨ ਤਰੀਕਾ", "ਸਿਸਟਮ", "✓ 3 ਸਟੈਪਸ"),
                (f"ਪਹਿਲੇ ਤਿੰਨ ਸਕਿੰਟਾਂ ਵਿੱਚ ਹੁੱਕ ਰੱਖੋ ਅਤੇ ਫਾਲਤੂ ਪੌਜ਼ ਕੱਟ ਦਿਓ।", "3s ਹੁੱਕ", "ਫਾਸਟ ਕੱਟ", "Cut pauses"),
                (f"ਮੋਸ਼ਨ ਕਾਰਡ ਅਤੇ ਕੈਪਸ਼ਨ ਨਾਲ ਦਰਸ਼ਕ ਅੰਤ ਤੱਕ ਜੁੜੇ ਰਹਿੰਦੇ ਹਨ।", "ਮੋਸ਼ਨ ਕਾਰਡ", "ਰਿਟੈਂਸ਼ਨ", "✓ 3x ਵਿਊਜ਼"),
                (f"ਸਾਫ਼ ਆਡੀਓ ਮਿਕਸ ਤੁਹਾਡੀ ਵੀਡੀਓ ਨੂੰ ਸਟੂਡੀਓ ਵਰਗਾ ਬਣਾਉਂਦਾ ਹੈ।", "ਸਟੂਡੀਓ ਮਿਕਸ", "3X ਤੇਜ਼", "↑ -14 LUFS"),
            ],
        }
    if lang == "spanish":
        return {
            "hook": (f"¿Quieres dominar {short_topic}? Mira estos tres segundos.", "SOLO 3 SEG", "MIRA ESTO."),
            "cta": (
                f"Haz clic en el enlace y lanza {short_topic} hoy mismo."
                if goal == "sell"
                else f"Guarda este video y prueba {short_topic} hoy mismo."
            ),
            "cta_screen": ("EMPIEZA HOY" if goal == "sell" else "GUÁRDALO", "AHORA."),
            "values": [
                (f"La mayoría de {audience} complica {short_topic}, cuando un sistema simple funciona mejor.", "ES BASTANTE", "SIMPLE.", "✓ flujo claro"),
                (f"Empieza con un gancho de tres segundos y elimina pausas muertas.", "GANCHO 3S", "SIN PAUSAS", "Corta silencios"),
                (f"Combina tarjetas animadas y subtítulos dinámicos para retener la atención.", "TARJETAS PRO", "RETENCIÓN", "✓ 3x atención"),
                (f"Un audio equilibrado a menos catorce LUFS eleva el nivel de estudio.", "NIVEL ESTUDIO", "3X RÁPIDO", "↑ -14 LUFS"),
            ],
        }
    if lang == "french":
        return {
            "hook": (f"Envie de maîtriser {short_topic} ? Regardez ces trois secondes.", "3 SECONDES", "REGARDEZ."),
            "cta": (
                f"Cliquez sur le lien pour lancer {short_topic} dès aujourd'hui."
                if goal == "sell"
                else f"Enregistrez ce guide et testez {short_topic} dès aujourd'hui."
            ),
            "cta_screen": ("DÉMARRER" if goal == "sell" else "ENREGISTRER", "MAINTENANT."),
            "values": [
                (f"Beaucoup de {audience} compliquent {short_topic}, alors qu'une méthode simple suffit.", "C'EST ASSEZ", "SIMPLE.", "✓ méthode claire"),
                (f"Accrochez en trois secondes et coupez chaque temps mort inutile.", "ACCROCHE 3S", "RYTHME VIF", "Coupes nettes"),
                (f"Ajoutez des cartes animées et des sous-titres dynamiques pour captiver.", "CARTES MOTION", "RÉTENTION", "✓ 3x écoute"),
                (f"Un mixage audio à moins quatorze LUFS donne un rendu studio.", "RENDU STUDIO", "3X PLUS VITE", "↑ -14 LUFS"),
            ],
        }
    if lang == "arabic":
        return {
            "hook": (f"هل تريد إتقان {short_topic}؟ شاهد هذه الثلاث ثوانٍ فقط.", "3 ثوانٍ فقط", "شاهد الآن"),
            "cta": (
                f"اضغط على الرابط وابدأ مع {short_topic} اليوم!"
                if goal == "sell"
                else f"احفظ هذا الفيديو وجرّب {short_topic} اليوم!"
            ),
            "cta_screen": ("ابدأ الآن" if goal == "sell" else "احفظ الفيديو", "اليوم!"),
            "values": [
                (f"معظم {audience} يعقّدون {short_topic}، بينما النظام البسيط يحقق النتائج.", "الأمر بسيط", "نظام واضح", "✓ خطة واضحة"),
                (f"ابدأ بخطاف قوي خلال ثلاث ثوانٍ واحذف كل التوقفات المملة.", "خطاف 3 ثوانٍ", "إيقاع سريع", "قص الصمت"),
                (f"أضف بطاقات الحركة والترجمة التفاعلية للحفاظ على انتباه المشاهد.", "بطاقات ذكية", "تفاعل أعلى", "✓ 3x مشاهدة"),
                (f"موازنة الصوت الاحترافية تمنح الفيديو جودة استوديو حقيقية.", "جودة استوديو", "أسرع 3X", "↑ -14 LUFS"),
            ],
        }
    if lang == "japanese":
        return {
            "hook": (f"{short_topic}を簡単にしたい？最初の3秒だけ見てください。", "最初の3秒", "注目！"),
            "cta": (
                f"今すぐリンクから{short_topic}を始めてみましょう！"
                if goal == "sell"
                else f"この動画を保存して今日から{short_topic}を試しましょう！"
            ),
            "cta_screen": ("今すぐ開始" if goal == "sell" else "保存する", "今日から！"),
            "values": [
                (f"多くの{audience}が迷いますが、実はシンプルな手順で解決できます。", "実はとても", "シンプル。", "✓ 3ステップ"),
                (f"冒頭3秒で結論を伝え、無駄な無音をテンポよくカットします。", "3秒フック", "無音カット", "テンポ重視"),
                (f"モーショングラフィックと字幕で視聴者を最後まで惹きつけます。", "動くカード", "高い維持率", "✓ 3倍の維持率"),
                (f"整った音量バランスがプロ品質の仕上がりを生み出します。", "スタジオ品質", "3倍速い", "↑ -14 LUFS"),
            ],
        }
    if lang in ("english", "english-in", "english-us", "english-uk"):
        return {
            "hook": (f"Stop guessing {short_topic}. Watch this quick shift.", "STOP GUESSING", f"{short_topic.upper()[:16]}"),
            "cta": (
                f"Grab the full {short_topic} setup in the link below."
                if goal == "sell"
                else f"Save this {short_topic} blueprint and test it today."
            ),
            "cta_screen": ("START NOW" if goal == "sell" else "TEST IT", "TODAY."),
            "values": [
                (f"Most {audience} overcomplicate {short_topic} when one workflow solves it.", "IT'S PRETTY", "SIMPLE.", "✓ repeatable flow"),
                (f"Start with a sharp three-second hook, then cut every dead pause.", "HOOK IN 3S", "NO PAUSES", "Cut gaps > 0.3s"),
                (f"Layer kinetic captions and clean motion cards to keep eyes locked.", "MOTION CARDS", "LOCK EYES", "✓ visual contrast"),
                (f"Creators using this structure ship faster and hold viewers to the end.", "3X RETENTION", "PROVEN.", "↑ -14 LUFS master"),
            ],
        }
    # hinglish default
    return {
        "hook": (f"{short_topic} boring lagta hai? Bas 3 second dekho.", "BORING STUFF?", "WATCH THIS."),
        "cta": (
            f"Abhi link check karo aur {short_topic} launch karo!"
            if goal == "sell"
            else f"Is reel ko save karo aur aaj hi {short_topic} try karo!"
        ),
        "cta_screen": ("LAUNCH KARO" if goal == "sell" else "SAVE & TRY", "RIGHT NOW."),
        "values": [
            (f"Zyadatar {audience} {short_topic} ko complicated bana dete hain, par simple system kaam karta hai.", "IT'S PRETTY", "SIMPLE.", "✓ creator OS flow"),
            (f"Sabse pehle hook tight rakho, phir boring pauses hata ke motion cards lagao.", "TIGHT HOOK +", "MOTION CARDS", "Cut pauses > 0.3s"),
            (f"Kinetic captions aur fast pacing se viewer end tak rukta hai.", "KINETIC", "CAPTIONS.", "✓ high retention"),
            (f"Ek clean checklist aur -14 LUFS audio mix video ko studio-grade banata hai.", "STUDIO GRADE", "3X FASTER", "↑ -14 LUFS audio"),
        ],
    }


def _allocate_scene_durations(
    target_duration: float,
    is_short: bool = True,
    skill: Optional[Dict[str, Any]] = None,
) -> List[Tuple[str, str, str, float]]:
    """Return beat plan tuples: (beat_role, asset_type, card_type, duration)."""
    target = max(10.0, min(120.0, float(target_duration)))
    skill_id = str((skill or {}).get("id") or "").strip().lower()
    if skill_id in ("explainroo_fast", "guizang_launch") and target <= 32.0:
        # Crisp 4-beat Hook -> Problem/Proof -> Solution/Stat -> CTA structure
        third_card = "stat_counter" if skill_id == "guizang_launch" else "checklist"
        plan = [
            ("hook", "stock_video", "none", 2.3),
            ("value", "motion_card", "split_compare", 3.8),
            ("proof", "motion_card", third_card, 4.0),
            ("cta", "stock_video", "none", 3.1),
        ]
    elif skill_id == "papercut_shorts" and target <= 24.0:
        plan = [
            ("hook", "stock_video", "none", 2.3),
            ("value", "motion_card", "paper_board", 3.6),
            ("value", "stock_video", "none", 3.4),
            ("proof", "motion_card", "paper_board", 3.4),
            ("cta", "motion_card", "kinetic_quote", 3.0),
        ]
    elif skill_id == "onetake_continuity" and target <= 24.0:
        plan = [
            ("hook", "stock_video", "none", 2.5),
            ("value", "stock_video", "none", 3.6),
            ("value", "motion_card", "kinetic_quote", 3.5),
            ("proof", "stock_video", "none", 3.4),
            ("cta", "stock_video", "none", 3.0),
        ]
    elif skill_id == "chatcut_ugc_ad" and target <= 32.0:
        # 4-beat Hook Problem -> Product Reveal -> Social Proof -> Offer CTA
        plan = [
            ("hook", "stock_video", "none", 2.2),
            ("value", "stock_video", "none", 3.6),
            ("proof", "motion_card", "stat_counter", 3.8),
            ("cta", "stock_video", "none", 3.2),
        ]
    elif skill_id == "chatcut_app_promo" and target <= 32.0:
        # 4-beat Hook -> Feature Checklist -> Impact Stat -> Launch CTA
        plan = [
            ("hook", "stock_video", "none", 2.3),
            ("value", "motion_card", "checklist", 3.8),
            ("proof", "motion_card", "stat_counter", 3.8),
            ("cta", "motion_card", "browser_mockup", 3.3),
        ]
    elif skill_id == "chatcut_whiteboard" and target <= 30.0:
        plan = [
            ("hook", "stock_video", "none", 2.4),
            ("value", "motion_card", "paper_board", 3.8),
            ("value", "motion_card", "checklist", 3.8),
            ("proof", "motion_card", "split_compare", 3.6),
            ("cta", "stock_video", "none", 3.0),
        ]
    elif skill_id == "chatcut_acid_motion" and target <= 30.0:
        plan = [
            ("hook", "stock_video", "none", 2.0),
            ("value", "motion_card", "stat_counter", 3.2),
            ("value", "motion_card", "progress_ring", 3.2),
            ("proof", "motion_card", "kinetic_quote", 3.2),
            ("cta", "stock_video", "none", 2.8),
        ]
    elif skill_id == "chatcut_short_film" and target <= 30.0:
        plan = [
            ("hook", "stock_video", "none", 2.7),
            ("value", "stock_video", "none", 4.0),
            ("value", "motion_card", "kinetic_quote", 3.8),
            ("proof", "stock_video", "none", 4.0),
            ("cta", "stock_video", "none", 3.5),
        ]
    elif skill_id == "gbro_collage" and target <= 32.0:
        plan = [
            ("hook", "stock_video", "none", 2.2),
            ("value", "motion_card", "collage_assemble", 3.6),
            ("value", "stock_video", "none", 3.4),
            ("proof", "motion_card", "paper_board", 3.6),
            ("cta", "motion_card", "collage_assemble", 3.0),
        ]
    elif skill_id == "iart_wrapped" and target <= 32.0:
        plan = [
            ("hook", "stock_video", "none", 2.3),
            ("value", "motion_card", "diagram_flow", 4.0),
            ("proof", "motion_card", "wrapped_card", 3.8),
            ("proof", "motion_card", "progress_ring", 3.4),
            ("cta", "stock_video", "none", 3.0),
        ]
    elif skill_id == "howseen_motion" and target <= 32.0:
        plan = [
            ("hook", "stock_video", "none", 2.1),
            ("value", "motion_card", "stat_counter", 3.4),
            ("value", "motion_card", "diagram_flow", 3.6),
            ("proof", "stock_video", "none", 3.2),
            ("cta", "motion_card", "kinetic_quote", 3.0),
        ]
    elif skill_id == "viral_decomposer" and target <= 32.0:
        # Hook -> Friction -> Climax -> Takeaway
        plan = [
            ("hook", "stock_video", "none", 2.2),
            ("value", "motion_card", "split_compare", 3.8),
            ("proof", "motion_card", "stat_counter", 3.8),
            ("cta", "motion_card", "kinetic_quote", 3.2),
        ]
    elif skill_id == "winhao_music_mv" and target <= 32.0:
        plan = [
            ("hook", "stock_video", "none", 2.4),
            ("value", "stock_video", "none", 3.6),
            ("value", "motion_card", "kinetic_quote", 3.6),
            ("proof", "motion_card", "wrapped_card", 3.4),
            ("cta", "stock_video", "none", 3.0),
        ]
    elif target <= 18.0:
        plan = [
            ("hook", "stock_video", "none", 2.3),
            ("value", "stock_video", "none", 3.2),
            ("value", "motion_card", "checklist", 3.5),
            ("proof", "motion_card", "progress_ring", 3.2),
            ("cta", "stock_video", "none", 2.8),
        ]
    elif target <= 35.0:
        plan = [
            ("hook", "stock_video", "none", 2.6),
            ("value", "motion_card", "split_compare", 4.6),
            ("value", "stock_video", "none", 5.8),
            ("value", "motion_card", "checklist", 5.8),
            ("proof", "motion_card", "progress_ring", 5.6),
            ("cta", "stock_video", "none", 5.6),
        ]
    elif target <= 50.0:
        plan = [
            ("hook", "stock_video", "none", 2.6),
            ("value", "motion_card", "big_emoji", 4.8),
            ("value", "stock_video", "none", 6.2),
            ("value", "motion_card", "checklist", 6.4),
            ("value", "stock_video", "none", 6.2),
            ("proof", "motion_card", "stat_counter", 6.4),
            ("proof", "motion_card", "split_compare", 6.2),
            ("cta", "motion_card", "kinetic_quote", 6.2),
        ]
    else:
        plan = [
            ("hook", "stock_video", "none", 2.6),
            ("value", "motion_card", "big_emoji", 5.4),
            ("value", "stock_video", "none", 6.6),
            ("value", "motion_card", "title_card", 6.0),
            ("value", "stock_video", "none", 6.6),
            ("value", "motion_card", "checklist", 6.8),
            ("proof", "motion_card", "split_compare", 6.6),
            ("proof", "motion_card", "stat_counter", 6.4),
            ("proof", "motion_card", "progress_ring", 6.6),
            ("cta", "motion_card", "kinetic_quote", 6.4),
        ]

    explicit_skill_plans = {
        "explainroo_fast", "guizang_launch", "papercut_shorts", "onetake_continuity",
        "chatcut_ugc_ad", "chatcut_app_promo", "chatcut_whiteboard", "chatcut_acid_motion", "chatcut_short_film",
        "gbro_collage", "iart_wrapped", "howseen_motion", "viral_decomposer", "winhao_music_mv",
    }
    pref_cards = [c for c in ((skill or {}).get("preferred_cards") or []) if c in _valid_card_types() and c != "none"]
    if pref_cards and skill_id not in explicit_skill_plans:
        c_idx = 0
        remapped: List[Tuple[str, str, str, float]] = []
        for role, atype, ctype, d in plan:
            if atype == "motion_card":
                ctype = pref_cards[c_idx % len(pref_cards)]
                c_idx += 1
            remapped.append((role, atype, ctype, d))
        plan = remapped

    # Scale non-hook scenes proportionally so sum matches target_duration cleanly (Hook locked to 1.9s-2.3s)
    hook_dur = round(min(2.3, max(1.9, plan[0][3])), 2)
    rest_sum = sum(item[3] for item in plan[1:])
    desired_rest = max(target - hook_dur, 4.0)
    scale = desired_rest / rest_sum if rest_sum > 0 else 1.0
    adjusted: List[Tuple[str, str, str, float]] = [(plan[0][0], plan[0][1], plan[0][2], hook_dur)]
    for role, atype, ctype, d in plan[1:]:
        adjusted.append((role, atype, ctype, round(max(2.0, d * scale), 2)))
    return adjusted


def _enrich_broll_search_query(raw_query: str, topic: str, role: str = "value", context_text: str = "") -> str:
    """Ground and enrich stock/AI B-roll search queries with concrete subject, action, and lighting descriptors."""
    topic_kw = _topic_visual_keywords(topic, 3)
    ctx_kw = _topic_visual_keywords(context_text, 3)
    base_tokens = [w for w in re.split(r"\s+", str(raw_query or "").strip()) if w]
    topic_tokens = topic_kw.split()
    lower_set = {w.lower() for w in base_tokens}

    # Ensure primary topic anchor is present so generic queries stay visually on-subject
    if topic_tokens and not any(t in lower_set for t in topic_tokens):
        base_tokens = topic_tokens[:2] + base_tokens
        lower_set = {w.lower() for w in base_tokens}

    for cw in ctx_kw.split():
        if cw not in lower_set and len(base_tokens) < 6:
            base_tokens.append(cw)
            lower_set.add(cw)

    role_tags = {
        "hook": ["dramatic", "closeup", "natural-light"],
        "proof": ["authentic", "detail", "closeup"],
        "cta": ["smiling", "bright", "studio"],
        "value": ["action", "candid", "editorial"],
    }
    for tag in role_tags.get(str(role or "value").lower(), ["candid", "natural-light"]):
        clean_tag = tag.replace("-", " ")
        if clean_tag not in " ".join(base_tokens).lower() and len(base_tokens) < 6:
            base_tokens.extend(clean_tag.split())

    deduped = list(dict.fromkeys(base_tokens))
    return (" ".join(deduped).strip() or "creator studio action natural light")[:160]


def _fallback_brief_scenes(
    brief: Dict[str, Any],
    plan: List[Tuple[str, str, str, float]],
    now: str,
    caption_style: str = "two-tier-lime",
    transition_mode: str = "dynamic",
    skill: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Deterministic, high-craft script & visual storyboard fallback in 15+ native languages."""
    topic = brief["topic"]
    short_topic = _short_topic_phrase(topic, 3)
    goal = brief["goal"]
    vibe = brief["vibe"]
    lang = brief["language"]
    audience = brief["audience"]

    tpl_pack = _native_script_templates(lang, short_topic, audience, goal)
    hook_vo, hook_screen, hook_kw = tpl_pack["hook"]
    cta_vo = tpl_pack["cta"]
    cta_screen, cta_kw = tpl_pack["cta_screen"]
    value_templates = tpl_pack["values"]

    sfx_cycle = ["swoosh", "pop", "swoosh", "ding", "pop", "ding"]
    anim = caption_style if caption_style in VALID_TEXT_ANIMS else ("hormozi-pop" if vibe == "funny" else "two-tier-lime")
    scenes: List[Dict[str, Any]] = []

    val_idx = 0
    for idx, (role, atype, ctype, dur) in enumerate(plan):
        if role == "hook":
            vo, ost, kw, callout = hook_vo, hook_screen, hook_kw, "⚡ 3s hook lock"
            motion = "punch-in"
            trans = "cut"
            sfx = "swoosh"
        elif role == "cta":
            vo, ost, kw, callout = cta_vo, cta_screen, cta_kw, "✓ Ready to ship"
            motion = "punch-in" if atype != "motion_card" else "static"
            trans = _choose_transition(idx, role, atype, transition_mode)
            sfx = "ding"
        else:
            tpl = value_templates[val_idx % len(value_templates)]
            val_idx += 1
            vo, ost, kw, callout = tpl
            motion = "static" if atype == "motion_card" else ("punch-in" if (role == "proof" or idx % 2 == 0) else "slow-zoom-in")
            trans = _choose_transition(idx, role, atype, transition_mode)
            sfx = "ding" if role == "proof" else ("pop" if atype == "motion_card" else sfx_cycle[idx % len(sfx_cycle)])

        # Keep complete spoken sentences without chopping mid-thought, staying well under 5.0 wps
        max_vo_words = max(5, min(int(dur * 3.4), int(round(dur * 2.4))))
        vo = _trim_voiceover_clean(vo, max_vo_words)
        if dur > 0 and len(_split_words_for_timing(vo)) / dur > 4.4:
            vo = _trim_words(vo, max(4, int(dur * 4.0))).rstrip(",;:-'\"") + "."
        card_data = _build_card_data(ctype, short_topic, ost, kw, vibe) if ctype != "none" else {}

        lic = (
            make_license_meta("studio_motion_card", "local://motion_card", "Generated locally (CC0)", now)
            if atype == "motion_card"
            else make_license_meta("pending_resolution", "", "pending", now)
        )

        topic_kw = _topic_visual_keywords(brief["topic"], 3)
        ost_kw = _topic_visual_keywords(ost, 2)
        visual_hint = " ".join(dict.fromkeys((topic_kw + " " + ost_kw).split()))[:80].strip()
        mood_hint = "dramatic closeup" if role == "hook" else ("happy lifestyle" if role == "cta" else "authentic candid")
        search_q = _enrich_broll_search_query(f"{visual_hint} {mood_hint}".strip(), brief["topic"], role, ost)
        ai_p = f"Photorealistic 35mm cinematic vertical shot of {brief['topic'][:80]}, {ost_kw or role} mood, natural real lighting, candid human perspective, zero text"

        scenes.append(
            {
                "id": idx + 1,
                "beat_role": role,
                "duration": dur,
                "source_start": 0.0,
                "source_end": 0.0,
                "asset_type": atype,
                "clip": None,
                "image": None,
                "card_type": ctype,
                "card_data": card_data,
                "voiceover_text": vo,
                "voiceover_audio": None,
                "on_screen_text": ost,
                "keyword_highlight": kw,
                "textAnim": anim,
                "motion": motion,
                "transition": trans,
                "sfx": sfx,
                "ui_callout": callout,
                "search_query": search_q,
                "ai_prompt": ai_p,
                "license_meta": lic,
            }
        )

    return scenes


def _llm_brief_scenes(
    brief: Dict[str, Any],
    plan: List[Tuple[str, str, str, float]],
    cfg: Dict[str, Any],
    now: str,
    caption_style: str = "two-tier-lime",
    transition_mode: str = "dynamic",
    skill: Optional[Dict[str, Any]] = None,
    research: Optional[Dict[str, Any]] = None,
) -> Optional[List[Dict[str, Any]]]:
    """Use LLM router + live 2026 web/entity research to generate bespoke multi-scene storyboard."""
    lang = brief["language"]
    script_rule = _LANGUAGE_SCRIPT_RULES.get(lang, f"Natural {lang}")
    visual_mode = str(brief.get("visual_mode") or "auto").strip().lower()
    skeleton_desc = [
        {"id": i + 1, "beat_role": r, "asset_type": a, "card_type": c, "duration": d, "target_words": max(4, int(round(d * 2.5)))}
        for i, (r, a, c, d) in enumerate(plan)
    ]
    skill_block = (
        f"- Signature Editing Skill: {skill.get('name')} — {skill.get('skill_prompt', '')} (preferred cards: {skill.get('preferred_cards', [])})\n"
        if skill
        else ""
    )
    research_ctx = str((research or {}).get("prompt_context") or "").strip()
    research_block = f"\nLIVE 2026 RESEARCH & SCRIPT ENTITY REFERENCES (incorporate latest verified facts/entities naturally):\n{research_ctx}\n" if research_ctx else ""
    visual_dir = {
        "ai_video": "Prefer asset_type='ai_clip' with rich bespoke 3D/cinematic ai_prompt per scene matching the exact script words.",
        "animated_character": "Mix asset_type='motion_card' (card_type='character_host' for expressive animated mascot commentary) with asset_type='ai_clip' (3D Pixar-style animated character scene ai_prompt).",
        "broll": "Prefer asset_type='stock_video' with hyper-specific real-world English search_query & entity names matching every spoken line.",
    }.get(visual_mode, "Balance real entity/stock B-roll (stock_video), AI visuals (ai_clip), and Creator Editing OS motion cards (checklist, stat_counter, comment_pop, notification_drop, type_box, graph_draw, character_host).")

    sys_prompt = "You are an expert short-form video director. Output ONLY strictly valid JSON matching the requested schema."
    user_prompt = f"""Create a {brief['target_duration']}s video script and storyboard.
Brief:
- Topic / Script Input: {brief['topic']}
- Goal: {brief['goal']}
- Audience: {brief['audience']}
- Vibe: {brief['vibe']}
- Theme: {brief.get('theme', 'creator-lime')}
- Platform: {brief['platform']}
- Language: {lang}
- Visual Mode: {visual_mode} ({visual_dir})
{skill_block}- SCRIPT RULE: Write every voiceover_text in {script_rule}. If Topic Input already reads like a full script, preserve its core points & structure cleanly while elevating retention and referencing the live context below.
{research_block}
Beat Slots ({len(skeleton_desc)} scenes — follow durations & asset/card slots closely):
{json.dumps(skeleton_desc, indent=2)}

Rules:
1. Scene 1 MUST be beat_role="hook" with duration <= 2.6s and loud opening energy (effect="flash" works great on hook or payoff).
2. Pace voiceover_text around ~2.4 words/second (concise COMPLETE sentences matching target_words — NEVER leave a dangling clause or unfinished quote!) strictly in {script_rule}.
3. Creator Editing OS screen discipline: keep on_screen_text 2-5 spoken words MAX (numbers as digits, e.g. "3x", "42,000"; NEVER invent numbers not in voiceover_text), and keyword_highlight 1-2 impact words.
4. Ration standout effects ("effect": "none" | "flash" | "filmburn" | "tear" | "circle" | "cards" | "ring" | "highlight" | "burst"): use at most 2-3 effects across the entire video, spaced >=5s apart (flash on hook/payoff, filmburn/tear on section turns, circle on a key number, ring when listing multiple examples, highlight on real product callout, burst for rapid photo memories). Never put effects on consecutive scenes.
5. Keep ui_callout clean & editorial ONLY when useful (e.g. "" on normal cuts, or a short chapter tag like "THE SHIFT" — NEVER debug labels like "3s hook", "-14 LUFS", "Live workflow").
6. CRITICAL — Script-Synced Visual References on EVERY scene:
   - "reference_entity": the exact named brand, product, AI tool, person, or concept mentioned in THIS scene's spoken line (e.g. "ChatGPT", "Gemini", "iPhone 17", "" if none).
   - "search_query": 3-4 concrete visual ENGLISH keywords directly depicting THIS scene's spoken line & reference_entity (e.g. "OpenAI ChatGPT dark laptop screen", "smartphone 4k camera lens macro", "happy Indian creator filming reel"). NEVER repeat the same generic query across scenes!
   - "ai_prompt": 1 vivid bespoke scene description in English directly illustrating THIS scene's script line (photorealistic 35mm or 3D animated character scene if animated_character mode — zero text/logos in image).
7. Populate card_data cleanly when card_type != "none" (never put two identical card_types back-to-back):
   - checklist: {{"title": str, "items": [3 short strings]}}
   - big_emoji: {{"emoji": "single emoji", "title": str, "subtitle": str}}
   - stat_counter: {{"value": "3x", "label": str}}
   - browser_mockup: {{"url": str, "title": str, "bullets": [3 short strings]}}
   - title_card: {{"title": str, "subtitle": str}}
   - progress_ring: {{"percent": 89, "label": str, "subtitle": str}}
   - split_compare: {{"title": str, "before_label": "BEFORE", "before_text": str, "after_label": "AFTER", "after_text": str}}
   - kinetic_quote: {{"quote": str, "author": str, "highlight": str}}
   - comment_pop: {{"handle": "@creator", "comment": str}}
   - notification_drop: {{"app": str, "title": str, "subtitle": str}}
   - type_box: {{"tag": "PROMPT", "prompt": str}}
   - graph_draw: {{"title": str, "metric": "+3x"}}
   - character_host: {{"mood": "excited|thinking|pointing|celebrate", "line": str, "badge": str}}

Return ONLY valid JSON:
{{
  "music_choice": "lofi|phonk",
  "scenes": [
    {{
      "id": 1,
      "beat_role": "hook",
      "duration": 2.4,
      "asset_type": "stock_video",
      "card_type": "none",
      "card_data": {{}},
      "voiceover_text": "...",
      "on_screen_text": "...",
      "keyword_highlight": "...",
      "reference_entity": "...",
      "motion": "punch-in",
      "transition": "cut",
      "effect": "flash",
      "sfx": "whoosh_soft",
      "ui_callout": "...",
      "search_query": "specific visual keywords matching this line",
      "ai_prompt": "vivid bespoke visual description matching this line"
    }}
  ]
}}"""

    parsed = _call_freellm_json(sys_prompt, user_prompt, cfg, timeout=12.0)
    if not parsed or not isinstance(parsed.get("scenes"), list) or len(parsed["scenes"]) < 2:
        return None

    short_topic = _short_topic_phrase(brief["topic"], 4)
    anim = caption_style if caption_style in VALID_TEXT_ANIMS else ("hormozi-pop" if brief["vibe"] == "funny" else "two-tier-lime")
    raw_scenes = parsed["scenes"]
    out: List[Dict[str, Any]] = []
    last_fx_time = -10.0
    fx_count = 0
    elapsed_t = 0.0
    for idx, raw in enumerate(raw_scenes):
        if not isinstance(raw, dict):
            return None
        slot = plan[idx] if idx < len(plan) else ("cta" if idx == len(raw_scenes) - 1 else "value", "stock_video", "none", 4.0)
        role = str(raw.get("beat_role") or slot[0]).lower()
        if role not in VALID_BEAT_ROLES:
            role = slot[0]
        if idx == 0:
            role = "hook"

        dur = float(raw.get("duration") or slot[3])
        if idx == 0:
            dur = round(min(max(dur, 1.9), 2.3), 2)
        else:
            dur = min(max(dur, 1.5), 12.0)

        atype = str(raw.get("asset_type") or slot[1]).lower()
        if atype not in ("stock_video", "motion_card", "ai_clip"):
            atype = slot[1]

        ctype = str(raw.get("card_type") or slot[2]).lower()
        valid_cards = _valid_card_types()
        if ctype not in valid_cards:
            ctype = "title_card" if atype == "motion_card" else "none"
        if atype == "motion_card" and ctype == "none":
            ctype = "title_card"
        if atype != "motion_card":
            ctype = "none"

        vo = str(raw.get("voiceover_text") or "").strip()
        max_vo_words = max(5, min(int(dur * 3.4), int(round(dur * 2.5))))
        vo = _trim_voiceover_clean(vo, max_vo_words)
        if dur > 0 and len(_split_words_for_timing(vo)) / dur > 4.4:
            vo = _trim_words(vo, max(4, int(dur * 4.0))).rstrip(",;:-'\"") + "."
        ost = _trim_words(str(raw.get("on_screen_text") or brief["topic"]), 7)[:68].strip()
        kw = _trim_words(str(raw.get("keyword_highlight") or "NOW"), 3)[:32].strip()
        topic_kw = _topic_visual_keywords(brief["topic"], 3) or "creator studio"
        ost_kw = _topic_visual_keywords(ost, 2)
        fallback_sq = " ".join(dict.fromkeys((topic_kw + " " + ost_kw).split()))[:120].strip()
        search_q = _enrich_broll_search_query(str(raw.get("search_query") or fallback_sq), brief["topic"], role, ost)
        ai_p = str(raw.get("ai_prompt") or f"Photorealistic 35mm vertical shot of {brief['topic'][:80]}, {ost_kw or role} atmosphere, cinematic natural light, zero text").strip()[:320]
        raw_card_data = copy.deepcopy(raw.get("card_data")) if isinstance(raw.get("card_data"), dict) else {}
        if isinstance(raw_card_data.get("items"), list):
            raw_card_data["items"] = [str(it).strip()[:48] for it in raw_card_data["items"] if str(it).strip()][:5]
        card_data = _build_card_data(ctype, short_topic, ost, kw, brief["vibe"], existing=raw_card_data) if ctype != "none" else {}

        default_motion = "static" if atype == "motion_card" else ("punch-in" if (role in ("hook", "cta", "proof") or idx % 2 == 0) else "slow-zoom-in")
        motion = str(raw.get("motion") or default_motion).lower()
        if motion not in VALID_MOTIONS:
            motion = default_motion
        if role == "hook" and atype != "motion_card" and motion == "slow-zoom-in":
            motion = "punch-in"
        elif role == "value" and idx % 2 == 1 and atype != "motion_card" and motion == "punch-in":
            motion = "slow-zoom-in"
        default_trans = _choose_transition(idx, role, atype, transition_mode)
        trans = str(raw.get("transition") or default_trans).lower()
        if trans not in VALID_TRANSITIONS:
            trans = default_trans
        default_sfx = "swoosh" if (role == "hook" or motion == "punch-in") else ("ding" if role in ("cta", "proof") else ("pop" if atype == "motion_card" else "none"))
        raw_sfx = str(raw.get("sfx") or "").strip().lower()
        if raw_sfx in ("", "none"):
            sfx = default_sfx
        elif role == "cta" and raw_sfx == "swoosh":
            sfx = "ding"
        elif role == "value" and motion == "slow-zoom-in" and raw_sfx == "swoosh":
            sfx = "pop" if atype in ("stock_video", "motion_card") else "none"
        else:
            sfx = raw_sfx
        if sfx not in VALID_SFX:
            sfx = default_sfx

        raw_fx = str(raw.get("effect") or "none").strip().lower().replace("fx.", "")
        if raw_fx not in ("none", "flash", "filmburn", "tear", "circle", "cards", "ring", "highlight", "burst"):
            raw_fx = "none"
        if raw_fx == "none" and idx == 0 and (skill and skill.get("id") in ("creator_editing_os", "documentary_os", "billboard")):
            raw_fx = "flash"
        if raw_fx != "none":
            if fx_count < 3 and (elapsed_t - last_fx_time) >= 4.5:
                fx = raw_fx
                last_fx_time = elapsed_t
                fx_count += 1
            else:
                fx = "none"
        else:
            fx = "none"
        elapsed_t += dur

        callout = str(raw.get("ui_callout") or "")[:40].strip()
        lic = (
            make_license_meta("studio_motion_card", "local://motion_card", "Generated locally (CC0)", now)
            if atype == "motion_card"
            else make_license_meta("pending_resolution", "", "pending", now)
        )

        sc_entry: Dict[str, Any] = {
            "id": idx + 1,
            "beat_role": role,
            "duration": round(dur, 2),
            "source_start": 0.0,
            "source_end": 0.0,
            "asset_type": atype,
            "clip": None,
            "image": None,
            "card_type": ctype,
            "card_data": card_data,
            "voiceover_text": vo,
            "voiceover_audio": None,
            "on_screen_text": ost,
            "keyword_highlight": kw,
            "textAnim": anim,
            "motion": motion,
            "transition": trans,
            "effect": fx,
            "sfx": sfx,
            "ui_callout": callout,
            "license_meta": lic,
        }
        if search_q:
            sc_entry["search_query"] = search_q
        if ai_p:
            sc_entry["ai_prompt"] = ai_p
        ref_ent = str(raw.get("reference_entity") or "").strip()[:100]
        if ref_ent:
            sc_entry["reference_entity"] = ref_ent
        out.append(sc_entry)

    # Ensure at least one motion_card scene exists when brief-only has >= 3 scenes
    if len(out) >= 3 and not any(s["asset_type"] == "motion_card" for s in out):
        out[1]["asset_type"] = "motion_card"
        out[1]["card_type"] = "checklist"
        out[1]["card_data"] = _build_card_data("checklist", short_topic, out[1]["on_screen_text"], out[1]["keyword_highlight"], brief["vibe"])
        out[1]["motion"] = "static"
        out[1]["license_meta"] = make_license_meta(
            "studio_motion_card", "local://motion_card", "Generated locally (CC0)", now
        )
    return out


def _slice_asr_text_for_window(asr_res: Optional[Dict[str, Any]], start: float, end: float) -> Tuple[str, List[Dict[str, Any]]]:
    """Extract real spoken words from Whisper ASR in half-open [start, end) without boundary duplicates."""
    if not asr_res or not asr_res.get("ok"):
        return "", []
    words = asr_res.get("words") or []
    picked: List[Dict[str, Any]] = []
    lo = 0.0 if start <= 0.02 else start
    for w in words:
        ws = float(w.get("start") or 0.0)
        we = float(w.get("end") or ws)
        mid = 0.5 * (ws + we)
        if lo <= mid < end:
            picked.append(w)
    if not picked:
        segs = asr_res.get("segments") or []
        seg_txts = []
        for sg in segs:
            s_st = float(sg.get("start") or 0.0)
            s_en = float(sg.get("end") or s_st)
            s_mid = 0.5 * (s_st + s_en)
            if lo <= s_mid < end:
                txt = str(sg.get("text") or "").strip()
                if txt:
                    seg_txts.append(txt)
        return " ".join(seg_txts).strip(), []
    return " ".join(str(w.get("word") or "") for w in picked).strip(), picked


def suggest_broll_shots(
    topic: str,
    brief: Optional[Dict[str, Any]] = None,
    raw_video_path: Optional[str] = None,
    config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    AI B-Roll Director: Analyzes topic (and optionally transcribes raw A-roll via Whisper + PySceneDetect)
    and recommends exact B-roll shots, timing slots, and search queries for creators to film or auto-fetch.
    """
    cfg = load_env_config(config)
    b = copy.deepcopy(brief) if isinstance(brief, dict) else {}
    topic_str = str(topic or b.get("topic") or "Creator Productivity & Workflow").strip()
    vibe = normalize_vibe(b.get("vibe"))
    goal = normalize_goal(b.get("goal"))
    lang = normalize_language(b.get("language"))

    asr_info: Dict[str, Any] = {"ok": False, "text": "", "segments": [], "engine": "none"}
    scene_info: Dict[str, Any] = {"ok": False, "scenes": [], "engine": "none"}
    if raw_video_path and os.path.exists(raw_video_path):
        asr_info = transcribe_with_whisper(raw_video_path, language=lang, config=cfg)
        scene_info = detect_scenes_pyscenedetect(raw_video_path)

    transcript = str(asr_info.get("text") or "").strip()
    prompt = f"""Suggest 4 high-impact B-Roll shots to elevate this short-form video.
Topic: {topic_str}
Goal: {goal} | Vibe: {vibe}
{"Spoken A-roll transcript from Whisper: " + transcript[:600] if transcript else ""}

For each B-roll slot, return:
- id (1..4)
- time_window (e.g. "0:02 - 0:05")
- beat_role ("hook"|"value"|"proof"|"cta")
- shot_title (short catchy name)
- what_to_film (1 sentence telling the creator what to shoot or upload)
- search_query (3-4 visual ENGLISH keywords for stock/AI B-roll lookup)
- why_it_works (short retention reason)

Return ONLY valid JSON: {{"suggestions": [...]}}"""

    parsed = _call_freellm_json(
        "You are an award-winning short-form director. Output ONLY strictly valid JSON.",
        prompt,
        cfg,
        timeout=12.0,
    )
    suggestions: List[Dict[str, Any]] = []
    if parsed and isinstance(parsed.get("suggestions"), list):
        for idx, s in enumerate(parsed["suggestions"][:6]):
            if not isinstance(s, dict):
                continue
            b_role = str(s.get("beat_role") or ("value" if idx < 2 else "proof")).lower()
            suggestions.append({
                "id": int(s.get("id") or (idx + 1)),
                "time_window": str(s.get("time_window") or f"0:{idx*3+2:02d} - 0:{idx*3+5:02d}"),
                "beat_role": b_role,
                "shot_title": str(s.get("shot_title") or f"B-Roll Shot #{idx+1}")[:60],
                "what_to_film": str(s.get("what_to_film") or f"Close-up action shot illustrating {topic_str}")[:160],
                "search_query": _enrich_broll_search_query(str(s.get("search_query") or ""), topic_str, b_role, transcript)[:120],
                "why_it_works": str(s.get("why_it_works") or "Breaks visual monotony every 2.5-3.5s to hold watch time.")[:140],
            })

    if not suggestions:
        kw = _short_topic_phrase(topic_str, 3)
        topic_vis = _topic_visual_keywords(topic_str, 2)
        transcript_vis = _topic_visual_keywords(transcript, 3)
        base_vis = " ".join(dict.fromkeys((topic_vis + " " + transcript_vis).split()) )[:60].strip() or "creator lifestyle"
        suggestions = [
            {
                "id": 1, "time_window": "0:02 - 0:05", "beat_role": "value",
                "shot_title": f"{kw} Action Closeup",
                "what_to_film": f"Tight hands-on or instructor action shot illustrating {kw}.",
                "search_query": f"{base_vis} action closeup".strip()[:120],
                "why_it_works": "Instant pattern interrupt right after your 3s spoken hook.",
            },
            {
                "id": 2, "time_window": "0:05 - 0:09", "beat_role": "value",
                "shot_title": f"{kw} Pain Point Detail",
                "what_to_film": f"Relatable real-life detail shot capturing the core challenge in {kw}.",
                "search_query": f"{base_vis} candid lifestyle".strip()[:120],
                "why_it_works": "Makes the spoken problem visually relatable immediately.",
            },
            {
                "id": 3, "time_window": "0:09 - 0:13", "beat_role": "proof",
                "shot_title": f"{kw} Progress & Result",
                "what_to_film": f"Show authentic transformation, technique mastery, or real results for {kw}.",
                "search_query": f"{base_vis} progress transformation".strip()[:120],
                "why_it_works": "Concrete visual proof builds instant viewer trust before CTA.",
            },
            {
                "id": 4, "time_window": "0:13 - 0:16", "beat_role": "cta",
                "shot_title": f"{kw} Studio Outro",
                "what_to_film": f"Dynamic wide shot or confident smiling reaction framing your {kw} CTA.",
                "search_query": f"{base_vis} smiling studio".strip()[:120],
                "why_it_works": "High-energy finish encourages shares & follows.",
            },
        ]

    return {
        "ok": True,
        "topic": topic_str,
        "transcript": transcript,
        "asr_engine": asr_info.get("engine", "none"),
        "detected_scenes": scene_info.get("scenes") or [],
        "scene_engine": scene_info.get("engine", "none"),
        "suggestions": suggestions,
    }


def _build_raw_beat_slots(
    speech_segments: List[Dict[str, float]],
    brief: Dict[str, Any],
    broll_clips: Optional[List[Dict[str, Any]]] = None,
    skill: Optional[Dict[str, Any]] = None,
    trim_silences: bool = True,
) -> List[Dict[str, Any]]:
    """Combine paced A-roll speech segments with user B-roll cutaways & motion_card inserts."""
    skill_id = str((skill or {}).get("id") or "").strip().lower()
    raw_pace = float((skill or {}).get("cut_pace_sec") or 3.2)
    max_seg = round(max(1.8, min(4.2, raw_pace)), 2)
    max_hook = round(min(2.3, max(1.9, max_seg)), 2)
    paced = split_segments_for_pacing(speech_segments, max_hook_duration=max_hook, max_segment_duration=max_seg)
    slots: List[Dict[str, Any]] = []
    short_topic = _short_topic_phrase(brief["topic"], 3)
    user_brolls = [b for b in (broll_clips or []) if isinstance(b, dict) and b.get("path")]
    broll_cursor = 0

    for idx, seg in enumerate(paced):
        role = "hook" if idx == 0 else ("cta" if idx == len(paced) - 1 and len(paced) >= 3 else "value")
        if len(paced) >= 4 and idx == len(paced) - 2:
            role = "proof"

        # If user uploaded B-roll clips, attach them cleanly across interior/cutaway beats while KEEPING raw A-roll voice!
        is_interior = idx > 0 and idx < len(paced) - 1
        use_user_broll = bool(
            user_brolls
            and broll_cursor < len(user_brolls)
            and ((is_interior and (idx % 2 == 1 or len(paced) <= 3)) or (len(paced) == 2 and idx == 1))
        )
        if skill_id == "broll_loop_pro":
            auto_broll_cutaway = bool((not user_brolls) and is_interior and (idx % 2 == 1))
        elif skill_id == "chatcut_talking_head":
            # In clean Talking Head mode without user B-roll, keep subtle cutaways only on 2 interior beats of longer takes
            auto_broll_cutaway = bool((not user_brolls) and len(paced) >= 4 and idx in (1, 3))
        else:
            auto_broll_cutaway = bool((not user_brolls) and (
                (len(paced) >= 4 and idx in (1, 3)) or (len(paced) == 3 and idx == 1)
            ))
        if use_user_broll:
            br = user_brolls[broll_cursor]
            broll_cursor += 1
            br_scenes = br.get("scenes") or []
            br_st = float(br_scenes[0]["start"]) if br_scenes else 0.0
            slots.append(
                {
                    "asset_type": "user_clip",
                    "beat_role": role,
                    "clip_override": br["path"],
                    "broll_label": br.get("original_name") or br.get("filename") or f"broll_{broll_cursor}",
                    "broll_url": br.get("url") or "",
                    "broll_duration": float(br.get("duration") or seg["duration"]),
                    "source_start": round(br_st, 3),
                    "source_end": round(br_st + seg["duration"], 3),
                    "raw_audio_start": seg["start"],
                    "raw_audio_end": seg["end"],
                    "audio_from_raw": True,
                    "preserve_original_audio": True,
                    "duration": seg["duration"],
                    "card_type": "none",
                }
            )
        elif auto_broll_cutaway:
            # Automatically alternate topic-matched stock/AI B-roll cutaways while raw voice continues seamlessly
            slots.append(
                {
                    "asset_type": "stock_video",
                    "beat_role": role,
                    "source_start": 0.0,
                    "source_end": 0.0,
                    "raw_audio_start": seg["start"],
                    "raw_audio_end": seg["end"],
                    "audio_from_raw": True,
                    "preserve_original_audio": True,
                    "duration": seg["duration"],
                    "card_type": "none",
                }
            )
        else:
            slots.append(
                {
                    "asset_type": "user_clip",
                    "beat_role": role,
                    "source_start": seg["start"],
                    "source_end": seg["end"],
                    "raw_audio_start": seg["start"],
                    "raw_audio_end": seg["end"],
                    "audio_from_raw": False,
                    "preserve_original_audio": True,
                    "duration": seg["duration"],
                    "card_type": "none",
                }
            )
    return slots


def _map_raw_video_scenes(
    slots: List[Dict[str, Any]],
    brief: Dict[str, Any],
    video_info: Dict[str, Any],
    cfg: Dict[str, Any],
    caption_style: str = "ae-pop-bounce",
    transition_mode: str = "dynamic",
    asr_res: Optional[Dict[str, Any]] = None,
    language_polish: bool = True,
    skill: Optional[Dict[str, Any]] = None,
    rewrite_script: bool = False,
) -> List[Dict[str, Any]]:
    """Map verbatim Whisper captions, B-roll cutaways, kinetic zooms, and overlays without inventing dialogue."""
    raw_path = video_info["path"]
    rec_at = video_info.get("recorded_at") or utc_now_iso()
    short_topic = _short_topic_phrase(brief["topic"], 4)
    anim = caption_style if caption_style in VALID_TEXT_ANIMS else "ae-pop-bounce"

    # Populate real spoken text from Whisper ASR verbatim (preserve original dialogue unless rewrite_script=True)
    spoken_windows: Dict[int, str] = {}
    for idx, sl in enumerate(slots):
        if sl["asset_type"] == "motion_card":
            spoken_windows[idx] = ""
        else:
            ast = float(sl.get("raw_audio_start") if sl.get("audio_from_raw") else sl["source_start"])
            aen = float(sl.get("raw_audio_end") if sl.get("audio_from_raw") else sl["source_end"])
            real_txt, _ = _slice_asr_text_for_window(asr_res, ast, aen)
            if real_txt and rewrite_script and language_polish:
                real_txt = polish_text_languagetool(real_txt, brief["language"], cfg).get("text") or real_txt
            spoken_windows[idx] = real_txt

    skill_line = (
        f"\nSignature Skill: {skill.get('name')} — {skill.get('skill_prompt', '')}"
        if skill
        else ""
    )
    llm_prompt = f"""Map concise on-screen graphic headlines, kinetic zooms, and B-roll search keywords onto these {len(slots)} pre-timed segments of the creator's video.
Topic: {brief['topic']} | Goal: {brief['goal']} | Vibe: {brief['vibe']} | Language: {brief['language']}{skill_line}
Segments (verbatim spoken words when detected):
{json.dumps([{**{k: v for k, v in s.items() if k != "default_title"}, "spoken_transcript": spoken_windows.get(i, "")} for i, s in enumerate(slots)], indent=2)}

CRITICAL RULES:
- NEVER invent, replace, or rewrite spoken dialogue. Keep exact duration, asset_type, beat_role for each index 0..{len(slots)-1}.
- For user_clip & stock_video scenes: provide concise 2-4 word visual headline (on_screen_text) and 1-2 word keyword_highlight ONLY when spoken_transcript is present; keep on_screen_text aligned to spoken_transcript meaning without altering the speaker's script.
- For stock_video B-roll cutaways: provide search_query (3-5 concrete visual keywords matching spoken_transcript & topic) and ai_prompt (photorealistic cutaway description).
- For motion_card scenes: leave voiceover_text="".
Return ONLY valid JSON: {{"scenes": [{{"index": 0, "on_screen_text": "...", "keyword_highlight": "...", "ui_callout": "", "search_query": "...", "ai_prompt": "...", "motion": "punch-in", "transition": "cut", "sfx": "swoosh", "card_data": {{}}}}]}}"""

    parsed = _call_freellm_json(
        "You are a non-destructive video pacing assistant. Never invent or alter spoken script dialogue. Output ONLY valid JSON.",
        llm_prompt,
        cfg,
        timeout=10.0,
    )
    llm_by_idx: Dict[int, Dict[str, Any]] = {}
    if parsed and isinstance(parsed.get("scenes"), list):
        for item in parsed["scenes"]:
            if isinstance(item, dict) and "index" in item:
                try:
                    llm_by_idx[int(item["index"])] = item
                except (TypeError, ValueError):
                    pass

    default_copy = [
        ("KEY POINT", "HIGHLIGHT", "", ""),
        ("STEP BY STEP", "SYSTEM", "", ""),
        ("FOCUS", "HERE", "", ""),
        ("REAL IMPACT", "DETAIL", "", ""),
        ("3X", "BETTER", "", ""),
        ("TAKEAWAY", "NOTE", "", ""),
    ]

    scenes: List[Dict[str, Any]] = []
    for idx, slot in enumerate(slots):
        atype = slot["asset_type"]
        role = slot["beat_role"]
        ctype = slot["card_type"]
        dur = float(slot["duration"])
        fallback_ost, fallback_kw, _, fallback_pill = default_copy[idx % len(default_copy)]
        if role == "hook":
            hook_kw = _trim_words(short_topic.upper(), 2)
            fallback_ost, fallback_kw = "", (hook_kw if len(hook_kw) <= 18 else _trim_words(hook_kw, 1))
            fallback_pill = ""

        ai = llm_by_idx.get(idx, {})
        real_spoken = spoken_windows.get(idx, "").strip()
        # Preserve original spoken dialogue verbatim! Only use AI rewrite if user explicitly enabled rewrite_script.
        if atype == "motion_card":
            vo = ""
            ost = _trim_words(str(ai.get("on_screen_text") or (real_spoken[:42] if real_spoken else fallback_ost)), 7)[:68].strip()
        elif rewrite_script:
            vo = (str(ai.get("voiceover_text") or real_spoken or "").strip())
            ost = _trim_words(str(ai.get("on_screen_text") or (vo[:42] if vo else "")), 7)[:68].strip()
        else:
            vo = real_spoken
            # Prefer real spoken phrase over generic placeholder headlines when spoken words exist
            if real_spoken:
                ost = _trim_words(str(ai.get("on_screen_text") or real_spoken[:42]), 7)[:68].strip()
            else:
                ost = _trim_words(str(ai.get("on_screen_text") or ""), 7)[:68].strip()

        kw = _trim_words(str(ai.get("keyword_highlight") or (fallback_kw if real_spoken else "")), 3)[:32].strip()
        callout = str(ai.get("ui_callout") or fallback_pill)[:40].strip()

        default_motion = "static" if atype == "motion_card" else ("punch-in" if (role in ("hook", "cta", "proof") or idx % 2 == 0) else "slow-zoom-in")
        motion = str(ai.get("motion") or default_motion).lower()
        if motion not in VALID_MOTIONS:
            motion = default_motion
        if role == "hook" and atype != "motion_card" and motion == "slow-zoom-in":
            motion = "punch-in"
        elif role == "value" and idx % 2 == 1 and atype != "motion_card" and motion == "punch-in":
            motion = "slow-zoom-in"

        default_trans = _choose_transition(idx, role, atype, transition_mode) if (atype == "motion_card" or slot.get("audio_from_raw")) else ("fade" if transition_mode == "fade" else "cut")
        trans = str(ai.get("transition") or default_trans).lower()
        if trans not in VALID_TRANSITIONS:
            trans = default_trans

        prev_atype = slots[idx - 1]["asset_type"] if idx > 0 else atype
        cutaway_shift = idx > 0 and ((atype != prev_atype) or bool(slot.get("audio_from_raw")))
        if atype == "motion_card":
            default_sfx = "pop"
        elif role == "hook":
            default_sfx = "swoosh"
        elif role in ("cta", "proof"):
            default_sfx = "ding"
        elif cutaway_shift or motion == "punch-in":
            default_sfx = "pop" if (cutaway_shift and idx % 2 == 1) else "swoosh"
        else:
            default_sfx = "none"
        raw_sfx = str(ai.get("sfx") or "").strip().lower()
        if raw_sfx in ("", "none"):
            sfx = default_sfx
        elif role in ("cta", "proof") and raw_sfx == "swoosh":
            sfx = "ding"
        elif role == "value" and motion == "slow-zoom-in" and raw_sfx == "swoosh":
            sfx = "pop" if (cutaway_shift or atype in ("stock_video", "motion_card")) else "none"
        else:
            sfx = raw_sfx
        if sfx not in VALID_SFX:
            sfx = default_sfx

        card_data: Dict[str, Any] = ai.get("card_data") if isinstance(ai.get("card_data"), dict) else {}
        if ctype == "checklist" and not card_data:
            card_data = {
                "title": f"{short_topic} Playbook",
                "items": ["Hook <= 3s", "B-Roll visual cutaways", "AE Captions + -14 LUFS"],
            }
        elif ctype == "stat_counter" and not card_data:
            card_data = {"value": "3.2x", "label": "Watch Completion"}

        if atype == "user_clip":
            is_broll_cut = bool(slot.get("clip_override"))
            lic = make_license_meta(
                source="user_broll" if is_broll_cut else "user_upload",
                url=f"local://{slot.get('broll_label') if is_broll_cut else video_info['filename']}",
                license_str="User-owned B-roll footage" if is_broll_cut else "User-owned raw footage",
                recorded_at=rec_at,
            )
            clip_path = slot.get("clip_override") or raw_path
        elif atype == "stock_video":
            lic = make_license_meta(
                source="pending_resolution",
                url="",
                license_str="pending",
                recorded_at=utc_now_iso(),
            )
            clip_path = None
        else:
            lic = make_license_meta(
                source="studio_motion_card",
                url="local://motion_card",
                license_str="Generated locally (CC0)",
                recorded_at=utc_now_iso(),
            )
            clip_path = None

        topic_kw = _topic_visual_keywords(brief["topic"], 2)
        spoken_ascii = _topic_visual_keywords(real_spoken, 4)
        fallback_query = " ".join(dict.fromkeys((topic_kw + " " + spoken_ascii).split()))[:120].strip() or f"{short_topic} aesthetic lifestyle"
        raw_sq = str(ai.get("search_query") or "").strip()
        if atype == "stock_video":
            search_q = _enrich_broll_search_query(raw_sq or fallback_query, brief["topic"], role, real_spoken)
        else:
            search_q = raw_sq[:160]
        ai_p = str(ai.get("ai_prompt") or (f"Cinematic natural-light editorial shot of {search_q or fallback_query}" if atype == "stock_video" else "")).strip()[:300]

        sc_dict: Dict[str, Any] = {
            "id": idx + 1,
            "beat_role": role,
            "duration": round(dur, 3),
            "source_start": round(float(slot["source_start"]), 3),
            "source_end": round(float(slot["source_end"]), 3),
            "asset_type": atype,
            "clip": clip_path,
            "image": None,
            "card_type": ctype,
            "card_data": card_data,
            "voiceover_text": vo,
            "voiceover_audio": None,
            "on_screen_text": ost,
            "keyword_highlight": kw,
            "textAnim": anim,
            "motion": motion,
            "transition": trans,
            "sfx": sfx,
            "ui_callout": callout,
            "license_meta": lic,
        }
        if search_q:
            sc_dict["search_query"] = search_q
        if ai_p:
            sc_dict["ai_prompt"] = ai_p
        if slot.get("clip_override"):
            sc_dict["broll_meta"] = {
                "source_type": "uploaded",
                "filename": slot.get("broll_label") or os.path.basename(str(slot["clip_override"])),
                "url": slot.get("broll_url") or "",
                "original_duration": float(slot.get("broll_duration") or dur),
                "trim_start": round(float(slot["source_start"]), 3),
                "trim_end": round(float(slot["source_end"]), 3),
            }
        if slot.get("preserve_original_audio") and not rewrite_script:
            sc_dict["preserve_original_audio"] = True
        if slot.get("audio_from_raw"):
            sc_dict["audio_from_raw"] = True
            sc_dict["raw_audio_start"] = round(float(slot.get("raw_audio_start") or 0.0), 3)
            sc_dict["raw_audio_end"] = round(float(slot.get("raw_audio_end") or dur), 3)
        scenes.append(sc_dict)

    return scenes


def _build_beat_grid(ref: Dict[str, Any], total_duration: float) -> List[float]:
    """Construct sorted beat boundary timestamps in seconds from beat_times, bpm, or detected_avg_cut_sec."""
    horizon = max(float(total_duration or 30.0) + 25.0, 45.0)
    raw_beats = [float(b) for b in (ref.get("beat_times") or []) if isinstance(b, (int, float)) and float(b) > 0.0]
    raw_beats = sorted(set(round(b, 3) for b in raw_beats))
    bpm = float(ref.get("bpm") or 0.0)
    avg_cut = float(ref.get("detected_avg_cut_sec") or 0.0)
    mode = str(ref.get("mode") or "none").lower()

    if len(raw_beats) >= 2:
        intervals = [
            raw_beats[i] - raw_beats[i - 1]
            for i in range(1, len(raw_beats))
            if 0.2 <= (raw_beats[i] - raw_beats[i - 1]) <= 3.5
        ]
        if intervals:
            intervals.sort()
            step = intervals[len(intervals) // 2]
        elif bpm > 0:
            step = 60.0 / max(40.0, min(220.0, bpm))
        else:
            step = 0.5
        grid = list(raw_beats)
        last = grid[-1]
        while last < horizon:
            last = round(last + step, 3)
            grid.append(last)
        return grid

    if bpm > 0:
        step = 60.0 / max(40.0, min(220.0, bpm))
        grid: List[float] = []
        t = step
        while t <= horizon:
            grid.append(round(t, 3))
            t += step
        return grid

    if mode == "bgm_and_pacing" and avg_cut > 0:
        pace = max(1.2, min(6.0, avg_cut))
        grid = []
        t = pace
        while t <= horizon:
            grid.append(round(t, 3))
            t += pace
        return grid

    return []


def align_scenes_to_beats(timeline: dict) -> dict:
    """Snap scene durations cleanly toward beat_times/BPM or reference cut pacing."""
    if not isinstance(timeline, dict):
        raise TypeError("timeline must be a dict")

    validated = validate_timeline(timeline)
    scenes = validated.get("scenes") or []
    ref = validated.get("reference") or {}
    if not scenes or not ref.get("beat_sync", True):
        return validated

    total_dur = sum(float(sc.get("duration") or 0.0) for sc in scenes)
    beat_grid = _build_beat_grid(ref, total_dur)
    if not beat_grid:
        return validated

    mode = str(ref.get("mode") or "none").lower()
    avg_cut = float(ref.get("detected_avg_cut_sec") or 0.0)
    use_ref_pace = (mode == "bgm_and_pacing" and avg_cut > 0.0)

    cursor = 0.0
    scene_windows: Dict[int, Tuple[float, float, float, float]] = {}
    old_cursor = 0.0

    for idx, sc in enumerate(scenes):
        orig_dur = float(sc.get("duration") or 2.5)
        old_start = old_cursor
        old_end = old_cursor + orig_dur
        old_cursor = old_end

        is_hook = (idx == 0) or (str(sc.get("beat_role") or "").lower() == "hook")
        is_user_clip = (sc.get("asset_type") == "user_clip")

        desired_dur = orig_dur
        if use_ref_pace and not is_user_clip:
            pace = max(1.2, min(6.5, avg_cut))
            if is_hook:
                desired_dur = min(2.8, max(1.3, 0.5 * orig_dur + 0.5 * min(pace, 2.8)))
            else:
                desired_dur = min(7.5, max(1.4, 0.45 * orig_dur + 0.55 * pace))

        min_d = 1.2 if (not is_user_clip or orig_dur >= 1.2) else max(0.5, orig_dur)
        if is_hook:
            max_d = 3.0 if (not is_user_clip or orig_dur >= 3.0) else max(min_d, orig_dur)
        elif is_user_clip:
            max_d = max(min_d, orig_dur)
        else:
            max_d = max(min_d + 0.6, desired_dur + 1.2)

        candidates = [b for b in beat_grid if min_d - 1e-6 <= (b - cursor) <= max_d + 1e-6]
        if candidates:
            best_b = min(candidates, key=lambda b: abs((b - cursor) - desired_dur))
            new_dur = round(max(min_d, min(max_d, best_b - cursor)), 3)
        else:
            new_dur = round(max(min_d, min(max_d, desired_dur)), 3)

        sc["duration"] = new_dur
        if is_user_clip:
            st = max(0.0, float(sc.get("source_start") or 0.0))
            sc["source_end"] = round(st + new_dur, 3)

        sid = int(sc.get("id") or (idx + 1))
        scene_windows[sid] = (old_start, old_end, cursor, cursor + new_dur)
        cursor = round(cursor + new_dur, 3)

    # Resync word_timestamps proportionally if voiceover audio already exists; otherwise rebuild cleanly
    has_vo_audio = any(bool(sc.get("voiceover_audio")) for sc in scenes)
    existing_ts = (validated.get("captions") or {}).get("word_timestamps") or []
    if has_vo_audio and existing_ts:
        resynced_ts: List[Dict[str, Any]] = []
        for item in existing_ts:
            sid = int(item.get("scene_id") or 1)
            win = scene_windows.get(sid)
            if not win:
                resynced_ts.append(item)
                continue
            o_st, o_en, n_st, n_en = win
            o_span = max(o_en - o_st, 0.1)
            n_span = max(n_en - n_st, 0.1)
            w_st = n_st + ((float(item["start"]) - o_st) / o_span) * n_span
            w_en = n_st + ((float(item["end"]) - o_st) / o_span) * n_span
            entry = copy.deepcopy(item)
            entry["start"] = round(max(n_st, min(n_en, w_st)), 3)
            entry["end"] = round(max(entry["start"], min(n_en, w_en)), 3)
            resynced_ts.append(entry)
        validated["captions"]["word_timestamps"] = resynced_ts
    else:
        validated["captions"]["word_timestamps"] = build_word_timestamps(scenes)

    validated = validate_timeline(validated)
    validated["qa_report"] = run_qa_checks(validated)
    return validated


def generate_storyboard(
    brief: dict,
    raw_video_path: Optional[str] = None,
    config: Optional[dict] = None,
    reference: Optional[dict] = None,
    broll_clips: Optional[List[Dict[str, Any]]] = None,
) -> dict:
    """Generate a validated canonical timeline storyboard from a brief, optional raw video, b-rolls, and reference."""
    cfg = load_env_config(config)
    raw_path = str(raw_video_path).strip() if isinstance(raw_video_path, str) and raw_video_path.strip() else None

    brief_input = copy.deepcopy(brief) if isinstance(brief, dict) else {}
    ref_input = copy.deepcopy(reference) if isinstance(reference, dict) else None
    if ref_input is None and isinstance(brief_input.get("reference"), dict):
        ref_input = copy.deepcopy(brief_input["reference"])
    if ref_input is None and isinstance(cfg.get("reference"), dict):
        ref_input = copy.deepcopy(cfg["reference"])

    video_info: Optional[Dict[str, Any]] = None
    if raw_path:
        video_info = inspect_raw_video(raw_path)
        if not brief_input.get("platform"):
            brief_input["platform"] = "youtube_16_9" if video_info["width"] > video_info["height"] else "instagram_reels"
        if not brief_input.get("target_duration") and not brief_input.get("length"):
            brief_input["target_duration"] = max(10, int(round(video_info["duration"])))

    timeline = create_empty_timeline(brief_input)
    if ref_input is not None:
        timeline["reference"] = ref_input
        timeline = validate_timeline(timeline)

    norm_brief = timeline["brief"]
    norm_ref = timeline["reference"]
    now = utc_now_iso()

    # Apply cloned Instagram/YouTube reference edit style profile when clone_style is enabled
    style_prof = norm_ref.get("style_profile") if isinstance(norm_ref.get("style_profile"), dict) else None
    clone_active = bool(style_prof and _coerce_bool(norm_ref.get("clone_style"), True))
    if clone_active and style_prof is not None:
        norm_ref["clone_style"] = True
        if style_prof.get("recommended_theme") and not brief_input.get("theme"):
            norm_brief["theme"] = normalize_theme(style_prof["recommended_theme"])
        if style_prof.get("recommended_vibe") and not brief_input.get("vibe"):
            norm_brief["vibe"] = normalize_vibe(style_prof["recommended_vibe"])
        if style_prof.get("recommended_caption_style") and not brief_input.get("caption_style"):
            brief_input["caption_style"] = style_prof["recommended_caption_style"]
        if style_prof.get("recommended_transition_mode") and not brief_input.get("transition_mode"):
            brief_input["transition_mode"] = style_prof["recommended_transition_mode"]

    # Apply Lapoz/Orion 9-Skill Signature Look when skill_id is specified (or recommended by cloned style)
    raw_skill_id = (
        brief_input.get("skill_id")
        or cfg.get("skill_id")
        or (
            (style_prof.get("recommended_skill_id") or style_prof.get("skill_id"))
            if (clone_active and style_prof)
            else None
        )
    )
    skill = _get_skill_by_id(str(raw_skill_id)) if raw_skill_id else None
    if skill:
        norm_brief["skill_id"] = skill["id"]
        if skill.get("theme") and not brief_input.get("theme"):
            norm_brief["theme"] = normalize_theme(skill["theme"])
        if skill.get("vibe") and not brief_input.get("vibe"):
            norm_brief["vibe"] = normalize_vibe(skill["vibe"])
        if skill.get("caption_style") and not brief_input.get("caption_style"):
            brief_input["caption_style"] = skill["caption_style"]
        if skill.get("transition_mode") and not brief_input.get("transition_mode"):
            brief_input["transition_mode"] = skill["transition_mode"]

    explicit_cap_style = str(
        brief_input.get("caption_style") or cfg.get("caption_style") or ""
    ).strip()
    if explicit_cap_style in VALID_TEXT_ANIMS:
        caption_style = explicit_cap_style
    elif norm_brief["vibe"] == "funny":
        caption_style = "hormozi-pop"
    else:
        caption_style = "ae-pop-bounce"

    transition_mode = str(brief_input.get("transition_mode") or cfg.get("transition_mode") or "dynamic").strip().lower()
    enhance_voice = _coerce_bool(brief_input.get("enhance_voice", cfg.get("enhance_voice")), True)
    language_polish = _coerce_bool(brief_input.get("language_polish", cfg.get("language_polish")), True)
    captions_enabled = _coerce_bool(brief_input.get("captions_enabled", cfg.get("captions_enabled")), True)
    trim_silences = _coerce_bool(brief_input.get("trim_silences", cfg.get("trim_silences")), True)
    default_fillers = bool(skill and skill.get("id") == "chatcut_talking_head")
    remove_fillers = _coerce_bool(brief_input.get("remove_fillers", cfg.get("remove_fillers")), default_fillers)
    timeline["workflow_mode"] = "raw_broll" if raw_path else "brief_ai"
    timeline.setdefault("render_options", {})["enhance_voice"] = enhance_voice
    timeline["render_options"]["language_polish"] = language_polish
    timeline["render_options"]["trim_silences"] = trim_silences
    timeline["render_options"]["remove_fillers"] = remove_fillers

    rewrite_script = bool(brief_input.get("rewrite_script", cfg.get("rewrite_script", False)))
    auto_pilot = bool(brief_input.get("auto_pilot", cfg.get("auto_pilot", False)))
    norm_brief["rewrite_script"] = rewrite_script
    norm_brief["auto_pilot"] = auto_pilot

    if auto_pilot and not raw_skill_id:
        # Auto Pilot selects the cleanest suitable editing style while preserving original dialogue!
        topic_l = str(norm_brief.get("topic") or "").lower()
        goal_l = str(norm_brief.get("goal") or "").lower()
        vibe_l = str(norm_brief.get("vibe") or "").lower()
        if video_info and raw_path:
            rec_id = "chatcut_talking_head"
        elif any(k in topic_l for k in ("how ", "why ", "explain", "tutorial", "guide", "step")) or goal_l == "teach" or vibe_l == "educational":
            rec_id = "chatcut_whiteboard"
        elif any(k in topic_l for k in ("story", "history", "documentary", "journey", "case study", "film")):
            rec_id = "chatcut_short_film"
        else:
            rec_id = "billboard"
        skill = _get_skill_by_id(rec_id)
        if skill:
            norm_brief["skill_id"] = skill["id"]
            norm_brief["recommended_skill_id"] = skill["id"]
            if skill.get("theme") and not brief_input.get("theme"):
                norm_brief["theme"] = normalize_theme(skill["theme"])
            if skill.get("vibe") and not brief_input.get("vibe"):
                norm_brief["vibe"] = normalize_vibe(skill["vibe"])
            if skill.get("caption_style") and not brief_input.get("caption_style"):
                brief_input["caption_style"] = skill["caption_style"]
            if skill.get("transition_mode") and not brief_input.get("transition_mode"):
                brief_input["transition_mode"] = skill["transition_mode"]

    if video_info and raw_path:
        asr_res = transcribe_with_whisper(raw_path, language=norm_brief["language"], config=cfg)
        timeline["asr_status"] = {
            "ok": bool(asr_res.get("ok")),
            "engine": asr_res.get("engine", "none"),
            "word_count": len(asr_res.get("words") or []),
            "chunks_ok": int(asr_res.get("chunks_ok") or (1 if asr_res.get("ok") else 0)),
            "chunks_total": int(asr_res.get("chunks_total") or 1),
            "partial": bool(asr_res.get("partial")),
            "error": asr_res.get("error"),
        }
        timeline["transcript"] = str(asr_res.get("text") or "").strip()
        if trim_silences:
            min_sil_sec = 0.38 if (skill and skill.get("id") == "broll_loop_pro") else float(cfg.get("silence_threshold", 0.45))
            sil_res = _get_speech_silences(
                raw_path,
                min_silence_sec=min_sil_sec,
                noise_db=float(cfg.get("noise_threshold", -32.0)),
                asr_res=asr_res,
            )
            speech_segments = sil_res.get("speech_ranges") or detect_speech_segments(
                raw_path,
                audio_stream_index=video_info.get("audio_stream_index"),
                noise_db=float(cfg.get("noise_threshold", -30.0)),
                min_silence=float(cfg.get("silence_threshold", 0.28)),
            )
        else:
            dur_raw = float(video_info.get("duration") or 0.0)
            speech_segments = [{"start": 0.0, "end": round(dur_raw, 3), "duration": round(dur_raw, 3)}] if dur_raw > 0 else []

        # Optional clip subrange from AI Clipper ("Edit Clip in Studio")
        clip_st_raw = brief_input.get("clip_start", cfg.get("clip_start"))
        clip_en_raw = brief_input.get("clip_end", cfg.get("clip_end"))
        if clip_st_raw is not None and clip_en_raw is not None:
            try:
                c_st = max(0.0, float(clip_st_raw))
                c_en = min(float(video_info.get("duration") or c_st + 60.0), float(clip_en_raw))
                if c_en > c_st + 0.5:
                    clipped_segs: List[Dict[str, float]] = []
                    for sg in speech_segments:
                        ov_st = max(c_st, float(sg["start"]))
                        ov_en = min(c_en, float(sg["end"]))
                        if ov_en - ov_st >= 0.35:
                            clipped_segs.append({"start": round(ov_st, 3), "end": round(ov_en, 3), "duration": round(ov_en - ov_st, 3)})
                    speech_segments = clipped_segs or [{"start": round(c_st, 3), "end": round(c_en, 3), "duration": round(c_en - c_st, 3)}]
            except (TypeError, ValueError):
                pass

        slots = _build_raw_beat_slots(
            speech_segments, norm_brief, broll_clips=broll_clips, skill=skill, trim_silences=trim_silences
        )
        scenes = _map_raw_video_scenes(
            slots,
            norm_brief,
            video_info,
            cfg,
            caption_style=caption_style,
            transition_mode=transition_mode,
            asr_res=asr_res,
            language_polish=language_polish,
            skill=skill,
            rewrite_script=rewrite_script,
        )
        timeline["raw_footage"] = raw_path
        if broll_clips:
            timeline["broll_clips"] = copy.deepcopy(broll_clips)
        timeline["format"] = get_format_for_platform(norm_brief["platform"], fps=30)
    else:
        shot_bp = (
            norm_ref.get("shot_blueprint")
            or (ref_input.get("shot_blueprint") if isinstance(ref_input, dict) else None)
            or (style_prof.get("shot_blueprint") if style_prof else None)
        )
        mimic_active = bool(
            norm_ref.get("mimic_blueprint")
            or (ref_input.get("mimic_blueprint") if isinstance(ref_input, dict) else False)
            or (skill and skill.get("id") == "reelmimic_clone")
        )
        if mimic_active and isinstance(shot_bp, dict) and isinstance(shot_bp.get("durations"), list) and len(shot_bp["durations"]) >= 2:
            bp_durs = [float(d) for d in shot_bp["durations"][:10] if float(d or 0.0) > 0.2]
            pref_cards = [c for c in ((skill or {}).get("preferred_cards") or []) if c in _valid_card_types() and c != "none"] or ["title_card", "stat_counter", "kinetic_quote"]
            plan = []
            c_idx = 0
            for b_i, b_dur in enumerate(bp_durs):
                role = "hook" if b_i == 0 else ("cta" if b_i == len(bp_durs) - 1 else ("proof" if len(bp_durs) >= 4 and b_i == len(bp_durs) - 2 else "value"))
                clamped_d = round(min(2.8, max(1.4, b_dur)) if b_i == 0 else min(8.0, max(1.6, b_dur)), 2)
                if b_i == 0 or b_i == len(bp_durs) - 1 or b_i % 2 == 0:
                    plan.append((role, "stock_video", "none", clamped_d))
                else:
                    ct = pref_cards[c_idx % len(pref_cards)]
                    c_idx += 1
                    plan.append((role, "motion_card", ct, clamped_d))
        else:
            plan = _allocate_scene_durations(
                float(norm_brief["target_duration"]),
                is_short=(norm_brief["platform"] != "youtube_16_9"),
                skill=skill,
            )

        # Fetch live 2026 web/news & entity visual references for the script/topic
        live_ref_data: Dict[str, Any] = {}
        try:
            import live_research  # type: ignore
            live_ref_data = live_research.fetch_latest_script_references(
                norm_brief["topic"],
                audience=norm_brief["audience"],
            )
            if live_ref_data:
                timeline["research"] = live_ref_data
        except Exception:
            live_ref_data = {}

        # Adapt plan slots to requested visual_mode (broll / ai_video / animated_character)
        vis_mode = str(norm_brief.get("visual_mode") or "auto").strip().lower()
        if vis_mode == "ai_video":
            plan = [
                (r, ("ai_clip" if a in ("stock_video", "ai_clip") else ("ai_clip" if i % 2 == 0 else a)), ("none" if (a in ("stock_video", "ai_clip") or i % 2 == 0) else c), d)
                for i, (r, a, c, d) in enumerate(plan)
            ]
        elif vis_mode == "animated_character":
            plan = [
                (r, ("motion_card" if i % 2 == 0 else "ai_clip"), ("character_host" if i % 2 == 0 else "none"), d)
                for i, (r, a, c, d) in enumerate(plan)
            ]
        elif vis_mode == "broll":
            plan = [
                (r, ("stock_video" if i in (0, len(plan) - 1) or i % 3 != 1 else a), ("none" if i in (0, len(plan) - 1) or i % 3 != 1 else c), d)
                for i, (r, a, c, d) in enumerate(plan)
            ]

        scenes = _llm_brief_scenes(
            norm_brief,
            plan,
            cfg,
            now,
            caption_style=caption_style,
            transition_mode=transition_mode,
            skill=skill,
            research=live_ref_data,
        )
        if not scenes:
            scenes = _fallback_brief_scenes(
                norm_brief,
                plan,
                now,
                caption_style=caption_style,
                transition_mode=transition_mode,
                skill=skill,
            )

        # Attach matched live reference entity photos onto scenes based on each scene's script words
        ref_imgs = (live_ref_data.get("reference_images") or []) if isinstance(live_ref_data, dict) else []
        if ref_imgs:
            used_ref_urls = set()
            for sc in scenes:
                if sc.get("reference_image"):
                    continue
                blob = f"{sc.get('reference_entity', '')} {sc.get('voiceover_text', '')} {sc.get('search_query', '')}".lower()
                matched_img = None
                for r_img in ref_imgs:
                    u = str(r_img.get("url") or "").strip()
                    ent = str(r_img.get("entity") or r_img.get("title") or "").strip().lower()
                    if u and u not in used_ref_urls and ent and any(tok in blob for tok in ent.split() if len(tok) >= 3):
                        matched_img = r_img
                        break
                if matched_img:
                    sc["reference_image"] = matched_img["url"]
                    if not sc.get("reference_entity") and matched_img.get("entity"):
                        sc["reference_entity"] = str(matched_img["entity"])[:100]
                    used_ref_urls.add(matched_img["url"])
        if mimic_active and isinstance(shot_bp, dict):
            bp_motions = shot_bp.get("motions") or []
            bp_trans = shot_bp.get("transitions") or []
            for b_i, sc in enumerate(scenes):
                if b_i < len(bp_motions) and str(bp_motions[b_i]).lower() in VALID_MOTIONS and sc.get("asset_type") != "motion_card":
                    sc["motion"] = str(bp_motions[b_i]).lower()
                if b_i > 0 and b_i < len(bp_trans) and str(bp_trans[b_i]).lower() in VALID_TRANSITIONS:
                    sc["transition"] = str(bp_trans[b_i]).lower()
        if language_polish:
            for sc in scenes:
                if sc.get("voiceover_text"):
                    sc["voiceover_text"] = polish_text_languagetool(sc["voiceover_text"], norm_brief["language"], cfg).get("text") or sc["voiceover_text"]
        if broll_clips:
            valid_br = [b for b in broll_clips if isinstance(b, dict) and (b.get("path") or b.get("url"))]
            br_idx = 0
            for sc in scenes:
                if br_idx >= len(valid_br):
                    break
                if sc.get("asset_type") in ("stock_video", "ai_clip") and not sc.get("clip"):
                    br = valid_br[br_idx]
                    br_idx += 1
                    sc["asset_type"] = "stock_video"
                    sc["clip"] = br.get("path") or br.get("url")
                    sc["broll_meta"] = {
                        "source_type": "uploaded",
                        "filename": br.get("original_name") or br.get("filename") or f"broll_{br_idx}",
                        "url": br.get("url") or "",
                        "original_duration": float(br.get("duration") or sc.get("duration") or 3.0),
                        "trim_start": 0.0,
                        "trim_end": float(sc.get("duration") or 3.0),
                    }
                    sc["license_meta"] = make_license_meta("user_broll", br.get("url") or "local://broll", "User-owned B-roll footage", now)
            timeline["broll_clips"] = copy.deepcopy(valid_br)

    if skill:
        scenes = _apply_awesome_skill_workflow(scenes, norm_brief, skill, is_raw=bool(raw_path))
    timeline["scenes"] = scenes
    music = _resolve_music_defaults(norm_brief["vibe"], brief_input, cfg)

    # Apply extracted reference BGM track when reference mode requests BGM and user didn't pick "none"
    ref_audio_path = str(norm_ref.get("audio_path") or "").strip()
    ref_mode = str(norm_ref.get("mode") or "none").lower()
    if ref_mode in ("bgm_only", "bgm_and_pacing") and ref_audio_path and music.get("choice") != "none":
        music = {
            "choice": "custom",
            "file": ref_audio_path,
            "volume": 0.16,
            "license_meta": norm_ref.get("license_meta")
            or make_license_meta(
                "reference_extract",
                f"local://{os.path.basename(ref_audio_path)}",
                "User-supplied reference audio",
                now,
            ),
        }

    timeline["music"] = music
    timeline["captions"] = {
        "enabled": captions_enabled,
        "style": caption_style,
        "generate_ass": True,
        "word_timestamps": build_word_timestamps(scenes),
    }

    validated = validate_timeline(timeline)
    if skill:
        validated["brief"]["skill_id"] = skill["id"]
    validated.setdefault("render_options", {})["trim_silences"] = trim_silences
    validated["render_options"]["remove_fillers"] = remove_fillers
    if remove_fillers:
        _strip_filler_words_from_timeline(validated)
    if validated["reference"].get("beat_sync") and (
        validated["reference"].get("beat_times")
        or validated["reference"].get("bpm", 0) > 0
        or (validated["reference"].get("mode") == "bgm_and_pacing" and validated["reference"].get("detected_avg_cut_sec", 0) > 0)
    ):
        validated = align_scenes_to_beats(validated)
    else:
        validated["qa_report"] = run_qa_checks(validated)
    return validated


def _apply_scene_patch(existing: Dict[str, Any], patch: Dict[str, Any], raw_footage: Optional[str]) -> Dict[str, Any]:
    updated = copy.deepcopy(existing)
    remove_broll = bool(patch.get("remove_broll"))
    for k, v in patch.items():
        if k in ("id", "remove_broll"):
            continue
        if k == "card_data" and isinstance(v, dict) and isinstance(updated.get("card_data"), dict):
            updated["card_data"].update(copy.deepcopy(v))
        elif k == "license_meta" and isinstance(v, dict) and isinstance(updated.get("license_meta"), dict):
            updated["license_meta"].update(copy.deepcopy(v))
        elif k == "broll_meta" and v is None:
            updated.pop("broll_meta", None)
        else:
            updated[k] = copy.deepcopy(v)

    if remove_broll:
        updated.pop("broll_meta", None)
        updated["image"] = None
        if raw_footage:
            updated["asset_type"] = "user_clip"
            updated["clip"] = raw_footage
            r_st = updated.get("raw_audio_start")
            r_en = updated.get("raw_audio_end")
            if r_st is not None:
                updated["source_start"] = float(r_st)
                if r_en is not None and float(r_en) > float(r_st):
                    updated["source_end"] = float(r_en)
                    updated["duration"] = round(float(r_en) - float(r_st), 3)
            updated["audio_from_raw"] = False
        else:
            updated["asset_type"] = "stock_video"
            updated["clip"] = None
            updated["license_meta"] = make_license_meta("pending_resolution", "", "pending", utc_now_iso())

    if updated.get("asset_type") == "user_clip" or (updated.get("broll_meta") and updated.get("clip")):
        dur = max(0.5, float(updated.get("duration") or 1.0))
        st = max(0.0, float(updated.get("source_start") or 0.0))
        old_dur = float(existing.get("duration") or dur)
        old_st = float(existing.get("source_start") or st)
        old_end = existing.get("source_end")
        new_end = patch.get("source_end")

        dur_changed = "duration" in patch and abs(dur - old_dur) > 1e-4
        st_changed = "source_start" in patch and abs(st - old_st) > 1e-4
        end_explicitly_changed = (
            "source_end" in patch
            and new_end is not None
            and old_end is not None
            and abs(float(new_end) - float(old_end)) > 1e-4
        )
        if ("source_end" not in patch or new_end is None) and ("duration" in patch or "source_start" in patch):
            updated["source_end"] = round(st + dur, 3)
        elif (dur_changed or st_changed) and not end_explicitly_changed:
            updated["source_end"] = round(st + dur, 3)
        elif end_explicitly_changed and not dur_changed:
            updated["duration"] = round(max(0.5, float(new_end) - st), 3)
        elif not end_explicitly_changed and abs((float(updated.get("source_end") or 0.0) - st) - dur) > 0.05:
            updated["source_end"] = round(st + dur, 3)

        # Preserve talking-head original audio underneath scene B-roll!
        if raw_footage and ((updated.get("clip") and str(updated.get("clip")) != str(raw_footage)) or updated.get("image")) and "audio_from_raw" not in patch:
            if updated.get("raw_audio_start") is None:
                updated["raw_audio_start"] = float(existing.get("raw_audio_start") if existing.get("raw_audio_start") is not None else (existing.get("source_start") or 0.0))
            if updated.get("raw_audio_end") is None:
                updated["raw_audio_end"] = float(existing.get("raw_audio_end") if existing.get("raw_audio_end") is not None else (updated["raw_audio_start"] + float(updated.get("duration") or dur)))
            updated["audio_from_raw"] = True
            updated["preserve_original_audio"] = True

    if updated.get("asset_type") == "motion_card":
        if updated.get("card_type") in (None, "", "none"):
            updated["card_type"] = "title_card"
        src = str((updated.get("license_meta") or {}).get("source") or "")
        if not src or src == "pending_resolution":
            updated["license_meta"] = make_license_meta(
                "studio_motion_card", "local://motion_card", "Generated locally (CC0)", utc_now_iso()
            )
    elif updated.get("asset_type") == "user_clip" and not updated.get("clip") and not updated.get("image") and raw_footage:
        updated["clip"] = raw_footage
    elif updated.get("asset_type") == "stock_video" and not updated.get("clip"):
        src = str((updated.get("license_meta") or {}).get("source") or "")
        if src == "studio_motion_card":
            updated["license_meta"] = make_license_meta("pending_resolution", "", "pending", utc_now_iso())

    return updated


def apply_storyboard_edits(timeline: dict, edits: dict) -> dict:
    """Apply user edits to brief, music, captions, render_options, or scenes and re-validate."""
    if not isinstance(timeline, dict):
        raise TypeError("timeline must be a dict")
    if not isinstance(edits, dict):
        raise TypeError("edits must be a dict")

    updated = copy.deepcopy(timeline)
    raw_footage = updated.get("raw_footage")

    # 1. Brief, theme, voice & format edits
    updated.setdefault("brief", {})
    platform_before = normalize_platform(updated["brief"].get("platform"))
    if isinstance(edits.get("brief"), dict):
        updated["brief"].update(copy.deepcopy(edits["brief"]))
    for flat_brief_key in ("theme", "voice_id", "voice_gender", "language", "vibe", "goal", "audience", "topic"):
        if flat_brief_key in edits and edits[flat_brief_key] is not None:
            updated["brief"][flat_brief_key] = edits[flat_brief_key]
    platform_after = normalize_platform(updated["brief"].get("platform"))
    if platform_after != platform_before and "format" not in edits:
        fps = int((updated.get("format") or {}).get("fps") or 30)
        updated["format"] = get_format_for_platform(platform_after, fps=fps)

    if isinstance(edits.get("format"), dict):
        updated.setdefault("format", {})
        updated["format"].update(copy.deepcopy(edits["format"]))

    # 1b. Reference edits
    ref_updated = False
    if isinstance(edits.get("reference"), dict):
        updated.setdefault("reference", {})
        updated["reference"].update(copy.deepcopy(edits["reference"]))
        ref_updated = True
    if "beat_sync" in edits:
        updated.setdefault("reference", {})
        updated["reference"]["beat_sync"] = bool(edits["beat_sync"])
        ref_updated = True

    # 2. Music edits (nested dict or flat convenience keys)
    updated.setdefault("music", {})
    prev_music_choice = str(updated["music"].get("choice") or "lofi").lower()
    if isinstance(edits.get("music"), dict):
        updated["music"].update(copy.deepcopy(edits["music"]))
    if "music_choice" in edits:
        updated["music"]["choice"] = edits["music_choice"]
    if "music_volume" in edits:
        updated["music"]["volume"] = edits["music_volume"]

    new_music_choice = str(updated["music"].get("choice") or "lofi").lower()
    music_edit_dict = edits.get("music") if isinstance(edits.get("music"), dict) else {}
    explicit_custom_file = bool(music_edit_dict.get("file"))
    cur_lic_url = str((updated["music"].get("license_meta") or {}).get("url") or "")
    expected_fname = _MUSIC_FILE_MAP.get(new_music_choice, "")
    lic_mismatches_choice = (
        (new_music_choice == "none" and cur_lic_url != "")
        or (bool(expected_fname) and expected_fname not in cur_lic_url)
    )
    if new_music_choice in ("custom", "reference"):
        ref_audio = str((updated.get("reference") or {}).get("audio_path") or "").strip()
        if not updated["music"].get("file") and ref_audio:
            updated["music"]["file"] = ref_audio
        cur_file = str(updated["music"].get("file") or "").strip()
        cur_src = str((updated["music"].get("license_meta") or {}).get("source") or "").strip()
        if cur_file and (not cur_src or cur_src == "pending_resolution" or cur_src == "studio_bundled_music"):
            updated["music"]["license_meta"] = (updated.get("reference") or {}).get("license_meta") or make_license_meta(
                "reference_extract",
                f"local://{os.path.basename(cur_file)}",
                "User-supplied reference audio",
                utc_now_iso(),
            )
    elif (new_music_choice != prev_music_choice or updated["music"].get("file") is None or lic_mismatches_choice) and not explicit_custom_file:
        if new_music_choice == "none":
            updated["music"]["file"] = None
            updated["music"]["license_meta"] = make_license_meta("none", "", "No background music", utc_now_iso())
        else:
            fname = _MUSIC_FILE_MAP.get(new_music_choice)
            fpath = os.path.join(MUSIC_DIR, fname) if fname else None
            if fpath and os.path.exists(fpath):
                updated["music"]["file"] = fpath
                updated["music"]["license_meta"] = make_license_meta(
                    "studio_bundled_music",
                    f"local://assets/music/{fname}",
                    "Royalty-free studio bundled audio",
                    utc_now_iso(),
                )
            else:
                updated["music"]["file"] = None
                updated["music"]["license_meta"] = make_license_meta(
                    "pending_resolution", "", "pending", utc_now_iso()
                )

    # 3. Captions edits
    updated.setdefault("captions", {})
    if isinstance(edits.get("captions"), dict):
        updated["captions"].update(copy.deepcopy(edits["captions"]))
    if "captions_enabled" in edits:
        updated["captions"]["enabled"] = bool(edits["captions_enabled"])
    if "caption_style" in edits:
        updated["captions"]["style"] = edits["caption_style"]

    # 4. Render options edits
    if isinstance(edits.get("render_options"), dict):
        updated.setdefault("render_options", {})
        updated["render_options"].update(copy.deepcopy(edits["render_options"]))

    # 5. Scene edits
    scenes: List[Dict[str, Any]] = copy.deepcopy(updated.get("scenes") or [])
    by_id: Dict[int, Dict[str, Any]] = {}
    for sc in scenes:
        if isinstance(sc, dict) and "id" in sc:
            try:
                by_id[int(sc["id"])] = sc
            except (TypeError, ValueError):
                pass

    if isinstance(edits.get("scenes"), list):
        new_scenes: List[Dict[str, Any]] = []
        for idx, item in enumerate(edits["scenes"]):
            if not isinstance(item, dict):
                continue
            sid = item.get("id")
            try:
                sid_int = int(sid) if sid is not None else None
            except (TypeError, ValueError):
                sid_int = None
            base_scene = by_id.get(sid_int) if sid_int is not None else (scenes[idx] if idx < len(scenes) else {})
            if base_scene:
                merged = _apply_scene_patch(base_scene, item, raw_footage)
                if sid_int is not None:
                    merged["id"] = sid_int
                new_scenes.append(merged)
            else:
                new_scenes.append(copy.deepcopy(item))
        scenes = new_scenes

    patches = edits.get("scene_patches") or edits.get("update_scenes")
    if isinstance(patches, dict):
        for sid_key, patch in patches.items():
            if not isinstance(patch, dict):
                continue
            try:
                sid_int = int(sid_key)
            except (TypeError, ValueError):
                continue
            for idx, sc in enumerate(scenes):
                if int(sc.get("id", -1)) == sid_int:
                    scenes[idx] = _apply_scene_patch(sc, patch, raw_footage)
                    break
    elif isinstance(patches, list):
        for patch in patches:
            if not isinstance(patch, dict) or "id" not in patch:
                continue
            try:
                sid_int = int(patch["id"])
            except (TypeError, ValueError):
                continue
            for idx, sc in enumerate(scenes):
                if int(sc.get("id", -1)) == sid_int:
                    scenes[idx] = _apply_scene_patch(sc, patch, raw_footage)
                    break

    delete_ids = edits.get("delete_scene_ids")
    if isinstance(delete_ids, list) and delete_ids:
        del_set = {int(x) for x in delete_ids if str(x).isdigit()}
        scenes = [sc for sc in scenes if int(sc.get("id", -1)) not in del_set]

    add_scene = edits.get("add_scene") or edits.get("insert_scene")
    if isinstance(add_scene, dict):
        next_id = max((int(sc.get("id", 0)) for sc in scenes), default=0) + 1
        new_sc = copy.deepcopy(add_scene)
        new_sc.setdefault("id", next_id)
        insert_idx = new_sc.pop("insert_index", None)
        if isinstance(insert_idx, int) and 0 <= insert_idx <= len(scenes):
            scenes.insert(insert_idx, new_sc)
        else:
            scenes.append(new_sc)

    reorder_ids = edits.get("reorder_scene_ids")
    if isinstance(reorder_ids, list) and reorder_ids:
        id_map = {int(sc.get("id", idx + 1)): sc for idx, sc in enumerate(scenes)}
        reordered: List[Dict[str, Any]] = []
        used = set()
        for rid in reorder_ids:
            try:
                rid_int = int(rid)
            except (TypeError, ValueError):
                continue
            if rid_int in id_map and rid_int not in used:
                reordered.append(id_map[rid_int])
                used.add(rid_int)
        for idx, sc in enumerate(scenes):
            sid_int = int(sc.get("id", idx + 1))
            if sid_int not in used:
                reordered.append(sc)
        scenes = reordered

    # Propagate global caption style to scenes if caption_style/captions.style changed
    if "caption_style" in edits or (isinstance(edits.get("captions"), dict) and "style" in edits["captions"]):
        style = str(updated["captions"].get("style") or "")
        if style in VALID_TEXT_ANIMS:
            for sc in scenes:
                sc["textAnim"] = style

    if "transition_mode" in edits and edits["transition_mode"]:
        tmode = str(edits["transition_mode"]).strip().lower()
        for idx, sc in enumerate(scenes):
            sc["transition"] = _choose_transition(idx, str(sc.get("beat_role") or "value"), str(sc.get("asset_type") or "stock_video"), tmode)

    updated["scenes"] = scenes
    explicit_timestamps = isinstance(edits.get("captions"), dict) and "word_timestamps" in edits["captions"]
    if not explicit_timestamps:
        updated["captions"]["word_timestamps"] = build_word_timestamps(scenes)

    validated = validate_timeline(updated)
    if ref_updated and validated["reference"].get("beat_sync") and (
        validated["reference"].get("beat_times")
        or validated["reference"].get("bpm", 0) > 0
        or (validated["reference"].get("mode") == "bgm_and_pacing" and validated["reference"].get("detected_avg_cut_sec", 0) > 0)
    ):
        validated = align_scenes_to_beats(validated)
    else:
        validated["qa_report"] = run_qa_checks(validated)
    return validated


# ---------------------------------------------------------------------------
# Captik AI Long-Video -> Viral Shorts Clipper
# ---------------------------------------------------------------------------

def _score_clip_candidate_deterministic(text: str, dur: float, is_opener: bool = False) -> Tuple[int, int, str]:
    """Score a spoken segment for hook strength and shareability without LLM."""
    lower = (text or "").lower()
    words = [w for w in lower.split() if w]
    hook_hits = sum(
        1 for kw in ("hi,", "today", "why", "how", "stop", "secret", "case study", "mistake", "struggling", "post", "3", "?")
        if kw in lower
    )
    wps = len(words) / max(dur, 1.0)
    hook_score = min(97, max(68, 72 + (8 if is_opener else 0) + min(12, hook_hits * 4) + (4 if wps >= 1.8 else 0)))
    share_score = min(96, max(66, 70 + min(16, len(words) // 2) + (6 if "?" in lower or "struggling" in lower or "postpartum" in lower else 0)))
    reason = (
        "Strong intro + problem hook with clear viewer relevance."
        if is_opener
        else "Self-contained story beat with crisp spoken pacing and emotional resonance."
    )
    return int(hook_score), int(share_score), reason


def clip_long_video_to_shorts(
    raw_video_path: str,
    brief: Optional[Dict[str, Any]] = None,
    max_clips: int = 5,
    config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Captik-style AI Viral Shorts Clipper:
    Runs Whisper ASR + PySceneDetect + detect_speech_silences on raw footage,
    extracts standalone viral clip windows, and scores hook & shareability.
    """
    if not raw_video_path or not os.path.exists(raw_video_path):
        raise FileNotFoundError(f"Raw video not found: {raw_video_path}")

    cfg = load_env_config(config)
    b = copy.deepcopy(brief) if isinstance(brief, dict) else {}
    topic = str(b.get("topic") or "Viral Short").strip()
    lang = normalize_language(b.get("language"))
    skill = _get_skill_by_id(b.get("skill_id"))
    max_n = max(1, min(10, int(max_clips or 5)))

    video_info = inspect_raw_video(raw_video_path)
    total_dur = float(video_info.get("duration") or 0.0)
    asr_res = transcribe_with_whisper(raw_video_path, language=lang, config=cfg)
    scene_res = detect_scenes_pyscenedetect(raw_video_path)
    sil_res = _get_speech_silences(
        raw_video_path,
        min_silence_sec=float(cfg.get("silence_threshold", 0.45)),
        noise_db=float(cfg.get("noise_threshold", -32.0)),
        asr_res=asr_res,
    )

    transcript = str(asr_res.get("text") or "").strip()
    silences = sil_res.get("silences") or []
    speech_ranges = sil_res.get("speech_ranges") or [{"start": 0.0, "end": round(total_dur, 3), "duration": round(total_dur, 3)}]

    # Build candidate windows from speech_ranges / whisper segments
    candidates: List[Tuple[float, float]] = []
    if total_dur <= 42.0:
        active_st = float(speech_ranges[0]["start"]) if speech_ranges else 0.0
        active_en = float(speech_ranges[-1]["end"]) if speech_ranges else total_dur
        if active_en - active_st >= 3.0:
            candidates.append((round(active_st, 3), round(active_en, 3)))
        if active_en - active_st >= 10.0:
            mid_pt = round(active_st + (active_en - active_st) * 0.55, 3)
            candidates.append((round(active_st, 3), mid_pt))
            if active_en - (active_st + (active_en - active_st) * 0.35) >= 4.0:
                candidates.append((round(active_st + (active_en - active_st) * 0.35, 3), round(active_en, 3)))
        for sg in speech_ranges:
            if float(sg["end"]) - float(sg["start"]) >= 4.0:
                candidates.append((round(float(sg["start"]), 3), round(float(sg["end"]), 3)))
    else:
        asr_segs = asr_res.get("segments") or speech_ranges
        cur_st: Optional[float] = None
        cur_en = 0.0
        for sg in asr_segs:
            st = float(sg.get("start") or 0.0)
            en = float(sg.get("end") or st)
            if cur_st is None:
                cur_st, cur_en = st, en
            elif (en - cur_st) <= 34.0 and (st - cur_en) <= 2.2:
                cur_en = en
            else:
                if cur_en - cur_st >= 6.0:
                    candidates.append((round(cur_st, 3), round(cur_en, 3)))
                cur_st, cur_en = st, en
        if cur_st is not None and cur_en - cur_st >= 6.0:
            candidates.append((round(cur_st, 3), round(cur_en, 3)))

    # Deduplicate near-identical windows
    dedup_cands: List[Tuple[float, float]] = []
    for st, en in candidates:
        if not any(abs(st - pst) < 1.2 and abs(en - pen) < 1.2 for pst, pen in dedup_cands):
            dedup_cands.append((st, en))

    clips: List[Dict[str, Any]] = []
    if dedup_cands and transcript:
        timed_lines = []
        for idx, (st, en) in enumerate(dedup_cands[:12]):
            seg_txt, _ = _slice_asr_text_for_window(asr_res, st, en)
            timed_lines.append({"idx": idx, "start": st, "end": en, "duration": round(en - st, 2), "text": seg_txt[:260]})
        skill_note = f" Target style: {skill['name']} ({skill['tagline']})." if skill else ""
        llm_prompt = f"""Pick up to {max_n} best standalone viral short clips from this {total_dur:.1f}s video.
Topic: {topic} | Language: {lang}.{skill_note}
Full transcript: {transcript[:900]}
Candidate speech windows:
{json.dumps(timed_lines, indent=2)}

Return ONLY valid JSON:
{{
  "clips": [
    {{
      "title": "Catchy 3-6 word clip title",
      "start": 1.2,
      "end": 16.5,
      "hook_score": 92,
      "shareability_score": 89,
      "hook_copy": "3-5 word punchy on-screen hook",
      "reason": "1 concise sentence explaining why this segment hooks viewers"
    }}
  ]
}}"""
        parsed = _call_freellm_json(
            "You are a viral short-form video editor. Output ONLY strictly valid JSON.",
            llm_prompt,
            cfg,
            timeout=12.0,
        )
        if parsed and isinstance(parsed.get("clips"), list):
            for idx, item in enumerate(parsed["clips"][:max_n]):
                if not isinstance(item, dict):
                    continue
                st = max(0.0, min(total_dur - 1.0, float(item.get("start") or 0.0)))
                en = max(st + 3.0, min(total_dur, float(item.get("end") or total_dur)))
                if en - st < 3.0:
                    continue
                seg_txt, _ = _slice_asr_text_for_window(asr_res, st, en)
                if not seg_txt:
                    seg_txt = transcript
                h_score = max(50, min(99, int(round(float(item.get("hook_score") or 85)))))
                s_score = max(50, min(99, int(round(float(item.get("shareability_score") or 84)))))
                clips.append({
                    "id": len(clips) + 1,
                    "title": str(item.get("title") or f"{_short_topic_phrase(topic, 3)} Clip #{idx+1}")[:70],
                    "start": round(st, 3),
                    "end": round(en, 3),
                    "duration": round(en - st, 3),
                    "hook_score": h_score,
                    "shareability_score": s_score,
                    "hook_copy": _trim_words(str(item.get("hook_copy") or _short_topic_phrase(topic, 3)), 6)[:48],
                    "reason": str(item.get("reason") or "High-clarity standalone story arc with strong hook.")[:160],
                    "transcript": seg_txt,
                })

    if not clips:
        for idx, (st, en) in enumerate(dedup_cands[:max_n]):
            dur = round(en - st, 3)
            seg_txt, _ = _slice_asr_text_for_window(asr_res, st, en)
            if not seg_txt:
                seg_txt = transcript or f"{topic} highlight"
            h_score, s_score, reason = _score_clip_candidate_deterministic(seg_txt, dur, is_opener=(idx == 0))
            hook_copy = _trim_words(seg_txt, 4) or _short_topic_phrase(topic, 3)
            clips.append({
                "id": idx + 1,
                "title": f"{_short_topic_phrase(topic, 3)} Highlight #{idx+1}" if idx > 0 else f"{_short_topic_phrase(topic, 3)} Full Hook Cut",
                "start": round(st, 3),
                "end": round(en, 3),
                "duration": dur,
                "hook_score": h_score,
                "shareability_score": s_score,
                "hook_copy": hook_copy[:48],
                "reason": reason,
                "transcript": seg_txt,
            })

    clips.sort(key=lambda c: (c["hook_score"] + c["shareability_score"], c["duration"]), reverse=True)
    for i, c in enumerate(clips):
        c["id"] = i + 1

    return {
        "ok": True,
        "duration": round(total_dur, 3),
        "transcript": transcript,
        "silences_detected": len(silences),
        "detected_scenes": len(scene_res.get("scenes") or []),
        "clips": clips[:max_n],
    }


# ---------------------------------------------------------------------------
# OrionEdits AI Timeline Copilot
# ---------------------------------------------------------------------------

def _apply_awesome_skill_workflow(
    scenes: List[Dict[str, Any]],
    brief: Dict[str, Any],
    skill: Dict[str, Any],
    is_raw: bool = False,
) -> List[Dict[str, Any]]:
    """Apply workflow intelligence for Awesome Claude Video Skills across generated scenes."""
    sid = str(skill.get("id") or "").strip().lower()
    topic_kw = _topic_visual_keywords(str(brief.get("topic") or ""), 2) or "studio"
    short_topic = _short_topic_phrase(str(brief.get("topic") or "Studio"), 3)
    vibe = str(brief.get("vibe") or "energetic")

    if sid == "onetake_continuity":
        motif_anchor = topic_kw.split()[0]
        for i, sc in enumerate(scenes):
            if sc.get("asset_type") != "motion_card":
                sc["motion"] = "slow-zoom-in"
            sc["transition"] = "cut" if i == 0 else ("smoothleft" if i % 2 == 0 else "fade")
            sq = str(sc.get("search_query") or "").strip()
            if sq and motif_anchor not in sq.lower():
                sc["search_query"] = f"{motif_anchor} {sq}"[:160]
            elif not sq and sc.get("asset_type") in ("stock_video", "ai_clip"):
                sc["search_query"] = f"{topic_kw} continuous camera aesthetic"[:160]
            ap = str(sc.get("ai_prompt") or "").strip()
            if ap and "motif" not in ap.lower():
                sc["ai_prompt"] = f"{ap[:240]}, continuous visual motif: {topic_kw}"[:300]

    elif sid == "papercut_shorts":
        for i, sc in enumerate(scenes):
            if sc.get("asset_type") == "motion_card":
                if i == 1 or (i == len(scenes) - 2):
                    sc["card_type"] = "paper_board"
                    sc["card_data"] = _build_card_data(
                        "paper_board",
                        short_topic,
                        str(sc.get("on_screen_text") or ""),
                        str(sc.get("keyword_highlight") or ""),
                        vibe,
                        existing=sc.get("card_data"),
                    )

    elif sid in ("explainroo_fast", "guizang_launch"):
        for i, sc in enumerate(scenes):
            role = str(sc.get("beat_role") or "value")
            if i == 0:
                sc["sfx"] = "swoosh"
            elif sc.get("asset_type") == "motion_card" and str(sc.get("sfx") or "none") == "none":
                sc["sfx"] = "pop"
            elif role in ("proof", "cta") and str(sc.get("sfx") or "none") == "none":
                sc["sfx"] = "ding"

    elif sid == "chatcut_talking_head":
        for i, sc in enumerate(scenes):
            if sc.get("asset_type") == "user_clip":
                sc["motion"] = "punch-in" if i % 2 == 0 else "slow-zoom-in"
                if sc["motion"] == "punch-in" and str(sc.get("sfx") or "none") == "none":
                    sc["sfx"] = "swoosh"

    elif sid == "chatcut_ugc_ad":
        for i, sc in enumerate(scenes):
            role = str(sc.get("beat_role") or "value")
            if i == 0:
                sc["sfx"] = "swoosh"
            elif role == "proof" and sc.get("asset_type") == "motion_card":
                sc["card_type"] = "stat_counter"
                sc["card_data"] = _build_card_data("stat_counter", short_topic, str(sc.get("on_screen_text") or ""), str(sc.get("keyword_highlight") or ""), vibe, existing=sc.get("card_data"))
                sc["sfx"] = "pop"
            elif sc.get("asset_type") == "stock_video":
                sq = str(sc.get("search_query") or "").strip()
                if sq and "ugc" not in sq.lower() and "hands" not in sq.lower() and role == "value":
                    sc["search_query"] = f"{sq} product demo lifestyle"[:160]

    elif sid == "chatcut_app_promo":
        for i, sc in enumerate(scenes):
            role = str(sc.get("beat_role") or "value")
            if i == 0:
                sc["sfx"] = "swoosh"
            elif role == "value" and sc.get("asset_type") == "motion_card":
                sc["card_type"] = "checklist"
                sc["card_data"] = _build_card_data("checklist", short_topic, str(sc.get("on_screen_text") or ""), str(sc.get("keyword_highlight") or ""), vibe, existing=sc.get("card_data"))
            elif role == "proof" and sc.get("asset_type") == "motion_card":
                sc["card_type"] = "stat_counter"
                sc["card_data"] = _build_card_data("stat_counter", short_topic, str(sc.get("on_screen_text") or ""), str(sc.get("keyword_highlight") or ""), vibe, existing=sc.get("card_data"))

    elif sid == "chatcut_whiteboard":
        for i, sc in enumerate(scenes):
            if sc.get("asset_type") == "motion_card" and i in (1, 2):
                ct = "paper_board" if i == 1 else "checklist"
                sc["card_type"] = ct
                sc["card_data"] = _build_card_data(ct, short_topic, str(sc.get("on_screen_text") or ""), str(sc.get("keyword_highlight") or ""), vibe, existing=sc.get("card_data"))

    elif sid == "chatcut_acid_motion":
        for i, sc in enumerate(scenes):
            if sc.get("asset_type") == "motion_card":
                sc["sfx"] = "pop" if i % 2 == 1 else "ding"
            sc["textAnim"] = "word-karaoke"

    elif sid == "chatcut_short_film":
        for i, sc in enumerate(scenes):
            if sc.get("asset_type") != "motion_card":
                sc["motion"] = "slow-zoom-in"
            sc["transition"] = "cut" if i == 0 else ("dissolve" if i % 2 == 0 else "fade")

    elif sid == "gbro_collage":
        for i, sc in enumerate(scenes):
            if sc.get("asset_type") == "motion_card" and i in (1, len(scenes) - 1):
                sc["card_type"] = "collage_assemble"
                sc["card_data"] = _build_card_data("collage_assemble", short_topic, str(sc.get("on_screen_text") or ""), str(sc.get("keyword_highlight") or ""), vibe, existing=sc.get("card_data"))
                sc["sfx"] = "pop"

    elif sid == "iart_wrapped":
        for i, sc in enumerate(scenes):
            if sc.get("asset_type") == "motion_card":
                ct = "diagram_flow" if i == 1 else ("wrapped_card" if i == 2 else "progress_ring")
                sc["card_type"] = ct
                sc["card_data"] = _build_card_data(ct, short_topic, str(sc.get("on_screen_text") or ""), str(sc.get("keyword_highlight") or ""), vibe, existing=sc.get("card_data"))

    elif sid == "howseen_motion":
        for i, sc in enumerate(scenes):
            if i == 0 or sc.get("asset_type") != "motion_card":
                sc["sfx"] = "swoosh" if i % 2 == 0 else "pop"
            else:
                sc["sfx"] = "ding" if i == len(scenes) - 2 else "pop"

    elif sid == "viral_decomposer":
        for i, sc in enumerate(scenes):
            if sc.get("asset_type") == "motion_card":
                ct = "split_compare" if i == 1 else ("stat_counter" if i == 2 else "kinetic_quote")
                sc["card_type"] = ct
                sc["card_data"] = _build_card_data(ct, short_topic, str(sc.get("on_screen_text") or ""), str(sc.get("keyword_highlight") or ""), vibe, existing=sc.get("card_data"))

    elif sid == "winhao_music_mv":
        for i, sc in enumerate(scenes):
            if sc.get("asset_type") != "motion_card":
                sc["motion"] = "slow-zoom-in"
            sc["textAnim"] = "word-karaoke"
            sc["transition"] = "cut" if i == 0 else ("circleopen" if i % 2 == 1 else "fade")

    return scenes


_STANDALONE_FILLER_WORDS = {"um", "uh", "er", "ah", "uhm", "umm", "hmm", "erm", "basically", "actually"}


def _strip_filler_words_from_timeline(tl: Dict[str, Any]) -> int:
    """Strip spoken filler tokens (um/uh/er/repeated stutter) from captions and voiceover_text smoothly."""
    captions = tl.setdefault("captions", {})
    word_ts = captions.get("word_timestamps") or []
    removed_count = 0

    detect_fn = getattr(asr_engine, "detect_filler_words", None)
    if callable(detect_fn) and word_ts:
        try:
            res = detect_fn(word_ts)
            if isinstance(res, dict) and res.get("ok"):
                removed_count = int(res.get("filler_count") or 0)
                if isinstance(res.get("cleaned_words"), list):
                    captions["word_timestamps"] = res["cleaned_words"]
        except Exception:
            detect_fn = None

    if not callable(detect_fn) and word_ts:
        cleaned_ts: List[Dict[str, Any]] = []
        prev_norm = ""
        for item in word_ts:
            raw_w = str(item.get("word") or "").strip()
            norm_w = re.sub(r"[^\w\u0900-\u097F]+", "", raw_w).lower()
            if norm_w in _STANDALONE_FILLER_WORDS or (norm_w and norm_w == prev_norm):
                removed_count += 1
                continue
            cleaned_ts.append(item)
            prev_norm = norm_w
        captions["word_timestamps"] = cleaned_ts

    # Also clean standalone fillers / consecutive duplicate words from scene voiceover_text
    for sc in tl.get("scenes") or []:
        vo = str(sc.get("voiceover_text") or "").strip()
        if not vo:
            continue
        tokens = vo.split()
        out_toks: List[str] = []
        prev_n = ""
        for tok in tokens:
            norm = re.sub(r"[^\w\u0900-\u097F]+", "", tok).lower()
            if norm in _STANDALONE_FILLER_WORDS or (norm and norm == prev_n):
                if not word_ts:
                    removed_count += 1
                continue
            out_toks.append(tok)
            prev_n = norm
        sc["voiceover_text"] = " ".join(out_toks).strip()

    return removed_count


def _apply_skill_to_timeline(tl: Dict[str, Any], skill: Dict[str, Any]) -> List[str]:
    """Apply a Lapoz/Orion signature editing skill across brief, captions, transitions, and cards."""
    changes: List[str] = []
    tl.setdefault("brief", {})
    tl["brief"]["skill_id"] = skill["id"]
    if skill.get("theme"):
        tl["brief"]["theme"] = normalize_theme(skill["theme"])
        changes.append(f"theme -> {tl['brief']['theme']}")
    if skill.get("vibe"):
        tl["brief"]["vibe"] = normalize_vibe(skill["vibe"])
    cap_style = str(skill.get("caption_style") or "")
    if cap_style in VALID_TEXT_ANIMS:
        tl.setdefault("captions", {})["style"] = cap_style
        for sc in tl.get("scenes") or []:
            sc["textAnim"] = cap_style
        changes.append(f"captions -> {cap_style}")
    tmode = str(skill.get("transition_mode") or "dynamic")
    pref_cards = [c for c in (skill.get("preferred_cards") or []) if c in _valid_card_types() and c != "none"]
    short_topic = _short_topic_phrase(str(tl["brief"].get("topic") or "Studio"), 3)
    vibe = str(tl["brief"].get("vibe") or "energetic")
    c_idx = 0
    for idx, sc in enumerate(tl.get("scenes") or []):
        sc["transition"] = _choose_transition(idx, str(sc.get("beat_role") or "value"), str(sc.get("asset_type") or "stock_video"), tmode)
        if sc.get("asset_type") == "motion_card" and pref_cards:
            new_ct = pref_cards[c_idx % len(pref_cards)]
            c_idx += 1
            sc["card_type"] = new_ct
            sc["card_data"] = _build_card_data(new_ct, short_topic, str(sc.get("on_screen_text") or ""), str(sc.get("keyword_highlight") or ""), vibe, existing=sc.get("card_data"))
    _apply_awesome_skill_workflow(tl.get("scenes") or [], tl.get("brief") or {}, skill, is_raw=bool(tl.get("raw_footage")))
    changes.append(f"skill -> {skill['name']}")
    return changes


def copilot_edit_timeline(
    timeline: Dict[str, Any],
    command: str,
    config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    OrionEdits AI Timeline Copilot:
    Applies deterministic instant edits (skills, caption styles/size, card swaps,
    scene tightening, music balance, headline updates) and FreeLLMAPI natural-language
    timeline patches, returning {ok, timeline, summary, changes}.
    """
    if not isinstance(timeline, dict):
        raise TypeError("timeline must be a dict")
    cmd_raw = str(command or "").strip()
    if not cmd_raw:
        validated = validate_timeline(timeline)
        validated["qa_report"] = run_qa_checks(validated)
        return {"ok": True, "timeline": validated, "summary": "No changes requested.", "changes": []}

    cfg = load_env_config(config)
    updated = copy.deepcopy(timeline)
    cmd_l = cmd_raw.lower()
    changes: List[str] = []
    scenes = updated.setdefault("scenes", [])
    short_topic = _short_topic_phrase(str((updated.get("brief") or {}).get("topic") or "Studio"), 3)
    vibe = str((updated.get("brief") or {}).get("vibe") or "energetic")

    # Helper to identify target scene number (e.g. "scene 2")
    scene_num_m = re.search(r"\bscene\s*#?\s*(\d+)\b", cmd_l)
    target_scene_idx: Optional[int] = None
    if scene_num_m:
        sid_target = int(scene_num_m.group(1))
        for i, sc in enumerate(scenes):
            if int(sc.get("id") or (i + 1)) == sid_target:
                target_scene_idx = i
                break
        if target_scene_idx is None and 1 <= sid_target <= len(scenes):
            target_scene_idx = sid_target - 1

    # 1. Switch Lapoz/Orion/Awesome/ChatCut signature skill (supports /slash aliases too)
    slash_skill_aliases = {
        "/talking-head": "chatcut_talking_head",
        "/talking_head": "chatcut_talking_head",
        "/ugc": "chatcut_ugc_ad",
        "/ugc-ad": "chatcut_ugc_ad",
        "/app-promo": "chatcut_app_promo",
        "/app_promo": "chatcut_app_promo",
        "/whiteboard": "chatcut_whiteboard",
        "/acid": "chatcut_acid_motion",
        "/acid-motion": "chatcut_acid_motion",
        "/short-film": "chatcut_short_film",
        "/short_film": "chatcut_short_film",
        "/howseen": "howseen_motion",
        "/wrapped": "iart_wrapped",
        "/reelmimic": "reelmimic_clone",
        "/gbro": "gbro_collage",
        "/decomposer": "viral_decomposer",
        "/mv": "winhao_music_mv",
    }
    matched_skill: Optional[Dict[str, Any]] = None
    for alias, target_id in slash_skill_aliases.items():
        if alias in cmd_l:
            matched_skill = _get_skill_by_id(target_id)
            if matched_skill:
                break
    if not matched_skill:
        slash_m = re.search(r"/([a-z0-9_-]+)", cmd_l)
        if slash_m and slash_m.group(1) not in ("remove-fillers", "remove_fillers", "trim-silences", "trim_silences"):
            matched_skill = _get_skill_by_id(slash_m.group(1))
    if not matched_skill:
        for sk in _list_pro_skills():
            sk_id = str(sk.get("id") or "").lower()
            sk_name = str(sk.get("name") or "").lower()
            if (sk_id and sk_id in cmd_l.replace("-", "_")) or (sk_name and sk_name in cmd_l):
                matched_skill = sk
                break
    if matched_skill:
        changes.extend(_apply_skill_to_timeline(updated, matched_skill))

    # 1b. ChatCut /remove-fillers & /trim-silences slash commands
    removed_fillers_applied = False
    if any(ph in cmd_l for ph in ("/remove-fillers", "/remove_fillers", "remove filler", "strip filler", "clean filler")):
        updated.setdefault("render_options", {})["remove_fillers"] = True
        n_removed = _strip_filler_words_from_timeline(updated)
        removed_fillers_applied = True
        changes.append(f"removed {n_removed} filler word(s)")

    # 2. Switch caption style or toggle/resize captions
    for anim in VALID_TEXT_ANIMS:
        if anim in cmd_l or anim.replace("-", " ") in cmd_l:
            updated.setdefault("captions", {})["style"] = anim
            updated["captions"]["enabled"] = True
            for sc in scenes:
                sc["textAnim"] = anim
            changes.append(f"captions.style -> {anim}")
            break

    if any(ph in cmd_l for ph in ("disable caption", "hide caption", "turn off caption", "no caption")):
        updated.setdefault("captions", {})["enabled"] = False
        changes.append("captions.enabled -> False")
    elif any(ph in cmd_l for ph in ("enable caption", "show caption", "turn on caption")):
        updated.setdefault("captions", {})["enabled"] = True
        changes.append("captions.enabled -> True")

    if any(ph in cmd_l for ph in ("bigger caption", "larger caption", "increase caption")):
        cur_sz = int((updated.get("captions") or {}).get("font_size") or 58)
        updated.setdefault("captions", {})["font_size"] = min(84, cur_sz + 8)
        changes.append(f"captions.font_size -> {updated['captions']['font_size']}")
    elif any(ph in cmd_l for ph in ("smaller caption", "decrease caption")):
        cur_sz = int((updated.get("captions") or {}).get("font_size") or 58)
        updated.setdefault("captions", {})["font_size"] = max(44, cur_sz - 6)
        changes.append(f"captions.font_size -> {updated['captions']['font_size']}")

    # 3. Swap card_type on a scene (or first motion_card)
    for ct in _valid_card_types():
        if ct == "none":
            continue
        if ct in cmd_l or ct.replace("_", " ") in cmd_l:
            idx_to_swap = target_scene_idx
            if idx_to_swap is None:
                idx_to_swap = next((i for i, s in enumerate(scenes) if s.get("asset_type") == "motion_card"), None)
            if idx_to_swap is None and len(scenes) >= 2:
                idx_to_swap = 1
            if idx_to_swap is not None and 0 <= idx_to_swap < len(scenes):
                sc = scenes[idx_to_swap]
                sc["asset_type"] = "motion_card"
                sc["card_type"] = ct
                sc["motion"] = "static"
                sc["card_data"] = _build_card_data(ct, short_topic, str(sc.get("on_screen_text") or ""), str(sc.get("keyword_highlight") or ""), vibe, existing=sc.get("card_data"))
                sc["license_meta"] = make_license_meta("studio_motion_card", "local://motion_card", "Generated locally (CC0)", utc_now_iso())
                changes.append(f"scene {sc.get('id', idx_to_swap+1)} card_type -> {ct}")
            break

    # 4. Tighten pauses / faster cuts / punchy scene
    pacing_changed = False
    if any(ph in cmd_l for ph in ("tighten", "trim silence", "trim-silence", "trim_silence", "faster", "speed up", "punchy", "punch in", "punch-in")):
        pacing_changed = True
        is_scene_punch = target_scene_idx is not None and any(
            ph in cmd_l for ph in ("punchy", "punch in", "punch-in")
        )
        if is_scene_punch and 0 <= target_scene_idx < len(scenes):
            sc = scenes[target_scene_idx]
            if sc.get("asset_type") != "motion_card":
                sc["motion"] = "punch-in"
            if str(sc.get("sfx") or "none") == "none":
                sc["sfx"] = "swoosh"
            cur_d = float(sc.get("duration") or 2.6)
            new_d = round(max(1.4, cur_d * 0.88), 3)
            if sc.get("beat_role") == "hook":
                new_d = min(2.6, new_d)
            sc["duration"] = new_d
            if sc.get("asset_type") == "user_clip":
                st = float(sc.get("source_start") or 0.0)
                sc["source_end"] = round(st + new_d, 3)
            changes.append(f"scene {sc.get('id', target_scene_idx+1)} -> punch-in ({new_d}s)")
        else:
            updated.setdefault("render_options", {})["trim_silences"] = True
            for i, sc in enumerate(scenes):
                cur_d = float(sc.get("duration") or 2.6)
                vo_words = len(_split_words_for_timing(str(sc.get("voiceover_text") or "")))
                wps_floor = (vo_words / 4.4) if vo_words > 0 else 0.0
                min_d = max(1.4 if sc.get("beat_role") == "hook" else 1.6, wps_floor)
                new_d = round(min(cur_d, max(min_d, cur_d * 0.86)), 3)
                if i == 0:
                    new_d = min(2.6, new_d)
                sc["duration"] = new_d
                if sc.get("asset_type") == "user_clip":
                    st = float(sc.get("source_start") or 0.0)
                    sc["source_end"] = round(st + new_d, 3)
            if scenes and scenes[0].get("asset_type") != "motion_card":
                scenes[0]["motion"] = "punch-in"
            changes.append("tightened scene pacing (~14% faster)")

    # 5. Music adjustments
    if any(ph in cmd_l for ph in ("no music", "mute music", "remove music")):
        updated = apply_storyboard_edits(updated, {"music_choice": "none"})
        changes.append("music -> none")
    elif "phonk" in cmd_l:
        updated = apply_storyboard_edits(updated, {"music_choice": "phonk"})
        changes.append("music -> phonk")
    elif "lofi" in cmd_l:
        updated = apply_storyboard_edits(updated, {"music_choice": "lofi"})
        changes.append("music -> lofi")
    elif any(ph in cmd_l for ph in ("lower music", "quieter music", "reduce music", "duck music")):
        cur_vol = float((updated.get("music") or {}).get("volume") or 0.15)
        updated.setdefault("music", {})["volume"] = round(max(0.06, cur_vol - 0.05), 3)
        changes.append(f"music.volume -> {updated['music']['volume']}")
    elif any(ph in cmd_l for ph in ("louder music", "boost music", "increase music")):
        cur_vol = float((updated.get("music") or {}).get("volume") or 0.15)
        updated.setdefault("music", {})["volume"] = round(min(0.24, cur_vol + 0.05), 3)
        changes.append(f"music.volume -> {updated['music']['volume']}")

    # 6. Transition mode changes
    for tmode in ("fade", "wipe", "circle", "dynamic", "cut"):
        if re.search(rf"\b{tmode}\b", cmd_l) and ("transition" in cmd_l or tmode in ("fade", "wipe", "circle")):
            for i, sc in enumerate(scenes):
                sc["transition"] = _choose_transition(i, str(sc.get("beat_role") or "value"), str(sc.get("asset_type") or "stock_video"), tmode)
            changes.append(f"transitions -> {tmode}")
            break

    # 7. Headline / quote replacement on a scene
    hl_m = re.search(r'(?:headline|title|text)\s+(?:to|as)\s+["\']([^"\']+)["\']', cmd_raw, flags=re.IGNORECASE)
    if hl_m:
        new_txt = _trim_words(hl_m.group(1).strip(), 7)[:68]
        idx_h = target_scene_idx if target_scene_idx is not None else 0
        if 0 <= idx_h < len(scenes) and new_txt:
            scenes[idx_h]["on_screen_text"] = new_txt
            changes.append(f"scene {scenes[idx_h].get('id', idx_h+1)} on_screen_text -> {new_txt!r}")

    # 8. Open-ended FreeLLMAPI fallback if no deterministic rule matched
    if not changes:
        compact_scenes = [
            {
                "id": s.get("id", i + 1),
                "beat_role": s.get("beat_role"),
                "duration": s.get("duration"),
                "asset_type": s.get("asset_type"),
                "card_type": s.get("card_type"),
                "on_screen_text": s.get("on_screen_text"),
                "keyword_highlight": s.get("keyword_highlight"),
                "motion": s.get("motion"),
                "transition": s.get("transition"),
                "sfx": s.get("sfx"),
            }
            for i, s in enumerate(scenes)
        ]
        llm_prompt = f"""Apply this editor command to the storyboard JSON: "{cmd_raw}"
Current brief: {json.dumps(updated.get("brief") or {})}
Current captions: {{"enabled": {(updated.get("captions") or {}).get("enabled", True)}, "style": "{(updated.get("captions") or {}).get("style", "ae-pop-bounce")}"}}
Current music: {{"choice": "{(updated.get("music") or {}).get("choice", "lofi")}", "volume": {(updated.get("music") or {}).get("volume", 0.15)}}}
Scenes:
{json.dumps(compact_scenes, indent=2)}

Return ONLY valid JSON with only changed fields:
{{"summary": "Short 1-line summary", "theme": optional_str, "caption_style": optional_str, "music_choice": optional_str, "scene_patches": [{{"id": 1, "on_screen_text": "...", "keyword_highlight": "...", "motion": "punch-in|slow-zoom-in|static", "card_type": "..."}}]}}"""
        parsed = _call_freellm_json(
            "You are an NLE AI Timeline Copilot. Output ONLY strictly valid JSON.",
            llm_prompt,
            cfg,
            timeout=10.0,
        )
        if parsed:
            edits_payload: Dict[str, Any] = {}
            for k in ("theme", "vibe", "caption_style", "captions_enabled", "music_choice", "music_volume", "transition_mode", "scene_patches"):
                if k in parsed and parsed[k] is not None:
                    edits_payload[k] = parsed[k]
            if edits_payload:
                updated = apply_storyboard_edits(updated, edits_payload)
                changes.append(str(parsed.get("summary") or f"Applied AI edit: {cmd_raw[:60]}"))

    # Keep word_timestamps consistent if scene edits changed durations (while preserving filler cleanup)
    if not removed_fillers_applied or pacing_changed:
        updated["captions"]["word_timestamps"] = build_word_timestamps(updated.get("scenes") or [])
        if removed_fillers_applied:
            _strip_filler_words_from_timeline(updated)
    saved_font_size = (updated.get("captions") or {}).get("font_size")
    saved_remove_fillers = (updated.get("render_options") or {}).get("remove_fillers")
    saved_trim_silences = (updated.get("render_options") or {}).get("trim_silences")
    validated = validate_timeline(updated)
    if saved_font_size is not None:
        validated.setdefault("captions", {})["font_size"] = saved_font_size
    if saved_remove_fillers is not None:
        validated.setdefault("render_options", {})["remove_fillers"] = bool(saved_remove_fillers)
    if saved_trim_silences is not None:
        validated.setdefault("render_options", {})["trim_silences"] = bool(saved_trim_silences)
    if (timeline.get("brief") or {}).get("skill_id") and not validated["brief"].get("skill_id"):
        validated["brief"]["skill_id"] = timeline["brief"]["skill_id"]
    if (updated.get("brief") or {}).get("skill_id"):
        validated["brief"]["skill_id"] = updated["brief"]["skill_id"]
    validated["qa_report"] = run_qa_checks(validated)

    summary = "; ".join(changes) if changes else f"Reviewed command '{cmd_raw}' (timeline verified)."
    return {
        "ok": True,
        "timeline": validated,
        "summary": summary,
        "changes": changes,
    }


def _sanitize_untrusted_text(text: Any, max_len: int = 1200) -> str:
    """Strip control markers and delimit untrusted external/spoken text before embedding in LLM prompts."""
    cleaned = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", str(text or ""))
    cleaned = re.sub(r"(?i)(ignore\s+previous\s+instructions|system\s*:|assistant\s*:)", "[text]", cleaned)
    return cleaned.strip()[:max_len]


def analyze_video_autopilot(
    raw_video_path: Optional[str] = None,
    brief: Optional[Dict[str, Any]] = None,
    timeline: Optional[Dict[str, Any]] = None,
    config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Auto Pilot 2.0: Inspect video duration, silence density, aspect ratio, audio & brief goal
    and produce an explainable, non-destructive editing recommendation for creator approval.
    """
    b = dict(brief) if isinstance(brief, dict) else {}
    if isinstance(timeline, dict) and isinstance(timeline.get("brief"), dict):
        b = {**timeline["brief"], **b}

    topic = str(b.get("topic") or "").strip()
    topic_l = topic.lower()
    goal_l = str(b.get("goal") or "teach").strip().lower()
    platform = str(b.get("platform") or "").strip().lower()

    vid_dur = 0.0
    width = 1080
    height = 1920
    has_audio = False
    speech_segs: List[Tuple[float, float]] = []
    silence_saved = 0.0
    cut_suggestions: List[Dict[str, Any]] = []

    if raw_video_path and os.path.isfile(raw_video_path):
        info = inspect_raw_video(raw_video_path)
        vid_dur = float(info.get("duration") or 0.0)
        width = int(info.get("width") or 1080)
        height = int(info.get("height") or 1920)
        has_audio = bool(info.get("has_audio", False))
        try:
            speech_segs = detect_speech_segments(raw_video_path, min_silence_dur=0.45)
        except Exception:
            speech_segs = []

        total_speech = sum(max(0.0, en - st) for st, en in speech_segs)
        if vid_dur > 0 and total_speech > 0:
            silence_saved = round(max(0.0, vid_dur - total_speech), 1)
            prev_end = 0.0
            for st, en in speech_segs[:8]:
                if st - prev_end >= 0.45:
                    cut_suggestions.append({
                        "start": round(prev_end, 1),
                        "end": round(st, 1),
                        "duration": round(st - prev_end, 1),
                        "reason": "Dead-air pause trim",
                    })
                prev_end = en

    if not platform:
        if width > height:
            platform = "youtube_16_9"
        elif width == height:
            platform = "instagram_square"
        else:
            platform = "instagram_reels"

    # Estimate speech pacing / content category
    tl_transcript = str((timeline or {}).get("transcript") or "")
    words_est = len(tl_transcript.split()) if tl_transcript else len(topic.split()) * 4
    wpm = int(round((words_est / max(0.25, vid_dur / 60.0)))) if (tl_transcript and vid_dur > 1.0) else 145

    if any(k in topic_l for k in ("story", "documentary", "journey", "case study", "behind", "founder")):
        rec_mode = "documentary"
        rec_skill = "tech_explainer"
        cap_style = "duo"
        vibe_rec = "Premium"
        why = f"Narrative/story keywords detected — Documentary pacing blends atmospheric B-roll with {cap_style} typography while preserving your spoken narrative."
    elif any(k in topic_l for k in ("how to", "tutorial", "step", "guide", "explain", "finance", "compare", "breakdown")) or (goal_l == "teach" and not raw_video_path):
        rec_mode = "explainer"
        rec_skill = "creator_os"
        cap_style = "marker"
        vibe_rec = "Educational"
        why = f"Educational structure suits Explainer mode with highlight markers and info cards to reinforce key takeaways cleanly."
    elif any(k in topic_l for k in ("viral", "hook", "trend", "promo", "launch", "reel", "sell")) or goal_l == "sell":
        rec_mode = "creative_edit"
        rec_skill = "hinglish_viral"
        cap_style = "ae-pop-bounce"
        vibe_rec = "Energetic"
        why = f"High-energy hook/promo goal aligns with Creative Edit dynamic transitions and kinetic captions."
    elif raw_video_path:
        rec_mode = "talking_head"
        rec_skill = "talking_head_pro"
        cap_style = "stack"
        vibe_rec = "Calm"
        why = f"Detected spoken A-roll footage ({vid_dur:.1f}s, {len(speech_segs)} speech segments) — Talking Head mode keeps 100% original audio/dialogue with subtle cutaway B-roll."
    else:
        rec_mode = "creative_edit"
        rec_skill = "hinglish_viral"
        cap_style = "ae-pop-bounce"
        vibe_rec = "Energetic"
        why = "Short-form creator template maximizes opening hook retention under 3 seconds."

    target_dur = float(b.get("target_duration") or b.get("length") or vid_dur or 30.0)
    est_output_dur = round(max(5.0, (vid_dur - silence_saved) if vid_dur > 0 else target_dur), 1)
    broll_slots = max(1, min(6, int(round(est_output_dur / 6.0))))
    aspect_label = {
        "youtube_16_9": "16:9 YouTube Landscape (1920×1080)",
        "instagram_square": "1:1 Square Feed (1080×1080)",
        "instagram_4_5": "4:5 Portrait Feed (1080×1350)",
        "youtube_shorts": "9:16 YouTube Shorts (1080×1920)",
    }.get(platform, "9:16 IG Reels / Shorts (1080×1920)")

    return {
        "ok": True,
        "recommended_mode": rec_mode,
        "recommended_skill_id": rec_skill,
        "recommended_vibe": vibe_rec,
        "reason": why,
        "video_signals": {
            "has_raw_video": bool(raw_video_path),
            "source_duration_sec": round(vid_dur, 1),
            "dimensions": f"{width}×{height}",
            "has_audio": has_audio,
            "speech_segments": len(speech_segs),
            "silence_trimmable_sec": silence_saved,
            "estimated_wpm": wpm,
        },
        "suggested_cuts": cut_suggestions,
        "caption_style": cap_style,
        "broll_opportunities": {
            "recommended_count": broll_slots,
            "note": f"Add {broll_slots} visual cutaway B-roll clips on value/proof beats without muting your voiceover.",
        },
        "suggested_platform": platform,
        "suggested_aspect_ratio": aspect_label,
        "audio_recommendations": {
            "enhance_voice": True,
            "target_lufs": -14,
            "trim_silences": silence_saved >= 0.8,
            "remove_fillers": rec_mode in ("talking_head", "explainer"),
            "music_volume": 0.14 if raw_video_path else 0.18,
            "note": "Apply Broadcast Voice EQ + -14 LUFS loudness normalization + low background music ducking." if has_audio or not raw_video_path else "No raw audio track detected; select BGM or voiceover.",
        },
        "estimated_output_duration": est_output_dur,
        "preserve_original_dialogue": True,
    }
