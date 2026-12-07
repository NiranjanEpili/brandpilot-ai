"""HTTP API Router for AI Social Media Trend Intelligence Engine (`/api/intel/*`).

Enforces Bearer auth (`user_id` ownership isolation), rate limiting,
input validation, and delegates cleanly to `intel_db`, `intel_sources`, and `intel_calendar`.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
import urllib.parse
from typing import Any, Dict, List, Optional

import composio_service
import intel_calendar
import intel_db
import intel_sources
import kalaos_backend

_CAL_JOBS_LOCK = threading.Lock()
_CAL_JOBS: Dict[str, Dict[str, Any]] = {}


def _ensure_default_profile(user_id: str) -> Dict[str, Any]:
    profiles = intel_db.list_profiles(user_id)
    if profiles:
        return profiles[0]
    state = kalaos_backend.get_user_state(user_id)
    creator = state.get("creator") or {}
    return intel_db.upsert_profile(
        user_id,
        {
            "account_name": creator.get("name") or "Primary Brand Account",
            "instagram_username": creator.get("handle") or "",
            "category": "Creator",
            "genre": _map_legacy_niche_to_genre(str(creator.get("niche") or "Technology")),
            "niche": creator.get("niche") or "Creator Growth & Reviews",
            "target_country": "India",
            "region": creator.get("city") or "",
            "preferred_language": "Hinglish" if int(creator.get("hinglish") or 65) >= 35 else "English",
            "platforms": ["Instagram", "YouTube"],
            "brand_personality": creator.get("voice") or "Relatable",
            "is_default": True,
        },
    )


def _map_legacy_niche_to_genre(niche: str) -> str:
    low = niche.lower()
    for candidate in ("Food", "Fashion", "Fitness", "Beauty", "Gaming", "Technology", "Education", "Travel", "Business", "Entertainment"):
        if candidate.lower() in low:
            return candidate
    if "finance" in low or "d2c" in low or "marketing" in low:
        return "Business"
    if "tech" in low or "ai" in low:
        return "Technology"
    if "skin" in low or "makeup" in low:
        return "Beauty"
    return "Entertainment"


def handle_intel_get(handler: Any, path: str, query: Dict[str, List[str]]) -> bool:
    """Handle GET /api/intel/* and /api/composio/* requests. Return True if handled."""
    if not path.startswith(("/api/intel/", "/api/composio/")):
        return False

    if path == "/api/composio/callback":
        tk = str((query.get("tk") or ["instagram"])[0] or "instagram")
        err = str((query.get("error") or [""])[0] or "")
        loc = "/?composio=error&why=" + urllib.parse.quote(err[:120]) if err else "/?composio=connected&tk=" + urllib.parse.quote(tk)
        evt_json = json.dumps({"type": "composio_oauth", "ok": not bool(err), "tk": tk, "error": err[:160], "ts": int(time.time() * 1000)})
        safe_title = f"{tk.upper()} Connection Failed" if err else f"{tk.upper()} Connected!"
        safe_msg = f"Error: {err[:140]}" if err else "Returning to your original BrandPilot tab…"
        html = f"""<!doctype html><html><head><meta charset="utf-8"><title>{safe_title}</title>
<style>body{{font-family:-apple-system,system-ui,sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;background:#f7f8fa;color:#111}}
.box{{background:#fff;border:1px solid #e5e7eb;border-radius:14px;padding:28px 32px;max-width:400px;text-align:center;box-shadow:0 6px 24px rgba(0,0,0,.06)}}</style></head>
<body><div class="box"><h2>{'❌' if err else '✅'} {safe_title}</h2><p style="color:#555;font-size:14px">{safe_msg}</p></div>
<script>
(function(){{
  var evt = {evt_json};
  try {{ var ch = new BroadcastChannel('brandpilot_oauth'); ch.postMessage(evt); ch.close(); }} catch(_){{}}
  try {{ localStorage.setItem('brandpilot_oauth_evt', JSON.stringify(evt)); }} catch(_){{}}
  try {{ if (window.opener && !window.opener.closed) window.opener.focus(); }} catch(_){{}}
  setTimeout(function(){{ try {{ window.close(); }} catch(_){{}} }}, 250);
  setTimeout(function(){{ location.replace({json.dumps(loc)}); }}, 1100);
}})();
</script></body></html>"""
        raw = html.encode("utf-8")
        handler.send_response(200)
        handler.send_header("Content-Type", "text/html; charset=utf-8")
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)
        return True

    if path == "/api/intel/genres":
        handler.send_json({"ok": True, "genres": intel_db.list_genres()})
        return True

    if path == "/api/intel/providers":
        opt_uid = ""
        try:
            auth_h = handler.headers.get("Authorization") or ""
            tok = auth_h.split(" ", 1)[1].strip() if auth_h.startswith("Bearer ") else ""
            if tok:
                opt_uid = str(kalaos_backend.session_user(tok) or "")
        except Exception:
            pass
        handler.send_json({"ok": True, **intel_sources.get_provider_capabilities(user_id=opt_uid), "scheduler": intel_calendar.scheduler.status()})
        return True

    uid = handler._require_kalaos_auth()
    if not uid:
        return True

    if path == "/api/composio/status":
        refresh = (query.get("refresh") or ["0"])[0] == "1"
        handler.send_json({"ok": True, **composio_service.get_full_status(uid, refresh=refresh)})
        return True

    if path == "/api/intel/profiles":
        _ensure_default_profile(uid)
        handler.send_json({"ok": True, "profiles": intel_db.list_profiles(uid)})
        return True

    if path == "/api/intel/trends":
        prof_list = intel_db.list_profiles(uid)
        active = prof_list[0] if prof_list else _ensure_default_profile(uid)
        genre = (query.get("genre") or [active.get("genre") or "Technology"])[0]
        niche = (query.get("niche") or [active.get("niche") or ""])[0]
        country = (query.get("country") or [active.get("target_country") or "India"])[0]
        region = (query.get("region") or [active.get("region") or ""])[0]
        fresh = (query.get("fresh") or ["0"])[0] == "1"
        res = intel_sources.research_trends_for_account(
            genre=genre, niche=niche, country=country, region=region, user_id=uid, force_refresh=fresh
        )
        handler.send_json({"ok": True, **res})
        return True

    if path == "/api/intel/calendars":
        handler.send_json({"ok": True, "calendars": intel_db.list_calendars(uid)})
        return True

    if path == "/api/intel/calendar":
        cid = (query.get("id") or [""])[0]
        cal = intel_db.get_calendar(uid, cid)
        briefs: Dict[str, Any] = {}
        try:
            for pr in intel_db.list_profiles(uid):
                b = kalaos_backend.store.get(f"cal-brief:{uid}:{pr['id']}")
                if isinstance(b, dict):
                    briefs[pr["id"]] = b
        except Exception:
            pass
        handler.send_json({"ok": True, "calendar": cal, "calendars": intel_db.list_calendars(uid), "briefs": briefs})
        return True

    if path == "/api/intel/calendar/job":
        jid = (query.get("id") or [""])[0]
        with _CAL_JOBS_LOCK:
            job = _CAL_JOBS.get(jid)
        if not job or job.get("user_id") != uid:
            handler.send_json({"error": "Calendar job not found"}, 404)
            return True
        handler.send_json({"ok": True, **{k: v for k, v in job.items() if k != "user_id"}})
        return True

    if path == "/api/intel/calendar/export":
        cid = (query.get("id") or [""])[0]
        fmt = (query.get("format") or ["csv"])[0]
        cal = intel_db.get_calendar(uid, cid)
        if not cal:
            handler.send_json({"error": "No calendar found to export"}, 404)
            return True
        ctype, fname, content = intel_calendar.export_calendar(cal, fmt)
        raw = content.encode("utf-8")
        handler.send_response(200)
        handler.send_header("Content-Type", ctype)
        handler.send_header("Content-Disposition", f'attachment; filename="{fname}"')
        handler.send_header("Content-Length", str(len(raw)))
        handler.send_header("Access-Control-Allow-Origin", "*")
        handler.end_headers()
        handler.wfile.write(raw)
        return True

    if path == "/api/intel/saved":
        itype = (query.get("type") or [""])[0]
        handler.send_json({
            "ok": True,
            "items": intel_db.list_saved_items(uid, itype),
            "history": intel_db.list_generation_history(uid, 20),
        })
        return True

    handler.send_json({"error": f"Unknown endpoint: {path}"}, 404)
    return True


def handle_intel_write(handler: Any, method: str, path: str, query: Dict[str, List[str]]) -> bool:
    """Handle POST/PUT/PATCH/DELETE /api/intel/* and /api/composio/* requests. Return True if handled."""
    if not path.startswith(("/api/intel/", "/api/composio/")):
        return False

    uid = handler._require_kalaos_auth()
    if not uid:
        return True

    allowed, retry = intel_db.check_rate_limit(f"{uid}:{path}", limit=35, window_sec=60)
    if not allowed:
        handler.send_json({"error": f"Rate limit exceeded — retry in {retry}s"}, 429)
        return True

    if method == "DELETE":
        if path == "/api/intel/profiles":
            pid = (query.get("id") or [""])[0]
            ok = intel_db.delete_profile(uid, pid)
            handler.send_json({"ok": ok, "profiles": intel_db.list_profiles(uid)})
            return True
        if path == "/api/intel/saved":
            sid = (query.get("id") or [""])[0]
            ok = intel_db.delete_saved_item(uid, sid)
            handler.send_json({"ok": ok, "items": intel_db.list_saved_items(uid)})
            return True
        handler.send_json({"error": "Unsupported delete target"}, 404)
        return True

    try:
        data = handler._read_json_body() if int(handler.headers.get("Content-Length", "0") or 0) > 0 else {}
    except Exception as exc:
        handler.send_json({"error": f"Invalid JSON: {exc}"}, 400)
        return True

    if path == "/api/composio/setup":
        try:
            ok = composio_service.set_server_api_key(str(data.get("api_key") or ""), user_id=uid)
            if not ok:
                handler.send_json({"error": "Please enter a valid Composio API key."}, 400)
                return True
            handler.send_json({"ok": True, "configured": True, **composio_service.get_full_status(uid)})
        except Exception as exc:
            handler.send_json({"error": str(exc)}, 400)
        return True

    if path == "/api/composio/connect":
        tk = str(data.get("toolkit") or "instagram").strip().lower()
        host = str(handler.headers.get("Host") or "localhost:8000")
        proto = str(handler.headers.get("X-Forwarded-Proto") or ("https" if "vercel.app" in host or "railway.app" in host else "http"))
        cb_url = str(data.get("callback_url") or f"{proto}://{host}/api/composio/callback?tk={urllib.parse.quote(tk)}")
        try:
            res = composio_service.initiate_connection(uid, tk, callback_url=cb_url)
            handler.send_json(res)
        except Exception as exc:
            handler.send_json({"error": str(exc)}, 400)
        return True

    if path == "/api/composio/sync":
        tk = str(data.get("toolkit") or "instagram").strip().lower()
        try:
            if tk == "youtube":
                res = composio_service.sync_youtube_account(uid)
            else:
                res = composio_service.sync_instagram_account(uid)
            handler.send_json({"ok": True, "toolkit": tk, **res})
        except Exception as exc:
            err_s = str(exc)
            is_exp = composio_service._is_auth_expired_error(err_s)
            handler.send_json({"ok": False, "error": err_s, "needsReconnect": is_exp, "tokenExpired": is_exp}, 401 if is_exp else 400)
        return True

    if path == "/api/composio/disconnect":
        tk = str(data.get("toolkit") or "").strip().lower()
        ca_id = str(data.get("connected_account_id") or "").strip()
        removed = composio_service.disconnect_account(uid, toolkit_slug=tk, connected_account_id=ca_id)
        handler.send_json({"ok": True, "removed": removed, **composio_service.get_full_status(uid, refresh=True)})
        return True

    if path == "/api/composio/account":
        tk = str(data.get("toolkit") or "").strip().lower()
        acct = str(data.get("account") or "").strip()
        composio_service.set_selected_account(uid, tk, acct)
        handler.send_json({"ok": True, **composio_service.get_full_status(uid, refresh=True)})
        return True

    if path == "/api/intel/profiles":
        prof = intel_db.upsert_profile(uid, data)
        handler.send_json({"ok": True, "profile": prof, "profiles": intel_db.list_profiles(uid)})
        return True

    if path == "/api/intel/profiles/analyze":
        try:
            res = intel_calendar.analyze_profile_and_brief(
                user_id=uid,
                instagram_input=str(data.get("instagram_input") or ""),
                custom_brief=str(data.get("custom_brief") or ""),
                apply_to_profile_id=str(data.get("profile_id") or ""),
            )
            handler.send_json({"ok": True, **res})
        except ValueError as exc:
            handler.send_json({"error": str(exc)}, 400)
        except Exception as exc:
            intel_db.log_error("profile_analyze", str(exc), {"user_id": uid})
            handler.send_json({"error": f"Profile analysis failed: {exc}"}, 500)
        return True

    if path == "/api/intel/trends/research":
        prof = intel_db.get_profile(uid, str(data.get("profile_id") or "")) or _ensure_default_profile(uid)
        res = intel_sources.research_trends_for_account(
            genre=str(data.get("genre") or prof.get("genre") or "Technology"),
            niche=str(data.get("niche") or prof.get("niche") or ""),
            sub_niche=str(data.get("sub_niche") or prof.get("sub_niche") or ""),
            country=str(data.get("country") or prof.get("target_country") or "India"),
            region=str(data.get("region") or prof.get("region") or ""),
            language=str(data.get("language") or prof.get("preferred_language") or "Hinglish"),
            user_id=uid,
            force_refresh=bool(data.get("force_refresh", True)),
            weights=data.get("scoring_weights") if isinstance(data.get("scoring_weights"), dict) else None,
        )
        handler.send_json({"ok": True, **res})
        return True

    if path == "/api/intel/audio/discover":
        prof = intel_db.get_profile(uid, str(data.get("profile_id") or "")) or _ensure_default_profile(uid)
        res = intel_sources.discover_trending_audio(
            platform=str(data.get("platform") or "Both"),
            country=str(data.get("country") or prof.get("target_country") or "India"),
            region=str(data.get("region") or prof.get("region") or ""),
            genre=str(data.get("genre") or prof.get("genre") or "Entertainment"),
            niche=str(data.get("niche") or prof.get("niche") or ""),
            language=str(data.get("language") or prof.get("preferred_language") or "Hindi"),
            time_range=str(data.get("time_range") or "7d"),
            top_n=int(data.get("top_n") or 20),
            trend_status=str(data.get("trend_status") or "All"),
            user_id=uid,
            force_refresh=bool(data.get("force_refresh", False)),
        )
        handler.send_json({"ok": True, **res})
        return True

    if path == "/api/intel/audio/analyze":
        prof = intel_db.get_profile(uid, str(data.get("profile_id") or "")) or _ensure_default_profile(uid)
        audio = data.get("audio") or {}
        if not audio.get("title"):
            handler.send_json({"error": "Missing audio track metadata"}, 400)
            return True
        ins = intel_sources.analyze_audio_for_account(audio, prof)
        handler.send_json({"ok": True, "insights": ins})
        return True

    if path == "/api/intel/videos/discover":
        prof = intel_db.get_profile(uid, str(data.get("profile_id") or "")) or _ensure_default_profile(uid)
        res = intel_sources.discover_trending_videos(
            platform=str(data.get("platform") or "Both"),
            country=str(data.get("country") or prof.get("target_country") or "India"),
            region=str(data.get("region") or prof.get("region") or ""),
            genre=str(data.get("genre") or prof.get("genre") or "Technology"),
            sub_niche=str(data.get("sub_niche") or prof.get("sub_niche") or prof.get("niche") or ""),
            language=str(data.get("language") or prof.get("preferred_language") or "Hinglish"),
            time_range=str(data.get("time_range") or "7d"),
            creator_size=str(data.get("creator_size") or "all"),
            max_duration_sec=int(data.get("max_duration_sec") or 90),
            trend_status=str(data.get("trend_status") or "All"),
            top_n=int(data.get("top_n") or 20),
            user_id=uid,
            force_refresh=bool(data.get("force_refresh", False)),
        )
        handler.send_json({"ok": True, **res})
        return True

    if path in ("/api/intel/videos/analyze", "/api/intel/videos/recreate"):
        prof = intel_db.get_profile(uid, str(data.get("profile_id") or "")) or _ensure_default_profile(uid)
        video = data.get("video") or {}
        if not video.get("original_url") and not video.get("title"):
            handler.send_json({"error": "Missing video URL or title"}, 400)
            return True
        res = intel_sources.analyze_and_recreate_video(
            user_id=uid,
            video=video,
            profile=prof,
            recreate=(path == "/api/intel/videos/recreate" or bool(data.get("recreate"))),
        )
        handler.send_json({"ok": True, **res})
        return True

    if path == "/api/intel/calendar/generate":
        prof = intel_db.get_profile(uid, str(data.get("profile_id") or "")) or _ensure_default_profile(uid)
        gen_kwargs = {
            "user_id": uid,
            "profile": prof,
            "range_type": str(data.get("range_type") or "30d"),
            "start_date": str(data.get("start_date") or ""),
            "end_date": str(data.get("end_date") or ""),
            "evergreen_only": bool(data.get("evergreen_only", False)),
            "refresh_trends": bool(data.get("refresh_trends", True)),
            "scoring_weights": data.get("scoring_weights") if isinstance(data.get("scoring_weights"), dict) else None,
        }
        if data.get("async"):
            jid = "cjob_" + secrets.token_hex(6)
            with _CAL_JOBS_LOCK:
                _CAL_JOBS[jid] = {"job_id": jid, "user_id": uid, "status": "running", "progress": 5, "stage": "Initializing...", "calendar": None, "error": None}

            def _worker() -> None:
                def _pcb(pct: int, stage: str) -> None:
                    with _CAL_JOBS_LOCK:
                        if jid in _CAL_JOBS:
                            _CAL_JOBS[jid]["progress"] = pct
                            _CAL_JOBS[jid]["stage"] = stage
                try:
                    cal = intel_calendar.generate_content_calendar(**gen_kwargs, progress_cb=_pcb)
                    with _CAL_JOBS_LOCK:
                        _CAL_JOBS[jid].update({"status": "done", "progress": 100, "stage": "Completed", "calendar": cal, "calendars": intel_db.list_calendars(uid)})
                except Exception as exc:
                    intel_db.log_error("calendar_generate_async", str(exc), {"user_id": uid})
                    with _CAL_JOBS_LOCK:
                        _CAL_JOBS[jid].update({"status": "error", "error": str(exc)})

            threading.Thread(target=_worker, daemon=True).start()
            handler.send_json({"ok": True, "status": "running", "job_id": jid})
            return True
        try:
            cal = intel_calendar.generate_content_calendar(**gen_kwargs)
            handler.send_json({"ok": True, "calendar": cal, "calendars": intel_db.list_calendars(uid)})
        except Exception as exc:
            intel_db.log_error("calendar_generate", str(exc), {"user_id": uid})
            handler.send_json({"error": f"Calendar generation failed: {exc}"}, 500)
        return True

    if path == "/api/intel/calendar/entry":
        eid = str(data.get("id") or "")
        existing = intel_db.get_calendar_entry(uid, eid)
        if not existing:
            handler.send_json({"error": "Calendar entry not found"}, 404)
            return True
        merged = {**existing, **{k: v for k, v in data.items() if k not in ("user_id", "calendar_id")}}
        saved = intel_db.update_calendar_entry(uid, eid, merged)
        handler.send_json({"ok": True, "entry": saved})
        return True

    if path == "/api/intel/calendar/entry/action":
        eid = str(data.get("entry_id") or data.get("id") or "")
        act = str(data.get("action") or "")
        prof = intel_db.get_profile(uid, str(data.get("profile_id") or "")) or _ensure_default_profile(uid)
        try:
            updated = intel_calendar.perform_entry_action(
                user_id=uid,
                entry_id=eid,
                action=act,
                payload=data.get("payload") or data,
                profile=prof,
            )
            handler.send_json({"ok": True, "entry": updated})
        except ValueError as exc:
            handler.send_json({"error": str(exc)}, 400)
        except Exception as exc:
            intel_db.log_error("calendar_action", str(exc), {"action": act, "entry_id": eid})
            handler.send_json({"error": f"Action failed: {exc}"}, 500)
        return True

    if path == "/api/intel/saved":
        item = intel_db.save_user_item(
            uid,
            str(data.get("item_type") or "trend"),
            str(data.get("item_key") or data.get("id") or data.get("title") or ""),
            str(data.get("title") or "Saved Item"),
            data.get("payload") or data,
        )
        handler.send_json({"ok": True, "item": item, "items": intel_db.list_saved_items(uid)})
        return True

    handler.send_json({"error": f"Unknown endpoint: {path}"}, 404)
    return True
