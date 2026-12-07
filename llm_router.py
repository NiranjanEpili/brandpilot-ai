"""Unified Multi-Provider AI Router (Groq + Google Gemini + NVIDIA NIM + FreeLLMAPI).

Supports:
- Automatic key rotation & cooldowns across keys from api_keys.json / LLM_KEYS_JSON / env
- Text & strict JSON completion routing (Groq -> Google Gemini -> NVIDIA NIM)
- Multimodal Vision routing (Google Gemini -> NVIDIA NIM VL)
- Whisper ASR transcription via Groq (whisper-large-v3-turbo)
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
import wave
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
KEYS_PATH = os.path.join(BASE_DIR, "api_keys.json")

_LOCK = threading.Lock()
_COOLDOWNS: Dict[str, float] = {}  # key -> unix timestamp until usable again
_RR_INDEX: Dict[str, int] = {"groq": 0, "google": 0, "nvidia": 0}

GROQ_TEXT_MODELS = [
    "openai/gpt-oss-120b",
    "qwen/qwen3.8-27b",
    "openai/gpt-oss-20b",
]
GOOGLE_TEXT_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite-preview",
    "gemma-4-26b-a4b-it",
]
GOOGLE_VISION_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite-preview",
    "gemma-4-26b-a4b-it",
]
GEMINI_TTS_MODELS = [
    "gemini-3.8-flash-tts",
    "gemini-3.8-flash-lite-tts",
    "gemini-3.1-flash-tts-preview",
    "gemini-2.5-flash-preview-tts",
]
NVIDIA_TEXT_MODELS = [
    "nvidia/nemotron-3.5-lightning-30b-a3b",
    "nvidia/nemotron-3-ultra-550b-a55b",
    "mistralai/mistral-large-4-1t-a52b",
]
NVIDIA_VISION_MODELS = [
    "nvidia/nemotron-3.5-super-vl-120b-a12b",
]


def load_key_pool() -> Dict[str, List[str]]:
    """Load and deduplicate API keys grouped by platform: groq, google, nvidia."""
    pool: Dict[str, List[str]] = {"groq": [], "google": [], "nvidia": []}
    seen = set()

    def _add(platform: str, key: str) -> None:
        p = str(platform or "").strip().lower()
        k = str(key or "").strip()
        if not k or p not in pool or k in seen:
            return
        seen.add(k)
        pool[p].append(k)

    # 1. File-based key bundle (api_keys.json)
    if os.path.isfile(KEYS_PATH):
        try:
            with open(KEYS_PATH, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            for entry in data.get("keys") or []:
                if isinstance(entry, dict):
                    _add(entry.get("platform", ""), entry.get("key", ""))
        except Exception:
            pass

    # 2. JSON env var for cloud PaaS deploys (LLM_KEYS_JSON)
    raw_json = os.environ.get("LLM_KEYS_JSON", "").strip()
    if raw_json:
        try:
            data = json.loads(raw_json)
            items = data.get("keys") if isinstance(data, dict) else data
            if isinstance(items, list):
                for entry in items:
                    if isinstance(entry, dict):
                        _add(entry.get("platform", ""), entry.get("key", ""))
        except Exception:
            pass

    # 3. Standard single-key env vars
    for env_name, plat in (
        ("GROQ_API_KEY", "groq"),
        ("GEMINI_API_KEY", "google"),
        ("GOOGLE_API_KEY", "google"),
        ("NVIDIA_API_KEY", "nvidia"),
    ):
        val = os.environ.get(env_name, "").strip()
        if val:
            for part in val.split(","):
                _add(plat, part)

    return pool


def _next_keys(platform: str) -> List[str]:
    """Return available (non-cooled-down) keys rotated via round-robin."""
    pool = load_key_pool().get(platform, [])
    if not pool:
        return []
    now = time.time()
    with _LOCK:
        start = _RR_INDEX.get(platform, 0) % len(pool)
        _RR_INDEX[platform] = (start + 1) % len(pool)
        rotated = pool[start:] + pool[:start]
        avail = [k for k in rotated if _COOLDOWNS.get(k, 0) <= now]
        if not avail:
            # If everything is cooling down, return soonest-expiring first
            avail = sorted(rotated, key=lambda k: _COOLDOWNS.get(k, 0))
    return avail


def _mark_cooldown(key: str, seconds: float) -> None:
    with _LOCK:
        _COOLDOWNS[key] = time.time() + seconds


def _strip_think(text: str) -> str:
    return re.sub(r"<think>[\s\S]*?</think>", "", str(text or ""), flags=re.IGNORECASE).strip()


def extract_json(text: str) -> Any:
    """Extract first valid JSON object or array from an LLM response."""
    clean = _strip_think(text).replace("```json", "").replace("```", "").strip()
    if not clean:
        return None
    try:
        return json.loads(clean)
    except Exception:
        pass
    m = re.search(r"[{\[]", clean)
    if not m:
        return None
    start = m.start()
    open_ch = clean[start]
    close_ch = "}" if open_ch == "{" else "]"
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(clean)):
        ch = clean[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == open_ch or (open_ch == "{" and ch == "[") or (open_ch == "[" and ch == "{"):
            depth += 1
        elif ch == close_ch or ((ch in ("}", "]")) and depth > 0):
            if ch in ("}", "]"):
                depth -= 1
            if depth == 0:
                try:
                    return json.loads(clean[start : i + 1])
                except Exception:
                    return None
    return None


def _call_openai_compat(
    base_url: str,
    api_key: str,
    model: str,
    system: str,
    user: str,
    image_b64: Optional[str] = None,
    temperature: float = 0.6,
    max_tokens: int = 2200,
    timeout: float = 25.0,
) -> Tuple[Optional[str], int, str]:
    content: Any = user
    if image_b64:
        content = [
            {"type": "text", "text": user},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
        ]
    payload: Dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": content},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "KalaOS-Studio/2.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            msg = (data.get("choices") or [{}])[0].get("message") or {}
            txt = _strip_think(msg.get("content") or "")
            if not txt and msg.get("reasoning_content"):
                txt = _strip_think(msg["reasoning_content"])
            return (txt if txt else None), resp.status, ""
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")[:200]
        except Exception:
            pass
        return None, exc.code, err_body or str(exc)
    except Exception as exc:
        return None, 0, str(exc)


def _call_google_gemini(
    api_key: str,
    model: str,
    system: str,
    user: str,
    image_b64: Optional[str] = None,
    expect_json: bool = False,
    temperature: float = 0.6,
    max_tokens: int = 2200,
    timeout: float = 25.0,
) -> Tuple[Optional[str], int, str]:
    parts: List[Dict[str, Any]] = [{"text": f"{system}\n\n{user}" if system else user}]
    if image_b64:
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": image_b64}})

    gen_cfg: Dict[str, Any] = {
        "temperature": temperature,
        "maxOutputTokens": max_tokens,
    }
    if expect_json and not model.startswith("gemma"):
        gen_cfg["responseMimeType"] = "application/json"

    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": gen_cfg,
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            cands = data.get("candidates") or []
            if not cands:
                return None, resp.status, "empty candidates"
            out_parts = (cands[0].get("content") or {}).get("parts") or []
            texts = [str(p.get("text") or "") for p in out_parts if p.get("text")]
            txt = _strip_think("\n".join(texts))
            return (txt if txt else None), resp.status, ""
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")[:200]
        except Exception:
            pass
        return None, exc.code, err_body or str(exc)
    except Exception as exc:
        return None, 0, str(exc)


def generate_text(
    system: str,
    user: str,
    image_b64: Optional[str] = None,
    expect_json: bool = False,
    temperature: float = 0.6,
    max_tokens: int = 2200,
    timeout: float = 22.0,
    cfg: Optional[Dict[str, Any]] = None,
) -> Tuple[str, str]:
    """
    Generate text/JSON across the multi-provider key pool.
    Returns (response_text, provider_model_label). Raises RuntimeError if all fail.
    """
    errors: List[str] = []

    if image_b64:
        # Vision path: Google Gemini (supports inline_data across 10 keys) -> NVIDIA VL
        for key in _next_keys("google")[:4]:
            for model in GOOGLE_VISION_MODELS:
                txt, code, err = _call_google_gemini(
                    key, model, system, user,
                    image_b64=image_b64, expect_json=expect_json,
                    temperature=temperature, max_tokens=max_tokens, timeout=timeout,
                )
                if txt:
                    return txt, f"google/{model}"
                if code in (429, 503):
                    if "request too large" not in (err or "").lower() and "tpm" not in (err or "").lower():
                        _mark_cooldown(key, 45.0)
                        break
                if code in (401, 403):
                    _mark_cooldown(key, 300.0)
                    break
                errors.append(f"google/{model} ({code}): {err}")

        for key in _next_keys("nvidia")[:2]:
            for model in NVIDIA_VISION_MODELS:
                txt, code, err = _call_openai_compat(
                    "https://integrate.api.nvidia.com/v1", key, model,
                    system, user, image_b64=image_b64,
                    temperature=temperature, max_tokens=max_tokens, timeout=timeout,
                )
                if txt:
                    return txt, f"nvidia/{model}"
                if code in (429, 402, 503):
                    _mark_cooldown(key, 45.0)
                errors.append(f"nvidia/{model} ({code}): {err}")
    else:
        # Text/JSON path: Groq (ultra-fast) -> Google Gemini -> NVIDIA NIM -> optional local FreeLLMAPI
        for key in _next_keys("groq"):
            for model in GROQ_TEXT_MODELS:
                txt, code, err = _call_openai_compat(
                    "https://api.groq.com/openai/v1", key, model,
                    system, user, temperature=temperature, max_tokens=max_tokens, timeout=min(timeout, 16.0),
                )
                if txt:
                    if expect_json and extract_json(txt) is None:
                        errors.append(f"groq/{model}: non-JSON output")
                        continue
                    return txt, f"groq/{model}"
                if code in (429, 503):
                    if "request too large" not in (err or "").lower() and "tpm" not in (err or "").lower():
                        _mark_cooldown(key, 45.0)
                        break
                if code in (401, 403):
                    _mark_cooldown(key, 300.0)
                    break
                errors.append(f"groq/{model} ({code}): {err}")

        for key in _next_keys("google")[:4]:
            for model in GOOGLE_TEXT_MODELS:
                txt, code, err = _call_google_gemini(
                    key, model, system, user,
                    expect_json=expect_json, temperature=temperature,
                    max_tokens=max_tokens, timeout=timeout,
                )
                if txt:
                    if expect_json and extract_json(txt) is None:
                        errors.append(f"google/{model}: non-JSON output")
                        continue
                    return txt, f"google/{model}"
                if code in (429, 503):
                    if "request too large" not in (err or "").lower() and "tpm" not in (err or "").lower():
                        _mark_cooldown(key, 45.0)
                        break
                if code in (401, 403):
                    _mark_cooldown(key, 300.0)
                    break
                errors.append(f"google/{model} ({code}): {err}")

        for key in _next_keys("nvidia"):
            for model in NVIDIA_TEXT_MODELS:
                txt, code, err = _call_openai_compat(
                    "https://integrate.api.nvidia.com/v1", key, model,
                    system, user, temperature=temperature, max_tokens=max_tokens, timeout=timeout,
                )
                if txt:
                    if expect_json and extract_json(txt) is None:
                        errors.append(f"nvidia/{model}: non-JSON output")
                        continue
                    return txt, f"nvidia/{model}"
                if code in (429, 402, 503):
                    _mark_cooldown(key, 45.0)
                    break
                errors.append(f"nvidia/{model} ({code}): {err}")

    # Optional local/custom OpenAI-compatible fallback (e.g. FreeLLMAPI proxy if running)
    if isinstance(cfg, dict):
        base_url = str(cfg.get("LLM_BASE_URL") or "").strip().rstrip("/")
        api_key = str(cfg.get("LLM_API_KEY") or "").strip()
        if base_url and api_key and "127.0.0.1:31415" in base_url:
            for m in (cfg.get("FAST_MODEL"), cfg.get("SMART_MODEL"), "auto"):
                if not m:
                    continue
                txt, code, err = _call_openai_compat(
                    base_url, api_key, str(m), system, user,
                    image_b64=image_b64, temperature=temperature, max_tokens=max_tokens, timeout=8.0,
                )
                if txt:
                    return txt, f"freellmapi/{m}"

    raise RuntimeError("All AI providers failed: " + ("; ".join(errors[:3]) or "no keys configured"))


def generate_json(
    system: str,
    user: str,
    image_b64: Optional[str] = None,
    temperature: float = 0.4,
    max_tokens: int = 2200,
    timeout: float = 22.0,
    cfg: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Convenience wrapper returning parsed JSON dict/list or None."""
    try:
        txt, _used = generate_text(
            system=system,
            user=user,
            image_b64=image_b64,
            expect_json=True,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=timeout,
            cfg=cfg,
        )
        parsed = extract_json(txt)
        return parsed if isinstance(parsed, (dict, list)) else None
    except Exception:
        return None


