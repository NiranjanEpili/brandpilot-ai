"""Brief se Video — Hybrid AI Director Studio Web Server (Python 3.15 compatible)."""

from __future__ import annotations

import copy
from email.parser import BytesParser
from email.policy import default as email_default_policy
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import mimetypes
import os
from socketserver import ThreadingMixIn
import shutil
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, List, Optional, Tuple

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
    get_pro_edit_skills,
    make_license_meta,
    run_qa_checks,
    utc_now_iso,
    validate_timeline,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
JOBS_DIR = os.path.join(DATA_DIR, "jobs")
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
EXPORT_DIR = os.path.join(BASE_DIR, "exports")
STATIC_DIR = os.path.join(BASE_DIR, "static")

os.makedirs(JOBS_DIR, exist_ok=True)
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

MAX_UPLOAD_BYTES = 1024 * 1024 * 1024  # 1 GB safety limit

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
    cleaned = urllib.parse.unquote(str(rel_or_url_path or "")).lstrip("/")
    if not cleaned:
        return None
    base_real = os.path.realpath(base_dir)
    target_real = os.path.realpath(os.path.join(base_real, cleaned))
    if target_real == base_real or not target_real.startswith(base_real + os.sep):
        return None
    return target_real


def _resolve_raw_video_path(raw_ref: Optional[str]) -> Optional[str]:
    """Resolve a raw footage filename or path to an existing file in uploads/ or workspace."""
    if not raw_ref or not isinstance(raw_ref, str):
        return None
    raw = raw_ref.strip()
    if not raw:
        return None

    if raw.startswith("/uploads/"):
        raw = raw[len("/uploads/"):]

    # Prefer uploads/<basename>
    upload_candidate = _safe_contained_path(UPLOAD_DIR, os.path.basename(raw))
    if upload_candidate and os.path.isfile(upload_candidate):
        return upload_candidate

    # Allow explicit existing path within BASE_DIR
    base_real = os.path.realpath(BASE_DIR)
    cand_real = os.path.realpath(raw if os.path.isabs(raw) else os.path.join(base_real, raw))
    if cand_real.startswith(base_real + os.sep) and os.path.isfile(cand_real):
        return cand_real
    return None


def _resolve_mp4_path(mp4_ref: Optional[str]) -> Optional[str]:
    """Resolve an /exports/... URL or filesystem path to an existing MP4 path."""
    if not mp4_ref or not isinstance(mp4_ref, str):
        return None
    raw = mp4_ref.strip()
    if not raw:
        return None
    if raw.startswith("/exports/"):
        cand = _safe_contained_path(EXPORT_DIR, raw[len("/exports/"):])
        return cand if (cand and os.path.isfile(cand)) else None
    base_real = os.path.realpath(BASE_DIR)
    cand_real = os.path.realpath(raw if os.path.isabs(raw) else os.path.join(base_real, raw))
    if cand_real.startswith(base_real + os.sep) and os.path.isfile(cand_real):
        return cand_real
    return None


def _resolve_media_ref_path(media_ref: Optional[str]) -> Optional[str]:
    """Resolve an /exports/..., /uploads/..., or workspace-contained path safely."""
    if not media_ref or not isinstance(media_ref, str):
        return None
    raw = media_ref.strip()
    if not raw:
        return None
    if raw.startswith("/exports/"):
        cand = _safe_contained_path(EXPORT_DIR, raw[len("/exports/"):])
        return cand if (cand and os.path.isfile(cand)) else None
    if raw.startswith("/uploads/"):
        cand = _safe_contained_path(UPLOAD_DIR, raw[len("/uploads/"):])
        return cand if (cand and os.path.isfile(cand)) else None
    base_real = os.path.realpath(BASE_DIR)
    cand_real = os.path.realpath(raw if os.path.isabs(raw) else os.path.join(base_real, raw))
    if cand_real.startswith(base_real + os.sep) and os.path.isfile(cand_real):
        return cand_real
    return None


def _export_url_for_path(abs_path: Optional[str]) -> Optional[str]:
    """Convert a filesystem path inside EXPORT_DIR to its /exports/... URL."""
    if not abs_path or not os.path.isfile(abs_path):
        return None
    export_real = os.path.realpath(EXPORT_DIR)
    target_real = os.path.realpath(abs_path)
    if target_real.startswith(export_real + os.sep):
        rel = os.path.relpath(target_real, export_real).replace(os.sep, "/")
        return f"/exports/{rel}"
    return None


