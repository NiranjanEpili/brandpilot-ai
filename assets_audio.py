"""
Step 4 (Assets + License Tracking) and Step 7 (Neural Voiceover Cascade, Speech
Timestamps, Reference/Music Ducking, SFX Mix, -14 LUFS Loudness) for the
Brief-to-Video AI Studio (V2).
"""

import asyncio
import base64
from datetime import datetime, timezone
import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from typing import Any, Dict, List, Optional, Tuple

from assets.procedural_bg import generate_procedural_background


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ASSETS_DIR = os.path.join(BASE_DIR, "assets")
MUSIC_DIR = os.path.join(ASSETS_DIR, "music")
SFX_DIR = os.path.join(ASSETS_DIR, "sfx")
STOCK_CACHE_DIR = os.path.join(ASSETS_DIR, "stock_cache")
os.makedirs(STOCK_CACHE_DIR, exist_ok=True)

FFMPEG_BIN = (
    "/opt/homebrew/bin/ffmpeg"
    if os.path.exists("/opt/homebrew/bin/ffmpeg")
    else (shutil.which("ffmpeg") or "ffmpeg")
)
FFMPEG_THREADS = os.environ.get("FFMPEG_THREADS", "1" if sys.platform.startswith("linux") else "4")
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
SAY_BIN = "/usr/bin/say" if os.path.exists("/usr/bin/say") else shutil.which("say")

MUSIC_TRACKS = {
    "lofi": os.path.join(MUSIC_DIR, "lofi_chill.wav"),
    "phonk": os.path.join(MUSIC_DIR, "phonk_hustle.wav"),
}

SFX_TRACKS = {
    "pop": os.path.join(SFX_DIR, "pop.wav"),
    "swoosh": os.path.join(SFX_DIR, "swoosh.wav"),
    "ding": os.path.join(SFX_DIR, "ding.wav"),
    "whoosh_soft": os.path.join(SFX_DIR, "whoosh_soft.wav"),
    "whoosh_fast": os.path.join(SFX_DIR, "whoosh_fast.wav"),
    "paper_slide": os.path.join(SFX_DIR, "paper_slide.wav"),
    "page_flip": os.path.join(SFX_DIR, "page_flip.wav"),
    "punch": os.path.join(SFX_DIR, "punch.wav"),
    "tick": os.path.join(SFX_DIR, "tick.wav"),
    "snap": os.path.join(SFX_DIR, "snap.wav"),
    "boom": os.path.join(SFX_DIR, "boom.wav"),
    "typing": os.path.join(SFX_DIR, "typing.wav"),
    "text_pop": os.path.join(SFX_DIR, "text_pop.wav"),
    "notification": os.path.join(SFX_DIR, "notification.wav"),
    "shutter": os.path.join(SFX_DIR, "shutter.wav"),
    "sparkle": os.path.join(SFX_DIR, "sparkle.wav"),
    "cash_register": os.path.join(SFX_DIR, "cash_register.wav"),
    "glitch": os.path.join(SFX_DIR, "glitch.wav"),
    "data_blip": os.path.join(SFX_DIR, "data_blip.wav"),
    "riser": os.path.join(SFX_DIR, "riser.wav"),
}


def _write_mono_wav(path: str, samples: List[float], sr: int = 48000) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        frames = bytearray()
        for s in samples:
            val = max(-32767, min(32767, int(round(s * 32767.0))))
            frames.extend(struct.pack("<hh", val, val))
        wf.writeframes(bytes(frames))


def _ensure_sfx_library() -> None:
    """Create crisp procedural WAV files for missing Creator Editing OS SFX if absent."""
    import random
    sr = 48000
    rng = random.Random(42)

    def _noise_sweep(dur: float, f0: float, f1: float, amp: float = 0.35, curve: str = "bell") -> List[float]:
        n = int(dur * sr)
        out = []
        lp = 0.0
        for i in range(n):
            p = i / max(n - 1, 1)
            freq = f0 + (f1 - f0) * p
            alpha = min(0.95, 2.0 * math.pi * freq / sr)
            lp += alpha * ((rng.uniform(-1.0, 1.0)) - lp)
            if curve == "bell":
                env = math.sin(math.pi * p) ** 1.4
            elif curve == "riser":
                env = (p ** 2.2) * (1.0 - max(0.0, (p - 0.94) / 0.06))
            else:
                env = (1.0 - p) ** 1.8
            out.append(lp * env * amp)
        return out

    def _tone_burst(dur: float, freqs: List[float], amp: float = 0.35, sweep_down: bool = False) -> List[float]:
        n = int(dur * sr)
        out = []
        for i in range(n):
            p = i / max(n - 1, 1)
            t = i / sr
            env = min(1.0, p / 0.06) * math.exp(-7.5 * p)
            val = 0.0
            for idx_f, f in enumerate(freqs):
                ff = f * (1.0 - 0.45 * p) if sweep_down else f
                val += math.sin(2.0 * math.pi * ff * t) / (idx_f + 1.0)
            out.append(val * env * amp)
        return out

    specs = {
        "whoosh_soft": lambda: _noise_sweep(0.42, 350, 1100, 0.28, "bell"),
        "whoosh_fast": lambda: _noise_sweep(0.28, 600, 2200, 0.32, "bell"),
        "paper_slide": lambda: _noise_sweep(0.32, 950, 2600, 0.25, "decay"),
        "page_flip": lambda: _noise_sweep(0.24, 1400, 3200, 0.26, "bell"),
        "punch": lambda: _tone_burst(0.22, [145.0, 72.0], 0.55, sweep_down=True),
        "tick": lambda: _tone_burst(0.06, [2200.0, 3400.0], 0.30),
        "snap": lambda: _tone_burst(0.09, [1850.0, 2900.0], 0.36, sweep_down=True),
        "boom": lambda: _tone_burst(0.65, [62.0, 95.0, 42.0], 0.60, sweep_down=True),
        "typing": lambda: _tone_burst(0.055, [1500.0, 2600.0], 0.26),
        "text_pop": lambda: _tone_burst(0.11, [680.0, 1020.0], 0.32),
        "notification": lambda: _tone_burst(0.32, [987.77, 1318.51], 0.34),
        "shutter": lambda: _noise_sweep(0.14, 1800, 4200, 0.32, "decay"),
        "sparkle": lambda: _tone_burst(0.38, [1760.0, 2637.0, 3520.0], 0.25),
        "cash_register": lambda: _tone_burst(0.36, [1567.98, 2093.0, 3135.96], 0.32),
        "glitch": lambda: _noise_sweep(0.18, 2800, 700, 0.34, "decay"),
        "data_blip": lambda: _tone_burst(0.12, [1180.0, 1580.0], 0.28),
        "riser": lambda: _noise_sweep(1.4, 240, 2600, 0.35, "riser"),
    }
    for name, builder in specs.items():
        path = SFX_TRACKS.get(name)
        if path and not os.path.exists(path):
            try:
                _write_mono_wav(path, builder(), sr=sr)
            except Exception:
                pass


_ensure_sfx_library()

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "from",
    "hai", "how", "i", "in", "is", "it", "ka", "ke", "ki", "ko", "me", "my",
    "of", "on", "or", "se", "so", "that", "the", "this", "to", "was", "we",
    "what", "when", "why", "with", "you", "your", "ab", "aur", "bhi", "ek",
    "ho", "karo", "kya", "mein", "na", "par", "pe", "toh", "ye", "yeh",
}

LANGUAGE_CATALOG: List[Dict[str, str]] = [
    {"id": "hinglish", "label": "Hinglish (Hindi + English)", "default_male": "aarav-hinglish", "default_female": "kavya-hinglish"},
    {"id": "hindi", "label": "Hindi (Devanagari / हिन्दी)", "default_male": "hi-IN-MadhurNeural", "default_female": "hi-IN-SwaraNeural"},
    {"id": "english-in", "label": "English (India)", "default_male": "en-IN-PrabhatNeural", "default_female": "en-IN-NeerjaExpressiveNeural"},
    {"id": "english-us", "label": "English (US)", "default_male": "en-US-AndrewMultilingualNeural", "default_female": "en-US-AriaNeural"},
    {"id": "english-uk", "label": "English (UK)", "default_male": "en-GB-RyanNeural", "default_female": "en-GB-SoniaNeural"},
    {"id": "tamil", "label": "Tamil (தமிழ்)", "default_male": "ta-IN-ValluvarNeural", "default_female": "ta-IN-PallaviNeural"},
    {"id": "telugu", "label": "Telugu (తెలుగు)", "default_male": "te-IN-MohanNeural", "default_female": "te-IN-ShrutiNeural"},
    {"id": "marathi", "label": "Marathi (मराठी)", "default_male": "mr-IN-ManoharNeural", "default_female": "mr-IN-AarohiNeural"},
    {"id": "gujarati", "label": "Gujarati (ગુજરાતી)", "default_male": "gu-IN-NiranjanNeural", "default_female": "gu-IN-DhwaniNeural"},
    {"id": "bengali", "label": "Bengali (বাংলা)", "default_male": "bn-IN-BashkarNeural", "default_female": "bn-IN-TanishaaNeural"},
    {"id": "punjabi", "label": "Punjabi (ਪੰਜਾਬੀ)", "default_male": "pa-IN-OjasNeural", "default_female": "pa-IN-VaaniNeural"},
    {"id": "spanish", "label": "Spanish (Español)", "default_male": "es-ES-AlvaroNeural", "default_female": "es-ES-ElviraNeural"},
    {"id": "french", "label": "French (Français)", "default_male": "fr-FR-HenriNeural", "default_female": "fr-FR-DeniseNeural"},
    {"id": "arabic", "label": "Arabic (العربية)", "default_male": "ar-SA-HamedNeural", "default_female": "ar-SA-ZariyahNeural"},
    {"id": "japanese", "label": "Japanese (日本語)", "default_male": "ja-JP-KeitaNeural", "default_female": "ja-JP-NanamiNeural"},
]

VOICE_CATALOG: List[Dict[str, Any]] = [
    {"id": "aarav-hinglish", "name": "Aarav — Natural Hinglish Creator (Male)", "language": "hinglish", "languages": ["hinglish", "hindi", "english-in"], "gender": "male", "edge_voice": "hi-IN-MadhurNeural", "freellm_voice": "Charon", "say_voice": "Aman", "style": "Authentic Mumbai/Delhi Hinglish"},
    {"id": "kavya-hinglish", "name": "Kavya — Natural Hinglish Creator (Female)", "language": "hinglish", "languages": ["hinglish", "hindi", "english-in"], "gender": "female", "edge_voice": "hi-IN-SwaraNeural", "freellm_voice": "Aoede", "say_voice": "Tara", "style": "Warm conversational Hinglish"},
    {"id": "hi-IN-MadhurNeural", "name": "Madhur — Hindi / Hinglish Deep (Male)", "language": "hindi", "languages": ["hindi", "hinglish"], "gender": "male", "edge_voice": "hi-IN-MadhurNeural", "freellm_voice": "Orus", "say_voice": "Lekha", "style": "Deep storytelling"},
    {"id": "hi-IN-SwaraNeural", "name": "Swara — Hindi / Hinglish Clear (Female)", "language": "hindi", "languages": ["hindi", "hinglish"], "gender": "female", "edge_voice": "hi-IN-SwaraNeural", "freellm_voice": "Kore", "say_voice": "Lekha", "style": "Clear & natural"},
    {"id": "en-IN-PrabhatNeural", "name": "Prabhat — Indian English Creator (Male)", "language": "english-in", "languages": ["english-in", "hinglish"], "gender": "male", "edge_voice": "en-IN-PrabhatNeural", "freellm_voice": "Puck", "say_voice": "Aman", "style": "Punchy & energetic"},
    {"id": "en-IN-NeerjaExpressiveNeural", "name": "Neerja — Indian English Expressive (Female)", "language": "english-in", "languages": ["english-in", "hinglish"], "gender": "female", "edge_voice": "en-IN-NeerjaExpressiveNeural", "freellm_voice": "Leda", "say_voice": "Tara", "style": "Warm & expressive"},
    {"id": "en-US-AndrewMultilingualNeural", "name": "Andrew — US Multilingual (Male)", "language": "english-us", "languages": ["english-us", "english"], "gender": "male", "edge_voice": "en-US-AndrewMultilingualNeural", "freellm_voice": "Orus", "say_voice": "Reed", "style": "Crisp creator host"},
    {"id": "en-US-AriaNeural", "name": "Aria — US Studio (Female)", "language": "english-us", "languages": ["english-us", "english"], "gender": "female", "edge_voice": "en-US-AriaNeural", "freellm_voice": "Nova", "say_voice": "Samantha", "style": "Modern & bright"},
    {"id": "en-GB-RyanNeural", "name": "Ryan — British Studio (Male)", "language": "english-uk", "languages": ["english-uk"], "gender": "male", "edge_voice": "en-GB-RyanNeural", "freellm_voice": "Fenrir", "say_voice": "Daniel", "style": "Authoritative"},
    {"id": "en-GB-SoniaNeural", "name": "Sonia — British Studio (Female)", "language": "english-uk", "languages": ["english-uk"], "gender": "female", "edge_voice": "en-GB-SoniaNeural", "freellm_voice": "Shimmer", "say_voice": "Flo", "style": "Polished & calm"},
    {"id": "ta-IN-ValluvarNeural", "name": "Valluvar — Tamil (Male)", "language": "tamil", "languages": ["tamil"], "gender": "male", "edge_voice": "ta-IN-ValluvarNeural", "freellm_voice": "Charon", "say_voice": "Vani", "style": "Natural Tamil"},
    {"id": "ta-IN-PallaviNeural", "name": "Pallavi — Tamil (Female)", "language": "tamil", "languages": ["tamil"], "gender": "female", "edge_voice": "ta-IN-PallaviNeural", "freellm_voice": "Kore", "say_voice": "Vani", "style": "Expressive Tamil"},
    {"id": "te-IN-MohanNeural", "name": "Mohan — Telugu (Male)", "language": "telugu", "languages": ["telugu"], "gender": "male", "edge_voice": "te-IN-MohanNeural", "freellm_voice": "Orus", "say_voice": "Geeta", "style": "Natural Telugu"},
    {"id": "te-IN-ShrutiNeural", "name": "Shruti — Telugu (Female)", "language": "telugu", "languages": ["telugu"], "gender": "female", "edge_voice": "te-IN-ShrutiNeural", "freellm_voice": "Aoede", "say_voice": "Geeta", "style": "Expressive Telugu"},
    {"id": "mr-IN-ManoharNeural", "name": "Manohar — Marathi (Male)", "language": "marathi", "languages": ["marathi"], "gender": "male", "edge_voice": "mr-IN-ManoharNeural", "freellm_voice": "Charon", "say_voice": "Lekha", "style": "Natural Marathi"},
    {"id": "mr-IN-AarohiNeural", "name": "Aarohi — Marathi (Female)", "language": "marathi", "languages": ["marathi"], "gender": "female", "edge_voice": "mr-IN-AarohiNeural", "freellm_voice": "Kore", "say_voice": "Lekha", "style": "Warm Marathi"},
    {"id": "gu-IN-NiranjanNeural", "name": "Niranjan — Gujarati (Male)", "language": "gujarati", "languages": ["gujarati"], "gender": "male", "edge_voice": "gu-IN-NiranjanNeural", "freellm_voice": "Puck", "say_voice": "Aman", "style": "Natural Gujarati"},
    {"id": "gu-IN-DhwaniNeural", "name": "Dhwani — Gujarati (Female)", "language": "gujarati", "languages": ["gujarati"], "gender": "female", "edge_voice": "gu-IN-DhwaniNeural", "freellm_voice": "Aoede", "say_voice": "Tara", "style": "Expressive Gujarati"},
    {"id": "bn-IN-BashkarNeural", "name": "Bashkar — Bengali (Male)", "language": "bengali", "languages": ["bengali"], "gender": "male", "edge_voice": "bn-IN-BashkarNeural", "freellm_voice": "Orus", "say_voice": "Piya", "style": "Natural Bengali"},
    {"id": "bn-IN-TanishaaNeural", "name": "Tanishaa — Bengali (Female)", "language": "bengali", "languages": ["bengali"], "gender": "female", "edge_voice": "bn-IN-TanishaaNeural", "freellm_voice": "Kore", "say_voice": "Piya", "style": "Expressive Bengali"},
    {"id": "pa-IN-OjasNeural", "name": "Ojas — Punjabi (Male)", "language": "punjabi", "languages": ["punjabi"], "gender": "male", "edge_voice": "pa-IN-OjasNeural", "freellm_voice": "Puck", "say_voice": "Aman", "style": "Energetic Punjabi"},
    {"id": "pa-IN-VaaniNeural", "name": "Vaani — Punjabi (Female)", "language": "punjabi", "languages": ["punjabi"], "gender": "female", "edge_voice": "pa-IN-VaaniNeural", "freellm_voice": "Aoede", "say_voice": "Tara", "style": "Warm Punjabi"},
    {"id": "es-ES-AlvaroNeural", "name": "Alvaro — Spanish (Male)", "language": "spanish", "languages": ["spanish"], "gender": "male", "edge_voice": "es-ES-AlvaroNeural", "freellm_voice": "Puck", "say_voice": "Mónica", "style": "Dynamic Spanish"},
    {"id": "es-ES-ElviraNeural", "name": "Elvira — Spanish (Female)", "language": "spanish", "languages": ["spanish"], "gender": "female", "edge_voice": "es-ES-ElviraNeural", "freellm_voice": "Aoede", "say_voice": "Mónica", "style": "Natural Spanish"},
    {"id": "fr-FR-HenriNeural", "name": "Henri — French (Male)", "language": "french", "languages": ["french"], "gender": "male", "edge_voice": "fr-FR-HenriNeural", "freellm_voice": "Charon", "say_voice": "Thomas", "style": "Editorial French"},
    {"id": "fr-FR-DeniseNeural", "name": "Denise — French (Female)", "language": "french", "languages": ["french"], "gender": "female", "edge_voice": "fr-FR-DeniseNeural", "freellm_voice": "Kore", "say_voice": "Thomas", "style": "Modern French"},
    {"id": "ar-SA-HamedNeural", "name": "Hamed — Arabic (Male)", "language": "arabic", "languages": ["arabic"], "gender": "male", "edge_voice": "ar-SA-HamedNeural", "freellm_voice": "Orus", "say_voice": "Majed", "style": "Clear Arabic"},
    {"id": "ar-SA-ZariyahNeural", "name": "Zariyah — Arabic (Female)", "language": "arabic", "languages": ["arabic"], "gender": "female", "edge_voice": "ar-SA-ZariyahNeural", "freellm_voice": "Kore", "say_voice": "Majed", "style": "Warm Arabic"},
    {"id": "ja-JP-KeitaNeural", "name": "Keita — Japanese (Male)", "language": "japanese", "languages": ["japanese"], "gender": "male", "edge_voice": "ja-JP-KeitaNeural", "freellm_voice": "Puck", "say_voice": "Kyoko", "style": "Crisp Japanese"},
    {"id": "ja-JP-NanamiNeural", "name": "Nanami — Japanese (Female)", "language": "japanese", "languages": ["japanese"], "gender": "female", "edge_voice": "ja-JP-NanamiNeural", "freellm_voice": "Nova", "say_voice": "Kyoko", "style": "Natural Japanese"},
]