def transcribe_audio_groq(
    wav_path: str,
    language: Optional[str] = None,
    timeout: float = 90.0,
) -> Optional[Dict[str, Any]]:
    """Transcribe WAV audio using Groq whisper-large-v3-turbo with word/segment timestamps."""
    keys = _next_keys("groq")
    if not keys or not os.path.isfile(wav_path):
        return None
    if os.path.getsize(wav_path) > 24 * 1024 * 1024:
        return {"_error": f"Audio chunk exceeds 24MB upload ceiling ({os.path.getsize(wav_path)} bytes)"}
    with open(wav_path, "rb") as fh:
        wav_bytes = fh.read()

    boundary = "----KalaWhisperBoundary74c91"
    last_err = ""
    for key in keys:
        for model in ("whisper-large-v3-turbo", "whisper-large-v3"):
            parts: List[bytes] = [
                (
                    f'--{boundary}\r\n'
                    f'Content-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
                    f'Content-Type: audio/wav\r\n\r\n'
                ).encode("utf-8") + wav_bytes + b"\r\n",
                f'--{boundary}\r\nContent-Disposition: form-data; name="model"\r\n\r\n{model}\r\n'.encode("utf-8"),
                f'--{boundary}\r\nContent-Disposition: form-data; name="response_format"\r\n\r\nverbose_json\r\n'.encode("utf-8"),
                f'--{boundary}\r\nContent-Disposition: form-data; name="timestamp_granularities[]"\r\n\r\nword\r\n'.encode("utf-8"),
                f'--{boundary}\r\nContent-Disposition: form-data; name="timestamp_granularities[]"\r\n\r\nsegment\r\n'.encode("utf-8"),
            ]
            if language == "hinglish":
                parts.append(
                    f'--{boundary}\r\nContent-Disposition: form-data; name="prompt"\r\n\r\n'
                    f'Verbatim transcription preserving natural Hinglish (Hindi + English) words in Roman script or original spoken words without altering meaning.\r\n'.encode("utf-8")
                )
            elif language and language != "auto":
                parts.append(
                    f'--{boundary}\r\nContent-Disposition: form-data; name="language"\r\n\r\n{language}\r\n'.encode("utf-8")
                )
            parts.append(f"--{boundary}--\r\n".encode("utf-8"))
            body = b"".join(parts)
            req = urllib.request.Request(
                "https://api.groq.com/openai/v1/audio/transcriptions",
                data=body,
                headers={
                    "Authorization": f"Bearer {key}",
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                    "User-Agent": "PilotAI-Studio/2.0",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    data["_engine"] = f"groq/{model}"
                    return data
            except urllib.error.HTTPError as exc:
                try:
                    last_err = f"HTTP {exc.code}: {exc.read().decode('utf-8', errors='ignore')[:180]}"
                except Exception:
                    last_err = f"HTTP {exc.code}"
                if exc.code in (429, 503):
                    _mark_cooldown(key, 45.0)
                    break
            except Exception as exc:
                last_err = str(exc)[:180]
                continue
    return {"_error": last_err} if last_err else None


def _pcm_l16_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = 24000, channels: int = 1) -> bytes:
    """Wrap raw PCM 16-bit LE samples into a standard RIFF/WAV byte stream."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def synthesize_gemini_tts(
    text: str,
    voice_name: str = "Charon",
    language: str = "hinglish",
    vibe: str = "energetic",
    beat_role: str = "value",
    timeout: float = 20.0,
) -> Optional[Tuple[bytes, str]]:
    """
    Generate natural human-like speech audio using Gemini Native TTS across the Google key pool.
    Returns (wav_bytes, model_used) or None on failure.
    """
    clean = str(text or "").strip()
    if not clean:
        return None
    raw_keys = _next_keys("google")
    if not raw_keys:
        return None
    # Prefer standard AIza keys first (generativelanguage.googleapis.com)
    keys = [k for k in raw_keys if k.startswith("AIza")] + [k for k in raw_keys if not k.startswith("AIza")]

    lang_norm = str(language or "hinglish").strip().lower()
    vibe_norm = str(vibe or "energetic").strip().lower()
    role_norm = str(beat_role or "value").strip().lower()

    vibe_style = {
        "energetic": "confident, warm, engaging, natural conversational creator pace",
        "premium": "calm, grounded, authoritative founder storytelling pace",
        "funny": "playful, expressive, witty human timing with natural emphasis",
    }.get(vibe_norm, "warm, clear, natural conversational pace")

    role_note = {
        "hook": "crisp scroll-stopping opening energy",
        "cta": "warm, direct inviting closing delivery",
        "proof": "assured, clear explanation tone",
    }.get(role_norm, "natural conversational flow")

    if lang_norm == "hinglish":
        prompt_text = (
            f"Read ONLY the exact dialogue below aloud like a real Indian creator speaking authentic Mumbai/Delhi Hinglish "
            f"(natural Indian accent on both Hindi and English words, {vibe_style}, {role_note}, natural slight breath pauses at commas, "
            f"zero robotic AI stiffness, no extra words added or skipped):\n\n{clean}"
        )
    elif lang_norm == "hindi":
        prompt_text = (
            f"Read ONLY the exact Hindi dialogue below aloud like a real native Hindi speaker "
            f"({vibe_style}, {role_note}, natural human cadence, zero robotic announcer stiffness):\n\n{clean}"
        )
    elif lang_norm == "english-in":
        prompt_text = (
            f"Read ONLY the exact dialogue below aloud with a warm, natural modern Indian English accent "
            f"({vibe_style}, {role_note}, conversational human delivery):\n\n{clean}"
        )
    else:
        prompt_text = (
            f"Read ONLY the exact dialogue below aloud in a real, expressive, natural human voice "
            f"({vibe_style}, {role_note}, zero robotic cadence):\n\n{clean}"
        )

    payload = json.dumps({
        "contents": [{"parts": [{"text": prompt_text}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {"voiceName": voice_name or "Charon"}
                }
            },
        },
    }).encode("utf-8")

    for model in GEMINI_TTS_MODELS:
        for key in keys:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
            req = urllib.request.Request(
                url,
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                inline = next((p.get("inlineData") for p in parts if isinstance(p, dict) and p.get("inlineData")), None)
                if not inline or not inline.get("data"):
                    continue
                raw_audio = base64.b64decode(inline["data"])
                mime = str(inline.get("mimeType") or "").lower()
                if "wav" in mime or raw_audio[:4] == b"RIFF":
                    return raw_audio, model
                # Parse PCM rate & channels if L16/PCM
                rate_m = re.search(r"rate=(\d+)", mime)
                ch_m = re.search(r"channels=(\d+)", mime)
                sr = int(rate_m.group(1)) if rate_m else 24000
                ch = int(ch_m.group(1)) if ch_m else 1
                return _pcm_l16_to_wav_bytes(raw_audio, sample_rate=sr, channels=ch), model
            except urllib.error.HTTPError as exc:
                if exc.code in (429, 503):
                    _mark_cooldown(key, 45.0)
                    continue
                if exc.code in (400, 401, 403):
                    break  # try next model or key compatibility
                continue
            except Exception:
                continue
    return None


def provider_status() -> Dict[str, Any]:
    """Return summary of configured providers & active key counts."""
    pool = load_key_pool()
    total = sum(len(v) for v in pool.values())
    return {
        "configured": total > 0,
        "total_keys": total,
        "providers": {
            "groq": {"keys": len(pool["groq"]), "models": GROQ_TEXT_MODELS, "asr": "whisper-large-v3-turbo"},
            "google": {"keys": len(pool["google"]), "models": GOOGLE_TEXT_MODELS, "tts_models": GEMINI_TTS_MODELS, "vision": True},
            "nvidia": {"keys": len(pool["nvidia"]), "models": NVIDIA_TEXT_MODELS, "vision": True},
        },
    }
