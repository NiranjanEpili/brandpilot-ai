"""Brief se Video — Hybrid AI Director Studio Web Server (Python 3.15 compatible)."""

from __future__ import annotations

import concurrent.futures
import copy
from email.parser import BytesParser
from email.policy import default as email_default_policy
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import mimetypes
import os
import re
from socketserver import ThreadingMixIn
import shutil
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, List, Optional, Tuple

import security_utils

from asr_engine import (
    detect_scenes_pyscenedetect,
    generate_ass_subtitles,
    generate_fcpxml_timeline,
    generate_srt_subtitles,
    probe_open_providers,
)
from assets_audio import (
    get_media_info,
    list_supported_languages_and_voices,
    probe_capabilities,
    resolve_scene_assets,
    search_stock_broll_candidates,
    synthesize_voice_preview,
)
from brief_pipeline import (
    align_scenes_to_beats,
    analyze_video_autopilot,
    apply_storyboard_edits,
    build_word_timestamps,
    clip_long_video_to_shorts,
    copilot_edit_timeline,
    generate_storyboard,
    inspect_raw_video,
    load_env_config,
    suggest_broll_shots,
)
from motion_renderer import render_timeline
from reference_extractor import YTDLP_BIN, extract_reference
import kalaos_backend
import intel_api
import intel_calendar
import intel_db
import llm_router
from timeline_schema import (
    FFPROBE_BIN,
    get_pro_edit_skills,
    make_license_meta,
    run_qa_checks,
    utc_now_iso,
    validate_timeline,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
JOBS_DIR = os.path.join(DATA_DIR, "jobs")
TENANTS_DIR = os.path.join(DATA_DIR, "tenants")
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
EXPORT_DIR = os.path.join(DATA_DIR, "exports")
LEGACY_UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
LEGACY_EXPORT_DIR = os.path.join(BASE_DIR, "exports")
STATIC_DIR = os.path.join(BASE_DIR, "static")

os.makedirs(JOBS_DIR, exist_ok=True)
os.makedirs(TENANTS_DIR, exist_ok=True)
os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(EXPORT_DIR, exist_ok=True)
os.makedirs(STATIC_DIR, exist_ok=True)

CONFIG = load_env_config()

# Ensure common media MIME types are registered across macOS Python builds.
mimetypes.add_type("video/mp4", ".mp4")
mimetypes.add_type("video/quicktime", ".mov")
mimetypes.add_type("video/webm", ".webm")
mimetypes.add_type("image/png", ".png")
mimetypes.add_type("application/json", ".json")
mimetypes.add_type("audio/wav", ".wav")
mimetypes.add_type("audio/mpeg", ".mp3")
mimetypes.add_type("audio/mp4", ".m4a")
mimetypes.add_type("audio/aac", ".aac")
mimetypes.add_type("text/plain", ".ass")
mimetypes.add_type("text/plain", ".srt")
mimetypes.add_type("application/xml", ".xml")

BROLL_DIR = os.path.join(UPLOAD_DIR, "broll")
os.makedirs(BROLL_DIR, exist_ok=True)
mimetypes.add_type("audio/ogg", ".ogg")

MAX_UPLOAD_BYTES = 250 * 1024 * 1024  # 250 MB safe container memory limit per upload
MAX_TENANT_STORAGE_BYTES = 1536 * 1024 * 1024  # 1.5 GB quota per workspace
MAX_CONCURRENT_RENDERS = 2
RENDER_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=MAX_CONCURRENT_RENDERS, thread_name_prefix="pilot-render")
CANCEL_EVENTS_LOCK = threading.Lock()
JOB_CANCEL_EVENTS: Dict[str, threading.Event] = {}

_ALLOWED_CORS_ORIGINS = {
    "https://brandpilot-ai-gamma.vercel.app",
    "https://brandpilot-ai-niranjanepili000-1928s-projects.vercel.app",
    "https://brandpilot-ai-git-main-niranjanepili000-1928s-projects.vercel.app",
}

PIPELINE_STAGES: List[Tuple[str, str]] = [
    ("assets", "Resolving Assets"),
    ("audio", "Voiceover & Audio Mix"),
    ("graphics", "Burning Motion Graphics & Captions"),
    ("export", "Final H.264 Export"),
    ("qa", "QA Check"),
]

_MUSIC_EXPECTED_FILES = {
    "lofi": "lofi_chill.wav",
    "phonk": "phonk_hustle.wav",
}

_FALLBACK_PRO_EDIT_SKILLS: List[Dict[str, Any]] = [
    {
        "id": "billboard",
        "name": "Billboard",
        "tagline": "Bold split headlines & fast punch-in hooks",
        "accent": "#C5F849",
        "theme": "creator-lime",
        "caption_style": "ae-pop-bounce",
        "transition_mode": "punchy",
        "vibe": "energetic",
        "cut_pace_sec": 2.2,
        "preferred_cards": ["title_card", "stat_counter", "kinetic_quote"],
        "color_grade": "contrast_punch",
        "skill_prompt": "Lead with oversized split billboard typography, punchy 2s cuts, and high-contrast keywords.",
    },
    {
        "id": "vox_collage",
        "name": "Vox Collage",
        "tagline": "Editorial paper cards, highlighter strokes & explainer cutouts",
        "accent": "#FACC15",
        "theme": "editorial-cream",
        "caption_style": "ae-slide-box",
        "transition_mode": "dynamic",
        "vibe": "educational",
        "cut_pace_sec": 3.0,
        "preferred_cards": ["paper_board", "checklist", "split_compare"],
        "color_grade": "warm_editorial",
        "skill_prompt": "Use editorial paper_board cards, yellow marker highlights, and visual explainer proof beats.",
    },
    {
        "id": "layercut",
        "name": "Layercut",
        "tagline": "Multi-layer UI callouts & kinetic depth motion",
        "accent": "#22D3EE",
        "theme": "cyber-neon",
        "caption_style": "ae-pop-bounce",
        "transition_mode": "dynamic",
        "vibe": "energetic",
        "cut_pace_sec": 2.4,
        "preferred_cards": ["browser_mockup", "stat_counter", "progress_ring"],
        "color_grade": "crisp_tech",
        "skill_prompt": "Blend crisp UI mockups, kinetic callouts, and smooth directional wipes.",
    },
    {
        "id": "spiral",
        "name": "Spiral",
        "tagline": "Hypnotic rhythm cuts synced to beats & momentum",
        "accent": "#A855F7",
        "theme": "cyber-neon",
        "caption_style": "word-karaoke",
        "transition_mode": "punchy",
        "vibe": "energetic",
        "cut_pace_sec": 2.0,
        "preferred_cards": ["kinetic_quote", "progress_ring", "big_emoji"],
        "color_grade": "neon_vivid",
        "skill_prompt": "Keep escalating rhythmic cuts under 2.2s with continuous kinetic momentum.",
    },
    {
        "id": "eclipse",
        "name": "Eclipse",
        "tagline": "Luxury noir contrast with gold serif statements",
        "accent": "#E2B857",
        "theme": "luxury-noir",
        "caption_style": "ae-typewriter-glow",
        "transition_mode": "smooth",
        "vibe": "premium",
        "cut_pace_sec": 3.2,
        "preferred_cards": ["kinetic_quote", "title_card", "stat_counter"],
        "color_grade": "noir_gold",
        "skill_prompt": "Craft moody, authoritative luxury pacing with restrained gold highlights and dramatic dissolves.",
    },
    {
        "id": "aurora",
        "name": "Aurora",
        "tagline": "Frosted glass cards & calm ambient flow",
        "accent": "#38BDF8",
        "theme": "cyber-neon",
        "caption_style": "ae-typewriter-glow",
        "transition_mode": "smooth",
        "vibe": "calm",
        "cut_pace_sec": 3.4,
        "preferred_cards": ["progress_ring", "checklist", "title_card"],
        "color_grade": "soft_aurora",
        "skill_prompt": "Use calm frosted-glass visuals, smooth fades, and breathable phrasing.",
    },
    {
        "id": "explainer",
        "name": "Explainer",
        "tagline": "Structured step breakdowns, comparisons & data cards",
        "accent": "#34D399",
        "theme": "creator-lime",
        "caption_style": "ae-slide-box",
        "transition_mode": "dynamic",
        "vibe": "educational",
        "cut_pace_sec": 3.0,
        "preferred_cards": ["checklist", "split_compare", "stat_counter"],
        "color_grade": "clean_studio",
        "skill_prompt": "Break concepts into clear numbered steps, before/after comparisons, and crisp stat proof.",
    },
    {
        "id": "retro",
        "name": "Retro",
        "tagline": "Analog film grain, warm vignette & nostalgic pacing",
        "accent": "#FB923C",
        "theme": "hormozi-gold",
        "caption_style": "ae-typewriter-glow",
        "transition_mode": "smooth",
        "vibe": "premium",
        "cut_pace_sec": 2.9,
        "preferred_cards": ["kinetic_quote", "paper_board", "title_card"],
        "color_grade": "vintage_film",
        "skill_prompt": "Channel warm analog storytelling with quote cards and tactile pacing.",
    },
    {
        "id": "hinglish_viral",
        "name": "Hinglish Viral",
        "tagline": "High-retention creator hooks, neon pops & relatable Hinglish",
        "accent": "#C5F849",
        "theme": "hormozi-gold",
        "caption_style": "ae-pop-bounce",
        "transition_mode": "punchy",
        "vibe": "energetic",
        "cut_pace_sec": 2.3,
        "preferred_cards": ["big_emoji", "checklist", "stat_counter"],
        "color_grade": "viral_creator",
        "skill_prompt": "Write punchy Hinglish creator hooks, bold highlighted keywords, and fast scroll-stopping beats.",
    },
]


def _get_skills_payload() -> List[Dict[str, Any]]:
    """Return the 9 signature editing skills from timeline_schema with a safe fallback."""
    try:
        skills = get_pro_edit_skills()
        if isinstance(skills, list) and skills:
            return skills
    except Exception:
        pass
    return copy.deepcopy(_FALLBACK_PRO_EDIT_SKILLS)


def _generate_srt_safe(
    word_timestamps: List[Dict[str, Any]],
    out_srt_path: str,
    words_per_cue: int = 4,
) -> Dict[str, Any]:
    """Generate .srt subtitles via asr_engine.generate_srt_subtitles."""
    res = generate_srt_subtitles(word_timestamps, out_srt_path, words_per_cue=words_per_cue)
    if isinstance(res, dict):
        return res
    return {"ok": os.path.isfile(out_srt_path), "path": os.path.abspath(out_srt_path), "cue_count": 0}

JOBS_LOCK = threading.Lock()
JOBS: Dict[str, Dict[str, Any]] = {}
LATEST_JOB_ID: Optional[str] = None
SERVER_BOOT_ID: str = uuid.uuid4().hex[:8]


def _job_file_path(job_id: str) -> Optional[str]:
    clean = "".join(ch for ch in str(job_id or "") if ch.isalnum() or ch in ("-", "_"))
    if not clean:
        return None
    return os.path.join(JOBS_DIR, f"{clean}.json")


def _persist_job_locked(job_id: str, job: Dict[str, Any]) -> None:
    """Persist lightweight job status metadata (omitting heavy full timeline if large) across restarts."""
    fpath = _job_file_path(job_id)
    if not fpath:
        return
    try:
        slim = {k: v for k, v in job.items() if k != "timeline"}
        slim["boot_id"] = job.get("boot_id") or SERVER_BOOT_ID
        tmp_path = f"{fpath}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(slim, fh, ensure_ascii=False)
        os.replace(tmp_path, fpath)
    except Exception:
        pass


def _build_stage_list(active_stage_id: str, job_status: str = "running") -> List[Dict[str, str]]:
    """Build ordered 5-stage progress pills for the UI."""
    stage_ids = [s[0] for s in PIPELINE_STAGES]
    active_idx = stage_ids.index(active_stage_id) if active_stage_id in stage_ids else 0
    out: List[Dict[str, str]] = []
    for idx, (sid, label) in enumerate(PIPELINE_STAGES):
        if job_status == "done":
            st = "done"
        elif job_status == "error":
            st = "error" if idx == active_idx else ("done" if idx < active_idx else "pending")
        elif idx < active_idx:
            st = "done"
        elif idx == active_idx:
            st = "active"
        else:
            st = "pending"
        out.append({"id": sid, "label": label, "status": st})
    return out


def _update_job(job_id: str, **updates: Any) -> None:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return
        job.update(updates)
        stage_id = str(job.get("stage_id") or "assets")
        status = str(job.get("status") or "running")
        job["stages"] = _build_stage_list(stage_id, status)
        _persist_job_locked(job_id, job)


def _get_job_snapshot(job_id: str) -> Optional[Dict[str, Any]]:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job:
            return copy.deepcopy(job)
        fpath = _job_file_path(job_id)
        if not fpath or not os.path.isfile(fpath):
            return None
        try:
            with open(fpath, "r", encoding="utf-8") as fh:
                saved = json.load(fh)
        except Exception:
            return None
        if not isinstance(saved, dict):
            return None
        if saved.get("status") == "running" and saved.get("boot_id") != SERVER_BOOT_ID:
            msg = "Server updated or restarted while rendering — click Approve & Render MP4 to start a fresh render."
            saved["status"] = "error"
            saved["error"] = msg
            saved["message"] = msg
            saved["stages"] = _build_stage_list(str(saved.get("stage_id") or "assets"), "error")
            _persist_job_locked(job_id, saved)
        JOBS[job_id] = saved
        return copy.deepcopy(saved)


def _safe_contained_path(base_dir: str, rel_or_url_path: str) -> Optional[str]:
    """Resolve a relative or URL path safely inside base_dir without directory traversal."""
    cleaned = urllib.parse.unquote(str(rel_or_url_path or "")).split("?", 1)[0].lstrip("/")
    if not cleaned:
        return None
    base_real = os.path.realpath(base_dir)
    target_real = os.path.realpath(os.path.join(base_real, cleaned))
    if target_real == base_real or not target_real.startswith(base_real + os.sep):
        return None
    return target_real