_VOICE_BY_ID = {v["id"].lower(): v for v in VOICE_CATALOG}
_LANG_BY_ID = {l["id"]: l for l in LANGUAGE_CATALOG}

_PREVIEW_SAMPLES = {
    "hinglish": "Namaste creators! Aaj hum AI Director se ek high-retention video banayenge.",
    "hindi": "नमस्ते दोस्तों! आज हम एआई स्टूडियो से कमाल का वीडियो बनाएंगे।",
    "english-in": "Welcome to AI Director Studio. Turn your brief into a viral reel in seconds.",
    "english-us": "Stop spending hours editing manually. Turn your brief into a studio video.",
    "english-uk": "Welcome to AI Director Studio. Precision pacing and motion graphics built in.",
    "tamil": "வணக்கம் நண்பர்களே! இன்று AI மூலம் அசத்தலான வீடியோ உருவாக்குவோம்.",
    "telugu": "నమస్కారం! ఈ రోజు AI తో అద్భుతమైన వీడియోను రూపొందిద్దాం.",
    "marathi": "नमस्कार मित्रांनो! आज आपण AI स्टुडिओमधून शानदार व्हिडिओ बनवूया.",
    "gujarati": "નમસ્તે મિત્રો! આજે આપણે AI વડે શાનદાર વીડિયો બનાવીશું.",
    "bengali": "নমস্কার বন্ধুরা! আজ আমরা AI স্টুডিও দিয়ে দারুণ ভিডিও তৈরি করব।",
    "punjabi": "ਸਤ ਸ੍ਰੀ ਅਕਾਲ ਦੋਸਤੋ! ਅੱਜ ਅਸੀਂ AI ਸਟੂਡੀਓ ਨਾਲ ਸ਼ਾਨਦਾਰ ਵੀਡੀਓ ਬਣਾਵਾਂਗੇ।",
    "spanish": "¡Hola creadores! Hoy convertimos tu idea en un video viral con IA.",
    "french": "Bonjour les créateurs ! Transformons votre brief en vidéo percutante.",
    "arabic": "مرحباً بكم! اليوم نصنع فيديو احترافياً بالذكاء الاصطناعي في ثوانٍ.",
    "japanese": "こんにちは！今日はAIスタジオで魅力的な動画を素早く作成します。",
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_language_id(language: Optional[str]) -> str:
    raw = str(language or "").strip().lower().replace("_", "-")
    if not raw or "hinglish" in raw:
        return "hinglish"
    if raw in _LANG_BY_ID:
        return raw
    aliases = {
        "hi": "hindi",
        "en": "english-us",
        "english": "english-in",
        "en-in": "english-in",
        "en-us": "english-us",
        "en-gb": "english-uk",
        "en-uk": "english-uk",
        "ta": "tamil",
        "te": "telugu",
        "mr": "marathi",
        "gu": "gujarati",
        "bn": "bengali",
        "pa": "punjabi",
        "es": "spanish",
        "fr": "french",
        "ar": "arabic",
        "ja": "japanese",
    }
    if raw in aliases:
        return aliases[raw]
    for lang_id in _LANG_BY_ID:
        if lang_id in raw:
            return lang_id
    return "english-in" if "india" in raw else "hinglish"


def _load_env_config(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Merges .env in repo root, environment variables, and explicit config overrides."""
    merged: Dict[str, Any] = {}
    env_path = os.path.join(BASE_DIR, ".env")
    if os.path.exists(env_path):
        try:
            with open(env_path, "r", encoding="utf-8") as fh:
                for raw_line in fh:
                    line = raw_line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, val = line.split("=", 1)
                    merged[key.strip()] = val.strip().strip('"').strip("'")
        except OSError:
            pass

    for env_key in ("PEXELS_API_KEY", "PIXABAY_API_KEY", "LLM_BASE_URL", "LLM_API_KEY"):
        if env_key not in merged and os.environ.get(env_key):
            merged[env_key] = os.environ[env_key]

    if config:
        for k, v in config.items():
            if v is not None:
                merged[k] = v
    return merged


def _detect_whisper_backend() -> Optional[str]:
    """Returns installed whisper backend name or None."""
    try:
        import faster_whisper  # type: ignore  # noqa: F401
        return "faster-whisper"
    except ImportError:
        pass
    try:
        import whisper  # type: ignore  # noqa: F401
        return "openai-whisper"
    except ImportError:
        pass
    if shutil.which("faster-whisper"):
        return "faster-whisper-cli"
    if shutil.which("whisper") or shutil.which("whisper-cli"):
        return "whisper-cli"
    if _probe_freellm_tts(_load_env_config()):
        return "freellm-whisper"
    return None


def _detect_edge_tts_backend() -> Optional[str]:
    try:
        import edge_tts  # type: ignore  # noqa: F401
        return "python"
    except ImportError:
        pass
    if shutil.which("edge-tts"):
        return "cli"
    venv_edge = os.path.join(BASE_DIR, "venv", "bin", "edge-tts")
    if os.path.exists(venv_edge):
        return "cli"
    return None


def _probe_freellm_tts(cfg: Dict[str, Any]) -> bool:
    """Fast local health check whether FreeLLMAPI proxy is reachable."""
    base = str(cfg.get("LLM_BASE_URL") or "").strip().rstrip("/")
    key = str(cfg.get("LLM_API_KEY") or "").strip()
    if not base or not key or cfg.get("disable_freellm_tts"):
        return False
    req = urllib.request.Request(
        f"{base}/models",
        headers={"Authorization": f"Bearer {key}"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def _list_say_voices() -> set:
    if not SAY_BIN:
        return set()
    try:
        res = subprocess.run([SAY_BIN, "-v", "?"], capture_output=True, text=True, timeout=5)
        voices = set()
        for line in res.stdout.splitlines():
            m = re.match(r"^(.+?)\s+[a-z]{2,3}_[A-Za-z0-9]{2,4}\s+#", line)
            if m:
                full_name = m.group(1).strip()
                voices.add(full_name)
                # Strip nested locale suffixes like "Aman (English (India))" -> "Aman"
                short_name = full_name.split("(", 1)[0].strip()
                if short_name:
                    voices.add(short_name)
        return voices
    except Exception:
        return set()


def _probe_gemini_tts() -> bool:
    try:
        import llm_router  # type: ignore
        return len(llm_router.load_key_pool().get("google", [])) > 0
    except Exception:
        return False


def list_supported_languages_and_voices(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Returns supported languages, male/female voice personas, active TTS engine status,
    and a per-language voice mapping (`by_language`).
    """
    cfg = _load_env_config(config)
    gemini_ok = _probe_gemini_tts()
    freellm_ok = _probe_freellm_tts(cfg)
    edge_backend = _detect_edge_tts_backend()
    say_ok = bool(SAY_BIN)
    available_say_voices = _list_say_voices() if say_ok else set()

    if gemini_ok:
        primary = "gemini_human_tts"
    elif freellm_ok:
        primary = "freellm_tts"
    elif edge_backend:
        primary = "edge_tts"
    elif say_ok:
        primary = "macos_say_enhanced"
    else:
        primary = "none"

    voices_out = [
        {
            "id": v["id"],
            "name": v["name"],
            "language": v["language"],
            "languages": list(v["languages"]),
            "gender": v["gender"],
            "style": v["style"],
            "edge_voice": v["edge_voice"],
            "freellm_voice": v["freellm_voice"],
            "say_voice": v["say_voice"],
            "say_available": v["say_voice"] in available_say_voices,
            "engine": primary,
        }
        for v in VOICE_CATALOG
    ]

    by_language: Dict[str, List[Dict[str, Any]]] = {}
    for lang in LANGUAGE_CATALOG:
        lid = lang["id"]
        preview = _PREVIEW_SAMPLES.get(lid, _PREVIEW_SAMPLES["hinglish"])
        matched = [
            {
                "voice_id": v["id"],
                "voice_name": v["name"],
                "gender": v["gender"],
                "style": v["style"],
                "engine": primary,
                "say_voice": v["say_voice"],
                "say_available": v["say_available"],
                "preview_text": preview,
            }
            for v in voices_out
            if lid in v["languages"] or v["language"] == lid
        ]
        by_language[lid] = matched

    return {
        "languages": [dict(lang) for lang in LANGUAGE_CATALOG],
        "voices": voices_out,
        "by_language": by_language,
        "engines": {
            "gemini_human_tts": gemini_ok,
            "freellm_tts": freellm_ok,
            "edge_tts": bool(edge_backend),
            "macos_say": say_ok,
            "active_primary": primary,
        },
    }


def probe_capabilities(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Inspects available audio/video/TTS/ASR/stock capabilities on this host."""
    cfg = _load_env_config(config)
    ffmpeg_ok = bool(shutil.which(FFMPEG_BIN) or os.path.exists(FFMPEG_BIN))
    ffprobe_ok = bool(shutil.which(FFPROBE_BIN) or os.path.exists(FFPROBE_BIN))
    say_voices = _list_say_voices() if SAY_BIN else set()

    return {
        "ffmpeg": ffmpeg_ok,
        "ffprobe": ffprobe_ok,
        "ffmpeg_bin": FFMPEG_BIN,
        "ffprobe_bin": FFPROBE_BIN,
        "say": bool(SAY_BIN),
        "say_voices_count": len(say_voices),
        "freellm_tts": _probe_freellm_tts(cfg),
        "edge_tts": bool(_detect_edge_tts_backend()),
        "whisper": _detect_whisper_backend(),
        "pexels_configured": bool(str(cfg.get("PEXELS_API_KEY", "")).strip()),
        "pixabay_configured": bool(str(cfg.get("PIXABAY_API_KEY", "")).strip()),
        "music_available": {k: os.path.exists(v) for k, v in MUSIC_TRACKS.items()},
        "sfx_available": {k: os.path.exists(v) for k, v in SFX_TRACKS.items()},
    }


def get_audio_stream_index(video_path: str) -> Optional[int]:
    """
    Inspects streams via ffprobe and returns the first decodable audio stream index,
    skipping iPhone Spatial Audio ('apple_apac') tracks. Returns None if silent.
    """
    if not video_path or not os.path.exists(video_path):
        return None
    cmd = [FFPROBE_BIN, "-v", "quiet", "-print_format", "json", "-show_streams", video_path]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=10)
        data = json.loads(res.stdout or "{}")
    except Exception:
        return None

    for stream in data.get("streams", []):
        if stream.get("codec_type") != "audio":
            continue
        codec = str(stream.get("codec_name", "")).lower()
        codec_tag = str(stream.get("codec_tag_string", "")).lower()
        if "apac" in codec or "apac" in codec_tag:
            continue
        if int(stream.get("channels") or 0) <= 0:
            continue
        return int(stream.get("index", 1))
    return None


def get_media_info(media_path: str) -> Dict[str, Any]:
    """Returns duration, dimensions, fps, and decodable audio stream metadata via ffprobe."""
    default_info = {
        "duration": 0.0,
        "width": 1080,
        "height": 1920,
        "fps": 30.0,
        "has_video": False,
        "has_audio": False,
        "audio_stream_index": None,
        "audio_codec": None,
    }
    if not media_path or not os.path.exists(media_path):
        return default_info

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
        res = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=10)
        data = json.loads(res.stdout or "{}")
    except Exception:
        return default_info

    duration = float(data.get("format", {}).get("duration") or 0.0)
    info = dict(default_info)
    info["duration"] = duration

    for s in data.get("streams", []):
        ctype = s.get("codec_type")
        if ctype == "video" and not info["has_video"]:
            info["has_video"] = True
            info["width"] = int(s.get("width") or 1080)
            info["height"] = int(s.get("height") or 1920)
            r_fps = str(s.get("r_frame_rate") or "30/1")
            if "/" in r_fps:
                num, den = r_fps.split("/", 1)
                info["fps"] = float(num) / max(float(den), 1.0)
            else:
                info["fps"] = float(r_fps)
        elif ctype == "audio" and not info["has_audio"]:
            codec = str(s.get("codec_name") or "").lower()
            tag = str(s.get("codec_tag_string") or "").lower()
            if "apac" in codec or "apac" in tag:
                continue
            info["has_audio"] = True
            info["audio_stream_index"] = int(s.get("index", 1))
            info["audio_codec"] = codec
            if info["duration"] <= 0 and s.get("duration"):
                info["duration"] = float(s["duration"])
    return info


def _resolve_repo_path(path_value: Optional[str]) -> Optional[str]:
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


def _is_placeholder(val: Any) -> bool:
    s = str(val or "").strip().lower()
    return s in ("", "pending", "pending_resolution", "unknown", "none_yet")


def _ensure_license_meta(
    existing: Optional[Dict[str, Any]],
    source: str,
    url: str,
    license_text: str,
) -> Dict[str, Any]:
    meta = dict(existing) if isinstance(existing, dict) else {}
    if _is_placeholder(meta.get("source")):
        meta["source"] = source
    if not str(meta.get("url") or "").strip():
        meta["url"] = url
    if _is_placeholder(meta.get("license")):
        meta["license"] = license_text
    if _is_placeholder(meta.get("recorded_at")):
        meta["recorded_at"] = _utc_now_iso()
    return meta


def _clean_tts_text(text: str) -> str:
    cleaned = re.sub(r"[`*_#>~|]+", " ", text or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _resolve_voice_persona(
    text: str,
    language: str,
    voice_id: Optional[str] = None,
    voice_gender: Optional[str] = None,
) -> Dict[str, Any]:
    """Selects the matching persona from VOICE_CATALOG for language, voice_id, and gender."""
    if voice_id:
        key = str(voice_id).strip().lower()
        if key in _VOICE_BY_ID:
            return _VOICE_BY_ID[key]
        for v in VOICE_CATALOG:
            if key in (v["freellm_voice"].lower(), v["say_voice"].lower(), v["edge_voice"].lower()):
                return v

    has_devanagari = bool(re.search(r"[\u0900-\u097F]", text or ""))
    norm_lang = _normalize_language_id(language)
    if has_devanagari and norm_lang == "hinglish":
        norm_lang = "hindi"

    gender_norm = str(voice_gender or "male").strip().lower()
    if gender_norm not in ("male", "female"):
        gender_norm = "male"

    lang_meta = _LANG_BY_ID.get(norm_lang, _LANG_BY_ID["hinglish"])
    default_id = lang_meta["default_female"] if gender_norm == "female" else lang_meta["default_male"]
    if default_id.lower() in _VOICE_BY_ID:
        return _VOICE_BY_ID[default_id.lower()]

    for v in VOICE_CATALOG:
        if norm_lang in v["languages"] and v["gender"] == gender_norm:
            return v
    return VOICE_CATALOG[0]


def _synthesize_freellm_tts(
    clean_text: str,
    persona: Dict[str, Any],
    out_wav: str,
    tmp_dir: str,
    cfg: Dict[str, Any],
) -> Optional[float]:
    """Tier 1: Neural speech synthesis via FreeLLMAPI /v1/audio/speech."""
    base = str(cfg.get("LLM_BASE_URL") or "").strip().rstrip("/")
    key = str(cfg.get("LLM_API_KEY") or "").strip()
    if not base or not key or cfg.get("disable_freellm_tts"):
        return None

    payload = {
        "model": str(cfg.get("TTS_MODEL") or "auto"),
        "input": clean_text,
        "voice": persona["freellm_voice"],
        "response_format": "wav",
    }
    req = urllib.request.Request(
        f"{base}/audio/speech",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=14) as resp:
            raw_bytes = resp.read()
    except Exception:
        return None

    if len(raw_bytes) < 512 or raw_bytes[:1] == b"{":
        return None

    raw_path = os.path.join(tmp_dir, f"flm_{os.path.basename(out_wav)}")
    with open(raw_path, "wb") as fh:
        fh.write(raw_bytes)

    try:
        subprocess.run(
            [
                FFMPEG_BIN, "-y", "-i", raw_path,
                "-af",
                "highpass=f=80,acompressor=threshold=0.14:ratio=2.2:attack=15:release=140,"
                "areverse,silenceremove=start_periods=1:start_silence=0.05:start_threshold=-45dB,areverse",
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", out_wav,
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except Exception:
        return None
    finally:
        try:
            os.remove(raw_path)
        except OSError:
            pass

    dur = get_media_info(out_wav)["duration"]
    return dur if dur > 0.1 else None


def _synthesize_gemini_tts(
    clean_text: str,
    persona: Dict[str, Any],
    language: str,
    vibe: str,
    beat_role: str,
    out_wav: str,
    tmp_dir: str,
) -> Optional[Tuple[float, str]]:
    """Tier 1: Natural human-like multi-accent Gemini Studio TTS across Google key pool."""
    try:
        import llm_router  # type: ignore
        res = llm_router.synthesize_gemini_tts(
            text=clean_text,
            voice_name=str(persona.get("freellm_voice") or "Charon"),
            language=language,
            vibe=vibe,
            beat_role=beat_role,
        )
    except Exception:
        res = None
    if not res:
        return None
    wav_bytes, model_used = res
    if not wav_bytes or len(wav_bytes) < 512:
        return None

    raw_path = os.path.join(tmp_dir, f"gem_{os.path.basename(out_wav)}")
    with open(raw_path, "wb") as fh:
        fh.write(wav_bytes)
    try:
        # Creator Editing OS audio standard: keep human voice natural & untouched (only clean sub-bass rumble + tiny silence trim)
        subprocess.run(
            [
                FFMPEG_BIN, "-y", "-i", raw_path,
                "-af",
                "highpass=f=75,areverse,silenceremove=start_periods=1:start_silence=0.04:start_threshold=-46dB,areverse",
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", out_wav,
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except Exception:
        return None
    finally:
        try:
            os.remove(raw_path)
        except OSError:
            pass

    dur = get_media_info(out_wav)["duration"]
    return (dur, model_used) if dur > 0.1 else None


def _hinglish_to_native_script_for_edge(text: str) -> str:
    """Convert Romanized Hindi words inside Hinglish to Devanagari so hi-IN Neural voices pronounce them natively."""
    if not text or bool(re.search(r"[\u0900-\u097F]", text)):
        return text
    try:
        import llm_router  # type: ignore
        converted, _ = llm_router.generate_text(
            system=(
                "Convert ONLY the Hindi words in this Hinglish sentence into natural Devanagari script "
                "while keeping English words, product names, and numbers in English Latin script. "
                "Output ONLY the converted sentence with zero explanation."
            ),
            user=text,
            temperature=0.1,
            max_tokens=300,
            timeout=8.0,
        )
        converted = (converted or "").strip()
        if converted and bool(re.search(r"[\u0900-\u097F]", converted)):
            return converted
    except Exception:
        pass
    return text


def _synthesize_edge_tts(
    clean_text: str,
    persona: Dict[str, Any],
    vibe: str,
    out_wav: str,
    tmp_dir: str,
    language: str = "hinglish",
) -> Optional[float]:
    """Tier 3: Edge Neural TTS via edge-tts Python module or CLI if available."""
    backend = _detect_edge_tts_backend()
    if not backend:
        return None

    rate_str = "+6%" if (vibe or "").lower() == "energetic" else ("-3%" if (vibe or "").lower() == "premium" else "+2%")
    raw_mp3 = os.path.join(tmp_dir, f"edge_{os.path.basename(out_wav)}.mp3")
    voice_name = persona["edge_voice"]
    tts_text = clean_text
    if _normalize_language_id(language) == "hinglish" and voice_name.startswith("hi-IN-"):
        tts_text = _hinglish_to_native_script_for_edge(clean_text)

    try:
        if backend == "python":
            import edge_tts  # type: ignore

            async def _run() -> None:
                comm = edge_tts.Communicate(tts_text, voice_name, rate=rate_str)
                await comm.save(raw_mp3)

            asyncio.run(_run())
        else:
            edge_bin = shutil.which("edge-tts") or os.path.join(BASE_DIR, "venv", "bin", "edge-tts")
            subprocess.run(
                [edge_bin, "--voice", voice_name, f"--rate={rate_str}", "--text", tts_text, "--write-media", raw_mp3],
                check=True,
                capture_output=True,
                text=True,
                timeout=20,
            )
    except Exception:
        return None

    if not os.path.exists(raw_mp3) or os.path.getsize(raw_mp3) < 256:
        return None

    try:
        subprocess.run(
            [
                FFMPEG_BIN, "-y", "-i", raw_mp3,
                "-af",
                "highpass=f=75,areverse,silenceremove=start_periods=1:start_silence=0.04:start_threshold=-46dB,areverse",
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", out_wav,
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except Exception:
        return None
    finally:
        try:
            os.remove(raw_mp3)
        except OSError:
            pass

    dur = get_media_info(out_wav)["duration"]
    return dur if dur > 0.1 else None


def _select_say_voice_for_persona(
    text: str,
    language: str,
    vibe: str,
    persona: Dict[str, Any],
    available_voices: set,
) -> Tuple[Optional[str], int]:
    """Selects best macOS Siri/native `say` voice and speaking rate."""
    has_devanagari = bool(re.search(r"[\u0900-\u097F]", text or ""))
    norm_lang = _normalize_language_id(language)
    vibe_norm = (vibe or "energetic").strip().lower()

    rate = 184
    if vibe_norm == "energetic":
        rate = 192
    elif vibe_norm == "funny":
        rate = 186
    elif vibe_norm == "premium":
        rate = 172

    candidates: List[str] = []
    if persona.get("say_voice"):
        candidates.append(str(persona["say_voice"]))

    if has_devanagari or norm_lang in ("hindi", "marathi"):
        candidates.extend(["Lekha", "Aman", "Tara", "Rishi", "Samantha"])
    elif norm_lang in ("hinglish", "english-in", "gujarati", "punjabi"):
        if persona.get("gender") == "female":
            candidates.extend(["Tara", "Aman", "Rishi", "Samantha"])
        else:
            candidates.extend(["Aman", "Rishi", "Tara", "Samantha"])
    elif norm_lang == "tamil":
        candidates.extend(["Vani", "Aman", "Samantha"])
    elif norm_lang == "telugu":
        candidates.extend(["Geeta", "Aman", "Samantha"])
    elif norm_lang == "bengali":
        candidates.extend(["Piya", "Aman", "Samantha"])
    elif norm_lang == "english-uk":
        candidates.extend(["Daniel", "Flo", "Samantha"])
    elif norm_lang == "spanish":
        candidates.extend(["Mónica", "Paulina", "Samantha"])
    elif norm_lang == "french":
        candidates.extend(["Thomas", "Amélie", "Samantha"])
    elif norm_lang == "arabic":
        candidates.extend(["Majed", "Samantha"])
    elif norm_lang == "japanese":
        candidates.extend(["Kyoko", "Samantha"])
    else:
        candidates.extend(["Samantha", "Reed", "Daniel", "Aman"])

    for cand in candidates:
        if cand in available_voices:
            return cand, rate
    return None, rate


def _synthesize_macos_say_warm(
    clean_text: str,
    language: str,
    vibe: str,
    persona: Dict[str, Any],
    out_wav: str,
    tmp_dir: str,
    available_voices: set,
) -> Tuple[float, str]:
    """Tier 3: macOS Siri/native `say` polished with warm studio vocal EQ & room depth."""
    if not SAY_BIN:
        return 0.0, "none"

    voice, rate = _select_say_voice_for_persona(clean_text, language, vibe, persona, available_voices)
    aiff_path = os.path.join(tmp_dir, f"{os.path.basename(out_wav)}.aiff")

    cmd = [SAY_BIN]
    if voice:
        cmd.extend(["-v", voice])
    cmd.extend(["-r", str(rate), "-o", aiff_path, clean_text])

    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=30)
    except subprocess.CalledProcessError:
        fallback_cmd = [SAY_BIN, "-r", str(rate), "-o", aiff_path, clean_text]
        subprocess.run(fallback_cmd, check=True, capture_output=True, text=True, timeout=30)
        voice = "system_default"

    warm_af = (
        "highpass=f=85,"
        "equalizer=f=220:t=q:w=1.2:g=3.0,"
        "equalizer=f=3200:t=q:w=1.4:g=2.5,"
        "acompressor=threshold=0.12:ratio=2.8:attack=15:release=160,"
        "aecho=0.8:0.88:14:0.12,"
        "areverse,silenceremove=start_periods=1:start_silence=0.05:start_threshold=-45dB,areverse"
    )
    ff_cmd = [
        FFMPEG_BIN, "-y", "-i", aiff_path,
        "-af", warm_af,
        "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", out_wav,
    ]
    subprocess.run(ff_cmd, check=True, capture_output=True, text=True, timeout=30)

    if os.path.exists(aiff_path):
        try:
            os.remove(aiff_path)
        except OSError:
            pass

    dur = get_media_info(out_wav)["duration"]
    return dur, (voice or "system_default")


def _synthesize_speech_wav(
    text: str,
    out_wav: str,
    language: str,
    voice_id: Optional[str],
    voice_gender: Optional[str],
    vibe: str,
    tmp_dir: str,
    cfg: Dict[str, Any],
    available_voices: set,
    beat_role: str = "value",
) -> Tuple[float, str, str]:
    """
    4-tier human-grade TTS cascade:
      1) Gemini Native Human TTS (gemini-3.8-flash-tts / lite / 2.5-flash-tts)
      2) FreeLLMAPI /v1/audio/speech (when local proxy is running)
      3) edge-tts neural voices (with native Hinglish Devanagari conversion for hi-IN)
      4) macOS Siri/native `say` fallback
    Returns (duration_sec, engine_used, resolved_voice_id).
    """
    clean_text = _clean_tts_text(text)
    if not clean_text:
        return 0.0, "none", ""

    os.makedirs(os.path.dirname(os.path.abspath(out_wav)), exist_ok=True)
    os.makedirs(tmp_dir, exist_ok=True)
    persona = _resolve_voice_persona(clean_text, language, voice_id, voice_gender)

    # Tier 1: Gemini Studio Human Voice (authentic accent & natural intonation)
    gem_res = _synthesize_gemini_tts(clean_text, persona, language, vibe, beat_role, out_wav, tmp_dir)
    if gem_res and gem_res[0] > 0.1:
        return gem_res[0], f"gemini_human_tts:{gem_res[1]}", persona["id"]

    # Tier 2: FreeLLMAPI neural speech (if reachable)
    dur = _synthesize_freellm_tts(clean_text, persona, out_wav, tmp_dir, cfg)
    if dur and dur > 0.1:
        return dur, "freellm_tts", persona["id"]

    # Tier 3: Edge Neural TTS
    dur = _synthesize_edge_tts(clean_text, persona, vibe, out_wav, tmp_dir, language=language)
    if dur and dur > 0.1:
        return dur, "edge_tts", persona["edge_voice"]

    # Tier 3: Enhanced macOS Siri/Native fallback
    dur, say_voice = _synthesize_macos_say_warm(
        clean_text, language, vibe, persona, out_wav, tmp_dir, available_voices
    )
    if dur and dur > 0.1 and os.path.exists(out_wav):
        return dur, "macos_say_enhanced", say_voice

    # Tier 4: Deterministic silence WAV fallback (estimated speaking length)
    word_count = max(1, len(clean_text.split()))
    est_dur = round(max(1.2, min(8.0, word_count * 0.36)), 3)
    try:
        subprocess.run(
            [
                FFMPEG_BIN, "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                "-t", f"{est_dur:.3f}", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", out_wav,
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
        return get_media_info(out_wav)["duration"], "silence_fallback", persona["id"]
    except Exception:
        return 0.0, "none", persona["id"]


def synthesize_voice_preview(
    text: str,
    language: str,
    voice_id: Optional[str],
    output_wav: str,
    config: Optional[Dict[str, Any]] = None,
    voice_gender: Optional[str] = None,
    vibe: str = "energetic",
) -> Dict[str, Any]:
    """
    Generates a short voiceover preview WAV for the Studio Voice Selector UI.
    Returns {ok, audio_path, duration, engine_used, voice_id, language, text}.
    """
    cfg = _load_env_config(config)
    norm_lang = _normalize_language_id(language)
    sample_text = _clean_tts_text(text) or _PREVIEW_SAMPLES.get(norm_lang, _PREVIEW_SAMPLES["hinglish"])
    available_voices = _list_say_voices()

    with tempfile.TemporaryDirectory(prefix="voice_preview_") as tmp_dir:
        dur, engine_used, resolved_voice = _synthesize_speech_wav(
            text=sample_text,
            out_wav=output_wav,
            language=norm_lang,
            voice_id=voice_id,
            voice_gender=voice_gender,
            vibe=vibe,
            tmp_dir=tmp_dir,
            cfg=cfg,
            available_voices=available_voices,
        )

    if dur <= 0 or not os.path.exists(output_wav):
        return {
            "ok": False,
            "audio_path": None,
            "duration": 0.0,
            "engine_used": engine_used,
            "voice_id": resolved_voice,
            "language": norm_lang,
            "text": sample_text,
            "error": "No TTS engine succeeded.",
        }

    return {
        "ok": True,
        "audio_path": os.path.abspath(output_wav),
        "duration": round(dur, 3),
        "engine_used": engine_used,
        "voice_id": resolved_voice,
        "language": norm_lang,
        "text": sample_text,
    }


def synthesize_tts(
    text: str,
    language: str = "hinglish",
    voice_id: Optional[str] = None,
    work_dir: str = ".",
    config: Optional[Dict[str, Any]] = None,
    voice_gender: Optional[str] = None,
    vibe: str = "energetic",
    output_wav: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Public TTS synthesis helper using the 4-tier cascade (FreeLLMAPI -> edge-tts ->
    warm-EQ macOS `say` -> silence fallback). Returns {ok, audio_path, duration, engine_used, voice_id, language}.
    """
    os.makedirs(work_dir, exist_ok=True)
    target_wav = output_wav or os.path.join(work_dir, f"tts_{abs(hash(text)) % 1000000:06d}.wav")
    return synthesize_voice_preview(
        text=text,
        language=language,
        voice_id=voice_id,
        output_wav=target_wav,
        config=config,
        voice_gender=voice_gender,
        vibe=vibe,
    )


