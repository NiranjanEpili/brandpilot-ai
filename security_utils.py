"""Security utilities for SSRF prevention, upload content validation, signed URLs, and log redaction."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import re
import socket
import subprocess
import time
import urllib.parse
from typing import Any, Dict, Optional, Tuple


_DANGEROUS_PREFIXES = (
    b"<svg",
    b"<html",
    b"<!doctype",
    b"<script",
    b"<?php",
    b"#!/",
    b"\x7fELF",
    b"MZ",
)

_SECRET_PATTERNS = (
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\-_\.=]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"\b(gsk_[A-Za-z0-9]{10,})\b"), "[REDACTED_GROQ_KEY]"),
    (re.compile(r"\b(AIza[0-9A-Za-z\-_]{16,})\b"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"\b(nvapi-[A-Za-z0-9\-_]{16,})\b"), "[REDACTED_NVIDIA_KEY]"),
    (re.compile(r"\b(ak_[A-Za-z0-9\-_]{12,})\b"), "[REDACTED_COMPOSIO_KEY]"),
    (re.compile(r"(access_token|client_secret|password|sig)=([^&\s\"']+)", re.IGNORECASE), r"\1=[REDACTED]"),
)

_ALLOWED_IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
_ALLOWED_VID_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}
_ALLOWED_AUD_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}


def redact_sensitive(text: Any) -> str:
    """Scrub tokens, API keys, and credentials before logging or returning diagnostics."""
    out = str(text or "")
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


def is_safe_public_http_url(url: str) -> Tuple[bool, str]:
    """Validate URL is public http/https and does not target loopback, private, or link-local metadata IPs."""
    raw = str(url or "").strip()
    if not raw or len(raw) > 2048:
        return False, "URL is empty or exceeds maximum length"
    try:
        parsed = urllib.parse.urlparse(raw)
    except Exception:
        return False, "Malformed URL"
    if parsed.scheme.lower() not in ("http", "https"):
        return False, "Only http:// and https:// URLs are permitted"
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False, "URL missing hostname"
    if host in ("localhost", "localhost.localdomain", "metadata.google.internal", "169.254.169.254") or host.endswith((".local", ".internal", ".localhost")):
        return False, f"Blocked internal/reserved hostname: {host}"

    try:
        ip_literal = ipaddress.ip_address(host)
        if _is_blocked_ip(ip_literal):
            return False, f"Blocked non-public IP address: {host}"
        return True, ""
    except ValueError:
        pass

    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except socket.gaierror:
        return False, f"Hostname could not be resolved: {host}"

    if not infos:
        return False, f"No DNS records resolved for hostname: {host}"

    for _, _, _, _, sockaddr in infos:
        ip_str = sockaddr[0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
            if _is_blocked_ip(ip_obj):
                return False, f"Hostname {host} resolves to blocked non-public IP"
        except ValueError:
            return False, f"Invalid resolved IP for {host}"
    return True, ""


def _is_blocked_ip(ip_obj: ipaddress._BaseAddress) -> bool:
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def sanitize_owner_id(owner_id: Optional[str]) -> str:
    clean = re.sub(r"[^A-Za-z0-9_\-]", "", str(owner_id or "").strip())
    return clean[:64] or "anon"


def sign_media_path(rel_path: str, owner_id: str, secret: str, ttl_sec: int = 14400) -> str:
    """Create HMAC query string `?uid=...&exp=...&sig=...` authorizing time-limited media access."""
    clean_path = "/" + str(rel_path or "").lstrip("/").split("?", 1)[0]
    uid = sanitize_owner_id(owner_id)
    exp = int(time.time()) + max(60, int(ttl_sec))
    msg = f"{uid}:{exp}:{clean_path}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()[:32]
    return f"{clean_path}?uid={urllib.parse.quote(uid)}&exp={exp}&sig={sig}"


def verify_media_signature(clean_path: str, uid: str, exp_str: str, sig: str, secret: str) -> bool:
    if not clean_path or not uid or not exp_str or not sig:
        return False
    if not exp_str.isdigit() or int(exp_str) < int(time.time()):
        return False
    norm_path = "/" + str(clean_path).lstrip("/").split("?", 1)[0]
    norm_uid = sanitize_owner_id(uid)
    msg = f"{norm_uid}:{exp_str}:{norm_path}".encode("utf-8")
    expected = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()[:32]
    return hmac.compare_digest(str(sig), expected)


def _sniff_image_magic(head: bytes) -> Optional[str]:
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    if head.startswith(b"BM"):
        return ".bmp"
    return None


def validate_media_upload(
    file_path: str,
    ext: str,
    allow_image: bool = True,
    allow_video: bool = True,
    allow_audio: bool = False,
    ffprobe_bin: str = "ffprobe",
) -> Tuple[bool, str, Dict[str, Any]]:
    """Inspect uploaded file bytes & FFprobe streams (never trusting extension alone)."""
    if not os.path.isfile(file_path):
        return False, "Uploaded file missing on disk", {}
    size_b = os.path.getsize(file_path)
    if size_b < 32:
        return False, "Uploaded file is empty or corrupt", {}

    with open(file_path, "rb") as fh:
        head = fh.read(512)
    stripped_low = head.lstrip().lower()
    for bad in _DANGEROUS_PREFIXES:
        if stripped_low.startswith(bad.lower()):
            return False, "Rejected potentially unsafe or non-media file content", {}

    norm_ext = str(ext or "").lower()
    allowed_exts = set()
    if allow_image:
        allowed_exts |= _ALLOWED_IMG_EXTS
    if allow_video:
        allowed_exts |= _ALLOWED_VID_EXTS
    if allow_audio:
        allowed_exts |= _ALLOWED_AUD_EXTS

    if norm_ext not in allowed_exts:
        return False, f"Unsupported media file type '{norm_ext}'", {}

    if norm_ext in _ALLOWED_IMG_EXTS and allow_image:
        magic_ext = _sniff_image_magic(head)
        if not magic_ext:
            return False, "File header does not match a valid PNG, JPEG, WEBP, GIF, or BMP image", {}
        try:
            import cv2  # type: ignore
            img = cv2.imread(file_path)
            if img is None or img.size == 0:
                return False, "Corrupt or unreadable image payload", {}
            h, w = int(img.shape[0]), int(img.shape[1])
            return True, "", {"kind": "image", "width": w, "height": h, "duration": 4.0, "size_bytes": size_b}
        except Exception:
            return True, "", {"kind": "image", "width": 1080, "height": 1920, "duration": 4.0, "size_bytes": size_b}

    # Video / Audio validation using FFprobe stream inspection
    cmd = [
        ffprobe_bin, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", file_path,
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=15)
        import json
        probe = json.loads(res.stdout or "{}")
    except Exception:
        return False, "File failed media stream validation (not a readable video/audio file)", {}

    streams = probe.get("streams") or []
    has_video = any(s.get("codec_type") == "video" and (s.get("disposition") or {}).get("attached_pic") != 1 for s in streams)
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    if norm_ext in _ALLOWED_VID_EXTS and not has_video:
        return False, "Uploaded video file contains no valid video stream", {}
    if norm_ext in _ALLOWED_AUD_EXTS and not (has_audio or has_video):
        return False, "Uploaded audio file contains no valid audio stream", {}

    dur = float((probe.get("format") or {}).get("duration") or 0.0)
    vw, vh = 1080, 1920
    for s in streams:
        if s.get("codec_type") == "video" and int(s.get("width") or 0) > 0:
            vw = int(s.get("width") or 1080)
            vh = int(s.get("height") or 1920)
            break
    return True, "", {
        "kind": "audio" if (norm_ext in _ALLOWED_AUD_EXTS and not has_video) else "video",
        "width": vw,
        "height": vh,
        "duration": round(dur, 3),
        "has_audio": has_audio,
        "size_bytes": size_b,
    }