def _owner_dirs(owner_id: str) -> Tuple[str, str, str]:
    """Return durable owner-isolated `(upload_dir, broll_dir, export_dir)` inside persistent `DATA_DIR/tenants`."""
    safe_uid = security_utils.sanitize_owner_id(owner_id)
    root = os.path.join(TENANTS_DIR, safe_uid)
    up_d = os.path.join(root, "uploads")
    br_d = os.path.join(up_d, "broll")
    ex_d = os.path.join(root, "exports")
    os.makedirs(br_d, exist_ok=True)
    os.makedirs(ex_d, exist_ok=True)
    return up_d, br_d, ex_d


def _sign_media_url(url_path: Optional[str], owner_id: str) -> Optional[str]:
    if not url_path or not isinstance(url_path, str):
        return None
    raw = url_path.strip()
    if not raw or raw.startswith(("http://", "https://")):
        return raw or None
    return security_utils.sign_media_path(raw, owner_id, kalaos_backend.AUTH_SECRET, ttl_sec=14400)


def _sign_timeline_media_urls(tl: Dict[str, Any], owner_id: str) -> Dict[str, Any]:
    """Attach expiring owner-scoped HMAC signatures to local /uploads/ & /exports/ URLs for preview."""
    out = copy.deepcopy(tl)
    def _wrap(val: Optional[str]) -> Optional[str]:
        if not val or not isinstance(val, str):
            return val
        clean = val.strip()
        if clean.startswith(("/uploads/", "/exports/")):
            return _sign_media_url(clean.split("?", 1)[0], owner_id)
        return clean

    if isinstance(out.get("raw_footage"), str):
        out["raw_footage"] = _wrap(out["raw_footage"])
    for sc in out.get("scenes") or []:
        if not isinstance(sc, dict):
            continue
        if isinstance(sc.get("clip"), str):
            sc["clip"] = _wrap(sc["clip"])
        if isinstance(sc.get("image"), str):
            sc["image"] = _wrap(sc["image"])
        bm = sc.get("broll_meta")
        if isinstance(bm, dict):
            for k in ("url", "preview_url"):
                if isinstance(bm.get(k), str):
                    bm[k] = _wrap(bm[k])
    return out


def _resolve_raw_video_path(raw_ref: Optional[str], owner_id: Optional[str] = None) -> Optional[str]:
    """Resolve a raw footage filename or URL strictly inside the owner's namespace (never leaking another tenant's files)."""
    if not raw_ref or not isinstance(raw_ref, str):
        return None
    raw = raw_ref.strip().split("?", 1)[0]
    if not raw:
        return None

    if raw.startswith("/uploads/"):
        rel = raw[len("/uploads/"):].lstrip("/")
        if rel.startswith("tenants/"):
            parts = rel.split("/", 3)
            if len(parts) >= 3:
                path_uid = parts[1]
                if owner_id and path_uid != security_utils.sanitize_owner_id(owner_id):
                    return None
                cand = _safe_contained_path(TENANTS_DIR, rel[len("tenants/"):])
                return cand if (cand and os.path.isfile(cand)) else None
        if owner_id:
            owner_up, _, _ = _owner_dirs(owner_id)
            cand = _safe_contained_path(owner_up, os.path.basename(rel))
            if cand and os.path.isfile(cand):
                return cand
        return None

    if owner_id:
        owner_up, owner_br, _ = _owner_dirs(owner_id)
        for d in (owner_up, owner_br):
            cand = _safe_contained_path(d, os.path.basename(raw))
            if cand and os.path.isfile(cand):
                return cand
        # Allow full path strictly inside this owner's tenant directory
        tenant_root = os.path.realpath(os.path.join(TENANTS_DIR, security_utils.sanitize_owner_id(owner_id)))
        cand_abs = os.path.realpath(raw if os.path.isabs(raw) else os.path.join(BASE_DIR, raw))
        if cand_abs.startswith(tenant_root + os.sep) and os.path.isfile(cand_abs):
            return cand_abs
    return None


def _resolve_mp4_path(mp4_ref: Optional[str], owner_id: Optional[str] = None) -> Optional[str]:
    """Resolve an /exports/... URL or path strictly inside owner_id's directory."""
    if not mp4_ref or not isinstance(mp4_ref, str):
        return None
    raw = mp4_ref.strip().split("?", 1)[0]
    if not raw:
        return None
    if raw.startswith("/exports/"):
        rel = raw[len("/exports/"):].lstrip("/")
        if rel.startswith("tenants/"):
            parts = rel.split("/", 3)
            if len(parts) >= 3:
                path_uid = parts[1]
                if owner_id and path_uid != security_utils.sanitize_owner_id(owner_id):
                    return None
                cand = _safe_contained_path(TENANTS_DIR, rel[len("tenants/"):])
                return cand if (cand and os.path.isfile(cand)) else None
        if owner_id:
            _, _, owner_exp = _owner_dirs(owner_id)
            cand = _safe_contained_path(owner_exp, rel)
            if cand and os.path.isfile(cand):
                return cand
        return None
    if owner_id:
        tenant_root = os.path.realpath(os.path.join(TENANTS_DIR, security_utils.sanitize_owner_id(owner_id)))
        cand_abs = os.path.realpath(raw if os.path.isabs(raw) else os.path.join(BASE_DIR, raw))
        if cand_abs.startswith(tenant_root + os.sep) and os.path.isfile(cand_abs):
            return cand_abs
    return None


def _resolve_media_ref_path(media_ref: Optional[str], owner_id: Optional[str] = None) -> Optional[str]:
    """Resolve an owner-scoped /exports/..., /uploads/..., or tenant path safely (never across tenants)."""
    if not media_ref or not isinstance(media_ref, str):
        return None
    raw = media_ref.strip().split("?", 1)[0]
    if not raw:
        return None
    if raw.startswith("/exports/"):
        return _resolve_mp4_path(raw, owner_id=owner_id)
    if raw.startswith("/uploads/"):
        rel = raw[len("/uploads/"):].lstrip("/")
        if rel.startswith("tenants/"):
            parts = rel.split("/", 3)
            if len(parts) >= 3:
                path_uid = parts[1]
                if owner_id and path_uid != security_utils.sanitize_owner_id(owner_id):
                    return None
                cand = _safe_contained_path(TENANTS_DIR, rel[len("tenants/"):])
                return cand if (cand and os.path.isfile(cand)) else None
        if owner_id:
            owner_up, owner_br, _ = _owner_dirs(owner_id)
            for root in (owner_up, owner_br):
                cand = _safe_contained_path(root, os.path.basename(rel))
                if cand and os.path.isfile(cand):
                    return cand
        return None
    if owner_id:
        tenant_root = os.path.realpath(os.path.join(TENANTS_DIR, security_utils.sanitize_owner_id(owner_id)))
        cand_real = os.path.realpath(raw if os.path.isabs(raw) else os.path.join(BASE_DIR, raw))
        if cand_real.startswith(tenant_root + os.sep) and os.path.isfile(cand_real):
            return cand_real
    # Read-only built-in sample/assets inside BASE_DIR/assets
    assets_real = os.path.realpath(os.path.join(BASE_DIR, "assets"))
    cand_asset = os.path.realpath(raw if os.path.isabs(raw) else os.path.join(BASE_DIR, raw))
    if cand_asset.startswith(assets_real + os.sep) and os.path.isfile(cand_asset):
        return cand_asset
    return None


def _export_url_for_path(abs_path: Optional[str], owner_id: Optional[str] = None) -> Optional[str]:
    """Convert an owner-owned export path inside TENANTS_DIR or EXPORT_DIR into a signed /exports/... URL."""
    if not abs_path or not os.path.isfile(abs_path):
        return None
    target_real = os.path.realpath(abs_path)
    tenants_real = os.path.realpath(TENANTS_DIR)
    if target_real.startswith(tenants_real + os.sep):
        rel = os.path.relpath(target_real, tenants_real).replace(os.sep, "/")
        # rel = "<uid>/exports/<fname>"
        parts = rel.split("/", 2)
        if len(parts) == 3 and parts[1] == "exports":
            url_p = f"/exports/tenants/{parts[0]}/{parts[2]}"
            return _sign_media_url(url_p, owner_id or parts[0])
        return None
    export_real = os.path.realpath(EXPORT_DIR)
    if target_real.startswith(export_real + os.sep):
        rel = os.path.relpath(target_real, export_real).replace(os.sep, "/")
        url_p = f"/exports/{rel}"
        return _sign_media_url(url_p, owner_id or "shared") if owner_id else url_p
    return None


def _upload_url_for_path(abs_path: Optional[str], owner_id: str) -> Optional[str]:
    """Convert an owner-owned upload path inside TENANTS_DIR into a signed /uploads/... URL."""
    if not abs_path or not os.path.isfile(abs_path):
        return None
    target_real = os.path.realpath(abs_path)
    tenants_real = os.path.realpath(TENANTS_DIR)
    if target_real.startswith(tenants_real + os.sep):
        rel = os.path.relpath(target_real, tenants_real).replace(os.sep, "/")
        parts = rel.split("/", 2)
        if len(parts) == 3 and parts[1] == "uploads":
            return _sign_media_url(f"/uploads/tenants/{parts[0]}/{parts[2]}", owner_id)
    return None