def _extract_clip_audio_wav(
    clip_path: str,
    source_start: float,
    source_end: float,
    out_wav: str,
    audio_stream_idx: int,
    enhance_voice: bool = True,
) -> float:
    """Extracts [source_start, source_end] from a decodable audio stream to 48kHz stereo WAV with optional studio voice polish."""
    os.makedirs(os.path.dirname(os.path.abspath(out_wav)), exist_ok=True)
    start = max(0.0, float(source_start))
    end = max(start + 0.1, float(source_end))

    dur_slice = max(0.05, end - start)
    fade_d = min(0.018, dur_slice * 0.2)
    fade_out_st = max(0.0, dur_slice - fade_d)
    fade_chain = f",afade=t=in:st=0:d={fade_d:.4f},afade=t=out:st={fade_out_st:.4f}:d={fade_d:.4f}"

    if enhance_voice:
        af_chain = (
            f"atrim=start={start:.6f}:end={end:.6f},asetpts=PTS-STARTPTS,"
            "highpass=f=85,afftdn=nf=-22,"
            "equalizer=f=210:width_type=o:width=2:g=2.6,"
            "equalizer=f=3400:width_type=o:width=2:g=2.4,"
            "equalizer=f=7500:width_type=h:width=2000:g=-1.5,"
            "acompressor=threshold=0.09:ratio=3.5:attack=6:release=60"
            f"{fade_chain}"
        )
    else:
        af_chain = f"atrim=start={start:.6f}:end={end:.6f},asetpts=PTS-STARTPTS,highpass=f=75{fade_chain}"

    cmd = [
        FFMPEG_BIN,
        "-y",
        "-i",
        clip_path,
        "-map",
        f"0:{audio_stream_idx}",
        "-af",
        af_chain,
        "-ar",
        "48000",
        "-ac",
        "2",
        "-c:a",
        "pcm_s16le",
        out_wav,
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=60)
    return get_media_info(out_wav)["duration"]