def _normalize_reference_payload(ref: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Resolve media paths and preserve Viral Decomposer / ReelMimic blueprint fields."""
    if not isinstance(ref, dict):
        return None
    out = copy.deepcopy(ref)
    for key in ("audio_path", "full_audio_path"):
        val = out.get(key)
        if isinstance(val, str) and val.strip():
            resolved = _resolve_media_ref_path(val)
            if resolved:
                out[key] = resolved
    if not out.get("audio_path") and isinstance(out.get("audio_url"), str):
        resolved = _resolve_media_ref_path(out["audio_url"])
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


def _sync_music_mismatch(timeline: Dict[str, Any], edits: Dict[str, Any]) -> None:
    """Ensure changing music.choice clears mismatched cached file/license without wiping custom/reference tracks."""
    if isinstance(edits.get("music"), dict) and edits["music"].get("file"):
        resolved_custom = _resolve_media_ref_path(str(edits["music"]["file"]))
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
            resolved_existing = _resolve_media_ref_path(existing_file)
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


def _run_render_job(job_id: str, timeline: Dict[str, Any], work_dir: str, output_mp4: str) -> None:
    """Background worker executing Steps 4-8 (Assets -> Audio -> Render -> QA)."""
    global LATEST_JOB_ID
    try:
        os.makedirs(work_dir, exist_ok=True)
        resolved_tl = copy.deepcopy(timeline)
        if resolved_tl.get("raw_footage"):
            resolved_raw = _resolve_raw_video_path(resolved_tl["raw_footage"])
            if resolved_raw:
                resolved_tl["raw_footage"] = resolved_raw
        for sc in resolved_tl.get("scenes") or []:
            if not isinstance(sc, dict):
                continue
            c_ref = sc.get("clip")
            if isinstance(c_ref, str) and c_ref.strip() and not c_ref.strip().startswith(("http://", "https://")):
                resolved_c = _resolve_media_ref_path(c_ref)
                if resolved_c:
                    sc["clip"] = resolved_c
            img_ref = sc.get("image")
            if isinstance(img_ref, str) and img_ref.strip() and not img_ref.strip().startswith(("http://", "https://")):
                resolved_i = _resolve_media_ref_path(img_ref)
                if resolved_i:
                    sc["image"] = resolved_i
        if isinstance(resolved_tl.get("reference"), dict):
            resolved_tl["reference"] = _normalize_reference_payload(resolved_tl["reference"])
        if isinstance(resolved_tl.get("music"), dict) and resolved_tl["music"].get("file"):
            resolved_music = _resolve_media_ref_path(str(resolved_tl["music"]["file"]))
            if resolved_music:
                resolved_tl["music"]["file"] = resolved_music

        # Stage 1: Resolving Assets + TTS Voiceover + License Metadata
        _update_job(
            job_id,
            status="running",
            stage_id="assets",
            stage="Resolving Assets",
            progress=12,
            message="Resolving stock/procedural backgrounds, TTS voiceover & license metadata...",
        )
        resolved_tl = resolve_scene_assets(resolved_tl, work_dir=work_dir, config=CONFIG)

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
        timeline_path = os.path.join(EXPORT_DIR, timeline_filename)
        with open(timeline_path, "w", encoding="utf-8") as fh:
            json.dump(resolved_tl, fh, indent=2, ensure_ascii=False)

        latest_timeline_path = os.path.join(EXPORT_DIR, "timeline.json")
        with open(latest_timeline_path, "w", encoding="utf-8") as fh:
            json.dump(resolved_tl, fh, indent=2, ensure_ascii=False)

        sheet_abs = render_res.get("motion_sheet")
        sheet_url = f"/exports/{os.path.basename(sheet_abs)}" if sheet_abs and os.path.exists(sheet_abs) else None
        ass_abs = render_res.get("ass_path")
        ass_url = f"/exports/{os.path.basename(ass_abs)}" if ass_abs and os.path.exists(ass_abs) else None
        srt_abs = render_res.get("srt_path")
        if (not srt_abs or not os.path.exists(srt_abs)) and (resolved_tl.get("captions") or {}).get("enabled", True):
            words = list((resolved_tl.get("captions") or {}).get("word_timestamps") or [])
            if not words and resolved_tl.get("scenes"):
                words = build_word_timestamps(resolved_tl["scenes"])
            if words:
                stem = os.path.splitext(os.path.basename(output_mp4))[0]
                srt_name = "subtitles.srt" if stem in ("output", "final", "render") else f"{stem}_subtitles.srt"
                srt_cand = os.path.join(EXPORT_DIR, srt_name)
                try:
                    srt_res = _generate_srt_safe(words, srt_cand, words_per_cue=4)
                    srt_abs = srt_res.get("path") or srt_cand
                    resolved_tl.setdefault("captions", {})["srt_path"] = srt_abs
                except Exception:
                    srt_abs = None
        srt_url = f"/exports/{os.path.basename(srt_abs)}" if srt_abs and os.path.exists(srt_abs) else None

        xml_url: Optional[str] = None
        try:
            stem = os.path.splitext(os.path.basename(output_mp4))[0]
            xml_name = f"{stem}_premiere.xml"
            xml_cand = os.path.join(EXPORT_DIR, xml_name)
            xml_res = generate_fcpxml_timeline(resolved_tl, xml_cand)
            xml_abs = xml_res.get("path") if isinstance(xml_res, dict) else xml_cand
            xml_url = _export_url_for_path(xml_abs or xml_cand)
        except Exception:
            xml_url = None

        output_url = f"/exports/{os.path.basename(output_mp4)}"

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
            timeline_url=f"/exports/{timeline_filename}",
            timeline=resolved_tl,
            qa_report=qa_report,
            duration=render_res.get("duration", 0.0),
            error=None,
        )
    except Exception as exc:
        _update_job(
            job_id,
            status="error",
            message=f"Render failed: {exc}",
            error=str(exc),
        )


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

    def send_json(self, data: Dict[str, Any], status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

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
                self.send_header("Access-Control-Allow-Origin", "*")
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
                self.send_header("Access-Control-Allow-Origin", "*")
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
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def send_html(self, html_str: str, status: int = 200) -> None:
        raw = html_str.encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _require_kalaos_auth(self) -> Optional[str]:
        uid = kalaos_backend.verify_token(self.headers.get("Authorization", ""))
        if uid:
            return uid
        self.send_json({"error": "unauthorized"}, 401)
        return None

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
            self._handle_broll_library()
            return

        if path == "/api/draft/latest":
            self._handle_get_latest_draft()
            return

        if path == "/api/skills":
            self.send_json({"success": True, "ok": True, "skills": _get_skills_payload()})
            return

        if path == "/api/voices":
            try:
                voices_data = list_supported_languages_and_voices(CONFIG)
            except Exception as exc:
                self.send_json({"success": False, "ok": False, "error": f"Failed to list voices: {exc}"}, 500)
                return
            self.send_json({"success": True, "ok": True, **voices_data})
            return

        if path.startswith("/uploads/"):
            rel = path[len("/uploads/"):]
            self.serve_file(_safe_contained_path(UPLOAD_DIR, rel), force_download=force_download)
            return

        if path.startswith("/static/"):
            rel = path[len("/static/"):]
            self.serve_file(_safe_contained_path(STATIC_DIR, rel), force_download=False)
            return

        if path.startswith("/exports/"):
            rel = path[len("/exports/"):]
            self.serve_file(_safe_contained_path(EXPORT_DIR, rel), force_download=force_download)
            return

        if path.startswith("/api/job/") or path.startswith("/api/status/"):
            prefix = "/api/job/" if path.startswith("/api/job/") else "/api/status/"
            job_id = path[len(prefix):].strip("/")
            snap = _get_job_snapshot(job_id)
            if not snap:
                self.send_json({"success": False, "ok": False, "error": f"Job '{job_id}' not found"}, 404)
                return
            self.send_json({"success": True, "ok": True, **snap})
            return

        if path == "/api/jobs":
            with JOBS_LOCK:
                summaries = [
                    {
                        "job_id": jid,
                        "status": j.get("status"),
                        "progress": j.get("progress"),
                        "stage": j.get("stage"),
                        "output_video": j.get("output_video"),
                    }
                    for jid, j in JOBS.items()
                ]
            self.send_json({"success": True, "jobs": summaries})
            return

        if path == "/api/qa":
            req_job_id = query.get("job_id", [None])[0] or LATEST_JOB_ID
            if not req_job_id:
                self.send_json({"success": False, "error": "No job_id provided and no completed jobs exist"}, 404)
                return
            snap = _get_job_snapshot(req_job_id)
            if not snap or not snap.get("timeline"):
                self.send_json({"success": False, "error": f"Job '{req_job_id}' not found or missing timeline"}, 404)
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
        self.send_json({"error": f"Unknown endpoint: {parsed.path}"}, 404)

    def do_DELETE(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        if intel_api.handle_intel_write(self, "DELETE", parsed.path, query):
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
            if not self._require_kalaos_auth():
                return
            try:
                data = self._read_json_body()
            except Exception as exc:
                self.send_json({"error": f"Invalid JSON: {exc}"}, 400)
                return
            self.send_json(kalaos_backend.create_scope(data or {}))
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

        if path == "/api/upload":
            self._handle_upload()
            return

        if path == "/api/upload_broll":
            self._handle_upload_broll()
            return

        if path == "/api/broll/suggest":
            self._handle_broll_suggest()
            return

        if path == "/api/broll/search":
            self._handle_broll_search()
            return

        if path == "/api/voice_preview":
            self._handle_voice_preview()
            return

        if path == "/api/reference/extract":
            self._handle_reference_extract()
            return

        if path == "/api/storyboard":
            self._handle_storyboard()
            return

        if path in ("/api/storyboard/edit", "/api/storyboard/update"):
            self._handle_storyboard_edit()
            return

        if path == "/api/render":
            self._handle_render()
            return

        if path == "/api/clipper/analyze":
            self._handle_clipper_analyze()
            return

        if path == "/api/copilot/edit":
            self._handle_copilot_edit()
            return

        if path == "/api/captions/update":
            self._handle_captions_update()
            return

        if path == "/api/export/xml":
            self._handle_export_xml()
            return

        if path == "/api/qa":
            self._handle_qa_post()
            return

        self.send_json({"success": False, "error": f"Unknown endpoint: {path}"}, 404)

    def _handle_voice_preview(self) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self.send_json({"success": False, "ok": False, "error": f"Invalid JSON body: {exc}"}, 400)
            return

        text = str(data.get("text") or "")
        language = str(data.get("language") or "hinglish")
        voice_id = str(data["voice_id"]).strip() if data.get("voice_id") else None
        voice_gender = str(data["voice_gender"]).strip() if data.get("voice_gender") else None

        preview_name = f"voice_preview_{uuid.uuid4().hex[:8]}.wav"
        output_wav = os.path.join(EXPORT_DIR, preview_name)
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
            self.send_json({"success": False, "ok": False, "error": f"Voice preview failed: {exc}"}, 500)
            return

        audio_url = _export_url_for_path(res.get("audio_path") or output_wav) if res.get("ok") else None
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

    def _handle_reference_extract(self) -> None:
        content_type = self.headers.get("Content-Type", "")
        source_str = ""
        target_duration = 30.0
        use_viral_drop = True
        start_offset: Optional[float] = None
        reduce_vocals = False
        mimic_blueprint_override: Optional[bool] = None

        if "multipart/form-data" in content_type.lower():
            try:
                content_length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self.send_json({"success": False, "ok": False, "error": "Invalid Content-Length"}, 400)
                return
            if content_length <= 0:
                self.send_json({"success": False, "ok": False, "error": "Empty request body"}, 400)
                return
            if content_length > MAX_UPLOAD_BYTES:
                self.send_json({"success": False, "ok": False, "error": "Reference upload exceeds 1 GB limit"}, 413)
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
                saved_path = os.path.join(UPLOAD_DIR, saved_name)
                with open(saved_path, "wb") as f:
                    f.write(file_bytes)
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
                self.send_json({"success": False, "ok": False, "error": f"Invalid JSON body: {exc}"}, 400)
                return
            raw_src = str(data.get("url") or data.get("source") or "").strip()
            if raw_src and not raw_src.lower().startswith(("http://", "https://")):
                resolved_local = _resolve_media_ref_path(raw_src)
                if not resolved_local:
                    self.send_json({"success": False, "ok": False, "error": f"Reference file not found: {raw_src}"}, 404)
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
            self.send_json({"success": False, "ok": False, "error": "Provide a reference URL or upload a video/audio file."}, 400)
            return

        ref_id = uuid.uuid4().hex[:8]
        ref_work_dir = os.path.join(EXPORT_DIR, f"ref_{ref_id}")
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
            self.send_json({"success": False, "ok": False, "error": f"Reference extraction crashed: {exc}"}, 500)
            return

        audio_url = _export_url_for_path(res.get("audio_path"))
        full_audio_url = _export_url_for_path(res.get("full_audio_path"))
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

    def _handle_upload(self) -> None:
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type.lower():
            self.send_json({"success": False, "error": "Expected multipart/form-data"}, 400)
            return

        try:
            content_length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.send_json({"success": False, "error": "Invalid Content-Length"}, 400)
            return

        if content_length <= 0:
            self.send_json({"success": False, "error": "Empty request body"}, 400)
            return
        if content_length > MAX_UPLOAD_BYTES:
            self.send_json({"success": False, "error": "Upload exceeds 1 GB limit"}, 413)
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
            self.send_json({"success": False, "error": "No video file found in multipart upload"}, 400)
            return

        ext = os.path.splitext(os.path.basename(orig_filename))[1].lower() or ".mp4"
        unique_name = f"raw_{uuid.uuid4().hex[:8]}{ext}"
        saved_path = os.path.join(UPLOAD_DIR, unique_name)

        with open(saved_path, "wb") as f:
            f.write(file_bytes)

        try:
            info = inspect_raw_video(saved_path)
        except Exception:
            info = get_media_info(saved_path)

        self.send_json({
            "success": True,
            "filename": unique_name,
            "path": saved_path,
            "url": f"/uploads/{unique_name}",
            "info": info,
        })

    def _handle_upload_broll(self) -> None:
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type.lower():
            self.send_json({"success": False, "error": "Expected multipart/form-data"}, 400)
            return
        try:
            content_length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.send_json({"success": False, "error": "Invalid Content-Length"}, 400)
            return
        if content_length <= 0 or content_length > MAX_UPLOAD_BYTES:
            self.send_json({"success": False, "error": "Invalid upload size"}, 400)
            return

        raw_body = self.rfile.read(content_length)
        msg = BytesParser(policy=email_default_policy).parsebytes(
            f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin1") + raw_body
        )

        _IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
        uploaded: List[Dict[str, Any]] = []
        for part in msg.iter_parts():
            fname = part.get_filename()
            payload = part.get_payload(decode=True)
            if not fname or not payload:
                continue
            ext = os.path.splitext(os.path.basename(fname))[1].lower() or ".mp4"
            unique_name = f"broll_{uuid.uuid4().hex[:8]}{ext}"
            saved_path = os.path.join(BROLL_DIR, unique_name)
            with open(saved_path, "wb") as f:
                f.write(payload)
            is_img = ext in _IMG_EXTS
            if is_img:
                uploaded.append({
                    "filename": os.path.basename(fname),
                    "stored_name": unique_name,
                    "path": saved_path,
                    "url": f"/uploads/broll/{unique_name}",
                    "kind": "image",
                    "duration": 4.0,
                    "width": 1080,
                    "height": 1920,
                    "scenes": [],
                    "scene_engine": "image",
                })
            else:
                info = get_media_info(saved_path)
                sc_info = detect_scenes_pyscenedetect(saved_path)
                uploaded.append({
                    "filename": os.path.basename(fname),
                    "stored_name": unique_name,
                    "path": saved_path,
                    "url": f"/uploads/broll/{unique_name}",
                    "kind": "video",
                    "duration": info.get("duration", 0.0),
                    "width": info.get("width", 1080),
                    "height": info.get("height", 1920),
                    "scenes": sc_info.get("scenes") or [],
                    "scene_engine": sc_info.get("engine", "none"),
                })

        if not uploaded:
            self.send_json({"success": False, "error": "No B-roll files found in upload"}, 400)
            return
        self.send_json({"success": True, "ok": True, "clips": uploaded})

    def _handle_broll_library(self) -> None:
        _IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
        _VID_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}
        items: List[Dict[str, Any]] = []
        for fn in sorted(os.listdir(BROLL_DIR), reverse=True):
            fp = os.path.join(BROLL_DIR, fn)
            if not os.path.isfile(fp) or os.path.getsize(fp) < 256:
                continue
            ext = os.path.splitext(fn)[1].lower()
            if ext not in _IMG_EXTS and ext not in _VID_EXTS:
                continue
            is_img = ext in _IMG_EXTS
            dur = 4.0 if is_img else float(get_media_info(fp).get("duration") or 0.0)
            items.append({
                "filename": fn,
                "stored_name": fn,
                "path": fp,
                "url": f"/uploads/broll/{fn}",
                "kind": "image" if is_img else "video",
                "duration": round(dur, 2),
                "size_bytes": os.path.getsize(fp),
            })
        self.send_json({"success": True, "ok": True, "clips": items[:40]})

    def _handle_get_latest_draft(self) -> None:
        p = os.path.join(EXPORT_DIR, "timeline.json")
        if not os.path.isfile(p):
            self.send_json({"success": True, "ok": True, "timeline": None})
            return
        try:
            with open(p, "r", encoding="utf-8") as fh:
                tl = json.load(fh)
            self.send_json({"success": True, "ok": True, "timeline": tl})
        except Exception as exc:
            self.send_json({"success": False, "error": str(exc)}, 500)

    def _handle_broll_search(self) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self.send_json({"success": False, "error": f"Invalid JSON body: {exc}"}, 400)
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
            self.send_json({"success": False, "error": f"Stock search failed: {exc}"}, 500)

    def _handle_broll_suggest(self) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self.send_json({"success": False, "error": f"Invalid JSON body: {exc}"}, 400)
            return
        brief = _extract_brief_from_payload(data)
        topic = str(data.get("topic") or brief.get("topic") or "").strip()
        raw_ref = data.get("raw_filename") or data.get("filename") or data.get("raw_video_path") or data.get("raw_footage")
        raw_video_path = _resolve_raw_video_path(str(raw_ref)) if raw_ref else None
        if not topic and not raw_video_path:
            self.send_json({"success": False, "error": "Provide a topic or upload a raw video first."}, 400)
            return
        try:
            res = suggest_broll_shots(topic=topic, brief=brief, raw_video_path=raw_video_path, config=CONFIG)
        except Exception as exc:
            self.send_json({"success": False, "error": f"B-roll suggestion failed: {exc}"}, 500)
            return
        self.send_json({"success": True, **res})

    def _resolve_broll_list(self, raw_brolls: Any) -> List[Dict[str, Any]]:
        if not isinstance(raw_brolls, list):
            return []
        resolved: List[Dict[str, Any]] = []
        for item in raw_brolls:
            if isinstance(item, str):
                cand = _resolve_media_ref_path(item)
                if cand:
                    info = get_media_info(cand)
                    resolved.append({"path": cand, "filename": os.path.basename(cand), "duration": info.get("duration", 0.0), "scenes": []})
            elif isinstance(item, dict):
                ref = item.get("path") or item.get("url") or item.get("stored_name")
                cand = _resolve_media_ref_path(str(ref or ""))
                if cand:
                    copied = copy.deepcopy(item)
                    copied["path"] = cand
                    resolved.append(copied)
        return resolved

    def _handle_storyboard(self) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self.send_json({"success": False, "error": f"Invalid JSON body: {exc}"}, 400)
            return

        brief = _extract_brief_from_payload(data)
        reference = _normalize_reference_payload(
            data.get("reference") if isinstance(data.get("reference"), dict) else brief.get("reference")
        )
        if "mimic_blueprint" in data and data["mimic_blueprint"] is not None:
            reference = reference if isinstance(reference, dict) else {}
            reference["mimic_blueprint"] = _parse_bool(data.get("mimic_blueprint"), False)
        raw_ref = data.get("raw_filename") or data.get("filename") or data.get("raw_video_path") or data.get("raw_footage")
        raw_video_path: Optional[str] = None
        if raw_ref:
            raw_video_path = _resolve_raw_video_path(str(raw_ref))
            if not raw_video_path:
                self.send_json({"success": False, "error": f"Raw video not found: {raw_ref}"}, 404)
                return

        broll_clips = self._resolve_broll_list(data.get("broll_clips"))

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
            self.send_json({"success": False, "error": f"Storyboard generation failed: {exc}"}, 500)
            return

        draft_id = uuid.uuid4().hex[:8]
        draft_name = f"storyboard_{draft_id}.json"
        with open(os.path.join(EXPORT_DIR, draft_name), "w", encoding="utf-8") as fh:
            json.dump(timeline, fh, indent=2, ensure_ascii=False)

        self.send_json({
            "success": True,
            "draft_id": draft_id,
            "timeline_url": f"/exports/{draft_name}",
            "timeline": timeline,
        })

    def _handle_storyboard_edit(self) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self.send_json({"success": False, "error": f"Invalid JSON body: {exc}"}, 400)
            return

        timeline = data.get("timeline")
        edits = copy.deepcopy(data.get("edits")) if isinstance(data.get("edits"), dict) else {}
        if not isinstance(timeline, dict):
            self.send_json({"success": False, "error": "Missing 'timeline' object"}, 400)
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
            edits["reference"] = _normalize_reference_payload(edits["reference"])
        if isinstance(timeline.get("reference"), dict):
            timeline["reference"] = _normalize_reference_payload(timeline["reference"])

        try:
            _sync_music_mismatch(timeline, edits)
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
            self.send_json({"success": False, "error": f"Failed to apply storyboard edits: {exc}"}, 400)
            return

        try:
            with open(os.path.join(EXPORT_DIR, "timeline.json"), "w", encoding="utf-8") as fh:
                json.dump(updated, fh, indent=2, ensure_ascii=False)
        except Exception:
            pass

        self.send_json({"success": True, "timeline": updated})

    def _handle_render(self) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self.send_json({"success": False, "error": f"Invalid JSON body: {exc}"}, 400)
            return

        timeline = data.get("timeline")
        if not isinstance(timeline, dict):
            # Allow direct brief-to-render API call without pre-calling /api/storyboard
            brief = _extract_brief_from_payload(data)
            reference = _normalize_reference_payload(
                data.get("reference") if isinstance(data.get("reference"), dict) else brief.get("reference")
            )
            if "mimic_blueprint" in data and data["mimic_blueprint"] is not None:
                reference = reference if isinstance(reference, dict) else {}
                reference["mimic_blueprint"] = _parse_bool(data.get("mimic_blueprint"), False)
            raw_ref = data.get("raw_filename") or data.get("filename") or data.get("raw_video_path") or data.get("raw_footage")
            raw_video_path = _resolve_raw_video_path(str(raw_ref)) if raw_ref else None
            if raw_ref and not raw_video_path:
                self.send_json({"success": False, "error": f"Raw video not found: {raw_ref}"}, 404)
                return
            broll_clips = self._resolve_broll_list(data.get("broll_clips"))
            try:
                timeline = generate_storyboard(
                    brief=brief,
                    raw_video_path=raw_video_path,
                    config=CONFIG,
                    reference=reference,
                    broll_clips=broll_clips,
                )
            except Exception as exc:
                self.send_json({"success": False, "error": f"Storyboard generation failed: {exc}"}, 500)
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
            edits["reference"] = _normalize_reference_payload(edits["reference"])
        if isinstance(timeline.get("reference"), dict):
            timeline["reference"] = _normalize_reference_payload(timeline["reference"])

        try:
            _sync_music_mismatch(timeline, edits)
            prepared_tl = apply_storyboard_edits(timeline, edits) if edits else validate_timeline(timeline)
            if (prepared_tl.get("reference") or {}).get("beat_sync") and (
                "reference" in edits or "beat_sync" in edits or edits.get("align_to_beats")
            ) and (
                (prepared_tl.get("reference") or {}).get("beat_times")
                or float((prepared_tl.get("reference") or {}).get("bpm") or 0.0) > 0
            ):
                prepared_tl = align_scenes_to_beats(prepared_tl)
        except Exception as exc:
            self.send_json({"success": False, "error": f"Invalid timeline/edits: {exc}"}, 400)
            return

        if not prepared_tl.get("scenes"):
            self.send_json({"success": False, "error": "Timeline contains no scenes to render"}, 400)
            return

        job_id = uuid.uuid4().hex[:8]
        work_dir = os.path.join(EXPORT_DIR, f"work_{job_id}")
        output_name = f"studio_{job_id}.mp4"
        output_mp4 = os.path.join(EXPORT_DIR, output_name)

        with JOBS_LOCK:
            JOBS[job_id] = {
                "job_id": job_id,
                "status": "running",
                "stage_id": "assets",
                "stage": "Resolving Assets",
                "stages": _build_stage_list("assets", "running"),
                "progress": 5,
                "message": "Queued render job...",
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

        worker = threading.Thread(
            target=_run_render_job,
            args=(job_id, prepared_tl, work_dir, output_mp4),
            daemon=True,
        )
        worker.start()

        self.send_json({
            "success": True,
            "job_id": job_id,
            "status": "running",
            "poll_url": f"/api/job/{job_id}",
        })

    def _handle_clipper_analyze(self) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self.send_json({"success": False, "ok": False, "error": f"Invalid JSON body: {exc}"}, 400)
            return

        raw_ref = (
            data.get("raw_filename")
            or data.get("filename")
            or data.get("raw_video_path")
            or data.get("raw_footage")
        )
        if not raw_ref:
            self.send_json({"success": False, "ok": False, "error": "Missing 'raw_filename'"}, 400)
            return

        raw_video_path = _resolve_raw_video_path(str(raw_ref))
        if not raw_video_path:
            self.send_json({"success": False, "ok": False, "error": f"Raw video not found: {raw_ref}"}, 404)
            return

        brief = _extract_brief_from_payload(data)
        try:
            max_clips = max(1, min(12, int(data.get("max_clips") or 5)))
        except (TypeError, ValueError):
            max_clips = 5

        try:
            res = clip_long_video_to_shorts(raw_video_path, brief=brief, max_clips=max_clips, config=CONFIG)
        except Exception as exc:
            self.send_json({"success": False, "ok": False, "error": f"Clipper analysis failed: {exc}"}, 500)
            return

        if not isinstance(res, dict):
            self.send_json({"success": False, "ok": False, "error": "Invalid response from clipper"}, 500)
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

    def _handle_copilot_edit(self) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self.send_json({"success": False, "ok": False, "error": f"Invalid JSON body: {exc}"}, 400)
            return

        timeline = data.get("timeline")
        if not isinstance(timeline, dict) and data.get("job_id"):
            snap = _get_job_snapshot(str(data["job_id"]))
            if snap and isinstance(snap.get("timeline"), dict):
                timeline = snap["timeline"]
        if not isinstance(timeline, dict):
            self.send_json({"success": False, "ok": False, "error": "Missing 'timeline' object"}, 400)
            return

        command = str(data.get("command") or data.get("prompt") or "").strip()
        if not command:
            self.send_json({"success": False, "ok": False, "error": "Missing 'command'"}, 400)
            return

        try:
            tl_in = copy.deepcopy(timeline)
            if isinstance(tl_in.get("reference"), dict):
                tl_in["reference"] = _normalize_reference_payload(tl_in["reference"])
            validated_tl = validate_timeline(tl_in)
            res = copilot_edit_timeline(validated_tl, command, config=CONFIG)
        except Exception as exc:
            self.send_json({"success": False, "ok": False, "error": f"Copilot edit failed: {exc}"}, 500)
            return

        if not isinstance(res, dict):
            self.send_json({"success": False, "ok": False, "error": "Invalid response from copilot"}, 500)
            return

        ok = bool(res.get("ok", True))
        updated_tl = res.get("timeline")
        if isinstance(updated_tl, dict):
            updated_tl = validate_timeline(updated_tl)
            try:
                with open(os.path.join(EXPORT_DIR, "timeline.json"), "w", encoding="utf-8") as fh:
                    json.dump(updated_tl, fh, indent=2, ensure_ascii=False)
            except Exception:
                pass
        else:
            updated_tl = validated_tl

        self.send_json({
            "success": ok,
            "ok": ok,
            "timeline": updated_tl,
            "summary": res.get("summary", ""),
            "changes": res.get("changes") or [],
        }, status=(200 if ok else 422))

    def _handle_captions_update(self) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self.send_json({"success": False, "ok": False, "error": f"Invalid JSON body: {exc}"}, 400)
            return

        job_id = str(data.get("job_id") or "").strip()
        safe_jid = "".join(ch for ch in job_id if ch.isalnum() or ch in ("_", "-"))
        snap = _get_job_snapshot(job_id) if job_id else None

        timeline = data.get("timeline")
        if not isinstance(timeline, dict) and snap and isinstance(snap.get("timeline"), dict):
            timeline = snap["timeline"]
        if not isinstance(timeline, dict) and safe_jid:
            jid_path = os.path.join(EXPORT_DIR, f"timeline_{safe_jid}.json")
            if os.path.isfile(jid_path):
                try:
                    with open(jid_path, "r", encoding="utf-8") as fh:
                        timeline = json.load(fh)
                except Exception:
                    timeline = None

        if not isinstance(timeline, dict):
            if job_id:
                self.send_json({"success": False, "ok": False, "error": f"Timeline for job_id '{job_id}' not found"}, 404)
                return
            if isinstance(data.get("word_timestamps"), list):
                timeline = validate_timeline({"captions": {"word_timestamps": data["word_timestamps"]}})
            else:
                self.send_json({"success": False, "ok": False, "error": "Missing 'timeline' (or valid 'job_id')"}, 400)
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
            self.send_json({"success": False, "ok": False, "error": f"Invalid timeline: {exc}"}, 400)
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

        srt_out = os.path.join(EXPORT_DIR, srt_name)
        ass_out = os.path.join(EXPORT_DIR, ass_name)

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
            self.send_json({"success": False, "ok": False, "error": f"Subtitle generation failed: {exc}"}, 500)
            return

        tl.setdefault("captions", {})["srt_path"] = srt_abs
        tl["captions"]["ass_path"] = ass_abs

        srt_url = _export_url_for_path(srt_abs)
        ass_url = _export_url_for_path(ass_abs)

        try:
            with open(os.path.join(EXPORT_DIR, "timeline.json"), "w", encoding="utf-8") as fh:
                json.dump(tl, fh, indent=2, ensure_ascii=False)
            if safe_jid:
                with open(os.path.join(EXPORT_DIR, f"timeline_{safe_jid}.json"), "w", encoding="utf-8") as fh:
                    json.dump(tl, fh, indent=2, ensure_ascii=False)
                _update_job(safe_jid, timeline=tl, srt_url=srt_url, ass_url=ass_url)
        except Exception:
            pass

        self.send_json({
            "success": True,
            "ok": True,
            "timeline": tl,
            "srt_url": srt_url,
            "ass_url": ass_url,
            "cue_count": int(srt_res.get("cue_count") or 0),
        })

    def _handle_export_xml(self) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self.send_json({"success": False, "ok": False, "error": f"Invalid JSON body: {exc}"}, 400)
            return

        job_id = str(data.get("job_id") or "").strip()
        safe_jid = "".join(ch for ch in job_id if ch.isalnum() or ch in ("_", "-"))
        snap = _get_job_snapshot(job_id) if job_id else None

        timeline = data.get("timeline")
        if not isinstance(timeline, dict) and snap and isinstance(snap.get("timeline"), dict):
            timeline = snap["timeline"]
        if not isinstance(timeline, dict) and safe_jid:
            jid_path = os.path.join(EXPORT_DIR, f"timeline_{safe_jid}.json")
            if os.path.isfile(jid_path):
                try:
                    with open(jid_path, "r", encoding="utf-8") as fh:
                        timeline = json.load(fh)
                except Exception:
                    timeline = None
        if not isinstance(timeline, dict) and not job_id:
            if LATEST_JOB_ID:
                latest_snap = _get_job_snapshot(LATEST_JOB_ID)
                if latest_snap and isinstance(latest_snap.get("timeline"), dict):
                    timeline = latest_snap["timeline"]
            if not isinstance(timeline, dict):
                latest_path = os.path.join(EXPORT_DIR, "timeline.json")
                if os.path.isfile(latest_path):
                    try:
                        with open(latest_path, "r", encoding="utf-8") as fh:
                            timeline = json.load(fh)
                    except Exception:
                        timeline = None

        if not isinstance(timeline, dict):
            if job_id:
                self.send_json({"success": False, "ok": False, "error": f"Timeline for job_id '{job_id}' not found"}, 404)
            else:
                self.send_json({"success": False, "ok": False, "error": "Missing 'timeline' (or active timeline)"}, 400)
            return

        try:
            tl_in = copy.deepcopy(timeline)
            if isinstance(tl_in.get("reference"), dict):
                tl_in["reference"] = _normalize_reference_payload(tl_in["reference"])
            validated_tl = validate_timeline(tl_in)
        except Exception as exc:
            self.send_json({"success": False, "ok": False, "error": f"Invalid timeline: {exc}"}, 400)
            return

        stem = f"studio_{safe_jid}" if safe_jid else f"timeline_{uuid.uuid4().hex[:8]}"
        xml_out = os.path.join(EXPORT_DIR, f"{stem}_premiere.xml")
        try:
            xml_res = generate_fcpxml_timeline(validated_tl, xml_out)
        except Exception as exc:
            self.send_json({"success": False, "ok": False, "error": f"XML export failed: {exc}"}, 500)
            return

        xml_abs = xml_res.get("path") if isinstance(xml_res, dict) else xml_out
        xml_url = _export_url_for_path(xml_abs or xml_out)
        clip_count = int(xml_res.get("clip_count") or 0) if isinstance(xml_res, dict) else 0
        if safe_jid and xml_url:
            _update_job(safe_jid, xml_url=xml_url)

        self.send_json({
            "success": True,
            "ok": True,
            "xml_url": xml_url,
            "clip_count": clip_count,
        })

    def _handle_qa_post(self) -> None:
        try:
            data = self._read_json_body()
        except Exception as exc:
            self.send_json({"success": False, "error": f"Invalid JSON body: {exc}"}, 400)
            return

        job_id = data.get("job_id")
        snap = _get_job_snapshot(str(job_id)) if job_id else None

        timeline = data.get("timeline") if isinstance(data.get("timeline"), dict) else (snap.get("timeline") if snap else None)
        if not isinstance(timeline, dict):
            self.send_json({"success": False, "error": "Missing 'timeline' (or valid 'job_id') for QA check"}, 400)
            return

        mp4_ref = data.get("output_mp4") or (snap.get("output_mp4") if snap else None)
        resolved_mp4 = _resolve_mp4_path(str(mp4_ref)) if mp4_ref else None
        if mp4_ref and not resolved_mp4:
            self.send_json({"success": False, "error": f"MP4 file not found: {mp4_ref}"}, 404)
            return

        try:
            validated_tl = validate_timeline(timeline)
            report = run_qa_checks(validated_tl, output_mp4=resolved_mp4)
        except Exception as exc:
            self.send_json({"success": False, "error": f"QA check error: {exc}"}, 500)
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