def _normalize_reference_payload(ref: Optional[Dict[str, Any]], owner_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Resolve media paths and preserve Viral Decomposer / ReelMimic blueprint fields."""
    if not isinstance(ref, dict):
        return None
    out = copy.deepcopy(ref)
    for key in ("audio_path", "full_audio_path"):
        val = out.get(key)
        if isinstance(val, str) and val.strip():
            resolved = _resolve_media_ref_path(val, owner_id=owner_id)
            if resolved:
                out[key] = resolved
    if not out.get("audio_path") and isinstance(out.get("audio_url"), str):
        resolved = _resolve_media_ref_path(out["audio_url"], owner_id=owner_id)
        if resolved:
            out["audio_path"] = resolved

    style_prof = out.get("style_profile") if isinstance(out.get("style_profile"), dict) else {}
    if not isinstance(out.get("shot_breakdown"), list):
        out["shot_breakdown"] = copy.deepcopy(style_prof.get("shot_breakdown")) if isinstance(style_prof.get("shot_breakdown"), list) else []
    if not out.get("viral_mechanism"):
        out["viral_mechanism"] = str(style_prof.get("viral_mechanism") or "")
    if not isinstance(out.get("shot_blueprint"), dict):
        out["shot_blueprint"] = copy.deepcopy(style_prof.get("shot_blueprint")) if isinstance(style_prof.get("shot_blueprint"), dict) else {}
    if "mimic_blueprint" in out:
        out["mimic_blueprint"] = _parse_bool(out.get("mimic_blueprint"), False)
    elif "mimic_blueprint" in style_prof:
        out["mimic_blueprint"] = _parse_bool(style_prof.get("mimic_blueprint"), False)
    else:
        out["mimic_blueprint"] = False
    return out


def _parse_bool(val: Any, default: bool = False) -> bool:
    """Parse boolean values from JSON or multipart form string fields."""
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


def _build_capabilities() -> Dict[str, Any]:
    """Assemble full server capabilities including TTS voices, yt-dlp, Whisper, PySceneDetect, ASS & open providers."""
    caps = probe_capabilities(CONFIG)
    voices_info = list_supported_languages_and_voices(CONFIG)
    open_prov = probe_open_providers(CONFIG)
    ytdlp_ok = bool(shutil.which(YTDLP_BIN) or os.path.exists(YTDLP_BIN))
    caps.update({
        "yt_dlp": ytdlp_ok,
        "yt_dlp_bin": YTDLP_BIN if ytdlp_ok else None,
        "reference_extractor": True,
        "tts_engines": voices_info.get("engines", {}),
        "languages_count": len(voices_info.get("languages") or []),
        "voices_count": len(voices_info.get("voices") or []),
        "open_providers": open_prov,
        "pyscenedetect": bool((open_prov.get("pyscenedetect") or {}).get("active")),
        "ass_subtitles": True,
        "srt_subtitles": True,
        "fcpxml_export": True,
        "filler_detection": True,
        "pro_edit_skills": len(_get_skills_payload()),
        "ai_clipper": True,
        "ai_copilot": True,
        "languagetool": bool((open_prov.get("languagetool") or {}).get("active")),
        "whisper_asr": bool((open_prov.get("whisper") or {}).get("active")),
    })
    return caps


def _sync_music_mismatch(timeline: Dict[str, Any], edits: Dict[str, Any], owner_id: Optional[str] = None) -> None:
    """Ensure changing music.choice clears mismatched cached file/license without wiping custom/reference tracks."""
    if isinstance(edits.get("music"), dict) and edits["music"].get("file"):
        resolved_custom = _resolve_media_ref_path(str(edits["music"]["file"]), owner_id=owner_id)
        if resolved_custom:
            edits["music"]["file"] = resolved_custom
        return

    music = timeline.get("music")
    if not isinstance(music, dict):
        return

    choice = str(
        edits.get("music_choice")
        or (edits.get("music") or {}).get("choice")
        or music.get("choice")
        or "lofi"
    ).strip().lower()
    existing_file = str(music.get("file") or "")
    lic_url = str((music.get("license_meta") or {}).get("url") or "")
    expected_name = _MUSIC_EXPECTED_FILES.get(choice)

    if choice == "none":
        music["file"] = None
        music["license_meta"] = make_license_meta("none", "", "No background music", utc_now_iso())
        edits["music_choice"] = "none"
    elif choice in ("custom", "reference"):
        # Preserve valid custom/reference audio; only clear if currently pointing at a bundled lofi/phonk file.
        if existing_file and os.path.basename(existing_file) in _MUSIC_EXPECTED_FILES.values():
            music["file"] = None
            music["license_meta"] = make_license_meta("pending_resolution", "", "pending", utc_now_iso())
        elif existing_file:
            resolved_existing = _resolve_media_ref_path(existing_file, owner_id=owner_id)
            if resolved_existing:
                music["file"] = resolved_existing
    elif expected_name:
        file_mismatch = bool(existing_file and os.path.basename(existing_file) != expected_name)
        lic_mismatch = bool(lic_url and expected_name not in lic_url)
        if not existing_file or file_mismatch or lic_mismatch:
            music["file"] = None
            music["license_meta"] = make_license_meta("pending_resolution", "", "pending", utc_now_iso())
            edits["music_choice"] = choice


def _check_freellmapi_reachable(base_url: str) -> bool:
    """Return True if multi-provider AI pool has active keys or local FreeLLMAPI responds."""
    try:
        if llm_router.provider_status().get("configured"):
            return True
    except Exception:
        pass
    try:
        req = urllib.request.Request(f"{base_url.rstrip('/')}/models", method="GET")
        with urllib.request.urlopen(req, timeout=0.6) as resp:
            return 200 <= resp.status < 500
    except urllib.error.HTTPError as exc:
        return exc.code < 500
    except Exception:
        return False


def _extract_brief_from_payload(data: Dict[str, Any]) -> Dict[str, Any]:
    """Accept either nested payload['brief'] or flat brief fields (including V2 language/voice/theme)."""
    if isinstance(data.get("brief"), dict):
        brief = copy.deepcopy(data["brief"])
    else:
        brief = {}
    for k in (
        "topic",
        "prompt",
        "title",
        "goal",
        "audience",
        "vibe",
        "length",
        "target_duration",
        "platform",
        "language",
        "voice_id",
        "voice_gender",
        "theme",
        "visual_mode",
        "caption_style",
        "captions_enabled",
        "transition_mode",
        "enhance_voice",
        "language_polish",
        "workflow_mode",
        "skill_id",
        "trim_silences",
        "remove_fillers",
        "rewrite_script",
        "auto_pilot",
        "clip_start",
        "clip_end",
    ):
        if k in data and k not in brief and data[k] is not None:
            brief[k] = data[k]
    return brief


def _run_render_job(
    job_id: str,
    timeline: Dict[str, Any],
    work_dir: str,
    output_mp4: str,
    owner_id: str = "anon",
    project_id: str = "",
) -> None:
    """Background worker executing Steps 4-8 (Assets -> Audio -> Render -> QA) with cancel, retry & scratch cleanup."""
    global LATEST_JOB_ID
    with CANCEL_EVENTS_LOCK:
        cancel_ev = JOB_CANCEL_EVENTS.setdefault(job_id, threading.Event())
    _, _, owner_exp_dir = _owner_dirs(owner_id)

    def _is_cancelled() -> bool:
        return bool(cancel_ev.is_set())

    try:
        if _is_cancelled():
            _update_job(job_id, status="cancelled", message="Render cancelled before starting.", error="Cancelled by user")
            return
        os.makedirs(work_dir, exist_ok=True)
        resolved_tl = copy.deepcopy(timeline)
        resolved_tl["owner_id"] = owner_id
        if project_id:
            resolved_tl["project_id"] = project_id
        if resolved_tl.get("raw_footage"):
            resolved_raw = _resolve_raw_video_path(resolved_tl["raw_footage"], owner_id=owner_id)
            if resolved_raw:
                resolved_tl["raw_footage"] = resolved_raw
        for sc in resolved_tl.get("scenes") or []:
            if not isinstance(sc, dict):
                continue
            c_ref = sc.get("clip")
            if isinstance(c_ref, str) and c_ref.strip() and not c_ref.strip().startswith(("http://", "https://")):
                resolved_c = _resolve_media_ref_path(c_ref, owner_id=owner_id)
                if resolved_c:
                    sc["clip"] = resolved_c
            img_ref = sc.get("image")
            if isinstance(img_ref, str) and img_ref.strip() and not img_ref.strip().startswith(("http://", "https://")):
                resolved_i = _resolve_media_ref_path(img_ref, owner_id=owner_id)
                if resolved_i:
                    sc["image"] = resolved_i
        if isinstance(resolved_tl.get("reference"), dict):
            resolved_tl["reference"] = _normalize_reference_payload(resolved_tl["reference"], owner_id=owner_id)
        if isinstance(resolved_tl.get("music"), dict) and resolved_tl["music"].get("file"):
            resolved_music = _resolve_media_ref_path(str(resolved_tl["music"]["file"]), owner_id=owner_id)
            if resolved_music:
                resolved_tl["music"]["file"] = resolved_music

        # Stage 1: Resolving Assets (with 1 automatic exponential backoff retry on transient IO/network failures)
        _update_job(
            job_id,
            status="running",
            stage_id="assets",
            stage="Resolving Assets",
            progress=12,
            message="Resolving stock/procedural backgrounds, voiceover & license metadata...",
        )
        last_asset_exc: Optional[Exception] = None
        for attempt in range(2):
            if _is_cancelled():
                _update_job(job_id, status="cancelled", message="Render cancelled by user.", error="Cancelled by user")
                return
            try:
                resolved_tl = resolve_scene_assets(resolved_tl, work_dir=work_dir, config=CONFIG)
                last_asset_exc = None
                break
            except Exception as exc:
                last_asset_exc = exc
                if attempt == 0:
                    _update_job(job_id, progress=14, message="Transient asset error — retrying automatically with backoff...")
                    time.sleep(2.0)
        if last_asset_exc is not None:
            raise last_asset_exc

        if _is_cancelled():
            _update_job(job_id, status="cancelled", message="Render cancelled by user.", error="Cancelled by user")
            return

        _update_job(
            job_id,
            stage_id="audio",
            stage="Voiceover & Audio Mix",
            progress=32,
            message="Assets resolved. Preparing audio mix & speech timestamps...",
            timeline=copy.deepcopy(resolved_tl),
        )

        # Stage 2-4: Motion Renderer (Audio Mix -> Graphics/Captions -> H.264 Export + motion-sheet.png)
        def _on_render_progress(pct: int, stage_msg: str) -> None:
            if _is_cancelled():
                raise RuntimeError("Cancelled by user")
            msg_lower = str(stage_msg or "").lower()
            if "mix" in msg_lower or pct < 15:
                stage_id = "audio"
                stage_label = "Voiceover & Audio Mix"
                mapped_pct = 35 + int(round((pct / 15.0) * 12))
            elif pct < 82:
                stage_id = "graphics"
                stage_label = "Burning Motion Graphics & Captions"
                mapped_pct = 48 + int(round(((pct - 15) / 67.0) * 32))
            else:
                stage_id = "export"
                stage_label = "Final H.264 Export"
                mapped_pct = 82 + int(round(((pct - 82) / 18.0) * 12))
            mapped_pct = max(34, min(94, mapped_pct))
            _update_job(
                job_id,
                stage_id=stage_id,
                stage=stage_label,
                progress=mapped_pct,
                message=str(stage_msg),
            )

        render_res = render_timeline(
            resolved_tl,
            output_mp4=output_mp4,
            work_dir=work_dir,
            progress_cb=_on_render_progress,
        )

        # Stage 5: 8-Point QA Check
        _update_job(
            job_id,
            stage_id="qa",
            stage="QA Check",
            progress=96,
            message="Running 8-point QA checklist & ffprobe MP4 stream verification...",
        )
        qa_report = run_qa_checks(resolved_tl, output_mp4=output_mp4)
        resolved_tl["qa_report"] = qa_report

        timeline_filename = f"timeline_{job_id}.json"
        timeline_path = os.path.join(owner_exp_dir, timeline_filename)
        with open(timeline_path, "w", encoding="utf-8") as fh:
            json.dump(resolved_tl, fh, indent=2, ensure_ascii=False)

        sheet_abs = render_res.get("motion_sheet")
        sheet_url = _export_url_for_path(sheet_abs, owner_id=owner_id) if sheet_abs and os.path.exists(sheet_abs) else None
        ass_abs = render_res.get("ass_path")
        ass_url = _export_url_for_path(ass_abs, owner_id=owner_id) if ass_abs and os.path.exists(ass_abs) else None
        srt_abs = render_res.get("srt_path")
        if (not srt_abs or not os.path.exists(srt_abs)) and (resolved_tl.get("captions") or {}).get("enabled", True):
            words = list((resolved_tl.get("captions") or {}).get("word_timestamps") or [])
            if not words and resolved_tl.get("scenes"):
                words = build_word_timestamps(resolved_tl["scenes"])
            if words:
                stem = os.path.splitext(os.path.basename(output_mp4))[0]
                srt_cand = os.path.join(owner_exp_dir, f"{stem}_subtitles.srt")
                try:
                    srt_res = _generate_srt_safe(words, srt_cand, words_per_cue=4)
                    srt_abs = srt_res.get("path") or srt_cand
                    resolved_tl.setdefault("captions", {})["srt_path"] = srt_abs
                except Exception:
                    srt_abs = None
        srt_url = _export_url_for_path(srt_abs, owner_id=owner_id) if srt_abs and os.path.exists(srt_abs) else None

        xml_url: Optional[str] = None
        try:
            stem = os.path.splitext(os.path.basename(output_mp4))[0]
            xml_cand = os.path.join(owner_exp_dir, f"{stem}_premiere.xml")
            xml_res = generate_fcpxml_timeline(resolved_tl, xml_cand)
            xml_abs = xml_res.get("path") if isinstance(xml_res, dict) else xml_cand
            xml_url = _export_url_for_path(xml_abs or xml_cand, owner_id=owner_id)
        except Exception:
            xml_url = None

        output_url = _export_url_for_path(output_mp4, owner_id=owner_id)
        tl_url = _export_url_for_path(timeline_path, owner_id=owner_id)

        # Record durable export + project snapshot in SQLite
        exp_size = os.path.getsize(output_mp4) if os.path.isfile(output_mp4) else 0
        exp_dur = float(render_res.get("duration") or 0.0)
        exp_qual = str((resolved_tl.get("render_options") or {}).get("export_quality") or "1080p")
        proj_title = str(resolved_tl.get("project_title") or (resolved_tl.get("brief") or {}).get("topic") or f"Render {job_id}")
        try:
            intel_db.record_studio_export(
                owner_id=owner_id,
                job_id=job_id,
                mp4_path=output_mp4,
                mp4_url=str(output_url or "").split("?", 1)[0],
                project_id=project_id or str(resolved_tl.get("project_id") or ""),
                title=proj_title,
                duration=exp_dur,
                size_bytes=exp_size,
                quality=exp_qual,
                timeline=resolved_tl,
            )
            intel_db.save_studio_project(
                owner_id=owner_id,
                timeline=resolved_tl,
                project_id=project_id or resolved_tl.get("project_id"),
                title=proj_title,
                status="exported",
            )
        except Exception:
            pass

        with JOBS_LOCK:
            LATEST_JOB_ID = job_id

        _update_job(
            job_id,
            status="done",
            stage_id="qa",
            stage="QA Check",
            progress=100,
            message=f"Render & QA complete ({qa_report.get('passed_count', 0)}/{qa_report.get('total_checks', 8)} checks passed).",
            output_video=output_url,
            mp4_url=output_url,
            output_mp4=output_mp4,
            motion_sheet=sheet_url,
            motion_sheet_url=sheet_url,
            ass_url=ass_url,
            srt_url=srt_url,
            xml_url=xml_url,
            timeline_url=tl_url,
            timeline=_sign_timeline_media_urls(resolved_tl, owner_id),
            qa_report=qa_report,
            duration=exp_dur,
            error=None,
        )
    except Exception as exc:
        clean_err = security_utils.redact_sensitive(str(exc))
        status_final = "cancelled" if _is_cancelled() or "cancelled by user" in clean_err.lower() else "error"
        _update_job(
            job_id,
            status=status_final,
            message=("Render cancelled." if status_final == "cancelled" else f"Render failed: {clean_err}"),
            error=clean_err,
        )
        try:
            intel_db.log_error("render_worker", clean_err, {"job_id": job_id, "owner_id": owner_id})
        except Exception:
            pass
    finally:
        # Clean temporary render scratch intermediates while keeping final exports in owner_exp_dir
        try:
            if work_dir and os.path.isdir(work_dir):
                shutil.rmtree(work_dir, ignore_errors=True)
        except Exception:
            pass
        with CANCEL_EVENTS_LOCK:
            JOB_CANCEL_EVENTS.pop(job_id, None)


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class StudioHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        # Keep console logs readable without drowning stdout on 700ms polling
        path = getattr(self, "path", "")
        if path.startswith(("/api/job/", "/api/status/")):
            return
        super().log_message(format, *args)

    def _cors_origin(self) -> str:
        orig = str(self.headers.get("Origin") or "").strip().rstrip("/")
        if not orig:
            return "https://brandpilot-ai-gamma.vercel.app"
        if orig in _ALLOWED_CORS_ORIGINS:
            return orig
        if re.match(r"^https://brandpilot-[a-z0-9\-]+\.vercel\.app$", orig) or re.match(r"^http://(localhost|127\.0\.0\.1)(:\d+)?$", orig):
            return orig
        return "https://brandpilot-ai-gamma.vercel.app"

    def send_json(self, data: Dict[str, Any], status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Origin", self._cors_origin())
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Studio-Session")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_error_json(self, msg: str, status: int = 400, module: str = "server", extra: Optional[Dict[str, Any]] = None) -> None:
        err_id = f"err_{uuid.uuid4().hex[:8]}"
        clean_msg = security_utils.redact_sensitive(msg)
        try:
            intel_db.log_error(module, clean_msg, {"error_id": err_id, "status": status})
        except Exception:
            pass
        payload: Dict[str, Any] = {"success": False, "ok": False, "error": clean_msg, "error_id": err_id}
        if isinstance(extra, dict):
            payload.update(extra)
        self.send_json(payload, status=status)

    def _read_json_body(self) -> Dict[str, Any]:
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            return {}
        content_length = int(raw_len)
        if content_length <= 0:
            return {}
        if content_length > 20 * 1024 * 1024:
            raise ValueError("JSON payload exceeds 20 MB limit")
        raw = self.rfile.read(content_length)
        if not raw:
            return {}
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("JSON body must be an object")
        return parsed

    def serve_file(self, file_path: Optional[str], force_download: bool = False) -> None:
        if not file_path or not os.path.isfile(file_path):
            self.send_error(404, "File not found")
            return

        file_size = os.path.getsize(file_path)
        lower_path = file_path.lower()
        if lower_path.endswith((".srt", ".ass")):
            content_type = "text/plain; charset=utf-8"
        elif lower_path.endswith(".xml"):
            content_type = "application/xml; charset=utf-8"
        else:
            content_type = mimetypes.guess_type(file_path)[0] or "application/octet-stream"
        range_header = self.headers.get("Range")
        disp_header = None
        if force_download:
            fname = os.path.basename(file_path).replace('"', "")
            disp_header = f'attachment; filename="{fname}"'

        try:
            if range_header and file_size > 0 and range_header.strip().lower().startswith("bytes="):
                spec = range_header.strip()[6:].split(",", 1)[0].strip()
                if "-" not in spec:
                    self.send_error(416, "Invalid Range")
                    return
                start_s, end_s = spec.split("-", 1)
                if start_s == "":
                    # Suffix range bytes=-N
                    suffix = int(end_s)
                    start = max(0, file_size - suffix)
                    end = file_size - 1
                else:
                    start = int(start_s)
                    end = int(end_s) if end_s else file_size - 1

                if start < 0 or end >= file_size or start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{file_size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                length = (end - start) + 1
                self.send_response(206)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                self.send_header("Content-Length", str(length))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy", "sandbox; default-src 'none'")
                self.send_header("Access-Control-Allow-Origin", self._cors_origin())
                if disp_header:
                    self.send_header("Content-Disposition", disp_header)
                self.end_headers()

                remaining = length
                with open(file_path, "rb") as f:
                    f.seek(start)
                    while remaining > 0:
                        chunk = f.read(min(65536, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            else:
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(file_size))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy", "sandbox; default-src 'none'")
                self.send_header("Access-Control-Allow-Origin", self._cors_origin())
                if disp_header:
                    self.send_header("Content-Disposition", disp_header)
                self.end_headers()

                with open(file_path, "rb") as f:
                    while chunk := f.read(65536):
                        self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            # Normal when browser video player cancels range pre-fetch on seek
            pass

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Origin", self._cors_origin())
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Studio-Session")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def send_html(self, html_str: str, status: int = 200) -> None:
        raw = html_str.encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _require_kalaos_auth(self) -> Optional[str]:
        uid = kalaos_backend.verify_registered_token(self.headers.get("Authorization", ""))
        if uid:
            return uid
        self.send_json({"error": "unauthorized"}, 401)
        return None

    def _resolve_studio_owner(self, required: bool = True) -> Optional[str]:
        raw_auth = self.headers.get("Authorization") or self.headers.get("X-Studio-Session") or ""
        if not raw_auth:
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            raw_auth = (qs.get("token") or [""])[0]
        uid = kalaos_backend.verify_studio_token(raw_auth)
        if uid:
            return uid
        if required:
            self._send_error_json(
                "Studio session required. Refresh page or sign in.",
                status=401,
                module="studio_auth",
                extra={"code": "AUTH_REQUIRED"},
            )
        return None

    def _authorize_tenant_media(self, path_prefix: str, rel_path: str, query: Dict[str, List[str]]) -> Optional[str]:
        """Verify expiring HMAC signature OR authenticated owner header before serving /uploads or /exports."""
        clean_rel = urllib.parse.unquote(str(rel_path or "")).split("?", 1)[0].lstrip("/")
        if not clean_rel:
            return None
        full_url_path = f"{path_prefix.rstrip('/')}/{clean_rel}"
        sig = (query.get("sig") or [""])[0]
        exp_str = (query.get("exp") or [""])[0]
        q_uid = (query.get("uid") or [""])[0]
        if clean_rel.startswith("tenants/"):
            parts = clean_rel.split("/", 2)
            if len(parts) < 3:
                return None
            path_uid = security_utils.sanitize_owner_id(parts[1])
            inner_rel = parts[2]
            folder_kind = "uploads" if path_prefix == "/uploads" else "exports"
            cand = _safe_contained_path(os.path.join(TENANTS_DIR, path_uid, folder_kind), inner_rel)
            if not cand or not os.path.isfile(cand):
                return None
            if sig and security_utils.verify_media_signature(full_url_path, q_uid, exp_str, sig, kalaos_backend.AUTH_SECRET):
                if security_utils.sanitize_owner_id(q_uid) == path_uid:
                    return cand
            caller_uid = self._resolve_studio_owner(required=False)
            if caller_uid and security_utils.sanitize_owner_id(caller_uid) == path_uid:
                return cand
            self.send_error(403, "Forbidden")
            return "__FORBIDDEN__"
        root_dir = UPLOAD_DIR if path_prefix == "/uploads" else EXPORT_DIR
        cand = _safe_contained_path(root_dir, clean_rel)
        if not cand or not os.path.isfile(cand):
            return None
        if sig and security_utils.verify_media_signature(full_url_path, q_uid, exp_str, sig, kalaos_backend.AUTH_SECRET):
            return cand
        caller_uid = self._resolve_studio_owner(required=False)
        if caller_uid:
            return cand
        self.send_error(403, "Forbidden")
        return "__FORBIDDEN__"

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        force_download = query.get("download", ["0"])[0] in ("1", "true", "yes")

        if path in ("/", "/index.html"):
            bp_path = os.path.join(STATIC_DIR, "brandpilot.html")
            kalaos_path = os.path.join(STATIC_DIR, "kalaos.html")
            html_path = bp_path if os.path.isfile(bp_path) else (kalaos_path if os.path.isfile(kalaos_path) else os.path.join(STATIC_DIR, "index.html"))
            if not os.path.isfile(html_path):
                self.send_error(404, "Frontend missing")
                return
            with open(html_path, "rb") as f:
                content = f.read()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(content)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return

        if path in ("/studio", "/studio/"):
            html_path = os.path.join(STATIC_DIR, "index.html")
            if not os.path.isfile(html_path):
                self.send_error(404, "static/index.html missing")
                return
            with open(html_path, "rb") as f:
                content = f.read()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(content)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return

        if path == "/api/providers/status":
            self.send_json(llm_router.provider_status())
            return

        if path in ("/api/kit", "/kit"):
            h = (query.get("h") or [""])[0]
            self.send_html(kalaos_backend.render_kit_html(h))
            return

        if path in ("/api/scope", "/scope"):
            tok = (query.get("t") or [""])[0]
            self.send_html(kalaos_backend.render_scope_html(tok))
            return

        if path == "/api/instagram/callback":
            redir = kalaos_backend.ig_callback(query)
            self.send_response(302)
            self.send_header("Location", redir)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if path == "/api/state":
            uid = self._require_kalaos_auth()
            if not uid:
                return
            self.send_json(kalaos_backend.get_user_state(uid))
            return

        if path == "/api/trends":
            if not self._require_kalaos_auth():
                return
            fresh = (query.get("fresh") or ["0"])[0] == "1"
            code, payload = kalaos_backend.get_trends(fresh=fresh)
            self.send_json(payload, status=code)
            return

        if path == "/api/instagram/status":
            uid = self._require_kalaos_auth()
            if not uid:
                return
            self.send_json(kalaos_backend.ig_status(uid))
            return

        if path == "/api/instagram/posts":
            uid = self._require_kalaos_auth()
            if not uid:
                return
            posts = kalaos_backend.store.get(f"ig-posts:{uid}") or {"syncedAt": None, "posts": []}
            self.send_json(posts)
            return

        if path == "/api/instagram/insights":
            uid = self._require_kalaos_auth()
            if not uid:
                return
            import composio_service
            self.send_json(composio_service.get_instagram_insights_payload(uid))
            return

        if intel_api.handle_intel_get(self, path, query):
            return

        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if path in ("/health", "/api/health"):
            self.send_json({"ok": True, "status": "healthy", "python": sys.version.split()[0]})
            return

        if path == "/api/config":
            caps = _build_capabilities()
            pstat = llm_router.provider_status()
            fast_lbl = f"Multi-AI ({pstat['total_keys']} keys)" if pstat.get("configured") else CONFIG.get("FAST_MODEL")
            self.send_json({
                "success": True,
                "llm_base_url": CONFIG.get("LLM_BASE_URL"),
                "fast_model": fast_lbl,
                "smart_model": CONFIG.get("SMART_MODEL"),
                "freellmapi_reachable": _check_freellmapi_reachable(str(CONFIG.get("LLM_BASE_URL") or "")),
                "providers": pstat,
                "python_version": sys.version.split()[0],
                "capabilities": caps,
            })
            return

        if path == "/api/capabilities":
            caps = _build_capabilities()
            self.send_json({
                "success": True,
                "ok": True,
                "freellmapi_reachable": _check_freellmapi_reachable(str(CONFIG.get("LLM_BASE_URL") or "")),
                "python_version": sys.version.split()[0],
                "capabilities": caps,
                **caps,
            })
            return

        if path == "/api/broll/library":
            owner_id = self._resolve_studio_owner()
            if not owner_id:
                return
            self._handle_broll_library(owner_id)
            return

        if path == "/api/draft/latest":
            owner_id = self._resolve_studio_owner()
            if not owner_id:
                return
            self._handle_get_latest_draft(owner_id)
            return

        if path == "/api/projects":
            owner_id = self._resolve_studio_owner()
            if not owner_id:
                return
            self.send_json({"success": True, "ok": True, "projects": intel_db.list_studio_projects(owner_id)})
            return

        if path.startswith("/api/projects/"):
            owner_id = self._resolve_studio_owner()
            if not owner_id:
                return
            pid = path[len("/api/projects/"):].strip("/")
            proj = intel_db.get_studio_project(owner_id, pid, include_history=True)
            if not proj:
                self._send_error_json("Project not found or access denied", 404, "projects")
                return
            proj["timeline"] = _sign_timeline_media_urls(proj.get("timeline") or {}, owner_id)
            self.send_json({"success": True, "ok": True, "project": proj, "timeline": proj["timeline"]})
            return

        if path == "/api/exports":
            owner_id = self._resolve_studio_owner()
            if not owner_id:
                return
            items = intel_db.list_studio_exports(owner_id)
            for it in items:
                if it.get("mp4_url"):
                    it["mp4_url"] = _sign_media_url(it["mp4_url"], owner_id)
            self.send_json({"success": True, "ok": True, "exports": items})
            return

        if path == "/api/usage":
            owner_id = self._resolve_studio_owner()
            if not owner_id:
                return
            self.send_json({"success": True, "ok": True, **intel_db.get_owner_quota_usage(owner_id)})
            return

        if path == "/api/account/export":
            uid = self._require_kalaos_auth()
            if not uid:
                return
            payload = kalaos_backend.export_user_data(uid)
            payload["studio"] = intel_db.get_owner_quota_usage(uid)
            payload["projects"] = intel_db.list_studio_projects(uid)
            self.send_json({"success": True, "ok": True, "export": payload})
            return

        if path == "/api/skills":
            self.send_json({"success": True, "ok": True, "skills": _get_skills_payload()})
            return

        if path == "/api/voices":
            try:
                voices_data = list_supported_languages_and_voices(CONFIG)
            except Exception as exc:
                self._send_error_json(f"Failed to list voices: {exc}", 500, "voices")
                return
            self.send_json({"success": True, "ok": True, **voices_data})
            return

        if path.startswith("/uploads/"):
            rel = path[len("/uploads/"):]
            resolved = self._authorize_tenant_media("/uploads", rel, query)
            if resolved == "__FORBIDDEN__":
                return
            self.serve_file(resolved, force_download=force_download)
            return

        if path.startswith("/static/"):
            rel = path[len("/static/"):]
            self.serve_file(_safe_contained_path(STATIC_DIR, rel), force_download=False)
            return

        if path.startswith("/exports/"):
            rel = path[len("/exports/"):]
            resolved = self._authorize_tenant_media("/exports", rel, query)
            if resolved == "__FORBIDDEN__":
                return
            self.serve_file(resolved, force_download=force_download)
            return

        if path.startswith("/api/job/") or path.startswith("/api/status/"):
            owner_id = self._resolve_studio_owner()
            if not owner_id:
                return
            prefix = "/api/job/" if path.startswith("/api/job/") else "/api/status/"
            job_id = path[len(prefix):].strip("/")
            snap = _get_job_snapshot(job_id)
            if not snap or (snap.get("owner_id") and snap.get("owner_id") != owner_id):
                self._send_error_json(f"Job '{job_id}' not found", 404, "jobs")
                return
            if isinstance(snap.get("timeline"), dict):
                snap["timeline"] = _sign_timeline_media_urls(snap["timeline"], owner_id)
            self.send_json({"success": True, "ok": True, **snap})
            return

        if path == "/api/jobs":
            owner_id = self._resolve_studio_owner()
            if not owner_id:
                return
            with JOBS_LOCK:
                summaries = [
                    {
                        "job_id": jid,
                        "status": j.get("status"),
                        "progress": j.get("progress"),
                        "stage": j.get("stage"),
                        "project_id": j.get("project_id") or "",
                        "output_video": j.get("output_video"),
                    }
                    for jid, j in JOBS.items()
                    if j.get("owner_id") == owner_id
                ]
            self.send_json({"success": True, "jobs": summaries})
            return

        if path == "/api/qa":
            owner_id = self._resolve_studio_owner()
            if not owner_id:
                return
            req_job_id = query.get("job_id", [None])[0]
            if not req_job_id:
                with JOBS_LOCK:
                    owned_jobs = [jid for jid, j in JOBS.items() if j.get("owner_id") == owner_id and j.get("status") == "done"]
                    req_job_id = owned_jobs[-1] if owned_jobs else None
            if not req_job_id:
                self._send_error_json("No completed render job exists for this workspace", 404, "qa")
                return
            snap = _get_job_snapshot(req_job_id)
            if not snap or (snap.get("owner_id") and snap.get("owner_id") != owner_id) or not snap.get("timeline"):
                self._send_error_json(f"Job '{req_job_id}' not found or access denied", 404, "qa")
                return
            report = run_qa_checks(snap["timeline"], output_mp4=snap.get("output_mp4"))
            self.send_json({"success": True, "job_id": req_job_id, "qa_report": report, **report})
            return

        self.send_error(404, "Not Found")

    def do_PUT(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        if intel_api.handle_intel_write(self, "PUT", parsed.path, query):
            return
        if parsed.path == "/api/state":
            uid = self._require_kalaos_auth()
            if not uid:
                return
            try:
                body = self._read_json_body()
            except Exception as exc:
                self.send_json({"error": f"Invalid JSON: {exc}"}, 400)
                return
            kalaos_backend.set_user_state(uid, body if isinstance(body, dict) else {})
            self.send_json({"ok": True, "saved": True, "storage": kalaos_backend.store.mode()})
            return
        self.send_json({"error": f"Unknown endpoint: {parsed.path}"}, 404)

    def do_PATCH(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        if intel_api.handle_intel_write(self, "PATCH", parsed.path, query):
            return
        if parsed.path.startswith("/api/projects/"):
            owner_id = self._resolve_studio_owner()
            if not owner_id:
                return
            pid = parsed.path[len("/api/projects/"):].strip("/")
            try:
                data = self._read_json_body()
            except Exception as exc:
                self._send_error_json(f"Invalid JSON: {exc}", 400, "projects")
                return
            title = str(data.get("title") or "").strip()
            updated = intel_db.rename_studio_project(owner_id, pid, title) if title else None
            if not updated:
                self._send_error_json("Project not found or invalid title", 404, "projects")
                return
            self.send_json({"success": True, "ok": True, "project": updated})
            return
        self.send_json({"error": f"Unknown endpoint: {parsed.path}"}, 404)

    def do_DELETE(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        if intel_api.handle_intel_write(self, "DELETE", parsed.path, query):
            return
        if parsed.path.startswith("/api/projects/"):
            owner_id = self._resolve_studio_owner()
            if not owner_id:
                return
            pid = parsed.path[len("/api/projects/"):].strip("/")
            ok = intel_db.delete_studio_project(owner_id, pid)
            if not ok:
                self._send_error_json("Project not found or access denied", 404, "projects")
                return
            self.send_json({"success": True, "ok": True, "deleted": True, "projects": intel_db.list_studio_projects(owner_id)})
            return
        if parsed.path.startswith("/api/assets/"):
            owner_id = self._resolve_studio_owner()
            if not owner_id:
                return
            aid = parsed.path[len("/api/assets/"):].strip("/")
            removed = intel_db.delete_studio_asset(owner_id, aid)
            if not removed:
                self._send_error_json("Asset not found or access denied", 404, "assets")
                return
            rel_p = str(removed.get("rel_path") or "")
            resolved_p = _resolve_media_ref_path(rel_p, owner_id=owner_id)
            if resolved_p and os.path.isfile(resolved_p):
                try:
                    os.remove(resolved_p)
                except OSError:
                    pass
            self.send_json({"success": True, "ok": True, "deleted": True})
            return
        self.send_json({"error": f"Unknown endpoint: {parsed.path}"}, 404)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        if intel_api.handle_intel_write(self, "POST", path, query):
            return

        if path == "/api/register":
            try:
                data = self._read_json_body()
            except Exception as exc:
                self.send_json({"error": f"Invalid JSON: {exc}"}, 400)
                return
            code, payload = kalaos_backend.register_user(
                str(data.get("name") or ""),
                str(data.get("email") or ""),
                str(data.get("password") or ""),
            )
            self.send_json(payload, status=code)
            return

        if path == "/api/login":
            try:
                data = self._read_json_body()
            except Exception as exc:
                self.send_json({"error": f"Invalid JSON: {exc}"}, 400)
                return
            ip = (self.headers.get("X-Forwarded-For") or self.client_address[0] or "?").split(",")[0].strip()
            code, payload = kalaos_backend.login_user(
                ip,
                str(data.get("email") or ""),
                str(data.get("password") or ""),
            )
            self.send_json(payload, status=code)
            return

        if path == "/api/ai":
            if not self._require_kalaos_auth():
                return
            try:
                data = self._read_json_body()
            except Exception as exc:
                self.send_json({"error": f"Invalid JSON: {exc}"}, 400)
                return
            code, payload = kalaos_backend.run_ai_action(str(data.get("action") or ""), data.get("payload") or {}, cfg=CONFIG)
            self.send_json(payload, status=code)
            return

        if path == "/api/publish-kit":
            uid = self._require_kalaos_auth()
            if not uid:
                return
            try:
                data = self._read_json_body()
            except Exception as exc:
                self.send_json({"error": f"Invalid JSON: {exc}"}, 400)
                return
            kalaos_backend.publish_kit(uid, data or {})
            self.send_json({"published": True})
            return

        if path == "/api/scope":
            uid = self._require_kalaos_auth()
            if not uid:
                return
            try:
                data = self._read_json_body()
            except Exception as exc:
                self.send_json({"error": f"Invalid JSON: {exc}"}, 400)
                return
            self.send_json(kalaos_backend.create_scope(data or {}, owner_id=uid))
            return

        if path == "/api/studio/session":
            ip = (self.headers.get("X-Forwarded-For") or self.client_address[0] or "?").split(",")[0].strip()
            allowed, retry = intel_db.check_rate_limit(f"session:{ip}", limit=40, window_sec=60)
            if not allowed:
                self._send_error_json(f"Too many session requests — retry in {retry}s", 429, "rate_limit")
                return
            tok = kalaos_backend.sign_guest_token()
            uid = kalaos_backend.verify_studio_token(tok)
            self.send_json({"success": True, "ok": True, "token": tok, "owner_id": uid})
            return

        if path == "/api/account/delete":
            uid = self._require_kalaos_auth()
            if not uid:
                return
            res_kv = kalaos_backend.delete_user_account(uid)
            res_db = intel_db.delete_owner_workspace_data(uid)
            t_root = os.path.join(TENANTS_DIR, security_utils.sanitize_owner_id(uid))
            if os.path.isdir(t_root):
                shutil.rmtree(t_root, ignore_errors=True)
            self.send_json({"success": True, "ok": True, **res_kv, "records_deleted": res_db})
            return

        if path == "/api/instagram/sync":
            uid = self._require_kalaos_auth()
            if not uid:
                return
            import composio_service
            if composio_service.is_configured(uid):
                try:
                    conns = [c for c in composio_service.list_user_connections(uid) if c.get("toolkit") == "instagram" and c.get("status") == "ACTIVE"]
                    if conns:
                        res = composio_service.sync_instagram_account(uid)
                        self.send_json({"ok": True, "toolkit": "instagram", "count": res.get("post_count", 0), **res}, status=200)
                        return
                except Exception as exc:
                    err_s = str(exc)
                    is_exp = composio_service._is_auth_expired_error(err_s)
                    self.send_json({"ok": False, "error": err_s, "needsReconnect": is_exp, "tokenExpired": is_exp}, status=(401 if is_exp else 400))
                    return
            code, payload = kalaos_backend.ig_sync(uid)
            self.send_json(payload, status=code)
            return

        if path == "/api/instagram/disconnect":
            uid = self._require_kalaos_auth()
            if not uid:
                return
            kalaos_backend.store.set(f"ig-auth:{uid}", None)
            kalaos_backend.store.set(f"ig-posts:{uid}", None)
            self.send_json({"ok": True})
            return

        owner_id = self._resolve_studio_owner()
        if not owner_id:
            return

        allowed, retry = intel_db.check_rate_limit(f"studio:{owner_id}:{path}", limit=45, window_sec=60)
        if not allowed:
            self._send_error_json(f"Rate limit exceeded — retry in {retry}s", 429, "rate_limit")
            return

        if path == "/api/projects":
            try:
                data = self._read_json_body()
            except Exception as exc:
                self._send_error_json(f"Invalid JSON: {exc}", 400, "projects")
                return
            tl = data.get("timeline")
            if not isinstance(tl, dict):
                self._send_error_json("Missing 'timeline' object", 400, "projects")
                return
            saved, err = intel_db.save_studio_project(
                owner_id=owner_id,
                timeline=validate_timeline(tl),
                project_id=data.get("project_id"),
                title=data.get("title"),
                expected_version=data.get("expected_version"),
            )
            if err:
                self._send_error_json(err, 409 if "conflict" in err.lower() else 403, "projects")
                return
            self.send_json({"success": True, "ok": True, "project": saved})
            return

        if path.startswith("/api/projects/") and path.endswith("/duplicate"):
            pid = path[len("/api/projects/"):-len("/duplicate")].strip("/")
            dup = intel_db.duplicate_studio_project(owner_id, pid)
            if not dup:
                self._send_error_json("Project not found or access denied", 404, "projects")
                return
            self.send_json({"success": True, "ok": True, "project": dup, "projects": intel_db.list_studio_projects(owner_id)})
            return

        if path.startswith("/api/job/") and path.endswith("/cancel"):
            jid = path[len("/api/job/"):-len("/cancel")].strip("/")
            snap = _get_job_snapshot(jid)
            if not snap or (snap.get("owner_id") and snap.get("owner_id") != owner_id):
                self._send_error_json("Render job not found or access denied", 404, "jobs")
                return
            with CANCEL_EVENTS_LOCK:
                ev = JOB_CANCEL_EVENTS.setdefault(jid, threading.Event())
                ev.set()
            _update_job(jid, status="cancelled", message="Cancellation requested...", error="Cancelled by user")
            self.send_json({"success": True, "ok": True, "job_id": jid, "status": "cancelled"})
            return

        if path == "/api/autopilot/analyze":
            self._handle_autopilot_analyze(owner_id)
            return

        if path == "/api/upload":
            self._handle_upload(owner_id)
            return

        if path == "/api/upload_broll":
            self._handle_upload_broll(owner_id)
            return

        if path == "/api/broll/suggest":
            self._handle_broll_suggest(owner_id)
            return

        if path == "/api/broll/search":
            self._handle_broll_search()
            return

        if path == "/api/voice_preview":
            self._handle_voice_preview(owner_id)
            return

        if path == "/api/reference/extract":
            self._handle_reference_extract(owner_id)
            return

        if path == "/api/storyboard":
            self._handle_storyboard(owner_id)
            return

        if path in ("/api/storyboard/edit", "/api/storyboard/update"):
            self._handle_storyboard_edit(owner_id)
            return

        if path == "/api/render":
            self._handle_render(owner_id)
            return

        if path == "/api/clipper/analyze":
            self._handle_clipper_analyze(owner_id)
            return

        if path == "/api/copilot/edit":
            self._handle_copilot_edit(owner_id)
            return

        if path == "/api/captions/update":
            self._handle_captions_update(owner_id)
            return

        if path == "/api/export/xml":
            self._handle_export_xml(owner_id)
            return

        if path == "/api/qa":
            self._handle_qa_post(owner_id)
            return

        self.send_json({"success": False, "error": f"Unknown endpoint: {path}"}, 404)

    def _handle_voice_preview(self, owner_id: str) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self._send_error_json(f"Invalid JSON body: {exc}", 400, "voice_preview")
            return

        text = str(data.get("text") or "")
        language = str(data.get("language") or "hinglish")
        voice_id = str(data["voice_id"]).strip() if data.get("voice_id") else None
        voice_gender = str(data["voice_gender"]).strip() if data.get("voice_gender") else None

        _, _, owner_exp_dir = _owner_dirs(owner_id)
        preview_name = f"voice_preview_{uuid.uuid4().hex[:8]}.wav"
        output_wav = os.path.join(owner_exp_dir, preview_name)
        try:
            res = synthesize_voice_preview(
                text=text,
                language=language,
                voice_id=voice_id,
                output_wav=output_wav,
                config=CONFIG,
                voice_gender=voice_gender,
            )
        except Exception as exc:
            self._send_error_json(f"Voice preview failed: {exc}", 500, "voice_preview")
            return

        audio_url = _export_url_for_path(res.get("audio_path") or output_wav, owner_id=owner_id) if res.get("ok") else None
        ok = bool(res.get("ok") and audio_url)
        status = 200 if ok else 500
        self.send_json({
            "success": ok,
            "ok": ok,
            "audio_url": audio_url,
            "engine_used": res.get("engine_used"),
            "duration": res.get("duration", 0.0),
            "voice_id": res.get("voice_id"),
            "language": res.get("language"),
            "text": res.get("text"),
            "error": res.get("error"),
        }, status=status)

    def _handle_reference_extract(self, owner_id: str) -> None:
        content_type = self.headers.get("Content-Type", "")
        source_str = ""
        target_duration = 30.0
        use_viral_drop = True
        start_offset: Optional[float] = None
        reduce_vocals = False
        mimic_blueprint_override: Optional[bool] = None
        owner_up_dir, _, owner_exp_dir = _owner_dirs(owner_id)

        if "multipart/form-data" in content_type.lower():
            try:
                content_length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self._send_error_json("Invalid Content-Length", 400, "reference")
                return
            if content_length <= 0:
                self._send_error_json("Empty request body", 400, "reference")
                return
            if content_length > MAX_UPLOAD_BYTES:
                self._send_error_json("Reference upload exceeds 250 MB limit", 413, "reference")
                return

            raw_body = self.rfile.read(content_length)
            msg = BytesParser(policy=email_default_policy).parsebytes(
                f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin1") + raw_body
            )
            fields: Dict[str, str] = {}
            file_bytes: Optional[bytes] = None
            orig_filename = "reference.mp4"
            for part in msg.iter_parts():
                disp_name = str(part.get_param("name", header="Content-Disposition") or "")
                fname = part.get_filename()
                payload = part.get_payload(decode=True)
                if disp_name in ("reference", "file", "video", "audio") or fname:
                    if payload:
                        file_bytes = payload
                        orig_filename = fname or orig_filename
                elif disp_name and payload is not None:
                    fields[disp_name] = payload.decode("utf-8", errors="replace").strip()

            if file_bytes:
                ext = os.path.splitext(os.path.basename(orig_filename))[1].lower() or ".mp4"
                saved_name = f"refsrc_{uuid.uuid4().hex[:8]}{ext}"
                saved_path = os.path.join(owner_up_dir, saved_name)
                with open(saved_path, "wb") as f:
                    f.write(file_bytes)
                ok_v, err_v, _ = security_utils.validate_media_upload(
                    saved_path, ext, allow_image=False, allow_video=True, allow_audio=True, ffprobe_bin=FFPROBE_BIN
                )
                if not ok_v:
                    try:
                        os.remove(saved_path)
                    except OSError:
                        pass
                    self._send_error_json(err_v, 415, "reference")
                    return
                source_str = saved_path
            else:
                source_str = fields.get("url") or fields.get("source") or ""

            if fields.get("target_duration"):
                try:
                    target_duration = float(fields["target_duration"])
                except ValueError:
                    pass
            use_viral_drop = _parse_bool(fields.get("use_viral_drop"), True)
            if fields.get("start_offset") not in (None, "", "null"):
                try:
                    start_offset = float(fields["start_offset"])
                except ValueError:
                    start_offset = None
            reduce_vocals = _parse_bool(fields.get("reduce_vocals"), False)
            if "mimic_blueprint" in fields:
                mimic_blueprint_override = _parse_bool(fields.get("mimic_blueprint"), False)
        else:
            try:
                data = self._read_json_body()
            except Exception as exc:
                self._send_error_json(f"Invalid JSON body: {exc}", 400, "reference")
                return
            raw_src = str(data.get("url") or data.get("source") or "").strip()
            if raw_src and not raw_src.lower().startswith(("http://", "https://")):
                resolved_local = _resolve_media_ref_path(raw_src, owner_id=owner_id)
                if not resolved_local:
                    self._send_error_json(f"Reference file not found: {raw_src}", 404, "reference")
                    return
                source_str = resolved_local
            else:
                source_str = raw_src
            if data.get("target_duration") is not None:
                try:
                    target_duration = float(data["target_duration"])
                except (TypeError, ValueError):
                    pass
            use_viral_drop = _parse_bool(data.get("use_viral_drop"), True)
            if data.get("start_offset") not in (None, "", "null"):
                try:
                    start_offset = float(data["start_offset"])
                except (TypeError, ValueError):
                    start_offset = None
            reduce_vocals = _parse_bool(data.get("reduce_vocals"), False)
            if "mimic_blueprint" in data and data["mimic_blueprint"] is not None:
                mimic_blueprint_override = _parse_bool(data.get("mimic_blueprint"), False)

        if not source_str:
            self._send_error_json("Provide a reference URL or upload a video/audio file.", 400, "reference")
            return

        ref_id = uuid.uuid4().hex[:8]
        ref_work_dir = os.path.join(owner_exp_dir, f"ref_{ref_id}")
        try:
            res = extract_reference(
                source=source_str,
                work_dir=ref_work_dir,
                target_duration=target_duration,
                use_viral_drop=use_viral_drop,
                start_offset=start_offset,
                reduce_vocals=reduce_vocals,
            )
        except Exception as exc:
            self._send_error_json(f"Reference extraction crashed: {exc}", 500, "reference")
            return

        audio_url = _export_url_for_path(res.get("audio_path"), owner_id=owner_id)
        full_audio_url = _export_url_for_path(res.get("full_audio_path"), owner_id=owner_id)
        style_prof = res.get("style_profile") if isinstance(res.get("style_profile"), dict) else {}
        shot_breakdown = (
            res.get("shot_breakdown")
            if isinstance(res.get("shot_breakdown"), list)
            else (style_prof.get("shot_breakdown") if isinstance(style_prof.get("shot_breakdown"), list) else [])
        )
        viral_mechanism = str(res.get("viral_mechanism") or style_prof.get("viral_mechanism") or "")
        shot_blueprint = (
            res.get("shot_blueprint")
            if isinstance(res.get("shot_blueprint"), dict)
            else (style_prof.get("shot_blueprint") if isinstance(style_prof.get("shot_blueprint"), dict) else {})
        )
        mimic_blueprint = (
            mimic_blueprint_override
            if mimic_blueprint_override is not None
            else _parse_bool(res.get("mimic_blueprint", style_prof.get("mimic_blueprint")), False)
        )
        ok = bool(res.get("ok") and audio_url)
        payload = {
            "success": ok,
            **res,
            "audio_url": audio_url,
            "full_audio_url": full_audio_url,
            "shot_breakdown": shot_breakdown,
            "viral_mechanism": viral_mechanism,
            "shot_blueprint": shot_blueprint,
            "mimic_blueprint": mimic_blueprint,
        }
        self.send_json(payload, status=(200 if ok else 422))

    def _handle_upload(self, owner_id: str) -> None:
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type.lower():
            self._send_error_json("Expected multipart/form-data", 400, "upload")
            return

        try:
            content_length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._send_error_json("Invalid Content-Length", 400, "upload")
            return

        if content_length <= 0:
            self._send_error_json("Empty request body", 400, "upload")
            return
        if content_length > MAX_UPLOAD_BYTES:
            self._send_error_json("Upload exceeds 250 MB limit", 413, "upload")
            return

        quota = intel_db.get_owner_quota_usage(owner_id)
        if (quota.get("storage_bytes", 0) + content_length) > MAX_TENANT_STORAGE_BYTES:
            self._send_error_json("Workspace storage quota (1.5 GB) reached. Delete older projects/assets to upload more.", 413, "quota")
            return

        raw_body = self.rfile.read(content_length)
        msg = BytesParser(policy=email_default_policy).parsebytes(
            f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin1") + raw_body
        )

        file_bytes: Optional[bytes] = None
        orig_filename = "video.mp4"
        for part in msg.iter_parts():
            disp_name = part.get_param("name", header="Content-Disposition")
            if disp_name in ("video", "file") or part.get_filename():
                orig_filename = part.get_filename() or orig_filename
                payload = part.get_payload(decode=True)
                if payload:
                    file_bytes = payload
                    break

        if not file_bytes:
            self._send_error_json("No video file found in multipart upload", 400, "upload")
            return

        owner_up_dir, _, _ = _owner_dirs(owner_id)
        ext = os.path.splitext(os.path.basename(orig_filename))[1].lower() or ".mp4"
        unique_name = f"raw_{uuid.uuid4().hex[:8]}{ext}"
        saved_path = os.path.join(owner_up_dir, unique_name)

        with open(saved_path, "wb") as f:
            f.write(file_bytes)

        ok_v, err_v, v_meta = security_utils.validate_media_upload(
            saved_path, ext, allow_image=False, allow_video=True, allow_audio=False, ffprobe_bin=FFPROBE_BIN
        )
        if not ok_v:
            try:
                os.remove(saved_path)
            except OSError:
                pass
            self._send_error_json(err_v, 415, "upload_validation")
            return

        try:
            info = inspect_raw_video(saved_path)
        except Exception:
            info = get_media_info(saved_path)

        signed_url = _upload_url_for_path(saved_path, owner_id)
        rel_clean = (signed_url or f"/uploads/tenants/{security_utils.sanitize_owner_id(owner_id)}/{unique_name}").split("?", 1)[0]
        asset_rec = intel_db.record_studio_asset(
            owner_id=owner_id,
            kind="raw_video",
            stored_name=unique_name,
            orig_name=os.path.basename(orig_filename),
            rel_path=rel_clean,
            size_bytes=v_meta.get("size_bytes", len(file_bytes)),
            duration=float(info.get("duration") or v_meta.get("duration") or 0.0),
            width=int(info.get("width") or v_meta.get("width") or 1080),
            height=int(info.get("height") or v_meta.get("height") or 1920),
        )

        self.send_json({
            "success": True,
            "ok": True,
            "asset_id": asset_rec["id"],
            "filename": unique_name,
            "stored_name": unique_name,
            "path": rel_clean,
            "url": signed_url,
            "info": info,
        })

    def _handle_upload_broll(self, owner_id: str) -> None:
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type.lower():
            self._send_error_json("Expected multipart/form-data", 400, "upload_broll")
            return
        try:
            content_length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._send_error_json("Invalid Content-Length", 400, "upload_broll")
            return
        if content_length <= 0 or content_length > MAX_UPLOAD_BYTES:
            self._send_error_json("Invalid upload size (max 250 MB)", 413 if content_length > MAX_UPLOAD_BYTES else 400, "upload_broll")
            return

        quota = intel_db.get_owner_quota_usage(owner_id)
        if (quota.get("storage_bytes", 0) + content_length) > MAX_TENANT_STORAGE_BYTES:
            self._send_error_json("Workspace storage quota (1.5 GB) reached.", 413, "quota")
            return

        raw_body = self.rfile.read(content_length)
        msg = BytesParser(policy=email_default_policy).parsebytes(
            f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin1") + raw_body
        )

        _, owner_broll_dir, _ = _owner_dirs(owner_id)
        uploaded: List[Dict[str, Any]] = []
        rejected: List[str] = []
        for part in msg.iter_parts():
            fname = part.get_filename()
            payload = part.get_payload(decode=True)
            if not fname or not payload:
                continue
            ext = os.path.splitext(os.path.basename(fname))[1].lower() or ".mp4"
            unique_name = f"broll_{uuid.uuid4().hex[:8]}{ext}"
            saved_path = os.path.join(owner_broll_dir, unique_name)
            with open(saved_path, "wb") as f:
                f.write(payload)
            ok_v, err_v, v_meta = security_utils.validate_media_upload(
                saved_path, ext, allow_image=True, allow_video=True, allow_audio=False, ffprobe_bin=FFPROBE_BIN
            )
            if not ok_v:
                try:
                    os.remove(saved_path)
                except OSError:
                    pass
                rejected.append(f"{os.path.basename(fname)}: {err_v}")
                continue
            signed_url = _upload_url_for_path(saved_path, owner_id)
            rel_clean = (signed_url or "").split("?", 1)[0]
            is_img = v_meta.get("kind") == "image"
            if is_img:
                rec = intel_db.record_studio_asset(
                    owner_id=owner_id, kind="broll", stored_name=unique_name,
                    orig_name=os.path.basename(fname), rel_path=rel_clean,
                    size_bytes=v_meta.get("size_bytes", len(payload)),
                    duration=4.0, width=int(v_meta.get("width") or 1080), height=int(v_meta.get("height") or 1920),
                )
                uploaded.append({
                    "id": rec["id"],
                    "filename": os.path.basename(fname),
                    "stored_name": unique_name,
                    "path": rel_clean,
                    "url": signed_url,
                    "kind": "image",
                    "duration": 4.0,
                    "width": rec["width"],
                    "height": rec["height"],
                    "scenes": [],
                    "scene_engine": "image",
                })
            else:
                info = get_media_info(saved_path)
                sc_info = detect_scenes_pyscenedetect(saved_path)
                dur = float(info.get("duration") or v_meta.get("duration") or 0.0)
                rec = intel_db.record_studio_asset(
                    owner_id=owner_id, kind="broll", stored_name=unique_name,
                    orig_name=os.path.basename(fname), rel_path=rel_clean,
                    size_bytes=v_meta.get("size_bytes", len(payload)),
                    duration=dur, width=int(info.get("width") or 1080), height=int(info.get("height") or 1920),
                )
                uploaded.append({
                    "id": rec["id"],
                    "filename": os.path.basename(fname),
                    "stored_name": unique_name,
                    "path": rel_clean,
                    "url": signed_url,
                    "kind": "video",
                    "duration": dur,
                    "width": rec["width"],
                    "height": rec["height"],
                    "scenes": sc_info.get("scenes") or [],
                    "scene_engine": sc_info.get("engine", "none"),
                })

        if not uploaded:
            err_msg = "; ".join(rejected) if rejected else "No valid B-roll media files found in upload"
            self._send_error_json(err_msg, 415 if rejected else 400, "upload_broll")
            return
        self.send_json({"success": True, "ok": True, "clips": uploaded, "rejected": rejected})

    def _handle_broll_library(self, owner_id: str) -> None:
        _, owner_broll_dir, _ = _owner_dirs(owner_id)
        records = intel_db.list_studio_assets(owner_id, kind="broll", limit=60)
        items: List[Dict[str, Any]] = []
        seen_names = set()
        for r in records:
            fn = r.get("stored_name") or ""
            fp = os.path.join(owner_broll_dir, fn) if fn else ""
            if not fp or not os.path.isfile(fp):
                continue
            seen_names.add(fn)
            signed_url = _upload_url_for_path(fp, owner_id)
            rel_clean = (signed_url or r.get("rel_path") or "").split("?", 1)[0]
            ext = os.path.splitext(fn)[1].lower()
            is_img = ext in {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
            items.append({
                "id": r.get("id"),
                "filename": r.get("orig_name") or fn,
                "original_name": r.get("orig_name") or fn,
                "stored_name": fn,
                "path": rel_clean,
                "url": signed_url,
                "kind": "image" if is_img else "video",
                "duration": r.get("duration") or 4.0,
                "size_bytes": r.get("size_bytes") or os.path.getsize(fp),
            })
        # Also include files present directly in owner's isolated broll dir
        _IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
        _VID_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}
        for fn in sorted(os.listdir(owner_broll_dir), reverse=True):
            if fn in seen_names:
                continue
            fp = os.path.join(owner_broll_dir, fn)
            if not os.path.isfile(fp) or os.path.getsize(fp) < 32:
                continue
            ext = os.path.splitext(fn)[1].lower()
            if ext not in _IMG_EXTS and ext not in _VID_EXTS:
                continue
            is_img = ext in _IMG_EXTS
            dur = 4.0 if is_img else float(get_media_info(fp).get("duration") or 0.0)
            signed_url = _upload_url_for_path(fp, owner_id)
            rel_clean = (signed_url or "").split("?", 1)[0]
            items.append({
                "filename": fn,
                "stored_name": fn,
                "path": rel_clean,
                "url": signed_url,
                "kind": "image" if is_img else "video",
                "duration": round(dur, 2),
                "size_bytes": os.path.getsize(fp),
            })
        self.send_json({"success": True, "ok": True, "clips": items[:40]})

    def _handle_get_latest_draft(self, owner_id: str) -> None:
        proj = intel_db.get_latest_studio_project(owner_id)
        if not proj:
            self.send_json({"success": True, "ok": True, "project": None, "timeline": None})
            return
        tl = _sign_timeline_media_urls(proj.get("timeline") or {}, owner_id)
        self.send_json({"success": True, "ok": True, "project": proj, "timeline": tl})

    def _handle_broll_search(self) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self._send_error_json(f"Invalid JSON body: {exc}", 400, "broll_search")
            return
        q = str(data.get("query") or data.get("topic") or "").strip()
        try:
            limit = max(1, min(16, int(data.get("limit") or 8)))
        except (TypeError, ValueError):
            limit = 8
        try:
            res = search_stock_broll_candidates(q, config=CONFIG, limit=limit)
            self.send_json({"success": True, **res})
        except Exception as exc:
            self._send_error_json(f"Stock search failed: {exc}", 500, "broll_search")

    def _handle_broll_suggest(self, owner_id: str) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self._send_error_json(f"Invalid JSON body: {exc}", 400, "broll_suggest")
            return
        brief = _extract_brief_from_payload(data)
        topic = str(data.get("topic") or brief.get("topic") or "").strip()
        raw_ref = data.get("raw_filename") or data.get("filename") or data.get("raw_video_path") or data.get("raw_footage")
        raw_video_path = _resolve_raw_video_path(str(raw_ref), owner_id=owner_id) if raw_ref else None
        if not topic and not raw_video_path:
            self._send_error_json("Provide a topic or upload a raw video first.", 400, "broll_suggest")
            return
        try:
            res = suggest_broll_shots(topic=topic, brief=brief, raw_video_path=raw_video_path, config=CONFIG)
        except Exception as exc:
            self._send_error_json(f"B-roll suggestion failed: {exc}", 500, "broll_suggest")
            return
        self.send_json({"success": True, **res})

    def _handle_autopilot_analyze(self, owner_id: str) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self._send_error_json(f"Invalid JSON body: {exc}", 400, "autopilot")
            return
        brief = _extract_brief_from_payload(data)
        raw_ref = data.get("raw_filename") or data.get("filename") or data.get("raw_video_path") or data.get("raw_footage")
        raw_video_path = _resolve_raw_video_path(str(raw_ref), owner_id=owner_id) if raw_ref else None
        tl = data.get("timeline") if isinstance(data.get("timeline"), dict) else None
        try:
            rec = analyze_video_autopilot(raw_video_path=raw_video_path, brief=brief, timeline=tl, config=CONFIG)
            self.send_json({"success": True, **rec})
        except Exception as exc:
            self._send_error_json(f"Auto Pilot analysis failed: {exc}", 500, "autopilot")

    def _resolve_broll_list(self, raw_brolls: Any, owner_id: Optional[str] = None) -> List[Dict[str, Any]]:
        if not isinstance(raw_brolls, list):
            return []
        resolved: List[Dict[str, Any]] = []
        for item in raw_brolls:
            if isinstance(item, str):
                cand = _resolve_media_ref_path(item, owner_id=owner_id)
                if cand:
                    info = get_media_info(cand)
                    resolved.append({"path": cand, "filename": os.path.basename(cand), "duration": info.get("duration", 0.0), "scenes": []})
            elif isinstance(item, dict):
                ref = item.get("path") or item.get("url") or item.get("stored_name")
                cand = _resolve_media_ref_path(str(ref or ""), owner_id=owner_id)
                if cand:
                    copied = copy.deepcopy(item)
                    copied["path"] = cand
                    resolved.append(copied)
        return resolved

    def _handle_storyboard(self, owner_id: str) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self._send_error_json(f"Invalid JSON body: {exc}", 400, "storyboard")
            return

        brief = _extract_brief_from_payload(data)
        reference = _normalize_reference_payload(
            data.get("reference") if isinstance(data.get("reference"), dict) else brief.get("reference"),
            owner_id=owner_id,
        )
        if "mimic_blueprint" in data and data["mimic_blueprint"] is not None:
            reference = reference if isinstance(reference, dict) else {}
            reference["mimic_blueprint"] = _parse_bool(data.get("mimic_blueprint"), False)
        raw_ref = data.get("raw_filename") or data.get("filename") or data.get("raw_video_path") or data.get("raw_footage")
        raw_video_path: Optional[str] = None
        if raw_ref:
            raw_video_path = _resolve_raw_video_path(str(raw_ref), owner_id=owner_id)
            if not raw_video_path:
                self._send_error_json(f"Raw video not found: {raw_ref}", 404, "storyboard")
                return

        broll_clips = self._resolve_broll_list(data.get("broll_clips"), owner_id=owner_id)

        try:
            timeline = generate_storyboard(
                brief=brief,
                raw_video_path=raw_video_path,
                config=CONFIG,
                reference=reference,
                broll_clips=broll_clips,
            )
            if (timeline.get("reference") or {}).get("beat_sync") and (
                (timeline.get("reference") or {}).get("beat_times")
                or float((timeline.get("reference") or {}).get("bpm") or 0.0) > 0
                or (
                    (timeline.get("reference") or {}).get("mode") == "bgm_and_pacing"
                    and float((timeline.get("reference") or {}).get("detected_avg_cut_sec") or 0.0) > 0
                )
            ):
                timeline = align_scenes_to_beats(timeline)
        except Exception as exc:
            self._send_error_json(f"Storyboard generation failed: {exc}", 500, "storyboard")
            return

        proj_rec, _ = intel_db.save_studio_project(
            owner_id=owner_id,
            timeline=timeline,
            project_id=data.get("project_id") or timeline.get("project_id"),
            title=data.get("project_title") or brief.get("topic") or "Untitled Project",
        )
        saved_tl = (proj_rec or {}).get("timeline") or timeline
        _, _, owner_exp_dir = _owner_dirs(owner_id)
        draft_id = (proj_rec or {}).get("id") or f"sb_{uuid.uuid4().hex[:8]}"
        draft_name = f"storyboard_{draft_id}.json"
        draft_path = os.path.join(owner_exp_dir, draft_name)
        with open(draft_path, "w", encoding="utf-8") as fh:
            json.dump(saved_tl, fh, indent=2, ensure_ascii=False)

        self.send_json({
            "success": True,
            "draft_id": draft_id,
            "project_id": (proj_rec or {}).get("id"),
            "project": proj_rec,
            "timeline_url": _export_url_for_path(draft_path, owner_id=owner_id),
            "timeline": _sign_timeline_media_urls(saved_tl, owner_id),
        })

    def _handle_storyboard_edit(self, owner_id: str) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self._send_error_json(f"Invalid JSON body: {exc}", 400, "storyboard_edit")
            return

        timeline = data.get("timeline")
        edits = copy.deepcopy(data.get("edits")) if isinstance(data.get("edits"), dict) else {}
        if not isinstance(timeline, dict):
            self._send_error_json("Missing 'timeline' object", 400, "storyboard_edit")
            return

        for opt_key in (
            "brief",
            "music",
            "music_choice",
            "music_volume",
            "captions",
            "caption_style",
            "captions_enabled",
            "render_options",
            "theme",
            "voice_id",
            "voice_gender",
            "language",
            "transition_mode",
            "reference",
            "beat_sync",
            "skill_id",
            "trim_silences",
            "remove_fillers",
            "rewrite_script",
            "auto_pilot",
        ):
            if opt_key in data and opt_key not in edits:
                edits[opt_key] = copy.deepcopy(data[opt_key])

        if isinstance(edits.get("reference"), dict):
            edits["reference"] = _normalize_reference_payload(edits["reference"], owner_id=owner_id)
        if isinstance(timeline.get("reference"), dict):
            timeline["reference"] = _normalize_reference_payload(timeline["reference"], owner_id=owner_id)

        try:
            _sync_music_mismatch(timeline, edits, owner_id=owner_id)
            updated = apply_storyboard_edits(timeline, edits)
            if (edits.get("align_to_beats") or _parse_bool(data.get("align_to_beats"), False) or (updated.get("reference") or {}).get("beat_sync")) and (
                (updated.get("reference") or {}).get("beat_times")
                or float((updated.get("reference") or {}).get("bpm") or 0.0) > 0
                or (
                    (updated.get("reference") or {}).get("mode") == "bgm_and_pacing"
                    and float((updated.get("reference") or {}).get("detected_avg_cut_sec") or 0.0) > 0
                )
            ):
                if edits.get("align_to_beats") or _parse_bool(data.get("align_to_beats"), False) or "beat_sync" in edits or "reference" in edits:
                    updated = align_scenes_to_beats(updated)
        except Exception as exc:
            self._send_error_json(f"Failed to apply storyboard edits: {exc}", 400, "storyboard_edit")
            return

        proj_rec, err_p = intel_db.save_studio_project(
            owner_id=owner_id,
            timeline=updated,
            project_id=data.get("project_id") or updated.get("project_id"),
            title=data.get("title") or updated.get("project_title"),
            expected_version=data.get("expected_version"),
        )
        if err_p:
            self._send_error_json(err_p, 409 if "conflict" in err_p.lower() else 403, "storyboard_edit")
            return

        saved_tl = (proj_rec or {}).get("timeline") or updated
        self.send_json({
            "success": True,
            "project": proj_rec,
            "timeline": _sign_timeline_media_urls(saved_tl, owner_id),
        })

    def _handle_render(self, owner_id: str) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self._send_error_json(f"Invalid JSON body: {exc}", 400, "render")
            return

        quota = intel_db.get_owner_quota_usage(owner_id)
        if quota.get("renders_today", 0) >= quota.get("daily_render_limit", 25):
            self._send_error_json("Daily render quota reached for this workspace.", 429, "quota")
            return

        timeline = data.get("timeline")
        if not isinstance(timeline, dict):
            brief = _extract_brief_from_payload(data)
            reference = _normalize_reference_payload(
                data.get("reference") if isinstance(data.get("reference"), dict) else brief.get("reference"),
                owner_id=owner_id,
            )
            if "mimic_blueprint" in data and data["mimic_blueprint"] is not None:
                reference = reference if isinstance(reference, dict) else {}
                reference["mimic_blueprint"] = _parse_bool(data.get("mimic_blueprint"), False)
            raw_ref = data.get("raw_filename") or data.get("filename") or data.get("raw_video_path") or data.get("raw_footage")
            raw_video_path = _resolve_raw_video_path(str(raw_ref), owner_id=owner_id) if raw_ref else None
            if raw_ref and not raw_video_path:
                self._send_error_json(f"Raw video not found: {raw_ref}", 404, "render")
                return
            broll_clips = self._resolve_broll_list(data.get("broll_clips"), owner_id=owner_id)
            try:
                timeline = generate_storyboard(
                    brief=brief,
                    raw_video_path=raw_video_path,
                    config=CONFIG,
                    reference=reference,
                    broll_clips=broll_clips,
                )
            except Exception as exc:
                self._send_error_json(f"Storyboard generation failed: {exc}", 500, "render")
                return

        edits = copy.deepcopy(data.get("edits")) if isinstance(data.get("edits"), dict) else {}
        for opt_key in (
            "brief",
            "music",
            "music_choice",
            "music_volume",
            "captions",
            "caption_style",
            "captions_enabled",
            "render_options",
            "theme",
            "voice_id",
            "voice_gender",
            "language",
            "transition_mode",
            "reference",
            "beat_sync",
            "skill_id",
            "trim_silences",
            "remove_fillers",
            "rewrite_script",
            "auto_pilot",
        ):
            if opt_key in data and opt_key not in edits:
                edits[opt_key] = copy.deepcopy(data[opt_key])

        if isinstance(edits.get("reference"), dict):
            edits["reference"] = _normalize_reference_payload(edits["reference"], owner_id=owner_id)
        if isinstance(timeline.get("reference"), dict):
            timeline["reference"] = _normalize_reference_payload(timeline["reference"], owner_id=owner_id)

        try:
            _sync_music_mismatch(timeline, edits, owner_id=owner_id)
            prepared_tl = apply_storyboard_edits(timeline, edits) if edits else validate_timeline(timeline)
            if (prepared_tl.get("reference") or {}).get("beat_sync") and (
                "reference" in edits or "beat_sync" in edits or edits.get("align_to_beats")
            ) and (
                (prepared_tl.get("reference") or {}).get("beat_times")
                or float((prepared_tl.get("reference") or {}).get("bpm") or 0.0) > 0
            ):
                prepared_tl = align_scenes_to_beats(prepared_tl)
        except Exception as exc:
            self._send_error_json(f"Invalid timeline/edits: {exc}", 400, "render")
            return

        if not prepared_tl.get("scenes"):
            self._send_error_json("Timeline contains no scenes to render", 400, "render")
            return

        proj_rec, _ = intel_db.save_studio_project(
            owner_id=owner_id,
            timeline=prepared_tl,
            project_id=data.get("project_id") or prepared_tl.get("project_id"),
            title=data.get("project_title") or prepared_tl.get("project_title"),
            status="rendering",
        )
        project_id = str((proj_rec or {}).get("id") or prepared_tl.get("project_id") or "")

        # Duplicate active job prevention & per-owner active render check
        with JOBS_LOCK:
            owner_active = [
                j for j in JOBS.values()
                if j.get("owner_id") == owner_id and j.get("status") in ("queued", "running")
            ]
            for aj in owner_active:
                if project_id and aj.get("project_id") == project_id:
                    self.send_json({
                        "success": True,
                        "duplicate": True,
                        "job_id": aj["job_id"],
                        "status": aj["status"],
                        "poll_url": f"/api/job/{aj['job_id']}",
                    })
                    return
            if len(owner_active) >= 2:
                self._send_error_json("Maximum 2 active/queued renders per workspace. Please wait or cancel an active render.", 429, "render_queue")
                return

        _, _, owner_exp_dir = _owner_dirs(owner_id)
        job_id = uuid.uuid4().hex[:8]
        work_dir = os.path.join(owner_exp_dir, f"work_{job_id}")
        output_name = f"studio_{job_id}.mp4"
        output_mp4 = os.path.join(owner_exp_dir, output_name)

        with CANCEL_EVENTS_LOCK:
            JOB_CANCEL_EVENTS[job_id] = threading.Event()

        with JOBS_LOCK:
            JOBS[job_id] = {
                "job_id": job_id,
                "owner_id": owner_id,
                "project_id": project_id,
                "status": "queued",
                "stage_id": "assets",
                "stage": "Queued",
                "stages": _build_stage_list("assets", "running"),
                "progress": 5,
                "message": "Queued in bounded video render worker pool...",
                "output_video": None,
                "mp4_url": None,
                "output_mp4": None,
                "motion_sheet": None,
                "motion_sheet_url": None,
                "ass_url": None,
                "srt_url": None,
                "xml_url": None,
                "timeline_url": None,
                "timeline": prepared_tl,
                "qa_report": None,
                "duration": 0.0,
                "error": None,
                "boot_id": SERVER_BOOT_ID,
            }
            _persist_job_locked(job_id, JOBS[job_id])

        RENDER_EXECUTOR.submit(_run_render_job, job_id, prepared_tl, work_dir, output_mp4, owner_id, project_id)

        self.send_json({
            "success": True,
            "job_id": job_id,
            "project_id": project_id,
            "status": "queued",
            "poll_url": f"/api/job/{job_id}",
        })

    def _handle_clipper_analyze(self, owner_id: str) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self._send_error_json(f"Invalid JSON body: {exc}", 400, "clipper")
            return

        raw_ref = (
            data.get("raw_filename")
            or data.get("filename")
            or data.get("raw_video_path")
            or data.get("raw_footage")
        )
        if not raw_ref:
            self._send_error_json("Missing 'raw_filename'", 400, "clipper")
            return

        raw_video_path = _resolve_raw_video_path(str(raw_ref), owner_id=owner_id)
        if not raw_video_path:
            self._send_error_json(f"Raw video not found: {raw_ref}", 404, "clipper")
            return

        brief = _extract_brief_from_payload(data)
        try:
            max_clips = max(1, min(12, int(data.get("max_clips") or 5)))
        except (TypeError, ValueError):
            max_clips = 5

        try:
            res = clip_long_video_to_shorts(raw_video_path, brief=brief, max_clips=max_clips, config=CONFIG)
        except Exception as exc:
            self._send_error_json(f"Clipper analysis failed: {exc}", 500, "clipper")
            return

        if not isinstance(res, dict):
            self._send_error_json("Invalid response from clipper", 500, "clipper")
            return

        ok = bool(res.get("ok", True))
        payload = {
            "success": ok,
            "ok": ok,
            "duration": res.get("duration", 0.0),
            "transcript": res.get("transcript", ""),
            "silences_detected": res.get("silences_detected", 0),
            "clips": res.get("clips") or [],
            **res,
        }
        self.send_json(payload, status=(200 if ok else 422))

    def _handle_copilot_edit(self, owner_id: str) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self._send_error_json(f"Invalid JSON body: {exc}", 400, "copilot")
            return

        timeline = data.get("timeline")
        if not isinstance(timeline, dict) and data.get("job_id"):
            snap = _get_job_snapshot(str(data["job_id"]))
            if snap and (not snap.get("owner_id") or snap.get("owner_id") == owner_id) and isinstance(snap.get("timeline"), dict):
                timeline = snap["timeline"]
        if not isinstance(timeline, dict):
            self._send_error_json("Missing 'timeline' object", 400, "copilot")
            return

        command = str(data.get("command") or data.get("prompt") or "").strip()
        if not command:
            self._send_error_json("Missing 'command'", 400, "copilot")
            return

        try:
            tl_in = copy.deepcopy(timeline)
            if isinstance(tl_in.get("reference"), dict):
                tl_in["reference"] = _normalize_reference_payload(tl_in["reference"], owner_id=owner_id)
            validated_tl = validate_timeline(tl_in)
            res = copilot_edit_timeline(validated_tl, command, config=CONFIG)
        except Exception as exc:
            self._send_error_json(f"Copilot edit failed: {exc}", 500, "copilot")
            return

        if not isinstance(res, dict):
            self._send_error_json("Invalid response from copilot", 500, "copilot")
            return

        ok = bool(res.get("ok", True))
        updated_tl = res.get("timeline")
        if isinstance(updated_tl, dict):
            updated_tl = validate_timeline(updated_tl)
            intel_db.save_studio_project(
                owner_id=owner_id,
                timeline=updated_tl,
                project_id=data.get("project_id") or updated_tl.get("project_id"),
                title=updated_tl.get("project_title"),
            )
        else:
            updated_tl = validated_tl

        self.send_json({
            "success": ok,
            "ok": ok,
            "timeline": _sign_timeline_media_urls(updated_tl, owner_id),
            "summary": res.get("summary", ""),
            "changes": res.get("changes") or [],
        }, status=(200 if ok else 422))

    def _handle_captions_update(self, owner_id: str) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self._send_error_json(f"Invalid JSON body: {exc}", 400, "captions")
            return

        job_id = str(data.get("job_id") or "").strip()
        safe_jid = "".join(ch for ch in job_id if ch.isalnum() or ch in ("_", "-"))
        snap = _get_job_snapshot(job_id) if job_id else None
        if snap and snap.get("owner_id") and snap.get("owner_id") != owner_id:
            self._send_error_json("Job not found or access denied", 403, "captions")
            return

        _, _, owner_exp_dir = _owner_dirs(owner_id)
        timeline = data.get("timeline")
        if not isinstance(timeline, dict) and snap and isinstance(snap.get("timeline"), dict):
            timeline = snap["timeline"]
        if not isinstance(timeline, dict) and safe_jid:
            jid_path = os.path.join(owner_exp_dir, f"timeline_{safe_jid}.json")
            if os.path.isfile(jid_path):
                try:
                    with open(jid_path, "r", encoding="utf-8") as fh:
                        timeline = json.load(fh)
                except Exception:
                    timeline = None

        if not isinstance(timeline, dict):
            if job_id:
                self._send_error_json(f"Timeline for job_id '{job_id}' not found", 404, "captions")
                return
            if isinstance(data.get("word_timestamps"), list):
                timeline = validate_timeline({"captions": {"word_timestamps": data["word_timestamps"]}})
            else:
                self._send_error_json("Missing 'timeline' (or valid 'job_id')", 400, "captions")
                return

        tl = copy.deepcopy(timeline)
        captions = tl.get("captions") if isinstance(tl.get("captions"), dict) else {}
        tl["captions"] = captions

        if "word_timestamps" in data and isinstance(data["word_timestamps"], list):
            captions["word_timestamps"] = copy.deepcopy(data["word_timestamps"])
        if data.get("style") or data.get("caption_style"):
            new_style = str(data.get("style") or data.get("caption_style")).strip()
            captions["style"] = new_style
            if isinstance(tl.get("brief"), dict):
                tl["brief"]["caption_style"] = new_style
        if "captions_enabled" in data and data["captions_enabled"] is not None:
            captions["enabled"] = _parse_bool(data["captions_enabled"], True)
        elif "enabled" in data and data["enabled"] is not None:
            captions["enabled"] = _parse_bool(data["enabled"], True)
        font_size_override: Optional[int] = None
        if data.get("font_size") is not None:
            try:
                font_size_override = int(data["font_size"])
                captions["font_size"] = font_size_override
            except (TypeError, ValueError):
                font_size_override = None

        try:
            tl = validate_timeline(tl)
        except Exception as exc:
            self._send_error_json(f"Invalid timeline: {exc}", 400, "captions")
            return

        if font_size_override is not None:
            tl.setdefault("captions", {})["font_size"] = font_size_override

        words = list((tl.get("captions") or {}).get("word_timestamps") or [])
        if not words and tl.get("scenes"):
            words = build_word_timestamps(tl["scenes"])
            tl.setdefault("captions", {})["word_timestamps"] = words

        fmt = tl.get("format") if isinstance(tl.get("format"), dict) else {}
        width = int(fmt.get("width") or 1080)
        height = int(fmt.get("height") or 1920)
        theme = str((tl.get("brief") or {}).get("theme") or "creator-lime")
        cap_style = str((tl.get("captions") or {}).get("style") or "ae-pop-bounce")
        try:
            words_per_cue = max(1, min(10, int(data.get("words_per_cue") or 4)))
        except (TypeError, ValueError):
            words_per_cue = 4

        if safe_jid:
            srt_name = f"studio_{safe_jid}_subtitles.srt"
            ass_name = f"studio_{safe_jid}_subtitles.ass"
        else:
            tag = uuid.uuid4().hex[:8]
            srt_name = f"captions_{tag}.srt"
            ass_name = f"captions_{tag}.ass"

        srt_out = os.path.join(owner_exp_dir, srt_name)
        ass_out = os.path.join(owner_exp_dir, ass_name)

        try:
            srt_res = _generate_srt_safe(words, srt_out, words_per_cue=words_per_cue)
            srt_abs = srt_res.get("path") or srt_out
            ass_abs = generate_ass_subtitles(
                words,
                ass_out,
                width=width,
                height=height,
                style=cap_style,
                theme=theme,
            )
        except Exception as exc:
            self._send_error_json(f"Subtitle generation failed: {exc}", 500, "captions")
            return

        tl.setdefault("captions", {})["srt_path"] = srt_abs
        tl["captions"]["ass_path"] = ass_abs

        srt_url = _export_url_for_path(srt_abs, owner_id=owner_id)
        ass_url = _export_url_for_path(ass_abs, owner_id=owner_id)

        try:
            intel_db.save_studio_project(
                owner_id=owner_id,
                timeline=tl,
                project_id=data.get("project_id") or tl.get("project_id"),
                title=tl.get("project_title"),
            )
            if safe_jid:
                with open(os.path.join(owner_exp_dir, f"timeline_{safe_jid}.json"), "w", encoding="utf-8") as fh:
                    json.dump(tl, fh, indent=2, ensure_ascii=False)
                _update_job(safe_jid, timeline=tl, srt_url=srt_url, ass_url=ass_url)
        except Exception:
            pass

        self.send_json({
            "success": True,
            "ok": True,
            "timeline": _sign_timeline_media_urls(tl, owner_id),
            "srt_url": srt_url,
            "ass_url": ass_url,
            "cue_count": int(srt_res.get("cue_count") or 0),
        })

    def _handle_export_xml(self, owner_id: str) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self._send_error_json(f"Invalid JSON body: {exc}", 400, "xml_export")
            return

        job_id = str(data.get("job_id") or "").strip()
        safe_jid = "".join(ch for ch in job_id if ch.isalnum() or ch in ("_", "-"))
        snap = _get_job_snapshot(job_id) if job_id else None
        if snap and snap.get("owner_id") and snap.get("owner_id") != owner_id:
            self._send_error_json("Job not found or access denied", 403, "xml_export")
            return

        _, _, owner_exp_dir = _owner_dirs(owner_id)
        timeline = data.get("timeline")
        if not isinstance(timeline, dict) and snap and isinstance(snap.get("timeline"), dict):
            timeline = snap["timeline"]
        if not isinstance(timeline, dict) and safe_jid:
            jid_path = os.path.join(owner_exp_dir, f"timeline_{safe_jid}.json")
            if os.path.isfile(jid_path):
                try:
                    with open(jid_path, "r", encoding="utf-8") as fh:
                        timeline = json.load(fh)
                except Exception:
                    timeline = None
        if not isinstance(timeline, dict) and not job_id:
            latest_proj = intel_db.get_latest_studio_project(owner_id)
            if latest_proj and isinstance(latest_proj.get("timeline"), dict):
                timeline = latest_proj["timeline"]

        if not isinstance(timeline, dict):
            self._send_error_json(
                f"Timeline for job_id '{job_id}' not found" if job_id else "Missing 'timeline' (or active project)",
                404 if job_id else 400,
                "xml_export",
            )
            return

        try:
            tl_in = copy.deepcopy(timeline)
            if isinstance(tl_in.get("reference"), dict):
                tl_in["reference"] = _normalize_reference_payload(tl_in["reference"], owner_id=owner_id)
            validated_tl = validate_timeline(tl_in)
        except Exception as exc:
            self._send_error_json(f"Invalid timeline: {exc}", 400, "xml_export")
            return

        stem = f"studio_{safe_jid}" if safe_jid else f"timeline_{uuid.uuid4().hex[:8]}"
        xml_out = os.path.join(owner_exp_dir, f"{stem}_premiere.xml")
        try:
            xml_res = generate_fcpxml_timeline(validated_tl, xml_out)
        except Exception as exc:
            self._send_error_json(f"XML export failed: {exc}", 500, "xml_export")
            return

        xml_abs = xml_res.get("path") if isinstance(xml_res, dict) else xml_out
        xml_url = _export_url_for_path(xml_abs or xml_out, owner_id=owner_id)
        clip_count = int(xml_res.get("clip_count") or 0) if isinstance(xml_res, dict) else 0
        if safe_jid and xml_url:
            _update_job(safe_jid, xml_url=xml_url)

        self.send_json({
            "success": True,
            "ok": True,
            "xml_url": xml_url,
            "clip_count": clip_count,
        })

    def _handle_qa_post(self, owner_id: str) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self._send_error_json(f"Invalid JSON body: {exc}", 400, "qa")
            return

        job_id = data.get("job_id")
        snap = _get_job_snapshot(str(job_id)) if job_id else None
        if snap and snap.get("owner_id") and snap.get("owner_id") != owner_id:
            self._send_error_json("Job not found or access denied", 403, "qa")
            return

        timeline = data.get("timeline") if isinstance(data.get("timeline"), dict) else (snap.get("timeline") if snap else None)
        if not isinstance(timeline, dict):
            self._send_error_json("Missing 'timeline' (or valid 'job_id') for QA check", 400, "qa")
            return

        mp4_ref = data.get("output_mp4") or (snap.get("output_mp4") if snap else None)
        resolved_mp4 = _resolve_mp4_path(str(mp4_ref), owner_id=owner_id) if mp4_ref else None
        if mp4_ref and not resolved_mp4:
            self._send_error_json(f"MP4 file not found: {mp4_ref}", 404, "qa")
            return

        try:
            validated_tl = validate_timeline(timeline)
            report = run_qa_checks(validated_tl, output_mp4=resolved_mp4)
        except Exception as exc:
            self._send_error_json(f"QA check error: {exc}", 500, "qa")
            return

        self.send_json({"success": True, "qa_report": report, **report})


def run(port: int = 8000, host: Optional[str] = None) -> None:
    intel_db.init_db()
    intel_calendar.scheduler.start()
    bind_host = host or os.environ.get("HOST", "0.0.0.0")
    server_address = (bind_host, port)
    httpd = ThreadedHTTPServer(server_address, StudioHandler)
    display_host = "localhost" if bind_host == "0.0.0.0" else bind_host
    print("\n=======================================================")
    print("🎬 BRIEF SE VIDEO — AI DIRECTOR STUDIO IS LIVE!")
    print(f"👉 Studio UI:    http://{display_host}:{port} (bound {bind_host}:{port})")
    print(f"🔗 LLM Base URL: {CONFIG.get('LLM_BASE_URL')}")
    print(f"🐍 Python:       {sys.version.split()[0]}")
    print("=======================================================\n", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        httpd.server_close()


if __name__ == "__main__":
    listen_port = int(os.environ.get("PORT", "8000"))
    if len(sys.argv) > 1:
        listen_port = int(sys.argv[1])
    run(listen_port)