def _detect_wav_speech_window(wav_path: str) -> Optional[Tuple[float, float]]:
    """Scans a PCM16 WAV file to locate actual active speech [start, end] in seconds."""
    if not wav_path or not os.path.exists(wav_path):
        return None
    try:
        with wave.open(wav_path, "rb") as wf:
            n_channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            framerate = wf.getframerate()
            n_frames = wf.getnframes()
            if sampwidth != 2 or framerate <= 0 or n_frames <= 0:
                return None

            chunk_frames = max(1, int(framerate * 0.02))
            energies: List[float] = []
            while True:
                raw = wf.readframes(chunk_frames)
                if not raw:
                    break
                count = len(raw) // 2
                samples = struct.unpack(f"<{count}h", raw)
                if n_channels > 1:
                    samples = samples[::n_channels]
                if not samples:
                    continue
                rms = math.sqrt(sum(s * s for s in samples) / len(samples)) / 32768.0
                energies.append(rms)

            if not energies:
                return None
            peak = max(energies)
            if peak <= 0.002:
                return None
            thresh = max(0.008, peak * 0.08)
            active_indices = [idx for idx, e in enumerate(energies) if e >= thresh]
            if not active_indices:
                return None

            total_dur = n_frames / float(framerate)
            start_s = max(0.0, active_indices[0] * 0.02 - 0.02)
            end_s = min(total_dur, (active_indices[-1] + 1) * 0.02 + 0.04)
            if end_s <= start_s + 0.05:
                return None
            return start_s, end_s
    except Exception:
        return None


def _whisper_word_timestamps(
    wav_path: str,
    scene_start: float,
    scene_duration: float,
    scene_id: Any,
    backend: Optional[str],
) -> Optional[List[Dict[str, Any]]]:
    """Attempts real word-level ASR timestamps if faster-whisper or whisper is installed."""
    if not backend or not wav_path or not os.path.exists(wav_path):
        return None
    words_out: List[Dict[str, Any]] = []
    try:
        if backend == "faster-whisper":
            from faster_whisper import WhisperModel  # type: ignore

            model = WhisperModel("base", device="cpu", compute_type="int8")
            segments, _ = model.transcribe(wav_path, word_timestamps=True)
            for seg in segments:
                for w in getattr(seg, "words", []) or []:
                    token = (w.word or "").strip()
                    if not token:
                        continue
                    ws = max(0.0, min(scene_duration, float(w.start)))
                    we = max(ws + 0.04, min(scene_duration, float(w.end)))
                    words_out.append({
                        "word": token,
                        "start": round(scene_start + ws, 3),
                        "end": round(scene_start + we, 3),
                        "scene_id": scene_id,
                    })
        elif backend == "openai-whisper":
            import whisper  # type: ignore

            model = whisper.load_model("base")
            result = model.transcribe(wav_path, word_timestamps=True)
            for seg in result.get("segments", []):
                for w in seg.get("words", []):
                    token = str(w.get("word", "")).strip()
                    if not token:
                        continue
                    ws = max(0.0, min(scene_duration, float(w.get("start", 0.0))))
                    we = max(ws + 0.04, min(scene_duration, float(w.get("end", ws + 0.1))))
                    words_out.append({
                        "word": token,
                        "start": round(scene_start + ws, 3),
                        "end": round(scene_start + we, 3),
                        "scene_id": scene_id,
                    })
        elif backend == "freellm-whisper":
            from asr_engine import transcribe_with_whisper  # type: ignore
            asr = transcribe_with_whisper(wav_path)
            if asr.get("ok") and asr.get("words"):
                for w in asr["words"]:
                    token = str(w.get("word") or "").strip()
                    if not token:
                        continue
                    ws = max(0.0, min(scene_duration, float(w.get("start") or 0.0)))
                    we = max(ws + 0.04, min(scene_duration, float(w.get("end") or (ws + 0.1))))
                    words_out.append({
                        "word": token,
                        "start": round(scene_start + ws, 3),
                        "end": round(scene_start + we, 3),
                        "scene_id": scene_id,
                    })
    except Exception:
        return None
    return words_out or None


def _extract_word_timestamps(
    text: str,
    wav_path: Optional[str],
    scene_start: float,
    scene_duration: float,
    scene_id: Any,
    whisper_backend: Optional[str],
    keyword_highlight: str = "",
) -> List[Dict[str, Any]]:
    """
    Extracts word timestamps via Whisper when available, otherwise distributes
    weights synced directly to the WAV speech envelope.
    """
    clean = (text or "").strip()
    if not clean:
        return []

    kw_tokens = {
        re.sub(r"[^\w\u0900-\u097F]", "", t).lower()
        for t in (keyword_highlight or "").split()
        if t.strip()
    }
    kw_tokens.discard("")

    def _tag_highlight(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if not kw_tokens:
            return items
        for item in items:
            norm_w = re.sub(r"[^\w\u0900-\u097F]", "", item.get("word", "")).lower()
            if norm_w and norm_w in kw_tokens:
                item["highlight"] = True
        return items

    tokens = [t for t in clean.split() if t.strip()]
    if whisper_backend and wav_path and (not tokens or whisper_backend != "freellm-whisper"):
        asr_words = _whisper_word_timestamps(wav_path, scene_start, scene_duration, scene_id, whisper_backend)
        if asr_words:
            return _tag_highlight(asr_words)

    if not tokens:
        return []

    window = _detect_wav_speech_window(wav_path) if wav_path else None
    if window is not None:
        win_start, win_end = window
        win_end = min(scene_duration, max(win_start + 0.15, win_end))
    else:
        win_start = min(0.08, scene_duration * 0.05)
        win_end = max(win_start + 0.15, scene_duration - min(0.18, scene_duration * 0.08))

    total_span = max(0.15, win_end - win_start)

    weights: List[float] = []
    pause_extras: List[float] = []
    for tok in tokens:
        alpha_len = len(re.sub(r"[^\w\u0900-\u097F]", "", tok))
        w = max(2.2, alpha_len + 1.4)
        p = 0.0
        if tok.endswith((",", ";", ":")):
            p = 1.6
        elif tok.endswith((".", "!", "?", "।")):
            p = 2.6
        weights.append(w)
        pause_extras.append(p)

    weight_sum = sum(weights) + sum(pause_extras)
    cursor = win_start
    result: List[Dict[str, Any]] = []

    for idx, tok in enumerate(tokens):
        word_dur = total_span * (weights[idx] / weight_sum)
        pause_dur = total_span * (pause_extras[idx] / weight_sum)
        w_start = cursor
        w_end = min(win_end, w_start + max(0.05, word_dur))
        if idx == len(tokens) - 1:
            w_end = win_end
        result.append({
            "word": tok,
            "start": round(scene_start + w_start, 3),
            "end": round(scene_start + max(w_start + 0.04, w_end), 3),
            "scene_id": scene_id,
        })
        cursor = min(win_end, w_end + pause_dur)

    return _tag_highlight(result)


def _build_stock_query(scene: Dict[str, Any], brief: Dict[str, Any]) -> str:
    explicit = str(scene.get("search_query") or "").strip()
    if explicit:
        return explicit

    raw_text = " ".join([
        str(scene.get("on_screen_text") or ""),
        str(scene.get("keyword_highlight") or ""),
        str(brief.get("topic") or ""),
        str(scene.get("voiceover_text") or ""),
    ])
    words = [
        w.lower()
        for w in re.findall(r"[A-Za-z]{3,}", raw_text)
        if w.lower() not in _STOPWORDS
    ]
    deduped: List[str] = []
    for w in words:
        if w not in deduped:
            deduped.append(w)
        if len(deduped) >= 3:
            break
    return " ".join(deduped) if deduped else "creator studio technology"


def _is_clean_video_segment(video_path: str) -> bool:
    """Inspect sampled frames with FFmpeg blackframe + signalstats to reject black slates or flat logo/subscribe cards."""
    if not video_path or not os.path.exists(video_path):
        return False
    cmd = [
        FFMPEG_BIN,
        "-v", "info",
        "-t", "5",
        "-i", video_path,
        "-vf", "fps=1.5,blackframe=amount=55:threshold=32,signalstats,metadata=mode=print",
        "-f", "null",
        "-",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=14)
    except Exception:
        return True

    stderr = res.stderr or ""
    yavg_vals = [float(m.group(1)) for m in re.finditer(r"lavfi\.signalstats\.YAVG=([0-9.]+)", stderr)]
    ylow_vals = [float(m.group(1)) for m in re.finditer(r"lavfi\.signalstats\.YLOW=([0-9.]+)", stderr)]
    yhigh_vals = [float(m.group(1)) for m in re.finditer(r"lavfi\.signalstats\.YHIGH=([0-9.]+)", stderr)]
    sat_vals = [float(m.group(1)) for m in re.finditer(r"lavfi\.signalstats\.SATAVG=([0-9.]+)", stderr)]
    sath_vals = [float(m.group(1)) for m in re.finditer(r"lavfi\.signalstats\.SATHIGH=([0-9.]+)", stderr)]
    black_hits = len(re.findall(r"\[Parsed_blackframe_", stderr))

    if not yavg_vals:
        return black_hits == 0

    n_frames = len(yavg_vals)
    if (black_hits / float(n_frames)) > 0.45:
        return False

    mean_y = sum(yavg_vals) / float(n_frames)
    if mean_y < 24.0 or mean_y > 240.0:
        return False

    if sat_vals:
        mean_sat = sum(sat_vals) / float(len(sat_vals))
        mean_sath = (sum(sath_vals) / float(len(sath_vals))) if sath_vals else mean_sat * 2.0
        # Reject bright/dark desaturated title/subscribe slates (near-zero color + blown/crushed background)
        if mean_sat < 4.5 and mean_sath <= 12.0 and (mean_y > 175.0 or mean_y < 55.0):
            return False

    if len(ylow_vals) == n_frames and len(yhigh_vals) == n_frames and len(sat_vals) == n_frames:
        flat_mono = sum(
            1
            for yl, yh, st in zip(ylow_vals, yhigh_vals, sat_vals)
            if (yh - yl) < 22.0 and st < 5.5
        )
        if (flat_mono / float(n_frames)) > 0.50:
            return False

    return True


def _conform_stock_clip(
    raw_mp4: str,
    out_mp4: str,
    duration: float,
    width: int,
    height: int,
    fps: int,
    check_slate: bool = True,
) -> bool:
    """Ensures downloaded stock clip covers exact duration, valid dimensions, clean non-slate frames, cinema grade, and yuv420p."""
    info = get_media_info(raw_mp4)
    if not info["has_video"] or info["duration"] <= 0.3 or info["width"] < 320 or info["height"] < 320:
        return False
    if check_slate and not _is_clean_video_segment(raw_mp4):
        return False

    dur = max(0.5, float(duration))
    cmd = [
        FFMPEG_BIN,
        "-y",
        "-threads",
        FFMPEG_THREADS,
        "-filter_threads",
        "1",
        "-stream_loop",
        "-1",
        "-i",
        raw_mp4,
        "-t",
        f"{dur:.3f}",
        "-vf",
        (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},fps={fps},"
            f"eq=contrast=1.05:saturation=1.08:brightness=-0.02,format=yuv420p"
        ),
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-threads",
        FFMPEG_THREADS,
        "-crf",
        "19",
        "-an",
        "-movflags",
        "+faststart",
        out_mp4,
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=60)
        return os.path.exists(out_mp4) and get_media_info(out_mp4)["has_video"]
    except Exception:
        return False


def _animate_still_to_mp4(
    img_path: str,
    out_mp4: str,
    duration: float,
    width: int,
    height: int,
    fps: int,
    crop_bottom_pct: float = 0.0,
    scene_idx: int = 0,
) -> bool:
    """Turn a high-res photo/AI image into a smooth eased 3D Ken Burns parallax zoom + subtle 35mm film crispness MP4 clip."""
    if not os.path.exists(img_path) or os.path.getsize(img_path) < 128:
        return False
    dur = max(0.5, float(duration))
    frames = max(15, int(round(dur * fps)))
    den = max(frames - 1, 1)
    crop_filter = f"crop=iw:ih*{1.0 - crop_bottom_pct:.3f}:0:0," if crop_bottom_pct > 0.0 else ""
    ease = f"((on/{den})*(on/{den})*(3-2*(on/{den})))"
    zoom_in = (scene_idx % 2 == 0)
    z_expr = f"1.00+0.13*{ease}" if zoom_in else f"1.13-0.12*{ease}"
    pan_dirs = [(1, 1), (-1, 1), (1, -1), (-1, -1)]
    px, py = pan_dirs[scene_idx % len(pan_dirs)]
    x_expr = f"max(0,min(iw-iw/zoom,iw/2-(iw/zoom/2)+({px})*(iw-iw/zoom)*0.32*((on/{den})-0.5)))"
    y_expr = f"max(0,min(ih-ih/zoom,ih/2-(ih/zoom/2)+({py})*(ih-ih/zoom)*0.22*((on/{den})-0.5)))"
    low_mem = sys.platform.startswith("linux") or bool(os.environ.get("LOW_MEM_FFMPEG"))
    scale_factor = 1.35 if low_mem else 2.0
    sw = max(width + 4, int(round(width * scale_factor)) & ~1)
    sh = max(height + 4, int(round(height * scale_factor)) & ~1)
    grain_part = "" if low_mem else ",noise=alls=2.5:allf=t"
    vf = (
        f"{crop_filter}"
        f"scale={sw}:{sh}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={sw}:{sh},"
        f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':"
        f"d={frames}:s={width}x{height}:fps={fps},"
        f"unsharp=5:5:0.85:5:5:0.0,"
        f"eq=contrast=1.06:saturation=1.08{grain_part},format=yuv420p"
    )
    cmd = [
        FFMPEG_BIN, "-y", "-threads", FFMPEG_THREADS, "-filter_threads", "1", "-i", img_path,
        "-vf", vf,
        "-t", f"{dur:.3f}",
        "-c:v", "libx264", "-preset", "veryfast", "-threads", FFMPEG_THREADS, "-crf", "19", "-pix_fmt", "yuv420p", "-an",
        out_mp4,
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=45)
        return os.path.exists(out_mp4) and get_media_info(out_mp4)["has_video"]
    except Exception:
        return False


_WATERMARK_RE = re.compile(
    r"(shutterstock|istock|getty|alamy|depositphotos|123rf|adobe\s*stock|dreamstime|"
    r"pond5|vecteezy|canva|envato|watermark|greenscreen|green\s*screen|stockphoto|"
    r"countdown|timer|subscribe|template|overlay|black\s*screen|film\s*leader|"
    r"no\s*signal|tv\s*glitch|glitch\s*effect|static\s*screen|intro|outro|channel|"
    r"flyer|poster|banner|brochure|cursos|infographic|diagram|powerpoint|"
    r"slide\s*deck|screenshot|meme|clipart|vector|illustration|cartoon|anime|"
    r"3d\s*render|typography|text\s*overlay|lower\s*third)",
    re.IGNORECASE,
)

_OFF_TOPIC_BROLL_RE = re.compile(
    r"\b(corona|coronavirus|covid|covid-?19|pandemic|vaccine|vaccination|lockdown|"
    r"quarantine|face\s*mask|medical\s*mask|surgical\s*mask|mask|n95|sanitizer|"
    r"hospital|bleeding|emergency|tablets|capsule|syrup|side\s*effect|usp|"
    r"embolized|uterus|haemorrhoids|hemorrhoids|piles|surgery|surgical|autopsy|"
    r"cadaver|tumor|cancer|clinic|pharma|pharmacy|"
    r"gameplay|walkthrough|playthrough|twitch|livestream|live\s*stream|"
    r"plusprogram|podcast|episode|official\s*music\s*video|lyric\s*video|lyrics|"
    r"karaoke|unboxing|minecraft|fortnite|valorant|gta|pubg|bgmi|roblox|fifa|"
    r"call\s*of\s*duty|league\s*of\s*legends|dota|csgo|counter\s*strike|"
    r"16scale|action\s*figure|actionfigure|femaleactionfigure|doll|barbie|lego|"
    r"forestservice|fauna)\b",
    re.IGNORECASE,
)

_GENERIC_VISUAL_FILLER = _STOPWORDS | {
    "woman", "women", "man", "men", "person", "people", "girl", "boy", "human",
    "indian", "young", "adult", "client", "creator", "creators", "founder",
    "studio", "room", "home", "house", "office", "desk", "indoor", "outdoor",
    "morning", "night", "dark", "bright", "light", "lighting", "natural",
    "modern", "aesthetic", "cinematic", "dramatic", "closeup", "close", "shot",
    "scene", "video", "clip", "clips", "footage", "broll", "roll", "stock",
    "photorealistic", "realistic", "35mm", "depth", "field", "focus",
    "struggling", "explaining", "showing", "looking", "holding", "sitting",
    "standing", "talking", "speaking", "discussing", "discuss", "today",
    "case", "study", "issue", "issues", "problem", "problems", "result",
    "results", "proof", "value", "hook", "cta", "workshop", "session",
    "free", "real", "best", "good", "great", "simple", "easy", "fast",
}

_AMBIGUOUS_SINGLE_WORDS = {
    "postpartum", "pregnancy", "pregnant", "weight", "gain", "loss", "belly",
    "stress", "hair", "fall", "diet", "pain", "health", "care", "body",
    "skin", "sleep", "break",
}


def _extract_broll_tokens(query: str, topic: str = "") -> Tuple[List[str], List[str]]:
    """Split query + topic into specific domain anchor tokens and secondary context tokens."""
    anchors: List[str] = []
    secondary: List[str] = []
    for tok in re.findall(r"[A-Za-z0-9]{3,}", f"{query} {topic}".lower()):
        if tok in _STOPWORDS:
            continue
        if tok in _GENERIC_VISUAL_FILLER:
            if tok not in secondary:
                secondary.append(tok)
        elif tok not in anchors:
            anchors.append(tok)
    return anchors, secondary


def _token_in_words(tok: str, meta_words: List[str]) -> bool:
    """Whole-word or clean inflection match without truncating distinct words (e.g. pilat vs pilates)."""
    if tok in meta_words:
        return True
    base = re.sub(r"(ing|ed|s)$", "", tok) if len(tok) > 5 else tok
    if len(base) >= 4 and any(w == base or w.startswith(base) and abs(len(w) - len(base)) <= 4 for w in meta_words):
        # Prevent 'pilates' (base 'pilate') from matching 'pilat'
        return any(w == tok or w == base or w.startswith(tok) or (w.startswith(base) and len(w) >= len(base)) for w in meta_words)
    return any(w.startswith(tok) and abs(len(w) - len(tok)) <= 3 for w in meta_words)


def _score_broll_candidate(
    meta_blob: str,
    query: str,
    topic: str = "",
    title_only: str = "",
) -> Optional[int]:
    """
    Score a YouTube CC or Openverse candidate for topical relevance and quality.
    Returns None if rejected (watermarks, pandemic/gaming/medical/toy noise, or zero overlap).
    """
    if not meta_blob or _WATERMARK_RE.search(meta_blob):
        return None

    allowed_blob = f"{query} {topic}".lower()
    for match in _OFF_TOPIC_BROLL_RE.finditer(meta_blob):
        term = match.group(0).lower().strip()
        if term not in allowed_blob:
            return None

    meta_words = re.findall(r"[a-z0-9]+", meta_blob.lower())
    if not meta_words:
        return None

    # Reject cryptic numeric/code titles like "20251124-USDA-FNS-UNK-0001"
    title_check = title_only or meta_blob
    alpha_title_words = [w for w in re.findall(r"[A-Za-z]{3,}", title_check) if w.lower() not in {"img", "dsc", "unk", "usda", "fns"}]
    if len(alpha_title_words) < 2:
        return None

    anchors, secondary = _extract_broll_tokens(query, topic)
    matched_anchors = [t for t in anchors if _token_in_words(t, meta_words)]
    matched_secondary = [t for t in secondary if _token_in_words(t, meta_words)]

    if anchors:
        if not matched_anchors:
            return None
        # Single ambiguous/medical word match with no supporting context (e.g. "Ember postpartum 2022 MC")
        if len(anchors) >= 2 and len(matched_anchors) == 1 and matched_anchors[0] in _AMBIGUOUS_SINGLE_WORDS and not matched_secondary:
            return None
    elif secondary:
        if len(matched_secondary) < min(2, len(secondary)):
            return None

    return len(matched_anchors) * 4 + len(matched_secondary)


def _fetch_yt_cc_broll(
    query: str,
    width: int,
    height: int,
    duration: float,
    fps: int,
    out_mp4: str,
    tmp_dir: str,
    used_ids: set,
    topic: str = "",
) -> Optional[Dict[str, Any]]:
    """Fetch real Creative Commons HD B-roll footage via yt-dlp with relevance scoring & disk caching."""
    if not YTDLP_BIN:
        return None
    clean_q = re.sub(r"\s+", " ", str(query or "creator studio night")).strip()
    anchors, _ = _extract_broll_tokens(clean_q, topic)
    _, topic_sec = _extract_broll_tokens("", topic)
    topic_anchors, _ = _extract_broll_tokens(topic, "")

    search_queries: List[str] = []
    if clean_q:
        search_queries.append(clean_q)
    compact_parts = list(dict.fromkeys(topic_anchors[:2] + anchors[:3]))
    if compact_parts:
        compact_q = " ".join(compact_parts[:3])
        if compact_q.lower() != clean_q.lower():
            search_queries.append(compact_q)
    elif topic_sec and topic.strip():
        search_queries.append(topic.strip())

    scored_candidates: List[Tuple[int, Dict[str, Any]]] = []
    seen_vids: set = set()
    for sq in search_queries[:2]:
        search_url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(sq + ' b roll footage')}&sp=EgIwAQ%253D%253D"
        try:
            res = subprocess.run(
                [YTDLP_BIN, "--no-playlist", "--flat-playlist", "--dump-single-json", search_url],
                capture_output=True, text=True, timeout=12,
            )
            if res.returncode != 0 or not res.stdout.strip():
                continue
            entries = json.loads(res.stdout).get("entries") or []
        except Exception:
            continue

        for entry in entries[:12]:
            vid = str(entry.get("id") or "").strip()
            title = str(entry.get("title") or "")
            v_dur = float(entry.get("duration") or 0.0)
            if not vid or vid in used_ids or vid in seen_vids:
                continue
            if v_dur and (v_dur < 5.0 or v_dur > 2400.0):
                continue
            rel_score = _score_broll_candidate(title, query=clean_q, topic=topic, title_only=title)
            if rel_score is None:
                continue
            seen_vids.add(vid)
            dur_bonus = 2 if (0.0 < v_dur <= 600.0) else 0
            scored_candidates.append((rel_score + dur_bonus, entry))

        if scored_candidates:
            break

    scored_candidates.sort(key=lambda pair: pair[0], reverse=True)
    for _, entry in scored_candidates[:4]:
        vid = str(entry.get("id") or "").strip()
        title = str(entry.get("title") or "")
        v_dur = float(entry.get("duration") or 0.0)
        if v_dur > 60.0:
            clip_start = round(min(25.0, max(5.0, v_dur * 0.15)), 1)
        elif v_dur > 4.0:
            clip_start = round(min(2.0, max(0.0, v_dur * 0.15)), 1)
        else:
            clip_start = 0.0
        clip_end = round(clip_start + max(duration + 1.5, 8.0), 1)
        cached_raw = os.path.join(STOCK_CACHE_DIR, f"ytcc_{vid}.mp4")

        if not (os.path.exists(cached_raw) and get_media_info(cached_raw)["duration"] >= max(2.0, duration * 0.8)):
            try:
                dl_res = subprocess.run(
                    [
                        YTDLP_BIN, "--no-playlist",
                        "-f", "bv*[height<=1080][ext=mp4]/bv*[height<=1080]/best[height<=1080]",
                        "--download-sections", f"*{clip_start}-{clip_end}",
                        "-o", cached_raw,
                        f"https://www.youtube.com/watch?v={vid}",
                    ],
                    capture_output=True, text=True, timeout=18,
                )
                if dl_res.returncode != 0 or not os.path.exists(cached_raw):
                    continue
            except Exception:
                continue

        raw_info = get_media_info(cached_raw)
        if raw_info["width"] < 320 or raw_info["height"] < 320:
            continue

        chosen_raw = cached_raw
        if not _is_clean_video_segment(chosen_raw):
            if v_dur > 24.0:
                mid_start = round(max(clip_start + 6.0, v_dur * 0.35), 1)
                mid_end = round(mid_start + max(duration + 1.5, 8.0), 1)
                cached_mid = os.path.join(STOCK_CACHE_DIR, f"ytcc_{vid}_mid.mp4")
                if not (os.path.exists(cached_mid) and get_media_info(cached_mid)["duration"] >= max(2.0, duration * 0.8)):
                    try:
                        dl_mid = subprocess.run(
                            [
                                YTDLP_BIN, "--no-playlist",
                                "-f", "bv*[height<=1080][ext=mp4]/bv*[height<=1080]/best[height<=1080]",
                                "--download-sections", f"*{mid_start}-{mid_end}",
                                "-o", cached_mid,
                                f"https://www.youtube.com/watch?v={vid}",
                            ],
                            capture_output=True, text=True, timeout=18,
                        )
                        if dl_mid.returncode != 0 or not os.path.exists(cached_mid):
                            continue
                    except Exception:
                        continue
                mid_info = get_media_info(cached_mid)
                if mid_info["width"] < 320 or mid_info["height"] < 320 or not _is_clean_video_segment(cached_mid):
                    continue
                chosen_raw = cached_mid
            else:
                continue

        if _conform_stock_clip(chosen_raw, out_mp4, duration, width, height, fps, check_slate=False):
            used_ids.add(vid)
            return {
                "path": out_mp4,
                "license_meta": {
                    "source": "youtube_cc",
                    "url": f"https://www.youtube.com/watch?v={vid}",
                    "license": f"YouTube Creative Commons ({title[:48]})",
                    "recorded_at": _utc_now_iso(),
                },
            }
    return None


def _validate_decoded_image(img_path: str, min_side: int = 240) -> bool:
    """Verify an image file decodes cleanly with OpenCV and meets minimum resolution."""
    if not os.path.exists(img_path) or os.path.getsize(img_path) < 2048:
        return False
    try:
        import cv2
        img = cv2.imread(img_path)
        if img is None or img.size == 0:
            return False
        h, w = img.shape[:2]
        return min(h, w) >= min_side
    except Exception:
        return os.path.getsize(img_path) > 4096


def _fetch_entity_reference_clip(
    scene: Dict[str, Any],
    brief: Dict[str, Any],
    width: int,
    height: int,
    duration: float,
    fps: int,
    out_mp4: str,
    scene_idx: int = 0,
) -> Optional[Dict[str, Any]]:
    """Fetch real script-matched entity photography from scene reference_image or live Wikimedia Commons."""
    ref_urls: List[Tuple[str, str, str]] = []
    direct_img = str(scene.get("reference_image") or "").strip()
    entity_name = str(scene.get("reference_entity") or "").strip()
    query = str(scene.get("search_query") or scene.get("voiceover_text") or brief.get("topic") or "").strip()
    if direct_img.startswith("http"):
        ref_urls.append((direct_img, entity_name or query[:48], "Wikimedia / Wikipedia Live Reference"))

    if not ref_urls or entity_name:
        try:
            import live_research
            search_term = entity_name or " ".join(query.split()[:4])
            if search_term:
                hits = live_research.search_wikimedia_images(search_term, limit=3)
                for h in hits:
                    u = str(h.get("url") or "").strip()
                    if u.startswith("http") and u != direct_img:
                        ref_urls.append((u, str(h.get("title") or search_term), str(h.get("source") or "Wikimedia Commons")))
        except Exception:
            pass

    for img_url, title, src_label in ref_urls[:4]:
        digest = hashlib.sha1(img_url.encode("utf-8")).hexdigest()[:12]
        cached_img = os.path.join(STOCK_CACHE_DIR, f"ref_{digest}.jpg")
        if not _validate_decoded_image(cached_img, min_side=240):
            try:
                req = urllib.request.Request(
                    img_url,
                    headers={"User-Agent": "BrandPilotAI/1.0 (https://brandpilot-ai-gamma.vercel.app)"},
                )
                with urllib.request.urlopen(req, timeout=12) as resp:
                    ctype = str(resp.headers.get("Content-Type") or "").lower()
                    if "svg" in ctype or "html" in ctype:
                        continue
                    raw = resp.read()
                if len(raw) < 4096:
                    continue
                with open(cached_img, "wb") as f:
                    f.write(raw)
            except Exception:
                continue
        if not _validate_decoded_image(cached_img, min_side=240):
            try:
                os.remove(cached_img)
            except OSError:
                pass
            continue
        if _animate_still_to_mp4(cached_img, out_mp4, duration, width, height, fps, crop_bottom_pct=0.0, scene_idx=scene_idx):
            return {
                "path": out_mp4,
                "license_meta": {
                    "source": "script_entity_reference",
                    "url": img_url,
                    "entity": entity_name or title,
                    "license": f"Live script reference ({src_label})",
                    "recorded_at": _utc_now_iso(),
                },
            }
    return None


def _fetch_freellm_photoreal_clip(
    scene: Dict[str, Any],
    brief: Dict[str, Any],
    width: int,
    height: int,
    duration: float,
    fps: int,
    cfg: Dict[str, Any],
    out_mp4: str,
    tmp_dir: str,
    scene_idx: int = 0,
) -> Optional[Dict[str, Any]]:
    """Generate bespoke scene visual via FreeLLMAPI (if configured) or Pollinations Flux + Ken Burns MP4."""
    base_url = str(cfg.get("LLM_BASE_URL") or "").strip().rstrip("/")
    api_key = str(cfg.get("LLM_API_KEY") or "").strip()
    visual_mode = str(brief.get("visual_mode") or "auto").strip().lower()
    raw_prompt = str(scene.get("ai_prompt") or scene.get("search_query") or brief.get("topic") or "modern creator desk").strip()
    entity_hint = str(scene.get("reference_entity") or "").strip()
    if entity_hint and entity_hint.lower() not in raw_prompt.lower():
        raw_prompt = f"{entity_hint}, {raw_prompt}"

    if visual_mode == "animated_character":
        full_prompt = (
            f"Stylized 3D Pixar-grade animated creator character presenting {raw_prompt[:170]}, "
            "expressive lighting, crisp studio background, modern 2026 tech aesthetic, zero text, zero watermark"
        )
    else:
        full_prompt = (
            f"Photorealistic 35mm candid photograph, {raw_prompt[:180]}, "
            "modern 2026 lighting, shallow depth of field, sharp focus, zero text, zero watermark"
        )

    digest = hashlib.sha1(f"{visual_mode}:{width}x{height}:{full_prompt}".encode("utf-8")).hexdigest()[:12]
    cached_img = os.path.join(STOCK_CACHE_DIR, f"ai_{digest}.jpg")
    used_source = "pollinations_flux"
    used_url = "https://image.pollinations.ai"

    # 1) Optional local FreeLLMAPI proxy if reachable
    if not _validate_decoded_image(cached_img) and base_url and api_key and "localhost" not in base_url and "127.0.0.1" not in base_url:
        req = urllib.request.Request(
            f"{base_url}/images/generations",
            data=json.dumps({"prompt": full_prompt, "n": 1}).encode("utf-8"),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            b64 = (data.get("data") or [{}])[0].get("b64_json")
            if b64:
                with open(cached_img, "wb") as f:
                    f.write(base64.b64decode(b64))
                used_source = "freellm_photoreal"
                used_url = "local://freellm/images/generations"
        except Exception:
            pass

    # 2) Keyless Pollinations Flux fallback (fast, 2026-grounded AI visuals)
    if not _validate_decoded_image(cached_img):
        gen_w = 768 if height >= width else 1344
        gen_h = 1344 if height >= width else 768
        seed = 101 + int(scene_idx) * 37 + (int(digest[:4], 16) % 500)
        q_prompt = urllib.parse.quote(full_prompt[:240], safe="")
        pol_url = f"https://image.pollinations.ai/prompt/{q_prompt}?width={gen_w}&height={gen_h}&nologo=true&seed={seed}"
        used_url = pol_url
        for attempt in range(2):
            try:
                req = urllib.request.Request(
                    pol_url,
                    headers={"User-Agent": "BrandPilotAI/1.0"},
                )
                with urllib.request.urlopen(req, timeout=22) as resp:
                    ctype = str(resp.headers.get("Content-Type") or "").lower()
                    raw = resp.read()
                if ("image" in ctype or raw[:2] == b"\xff\xd8" or raw[:4] == b"\x89PNG") and len(raw) > 4096:
                    with open(cached_img, "wb") as f:
                        f.write(raw)
                    if _validate_decoded_image(cached_img):
                        break
            except Exception:
                if attempt == 0:
                    time.sleep(1.5)
                continue

    if not _validate_decoded_image(cached_img):
        try:
            if os.path.exists(cached_img):
                os.remove(cached_img)
        except OSError:
            pass
        return None

    crop_bottom = 0.04 if used_source == "pollinations_flux" else 0.09
    if _animate_still_to_mp4(cached_img, out_mp4, duration, width, height, fps, crop_bottom_pct=crop_bottom, scene_idx=scene_idx):
        return {
            "path": out_mp4,
            "license_meta": {
                "source": used_source,
                "url": used_url,
                "license": "AI-generated visual frame (Pollinations Flux / Ken Burns)" if used_source == "pollinations_flux" else "AI-generated photorealistic frame",
                "recorded_at": _utc_now_iso(),
            },
        }
    return None


def _fetch_openverse_photo_clip(
    query: str,
    width: int,
    height: int,
    duration: float,
    fps: int,
    out_mp4: str,
    tmp_dir: str,
    scene_idx: int = 0,
    used_ov_ids: Optional[set] = None,
    topic: str = "",
) -> Optional[Dict[str, Any]]:
    """Fetch watermark-free CC photography via Openverse CDN with strict relevance & aspect checks."""
    used = used_ov_ids if used_ov_ids is not None else set()
    clean_q = re.sub(r"\s+", " ", str(query or "")).strip()
    q_anchors, _ = _extract_broll_tokens(clean_q, "")
    t_anchors, _ = _extract_broll_tokens(topic, "")

    queries: List[str] = []
    if clean_q:
        queries.append(clean_q)
    # Topic + query anchor pair (e.g. "workout postpartum" or "pilates workout") avoids noisy single words
    merged_anchors = list(dict.fromkeys(t_anchors + q_anchors))
    if len(merged_anchors) >= 2:
        pair = f"{merged_anchors[0]} {merged_anchors[1]}"
        if pair.lower() != clean_q.lower():
            queries.append(pair)
    if len(q_anchors) >= 2:
        q_pair = f"{q_anchors[0]} {q_anchors[1]}"
        if q_pair.lower() not in [x.lower() for x in queries]:
            queries.append(q_pair)
    # Only allow 1-word fallback if it is a concrete, non-ambiguous visual anchor
    for tok in merged_anchors:
        if tok not in _AMBIGUOUS_SINGLE_WORDS and tok not in _GENERIC_VISUAL_FILLER:
            if tok.lower() not in [x.lower() for x in queries]:
                queries.append(tok)
            break
    if not queries:
        queries = ["modern minimalist studio aesthetic"]

    want_portrait = height > width
    for q in queries[:4]:
        params = urllib.parse.urlencode({"q": q, "category": "photograph", "page_size": 16})
        url = f"https://api.openverse.org/v1/images/?{params}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "BriefSeVideo/3.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                results = json.loads(resp.read().decode("utf-8")).get("results") or []
        except Exception:
            continue

        scored_items: List[Tuple[int, Dict[str, Any]]] = []
        for item in results:
            ov_id = str(item.get("id") or "")
            if not ov_id or ov_id in used:
                continue
            iw = int(item.get("width") or 0)
            ih = int(item.get("height") or 0)
            if iw < 480 or ih < 400:
                continue
            aspect = iw / float(max(ih, 1))
            if aspect < 0.42 or aspect > 2.4 or (want_portrait and aspect > 2.1):
                continue

            title = str(item.get("title") or "")
            tags_str = " ".join(str(tg.get("name") or "") for tg in (item.get("tags") or []) if isinstance(tg, dict))
            raw_url = str(item.get("url") or "")
            if raw_url.lower().split("?")[0].endswith((".svg", ".gif", ".ico")):
                continue

            meta_blob = f"{title} {tags_str} {raw_url}".strip()
            score = _score_broll_candidate(meta_blob, query=q, topic=topic, title_only=title)
            if score is None:
                continue
            # Prefer aspect ratios closer to target orientation
            orient_bonus = 2 if ((want_portrait and ih >= iw) or (not want_portrait and iw >= ih)) else 0
            scored_items.append((score + orient_bonus, item))

        scored_items.sort(key=lambda pair: pair[0], reverse=True)
        for _, item in scored_items[:5]:
            ov_id = str(item.get("id") or "")
            candidates = [item.get("url"), item.get("thumbnail")]
            for img_url in candidates:
                if not img_url or str(img_url).lower().split("?")[0].endswith((".svg", ".gif", ".ico")):
                    continue
                img_id = re.sub(r"[^a-zA-Z0-9_-]", "", ov_id)[:16]
                dl_path = os.path.join(tmp_dir, f"ov_{img_id}.jpg")
                try:
                    dl_req = urllib.request.Request(img_url, headers={"User-Agent": "BriefSeVideo/3.0"})
                    with urllib.request.urlopen(dl_req, timeout=8) as r, open(dl_path, "wb") as f:
                        shutil.copyfileobj(r, f)
                    if os.path.getsize(dl_path) < 4096:
                        continue
                    img_info = get_media_info(dl_path)
                    if not img_info["has_video"] or img_info["width"] < 480 or img_info["height"] < 400:
                        continue
                    dl_aspect = img_info["width"] / float(max(img_info["height"], 1))
                    if dl_aspect < 0.42 or dl_aspect > 2.4 or (want_portrait and dl_aspect > 2.1):
                        continue
                    if _animate_still_to_mp4(dl_path, out_mp4, duration, width, height, fps, crop_bottom_pct=0.0, scene_idx=scene_idx):
                        used.add(ov_id)
                        return {
                            "path": out_mp4,
                            "license_meta": {
                                "source": "openverse_cc",
                                "url": item.get("foreign_landing_url") or img_url,
                                "license": f"Creative Commons ({item.get('license', 'cc-by')})",
                                "recorded_at": _utc_now_iso(),
                            },
                        }
                except Exception:
                    continue
    return None


def _fetch_pexels_video(
    query: str,
    width: int,
    height: int,
    duration: float,
    fps: int,
    api_key: str,
    out_mp4: str,
    tmp_dir: str,
) -> Optional[Dict[str, Any]]:
    orientation = "portrait" if height >= width else "landscape"
    params = urllib.parse.urlencode({
        "query": query,
        "orientation": orientation,
        "per_page": 5,
    })
    url = f"https://api.pexels.com/videos/search?{params}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": api_key,
            "User-Agent": "AI-Director-Studio/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None

    videos = payload.get("videos") or []
    for video in videos:
        files = sorted(
            video.get("video_files") or [],
            key=lambda f: abs((f.get("width") or 0) - width) + abs((f.get("height") or 0) - height),
        )
        for vf in files:
            link = vf.get("link")
            if not link:
                continue
            raw_dl = os.path.join(tmp_dir, f"pexels_dl_{video.get('id', 'clip')}.mp4")
            try:
                dl_req = urllib.request.Request(link, headers={"User-Agent": "AI-Director-Studio/1.0"})
                with urllib.request.urlopen(dl_req, timeout=15) as dl_resp, open(raw_dl, "wb") as out_f:
                    shutil.copyfileobj(dl_resp, out_f)
                if _conform_stock_clip(raw_dl, out_mp4, duration, width, height, fps):
                    return {
                        "path": out_mp4,
                        "license_meta": {
                            "source": "pexels",
                            "url": video.get("url") or link,
                            "license": "Pexels License (Free for commercial and personal use)",
                            "recorded_at": _utc_now_iso(),
                        },
                    }
            except Exception:
                continue
    return None


def _fetch_pixabay_video(
    query: str,
    width: int,
    height: int,
    duration: float,
    fps: int,
    api_key: str,
    out_mp4: str,
    tmp_dir: str,
) -> Optional[Dict[str, Any]]:
    params = urllib.parse.urlencode({
        "key": api_key,
        "q": query,
        "per_page": 5,
        "safesearch": "true",
    })
    url = f"https://pixabay.com/api/videos/?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": "AI-Director-Studio/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None

    for hit in payload.get("hits") or []:
        videos = hit.get("videos") or {}
        candidate = videos.get("large") or videos.get("medium") or videos.get("small")
        link = candidate.get("url") if isinstance(candidate, dict) else None
        if not link:
            continue
        raw_dl = os.path.join(tmp_dir, f"pixabay_dl_{hit.get('id', 'clip')}.mp4")
        try:
            dl_req = urllib.request.Request(link, headers={"User-Agent": "AI-Director-Studio/1.0"})
            with urllib.request.urlopen(dl_req, timeout=15) as dl_resp, open(raw_dl, "wb") as out_f:
                shutil.copyfileobj(dl_resp, out_f)
            if _conform_stock_clip(raw_dl, out_mp4, duration, width, height, fps):
                return {
                    "path": out_mp4,
                    "license_meta": {
                        "source": "pixabay",
                        "url": hit.get("pageURL") or link,
                        "license": "Pixabay Content License",
                        "recorded_at": _utc_now_iso(),
                    },
                }
        except Exception:
            continue
    return None


def _resolve_scene_voiceover(
    scene: Dict[str, Any],
    idx: int,
    timeline: Dict[str, Any],
    audio_dir: str,
    tmp_dir: str,
    cfg: Dict[str, Any],
    available_voices: set,
) -> Optional[str]:
    """
    Resolves voiceover WAV for a scene using the 4-tier neural TTS cascade
    (or raw clip extraction), updating scene['duration'] so audio and video sync cleanly.
    """
    scene_id = scene.get("id", idx + 1)
    asset_type = str(scene.get("asset_type") or "stock_video").strip().lower()
    raw_footage = _resolve_repo_path(timeline.get("raw_footage"))
    clip_path = _resolve_repo_path(scene.get("clip"))
    if asset_type == "user_clip" and not clip_path and not scene.get("image") and raw_footage:
        clip_path = raw_footage
        scene["clip"] = clip_path

    # Reuse pre-existing valid voiceover audio if provided
    existing_vo = _resolve_repo_path(scene.get("voiceover_audio"))
    if existing_vo:
        scene["voiceover_audio"] = existing_vo
        vo_dur = get_media_info(existing_vo)["duration"]
        if vo_dur > 0:
            scene["duration"] = round(max(float(scene.get("duration") or 0.0), vo_dur + 0.12), 3)
        return None

    # Check if scene derives audio from raw user footage (or raw A-roll voice underneath B-roll cutaway!)
    enhance_voice = bool((timeline.get("render_options") or {}).get("enhance_voice", True))
    brief = timeline.get("brief") if isinstance(timeline.get("brief"), dict) else {}
    preserve_original = bool(scene.get("preserve_original_audio")) or (
        str(timeline.get("workflow_mode") or "") == "raw_broll"
        and bool(raw_footage)
        and not bool(brief.get("rewrite_script", False))
    )
    audio_from_raw = bool(scene.get("audio_from_raw")) or (preserve_original and bool(raw_footage) and asset_type != "motion_card")
    if audio_from_raw and raw_footage:
        source_start = float(scene.get("raw_audio_start") if scene.get("raw_audio_start") is not None else (scene.get("source_start") or 0.0))
        default_end = source_start + float(scene.get("duration") or 3.0)
        source_end = float(scene.get("raw_audio_end") if scene.get("raw_audio_end") is not None else default_end)
        footage_candidate = raw_footage
    else:
        source_start = float(scene.get("source_start") or 0.0)
        source_end = float(scene.get("source_end") or 0.0)
        footage_candidate = clip_path if asset_type == "user_clip" else (
            clip_path if (clip_path and raw_footage and clip_path == raw_footage and source_end > source_start) else (
                raw_footage if (asset_type == "motion_card" and raw_footage and source_end > source_start) else None
            )
        )

    if footage_candidate:
        audio_idx = get_audio_stream_index(footage_candidate)
        if audio_idx is not None:
            media_dur = get_media_info(footage_candidate)["duration"]
            if source_end <= source_start:
                source_start = max(0.0, source_start)
                target_len = float(scene.get("duration") or 3.0)
                source_end = min(media_dur, source_start + target_len) if media_dur > 0 else (source_start + target_len)
                if not audio_from_raw:
                    scene["source_start"] = round(source_start, 3)
                    scene["source_end"] = round(source_end, 3)

            if source_end > source_start + 0.05:
                vo_wav = os.path.join(audio_dir, f"scene_{scene_id:02d}_vo.wav") if isinstance(scene_id, int) else os.path.join(audio_dir, f"scene_{idx+1:02d}_vo.wav")
                extracted_dur = _extract_clip_audio_wav(
                    footage_candidate, source_start, source_end, vo_wav, audio_idx, enhance_voice=enhance_voice
                )
                scene["voiceover_audio"] = vo_wav
                if extracted_dur > 0:
                    scene["duration"] = round(extracted_dur, 3)
                return "raw_clip_audio_enhanced" if enhance_voice else "raw_clip_audio"

    # Never synthesize replacement AI speech over original raw footage unless user explicitly turned on rewrite_script!
    if preserve_original:
        scene["voiceover_audio"] = None
        return None

    # Otherwise generate neural TTS voiceover if voiceover_text is present
    vo_text = str(scene.get("voiceover_text") or "").strip()
    if vo_text:
        brief = timeline.get("brief") or {}
        vo_wav = os.path.join(audio_dir, f"scene_{scene_id:02d}_vo.wav") if isinstance(scene_id, int) else os.path.join(audio_dir, f"scene_{idx+1:02d}_vo.wav")
        vo_dur, engine_used, resolved_voice = _synthesize_speech_wav(
            text=vo_text,
            out_wav=vo_wav,
            language=str(brief.get("language") or "hinglish"),
            voice_id=brief.get("voice_id"),
            voice_gender=brief.get("voice_gender"),
            vibe=str(brief.get("vibe") or "energetic"),
            tmp_dir=tmp_dir,
            cfg=cfg,
            available_voices=available_voices,
            beat_role=str(scene.get("beat_role") or "value"),
        )
        if vo_dur > 0 and os.path.exists(vo_wav):
            is_hook = str(scene.get("beat_role") or "").strip().lower() == "hook"
            breathing_pad = 0.22 if is_hook else 0.24
            # Enforce QA rule: hook beat must stay <= 3.0s
            if is_hook and vo_dur + breathing_pad > 3.0:
                target_vo = 2.74
                tempo = min(1.38, max(1.02, vo_dur / target_vo))
                sped_wav = os.path.join(tmp_dir, f"sped_{os.path.basename(vo_wav)}")
                subprocess.run(
                    [
                        FFMPEG_BIN, "-y", "-i", vo_wav,
                        "-af", f"atempo={tempo:.4f}",
                        "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
                        sped_wav,
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                shutil.move(sped_wav, vo_wav)
                vo_dur = get_media_info(vo_wav)["duration"]

            scene["voiceover_audio"] = vo_wav
            min_scene = 1.1 if is_hook else 1.4
            raw_dur = max(min_scene, vo_dur + breathing_pad)
            ref = timeline.get("reference") if isinstance(timeline.get("reference"), dict) else {}
            beat_sync_active = bool(ref.get("beat_sync")) and (
                bool(ref.get("beat_times")) or float(ref.get("bpm") or 0.0) > 0.0
            )
            cur_dur = float(scene.get("duration") or 0.0)
            if beat_sync_active and cur_dur >= raw_dur and (cur_dur - raw_dur) <= 1.35:
                final_dur = cur_dur
            else:
                final_dur = raw_dur
            scene["duration"] = round(min(3.0, final_dur) if is_hook else final_dur, 3)
            return f"{engine_used}:{resolved_voice}"

    scene["voiceover_audio"] = None
    return None


def _build_music_license_meta(
    existing: Optional[Dict[str, Any]],
    source: str,
    url: str,
    license_text: str,
) -> Dict[str, Any]:
    """
    Returns license_meta for the resolved music track, replacing any stale
    metadata left behind when the user switches tracks.
    """
    meta = dict(existing) if isinstance(existing, dict) else {}
    cur_source = str(meta.get("source") or "").strip()
    cur_url = str(meta.get("url") or "").strip()
    expected_basename = os.path.basename(url) if url and url != "local://none" else ""

    is_stale = (
        _is_placeholder(cur_source)
        or _is_placeholder(meta.get("license"))
        or _is_placeholder(meta.get("recorded_at"))
        or not cur_url
        or (source == "none" and cur_source != "none")
        or (source != "none" and cur_source == "none")
        or (expected_basename and not cur_url.endswith(expected_basename))
    )
    if is_stale:
        return {
            "source": source,
            "url": url,
            "license": license_text,
            "recorded_at": _utc_now_iso(),
        }
    return meta


def _resolve_music_entry(timeline: Dict[str, Any]) -> Dict[str, Any]:
    music = timeline.get("music")
    if not isinstance(music, dict):
        music = {}
        timeline["music"] = music

    reference = timeline.get("reference") if isinstance(timeline.get("reference"), dict) else {}
    ref_mode = str(reference.get("mode") or "none").strip().lower()
    ref_audio = _resolve_repo_path(reference.get("audio_path"))

    choice = str(music.get("choice") or "lofi").strip().lower()
    raw_vol = music.get("volume", 0.15)
    try:
        volume = float(raw_vol)
    except (TypeError, ValueError):
        volume = 0.15
    scenes = timeline.get("scenes") or []
    has_speech = any(
        bool(str(sc.get("voiceover_text") or "").strip()) or sc.get("asset_type") == "user_clip"
        for sc in scenes
    )
    if choice != "none" and has_speech:
        volume = round(max(0.05, min(0.25, volume)), 3)
    else:
        volume = round(max(0.0, min(0.35, volume)), 3)
    music["volume"] = volume

    if choice == "none":
        music["choice"] = "none"
        music["file"] = None
        music["license_meta"] = _build_music_license_meta(
            music.get("license_meta"),
            source="none",
            url="local://none",
            license_text="No music selected",
        )
        return music

    existing_file = _resolve_repo_path(music.get("file"))
    # If reference audio mode is active or music.choice is custom/reference, bind reference BGM
    if not existing_file and ref_audio and (
        ref_mode in ("bgm_only", "bgm_and_pacing") or choice in ("custom", "reference")
    ):
        existing_file = ref_audio

    # Drop stale bundled track path if music.choice was switched (e.g. lofi -> phonk)
    if existing_file and choice in MUSIC_TRACKS:
        bundled_target = os.path.abspath(MUSIC_TRACKS[choice])
        bundled_paths = {os.path.abspath(p) for p in MUSIC_TRACKS.values()}
        if os.path.abspath(existing_file) in bundled_paths and os.path.abspath(existing_file) != bundled_target:
            existing_file = None

    if existing_file:
        music["file"] = existing_file
        is_studio_lib = os.path.abspath(existing_file).startswith(os.path.abspath(MUSIC_DIR))
        is_ref_audio = bool(ref_audio and os.path.abspath(existing_file) == os.path.abspath(ref_audio))
        if is_studio_lib:
            src_label = "studio_music_library"
            url_label = f"local://assets/music/{os.path.basename(existing_file)}"
            lic_label = "Royalty-free studio bundled track (CC0)"
        elif is_ref_audio:
            ref_lic = reference.get("license_meta") if isinstance(reference.get("license_meta"), dict) else {}
            src_label = str(ref_lic.get("source") or "reference_audio")
            url_label = str(ref_lic.get("url") or f"file://{os.path.basename(existing_file)}")
            lic_label = str(ref_lic.get("license") or "User-provided reference media")
        else:
            src_label = "user_music"
            url_label = f"file://{os.path.basename(existing_file)}"
            lic_label = "User-provided audio"

        music["license_meta"] = _build_music_license_meta(
            music.get("license_meta"),
            source=src_label,
            url=url_label,
            license_text=lic_label,
        )
        return music

    bundled = MUSIC_TRACKS.get(choice) or MUSIC_TRACKS.get("lofi")
    if bundled and os.path.exists(bundled):
        music["choice"] = choice if choice in MUSIC_TRACKS else "lofi"
        music["file"] = bundled
        music["license_meta"] = _build_music_license_meta(
            music.get("license_meta"),
            source="studio_music_library",
            url=f"local://assets/music/{os.path.basename(bundled)}",
            license_text="Royalty-free studio bundled track (CC0)",
        )
    else:
        music["file"] = None
        music["license_meta"] = _build_music_license_meta(
            music.get("license_meta"),
            source="none",
            url="local://none",
            license_text="Music track unavailable",
        )
    return music


def resolve_scene_assets(
    timeline: Dict[str, Any],
    work_dir: str,
    config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Step 4 + Step 7 Prep:
    - Probes local capabilities (FreeLLMAPI TTS, edge-tts, macOS say, Whisper, Pexels/Pixabay)
    - Generates natural native-language TTS voiceover audio or extracts raw clip audio (skipping apple_apac)
    - Adjusts scene durations to match voiceover audio + breathing pad
    - Fetches stock video (Pexels/Pixabay) or generates theme-matched procedural MP4 clips
    - Records license_meta on every asset and music/reference track
    - Extracts synced word/phrase timestamps into timeline.captions.word_timestamps
    """
    cfg = _load_env_config(config)
    os.makedirs(work_dir, exist_ok=True)
    clips_dir = os.path.join(work_dir, "clips")
    audio_dir = os.path.join(work_dir, "audio")
    tmp_dir = os.path.join(work_dir, "tmp")
    os.makedirs(clips_dir, exist_ok=True)
    os.makedirs(audio_dir, exist_ok=True)
    os.makedirs(tmp_dir, exist_ok=True)

    available_voices = _list_say_voices()
    whisper_backend = _detect_whisper_backend()

    fmt = timeline.setdefault("format", {})
    width = int(fmt.get("width") or 1080)
    height = int(fmt.get("height") or 1920)
    fps = int(fmt.get("fps") or 30)
    fmt["width"] = width
    fmt["height"] = height
    fmt["fps"] = fps

    brief = timeline.setdefault("brief", {})
    vibe = str(brief.get("vibe") or "energetic")
    theme = str(brief.get("theme") or "").strip() or None

    pexels_key = str(cfg.get("PEXELS_API_KEY") or "").strip()
    pixabay_key = str(cfg.get("PIXABAY_API_KEY") or "").strip()

    scenes = timeline.get("scenes") or []
    all_word_timestamps: List[Dict[str, Any]] = []
    timeline_cursor = 0.0
    used_yt_ids: set = set()
    used_ov_ids: set = set()

    def _resolve_real_visual(sc: Dict[str, Any], s_idx: int, s_dur: float, out_path: str, prefer_ai: bool = True) -> Optional[Dict[str, Any]]:
        query = _build_stock_query(sc, brief)
        topic_str = str(brief.get("topic") or "").strip()
        visual_mode = str(brief.get("visual_mode") or "auto").strip().lower()
        has_entity_ref = bool(str(sc.get("reference_image") or "").strip().startswith("http") or str(sc.get("reference_entity") or "").strip())
        if visual_mode in ("ai_video", "animated_character"):
            prefer_ai = True
        elif visual_mode == "broll":
            prefer_ai = False
        res_vis = None
        # Optional open-source GPU servers (aileak.zip/free: Wan / Open-Sora / ComfyUI) if user configured URLs
        try:
            from asr_engine import generate_comfyui_image, generate_wan_or_opensora_video  # type: ignore
            if cfg.get("WAN_VIDEO_URL") or cfg.get("OPENSORA_URL"):
                wan_tmp = os.path.join(tmp_dir, f"wan_{s_idx}.mp4")
                if generate_wan_or_opensora_video(str(sc.get("ai_prompt") or query), wan_tmp, duration=s_dur, config=cfg):
                    if _conform_stock_clip(wan_tmp, out_path, s_dur, width, height, fps):
                        return {"path": out_path, "license_meta": {"source": "wan_opensora", "url": "local://wan-opensora", "license": "Local open video model", "recorded_at": _utc_now_iso()}}
            if cfg.get("COMFYUI_URL"):
                comfy_img = os.path.join(tmp_dir, f"comfy_{s_idx}.png")
                if generate_comfyui_image(str(sc.get("ai_prompt") or query), comfy_img, config=cfg):
                    if _animate_still_to_mp4(comfy_img, out_path, s_dur, width, height, fps, scene_idx=s_idx):
                        return {"path": out_path, "license_meta": {"source": "comfyui", "url": "local://comfyui", "license": "Local ComfyUI workflow", "recorded_at": _utc_now_iso()}}
        except Exception:
            pass
        if prefer_ai:
            res_vis = _fetch_freellm_photoreal_clip(
                scene=sc, brief=brief, width=width, height=height, duration=s_dur,
                fps=fps, cfg=cfg, out_mp4=out_path, tmp_dir=tmp_dir, scene_idx=s_idx,
            )
            if not res_vis and has_entity_ref:
                res_vis = _fetch_entity_reference_clip(
                    scene=sc, brief=brief, width=width, height=height, duration=s_dur,
                    fps=fps, out_mp4=out_path, scene_idx=s_idx,
                )
        else:
            if has_entity_ref:
                res_vis = _fetch_entity_reference_clip(
                    scene=sc, brief=brief, width=width, height=height, duration=s_dur,
                    fps=fps, out_mp4=out_path, scene_idx=s_idx,
                )
        if not res_vis and pexels_key:
            res_vis = _fetch_pexels_video(
                query=query, width=width, height=height, duration=s_dur, fps=fps,
                api_key=pexels_key, out_mp4=out_path, tmp_dir=tmp_dir,
            )
        if not res_vis and pixabay_key:
            res_vis = _fetch_pixabay_video(
                query=query, width=width, height=height, duration=s_dur, fps=fps,
                api_key=pixabay_key, out_mp4=out_path, tmp_dir=tmp_dir,
            )
        if not res_vis:
            res_vis = _fetch_yt_cc_broll(
                query=query, width=width, height=height, duration=s_dur, fps=fps,
                out_mp4=out_path, tmp_dir=tmp_dir, used_ids=used_yt_ids, topic=topic_str,
            )
        if not res_vis and not has_entity_ref:
            res_vis = _fetch_entity_reference_clip(
                scene=sc, brief=brief, width=width, height=height, duration=s_dur,
                fps=fps, out_mp4=out_path, scene_idx=s_idx,
            )
        if not res_vis:
            res_vis = _fetch_openverse_photo_clip(
                query=query, width=width, height=height, duration=s_dur, fps=fps,
                out_mp4=out_path, tmp_dir=tmp_dir, scene_idx=s_idx, used_ov_ids=used_ov_ids, topic=topic_str,
            )
        if not res_vis and not prefer_ai:
            res_vis = _fetch_freellm_photoreal_clip(
                scene=sc, brief=brief, width=width, height=height, duration=s_dur,
                fps=fps, cfg=cfg, out_mp4=out_path, tmp_dir=tmp_dir, scene_idx=s_idx,
            )
        return res_vis

    for idx, scene in enumerate(scenes):
        scene_id = scene.get("id", idx + 1)
        scene["id"] = scene_id
        asset_type = str(scene.get("asset_type") or "stock_video").strip().lower()
        scene["asset_type"] = asset_type
        scene["duration"] = round(max(0.5, float(scene.get("duration") or 3.0)), 3)

        # 1. Resolve voiceover audio first so scene duration reflects real speech duration
        voice_source = _resolve_scene_voiceover(
            scene=scene,
            idx=idx,
            timeline=timeline,
            audio_dir=audio_dir,
            tmp_dir=tmp_dir,
            cfg=cfg,
            available_voices=available_voices,
        )
        scene_dur = float(scene["duration"])

        # 2. Resolve visual clip & license_meta for every asset type
        _IMG_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif")

        def _prepare_explicit_media_ref(raw_ref: Optional[str], out_mp4_path: str) -> Optional[str]:
            if not raw_ref or not isinstance(raw_ref, str):
                return None
            r = raw_ref.strip()
            if r.startswith(("http://", "https://")):
                try:
                    import security_utils
                    safe_ok, _ = security_utils.is_safe_public_http_url(r)
                    if not safe_ok:
                        return None
                except Exception:
                    return None
                r_low = r.lower().split("?")[0]
                is_img = any(r_low.endswith(ext) for ext in _IMG_EXTS)
                dl_ext = ".webm" if r_low.endswith(".webm") else (".jpg" if is_img else ".mp4")
                dl_tmp = os.path.join(tmp_dir, f"sc_broll_{idx + 1}_{abs(hash(r)) % 99999}{dl_ext}")
                try:
                    req_b = urllib.request.Request(r, headers={"User-Agent": "PilotAI-Studio/2.0"})
                    with urllib.request.urlopen(req_b, timeout=18) as resp_b, open(dl_tmp, "wb") as out_f:
                        shutil.copyfileobj(resp_b, out_f)
                    if is_img:
                        if _animate_still_to_mp4(dl_tmp, out_mp4_path, scene_dur, width, height, fps, scene_idx=idx):
                            return out_mp4_path
                    else:
                        if _conform_stock_clip(dl_tmp, out_mp4_path, scene_dur, width, height, fps):
                            return out_mp4_path
                except Exception:
                    return None
                return None
            loc = _resolve_repo_path(r)
            if not loc:
                return None
            if loc.lower().endswith(_IMG_EXTS):
                if _animate_still_to_mp4(loc, out_mp4_path, scene_dur, width, height, fps, scene_idx=idx):
                    return out_mp4_path
                return None
            return loc

        if asset_type in ("stock_video", "ai_clip"):
            out_broll_mp4 = os.path.join(clips_dir, f"scene_{idx + 1:02d}_explicit.mp4")
            existing_clip = _prepare_explicit_media_ref(scene.get("clip") or scene.get("image"), out_broll_mp4)
            if existing_clip:
                scene["clip"] = existing_clip
                if existing_clip == out_broll_mp4:
                    scene["source_start"] = 0.0
                    scene["source_end"] = round(scene_dur, 3)
                scene["license_meta"] = _ensure_license_meta(
                    scene.get("license_meta"),
                    source="user_stock_clip",
                    url=f"file://{os.path.basename(existing_clip)}",
                    license_text="User-supplied clip",
                )
            else:
                out_mp4 = os.path.join(clips_dir, f"scene_{idx + 1:02d}_bg.mp4")
                fetched = _resolve_real_visual(scene, idx, scene_dur, out_mp4, prefer_ai=(asset_type == "ai_clip"))
                if fetched:
                    scene["clip"] = fetched["path"]
                    scene["license_meta"] = fetched["license_meta"]
                else:
                    proc = generate_procedural_background(
                        output_mp4=out_mp4,
                        width=width,
                        height=height,
                        duration=scene_dur,
                        fps=fps,
                        scene_index=idx,
                        beat_role=str(scene.get("beat_role") or "value"),
                        vibe=vibe,
                        ffmpeg_bin=FFMPEG_BIN,
                        theme=theme,
                    )
                    scene["clip"] = proc["path"]
                    scene["license_meta"] = proc["license_meta"]

        elif asset_type == "user_clip":
            out_broll_mp4 = os.path.join(clips_dir, f"scene_{idx + 1:02d}_userbroll.mp4")
            clip_path = _prepare_explicit_media_ref(scene.get("clip") or scene.get("image"), out_broll_mp4) or _resolve_repo_path(timeline.get("raw_footage"))
            if clip_path:
                scene["clip"] = clip_path
                if clip_path == out_broll_mp4:
                    scene["source_start"] = 0.0
                    scene["source_end"] = round(scene_dur, 3)
            scene["license_meta"] = _ensure_license_meta(
                scene.get("license_meta"),
                source="user_upload",
                url=f"file://{os.path.basename(clip_path)}" if clip_path else "local://user_upload",
                license_text="User-provided footage",
            )

        else:
            # Even motion_card scenes get a bespoke photoreal/real B-roll backdrop underneath translucent cards!
            existing_bg = _resolve_repo_path(scene.get("clip")) or _resolve_repo_path(scene.get("image"))
            if not existing_bg and not _resolve_repo_path(timeline.get("raw_footage")):
                card_bg_mp4 = os.path.join(clips_dir, f"scene_{idx + 1:02d}_cardbg.mp4")
                fetched_bg = _resolve_real_visual(scene, idx, scene_dur, card_bg_mp4, prefer_ai=True)
                if fetched_bg:
                    scene["clip"] = fetched_bg["path"]
                    scene["license_meta"] = fetched_bg["license_meta"]
            if voice_source and voice_source != "raw_clip_audio":
                scene["license_meta"] = _ensure_license_meta(
                    scene.get("license_meta"),
                    source="studio_motion_card",
                    url=f"local://motion_card/{scene.get('card_type', 'card')}",
                    license_text=f"Generated locally (CC0) + TTS ({voice_source})",
                )
            else:
                scene["license_meta"] = _ensure_license_meta(
                    scene.get("license_meta"),
                    source="studio_motion_card",
                    url=f"local://motion_card/{scene.get('card_type', 'card')}",
                    license_text="Generated locally (CC0)",
                )

        # 3. Extract synchronized caption word timestamps (only for spoken scenes)
        caption_source_text = str(scene.get("voiceover_text") or "").strip()
        if not caption_source_text and scene.get("voiceover_audio"):
            caption_source_text = str(scene.get("on_screen_text") or "").strip()
        scene_words = _extract_word_timestamps(
            text=caption_source_text,
            wav_path=scene.get("voiceover_audio"),
            scene_start=timeline_cursor,
            scene_duration=scene_dur,
            scene_id=scene_id,
            whisper_backend=whisper_backend,
            keyword_highlight=str(scene.get("keyword_highlight") or ""),
        )
        all_word_timestamps.extend(scene_words)
        timeline_cursor = round(timeline_cursor + scene_dur, 6)

    captions = timeline.setdefault("captions", {})
    if captions.get("enabled") is None:
        captions["enabled"] = True
    captions.setdefault("style", "two-tier-lime")
    captions["word_timestamps"] = all_word_timestamps

    _resolve_music_entry(timeline)
    return timeline


def _prepare_scene_vocal_wav(
    scene: Dict[str, Any],
    idx: int,
    raw_footage: Optional[str],
    audio_dir: str,
    enhance_voice: bool = True,
) -> Optional[str]:
    """Ensures a scene has an extracted WAV if it references raw footage audio."""
    vo_path = _resolve_repo_path(scene.get("voiceover_audio"))
    if vo_path:
        return vo_path

    asset_type = str(scene.get("asset_type") or "stock_video").strip().lower()
    clip_path = _resolve_repo_path(scene.get("clip")) or (raw_footage if asset_type == "user_clip" else None)
    if not clip_path:
        return None

    audio_idx = get_audio_stream_index(clip_path)
    if audio_idx is None:
        return None

    s_start = float(scene.get("source_start") or 0.0)
    s_end = float(scene.get("source_end") or 0.0)
    if s_end <= s_start:
        dur = float(scene.get("duration") or 3.0)
        media_dur = get_media_info(clip_path)["duration"]
        s_end = min(media_dur, s_start + dur) if media_dur > 0 else (s_start + dur)

    if s_end <= s_start + 0.05:
        return None

    out_wav = os.path.join(audio_dir, f"mix_scene_{idx + 1:02d}_vo.wav")
    try:
        _extract_clip_audio_wav(clip_path, s_start, s_end, out_wav, audio_idx, enhance_voice=enhance_voice)
        return out_wav if os.path.exists(out_wav) else None
    except Exception:
        return None


def _measure_loudnorm(wav_path: str, target_lufs: float) -> Optional[Dict[str, str]]:
    """Runs FFmpeg EBU R128 first pass to measure exact integrated loudness & true peak."""
    cmd = [
        FFMPEG_BIN,
        "-i",
        wav_path,
        "-af",
        f"loudnorm=I={target_lufs:.1f}:TP=-1.5:LRA=11:print_format=json",
        "-f",
        "null",
        "-",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    match = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", res.stderr, flags=re.DOTALL)
    if not match:
        return None
    try:
        stats = json.loads(match.group(0))
        input_i = float(stats.get("input_i", "-99"))
        if not math.isfinite(input_i) or input_i <= -60.0:
            return None
        return {
            "input_i": str(stats["input_i"]),
            "input_tp": str(stats["input_tp"]),
            "input_lra": str(stats["input_lra"]),
            "input_thresh": str(stats["input_thresh"]),
            "target_offset": str(stats["target_offset"]),
        }
    except Exception:
        return None


def mix_timeline_audio(timeline: Dict[str, Any], output_wav: str, work_dir: str) -> str:
    """
    Step 7: Builds the complete synchronized 48kHz stereo WAV audio mix:
    - Vocal track: concatenates/pads each scene's voiceover (or extracts decodable
      audio skipping iPhone 'apple_apac' from user_clip) to exact scene durations.
    - Background music / Reference BGM: loops seamlessly at timeline.music.volume
      with sidechain ducking under speech.
    - Sound effects: overlays pop.wav, swoosh.wav, ding.wav at scene transition times.
    - Final mastering: 2-pass linear loudnorm=I=-14:TP=-1.5:LRA=11 to 48kHz stereo WAV.
    """
    os.makedirs(work_dir, exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(output_wav)), exist_ok=True)
    mix_tmp = os.path.join(work_dir, "mix_tmp")
    os.makedirs(mix_tmp, exist_ok=True)

    scenes = timeline.get("scenes") or []
    if not scenes:
        subprocess.run(
            [
                FFMPEG_BIN, "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                "-t", "1.0", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", output_wav,
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        return output_wav

    raw_footage = _resolve_repo_path(timeline.get("raw_footage"))
    inputs: List[str] = []
    filter_chains: List[str] = []
    scene_audio_labels: List[str] = []

    timeline_cursor = 0.0
    sfx_events: List[Tuple[float, str, str]] = []
    has_vocal = False

    enhance_voice = bool((timeline.get("render_options") or {}).get("enhance_voice", True))
    for idx, scene in enumerate(scenes):
        dur = max(0.1, float(scene.get("duration") or 3.0))
        vo_wav = _prepare_scene_vocal_wav(scene, idx, raw_footage, mix_tmp, enhance_voice=enhance_voice)

        if vo_wav and os.path.exists(vo_wav):
            has_vocal = True
            in_idx = len(inputs) // 2
            inputs.extend(["-i", vo_wav])
            fade_d = min(0.018, dur * 0.1)
            fade_out_st = max(0.0, dur - fade_d)
            filter_chains.append(
                f"[{in_idx}:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                f"apad=whole_dur={dur:.6f},atrim=0:{dur:.6f},asetpts=PTS-STARTPTS,"
                f"afade=t=in:st=0:d={fade_d:.4f},afade=t=out:st={fade_out_st:.4f}:d={fade_d:.4f}"
                f"[vseg{idx}]"
            )
            scene_audio_labels.append(f"[vseg{idx}]")
        else:
            filter_chains.append(
                f"anullsrc=r=48000:cl=stereo:d={dur:.6f},aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
                f"[vseg{idx}]"
            )
            scene_audio_labels.append(f"[vseg{idx}]")

        sfx_name = str(scene.get("sfx") or "none").strip().lower().replace("sfx.", "").replace("-", "_")
        sfx_alias = {
            "whoosh_soft_1": "whoosh_soft", "whoosh_soft_2": "whoosh_soft",
            "whoosh_fast_1": "whoosh_fast", "whoosh_fast_2": "whoosh_fast", "whoosh_fast_3": "whoosh_fast",
            "whoosh_heavy_1": "swoosh", "whoosh_heavy_2": "swoosh",
            "punch_1": "punch", "punch_2": "punch", "impact": "punch",
            "typing_1": "typing", "typing_2": "typing", "key_single": "typing",
            "marker_swipe_1": "paper_slide", "marker_swipe_2": "paper_slide",
            "text_pop_1": "text_pop", "text_pop_2": "text_pop", "heart_pop": "text_pop",
            "ding_1": "ding", "ding_2": "ding",
            "notification_1": "notification", "notification_2": "notification",
            "shutter_1": "shutter", "shutter_2": "shutter", "polaroid_eject": "shutter",
            "glitter": "sparkle", "fail_horn": "boom",
            "data_blip_1": "data_blip", "data_blip_2": "data_blip", "power_up": "riser",
            "riser_1": "riser", "riser_2": "riser", "boom_1": "boom",
        }
        sfx_lookup = sfx_alias.get(sfx_name, sfx_name)
        sfx_path = SFX_TRACKS.get(sfx_lookup) or (SFX_TRACKS.get("swoosh") if "whoosh" in sfx_lookup else None)
        if sfx_path and os.path.exists(sfx_path):
            # Creator Editing OS contract (sounddesign.mjs): SFX leads transition slightly (-0.133s)
            cue_at = max(0.015, timeline_cursor - 0.133) if timeline_cursor > 0.2 else timeline_cursor
            sfx_events.append((cue_at, sfx_path, sfx_lookup))

        timeline_cursor += dur

    total_dur = max(0.1, timeline_cursor)

    if len(scene_audio_labels) == 1:
        filter_chains.append(f"{scene_audio_labels[0]}acopy[vocal_raw]")
    else:
        filter_chains.append(
            f"{''.join(scene_audio_labels)}concat=n={len(scene_audio_labels)}:v=0:a=1,"
            f"atrim=0:{total_dur:.6f},asetpts=PTS-STARTPTS[vocal_raw]"
        )

    mix_buses: List[str] = []

    music = _resolve_music_entry(timeline)
    music_file = music.get("file")
    music_vol = float(music.get("volume", 0.15))

    if music_file and os.path.exists(music_file) and music_vol > 0.001:
        bgm_idx = len(inputs) // 2
        inputs.extend(["-i", music_file])
        fade_in_d = min(0.28, total_dur * 0.15)
        fade_out_d = min(0.45, total_dur * 0.2)
        fade_out_st = max(0.0, total_dur - fade_out_d)
        filter_chains.append(
            f"[{bgm_idx}:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"aloop=loop=-1:size=2000000000,atrim=0:{total_dur:.6f},asetpts=PTS-STARTPTS,"
            f"afade=t=in:st=0:d={fade_in_d:.4f},afade=t=out:st={fade_out_st:.4f}:d={fade_out_d:.4f},"
            f"volume={music_vol:.4f}[bgm_raw]"
        )
        if has_vocal:
            filter_chains.append("[vocal_raw]asplit=2[vocal_bus][vocal_sc]")
            filter_chains.append(
                "[bgm_raw][vocal_sc]sidechaincompress="
                "threshold=0.022:ratio=4.0:attack=25:release=260:level_sc=1.6[bgm_bus]"
            )
            mix_buses.extend(["[vocal_bus]", "[bgm_bus]"])
        else:
            mix_buses.extend(["[vocal_raw]", "[bgm_raw]"])
    else:
        mix_buses.append("[vocal_raw]")

    for sfx_i, (ts_sec, sfx_path, sfx_kind) in enumerate(sfx_events):
        if ts_sec >= total_dur - 0.03:
            continue
        sfx_in_idx = len(inputs) // 2
        inputs.extend(["-i", sfx_path])
        delay_ms = max(15, int(round(ts_sec * 1000)))
        if sfx_kind in ("boom", "impact"):
            sfx_fx = "lowpass=f=240,volume=0.42"
        elif sfx_kind in ("whoosh_soft", "paper_slide", "page_flip", "tick", "typing", "text_pop"):
            sfx_fx = "highpass=f=180,volume=0.28"
        elif sfx_kind == "ding":
            sfx_fx = "highpass=f=180,volume=0.32"
        else:
            sfx_fx = "highpass=f=180,volume=0.34"
        filter_chains.append(
            f"[{sfx_in_idx}:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"adelay={delay_ms}|{delay_ms},{sfx_fx},"
            f"apad=whole_dur={total_dur:.6f},atrim=0:{total_dur:.6f},asetpts=PTS-STARTPTS[sfx_{sfx_i}]"
        )
        mix_buses.append(f"[sfx_{sfx_i}]")

    if len(mix_buses) > 1:
        filter_chains.append(
            f"{''.join(mix_buses)}amix=inputs={len(mix_buses)}:duration=first:normalize=0,"
            f"atrim=0:{total_dur:.6f},asetpts=PTS-STARTPTS[premaster]"
        )
        final_bus = "[premaster]"
    else:
        final_bus = mix_buses[0]

    premaster_wav = os.path.join(mix_tmp, "premaster.wav")
    cmd_mix = [
        FFMPEG_BIN,
        "-y",
        *inputs,
        "-filter_complex",
        ";".join(filter_chains),
        "-map",
        final_bus,
        "-ar",
        "48000",
        "-ac",
        "2",
        "-c:a",
        "pcm_s16le",
        premaster_wav,
    ]
    subprocess.run(cmd_mix, check=True, capture_output=True, text=True, timeout=120)

    render_opts = timeline.get("render_options") or {}
    normalize_audio = bool(render_opts.get("normalize_audio", True))
    target_lufs = float(render_opts.get("target_lufs", -14.0))

    if normalize_audio:
        stats = _measure_loudnorm(premaster_wav, target_lufs)
        if stats:
            ln_filter = (
                f"loudnorm=I={target_lufs:.1f}:TP=-1.5:LRA=11:"
                f"measured_I={stats['input_i']}:measured_TP={stats['input_tp']}:"
                f"measured_LRA={stats['input_lra']}:measured_thresh={stats['input_thresh']}:"
                f"offset={stats['target_offset']}:linear=true:print_format=summary,"
                f"aresample=48000"
            )
            subprocess.run(
                [
                    FFMPEG_BIN, "-y", "-i", premaster_wav,
                    "-af", ln_filter,
                    "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
                    output_wav,
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=60,
            )
            return output_wav

    shutil.copyfile(premaster_wav, output_wav)
    return output_wav


def search_stock_broll_candidates(
    query: str,
    config: Optional[Dict[str, Any]] = None,
    limit: int = 8,
) -> Dict[str, Any]:
    """Search real free stock footage / images (Pexels, Pixabay, Wikimedia Commons) for scene B-roll picker."""
    cfg = _load_env_config(config)
    q = str(query or "").strip() or "creator working laptop studio"
    pexels_key = str(cfg.get("PEXELS_API_KEY") or "").strip()
    pixabay_key = str(cfg.get("PIXABAY_API_KEY") or "").strip()
    results: List[Dict[str, Any]] = []
    sources_tried: List[str] = []

    if pexels_key:
        sources_tried.append("pexels")
        try:
            params = urllib.parse.urlencode({"query": q, "per_page": min(10, limit)})
            req = urllib.request.Request(
                f"https://api.pexels.com/videos/search?{params}",
                headers={"Authorization": pexels_key, "User-Agent": "PilotAI-Studio/2.0"},
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                pl = json.loads(resp.read().decode("utf-8"))
            for v in pl.get("videos") or []:
                vfs = sorted(v.get("video_files") or [], key=lambda f: abs((f.get("width") or 0) - 1080))
                link = vfs[0].get("link") if vfs else None
                if not link:
                    continue
                results.append({
                    "id": f"pexels_{v.get('id')}",
                    "title": f"{q} (Pexels)",
                    "kind": "video",
                    "url": link,
                    "preview_url": link,
                    "thumb_url": v.get("image") or ((v.get("video_pictures") or [{}])[0].get("picture") or ""),
                    "duration": float(v.get("duration") or 5.0),
                    "source": "pexels",
                    "license": "Pexels License (Free commercial use)",
                    "page_url": v.get("url") or link,
                })
        except Exception:
            pass

    if pixabay_key and len(results) < limit:
        sources_tried.append("pixabay")
        try:
            params = urllib.parse.urlencode({"key": pixabay_key, "q": q, "per_page": min(10, limit), "safesearch": "true"})
            req = urllib.request.Request(f"https://pixabay.com/api/videos/?{params}", headers={"User-Agent": "PilotAI-Studio/2.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                pl = json.loads(resp.read().decode("utf-8"))
            for h in pl.get("hits") or []:
                vids = h.get("videos") or {}
                cand = vids.get("medium") or vids.get("large") or vids.get("small")
                link = cand.get("url") if isinstance(cand, dict) else None
                if not link:
                    continue
                results.append({
                    "id": f"pixabay_{h.get('id')}",
                    "title": str(h.get("tags") or q),
                    "kind": "video",
                    "url": link,
                    "preview_url": link,
                    "thumb_url": f"https://i.vimeocdn.com/video/{h.get('picture_id')}_640x360.jpg" if h.get("picture_id") else "",
                    "duration": float(h.get("duration") or 5.0),
                    "source": "pixabay",
                    "license": "Pixabay Content License",
                    "page_url": h.get("pageURL") or link,
                })
        except Exception:
            pass

    # Keyless Wikimedia Commons open-license stock videos (WebM / MP4 <= 35MB)
    if len(results) < limit:
        sources_tried.append("wikimedia_video")
        try:
            qs = urllib.parse.urlencode({
                "action": "query",
                "format": "json",
                "generator": "search",
                "gsrnamespace": "6",
                "gsrsearch": f"filetype:video {q}",
                "gsrlimit": "12",
                "prop": "videoinfo",
                "viprop": "url|size|mime",
                "viurlwidth": "480",
            })
            req = urllib.request.Request(
                f"https://commons.wikimedia.org/w/api.php?{qs}",
                headers={"User-Agent": "BrandPilotAI/2.0 (https://brandpilot-ai-gamma.vercel.app)"},
            )
            with urllib.request.urlopen(req, timeout=7) as resp:
                pl = json.loads(resp.read().decode("utf-8"))
            pages = (pl.get("query") or {}).get("pages") or {}
            vid_cands: List[Tuple[int, Dict[str, Any]]] = []
            for p in pages.values():
                vi = (p.get("videoinfo") or [{}])[0]
                mime = str(vi.get("mime") or "").lower()
                size_b = int(vi.get("size") or 0)
                v_url = str(vi.get("url") or "").strip()
                if not v_url or mime not in ("video/webm", "video/mp4") or (size_b > 55 * 1024 * 1024):
                    continue
                clean_title = re.sub(r"^File:", "", str(p.get("title") or q)).rsplit(".", 1)[0][:72]
                vid_cands.append((size_b, {
                    "id": f"wmv_{p.get('pageid') or abs(hash(v_url)) % 999999}",
                    "title": clean_title,
                    "kind": "video",
                    "url": v_url,
                    "preview_url": v_url,
                    "thumb_url": str(vi.get("thumburl") or ""),
                    "duration": round(min(30.0, max(3.0, float(vi.get("duration") or 6.0))), 1),
                    "source": "wikimedia_video",
                    "license": "Wikimedia Commons Video (CC)",
                    "page_url": str(vi.get("descriptionurl") or v_url),
                }))
            vid_cands.sort(key=lambda pair: pair[0])
            for _, item in vid_cands[:min(4, limit)]:
                results.append(item)
        except Exception:
            pass

    # Always include keyless Wikimedia Commons real media search as stock fallback
    if len(results) < limit:
        sources_tried.append("wikimedia_commons")
        try:
            import live_research
            for wm in live_research.search_wikimedia_images(q, limit=max(4, limit - len(results))):
                u = str(wm.get("url") or "").strip()
                if not u:
                    continue
                results.append({
                    "id": f"wm_{abs(hash(u)) % 999999}",
                    "title": str(wm.get("title") or q)[:80],
                    "kind": "image",
                    "url": u,
                    "preview_url": u,
                    "thumb_url": u,
                    "duration": 4.0,
                    "source": "wikimedia_commons",
                    "license": str(wm.get("license") or "Wikimedia Commons"),
                    "page_url": str(wm.get("page_url") or u),
                })
        except Exception:
            pass

    return {
        "ok": True,
        "query": q,
        "video_stock_configured": bool(pexels_key or pixabay_key or any(r.get("kind") == "video" for r in results)),
        "sources_tried": sources_tried,
        "items": results[:limit],
    }
