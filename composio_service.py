"""Composio Multi-User Social OAuth, Insights Sync & Authenticated Discovery Service.

Allows every BrandPilot AI user to connect their own Instagram Business/Creator,
YouTube, TikTok, LinkedIn, and X accounts via Composio v3.1 Hosted Auth (`connected_accounts/link`),
sync A-to-Z account & post insights, query authenticated hashtag Reels / YouTube metrics,
and publish content when authorized.

Strict Security & Honesty Contract:
- Server-side `x-api-key` only; never exposes `COMPOSIO_API_KEY` to browser clients.
- Enforces `user_id` isolation on every connected_account lookup, execution, and disconnect.
- Never fabricates connected insights or metrics if `COMPOSIO_API_KEY` or user OAuth is absent.
"""

from __future__ import annotations

import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

_MCP_SID_LOCK = threading.Lock()
_CONN_USER_LOCKS: Dict[str, threading.Lock] = {}

import intel_db
import kalaos_backend
from brief_pipeline import load_env_config

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
os.makedirs(DATA_DIR, exist_ok=True)
_COMPOSIO_KEY_FILE = os.path.join(DATA_DIR, ".composio_key")
_COMPOSIO_API_BASE = "https://backend.composio.dev/api/v3.1"

SUPPORTED_TOOLKITS: List[Dict[str, str]] = [
    {
        "slug": "instagram",
        "name": "Instagram (Business / Creator)",
        "icon": "📸",
        "scope_note": "Profile stats, Reels/posts & insights (reach, saves, shares, views), hashtag discovery & publishing.",
    },
    {
        "slug": "youtube",
        "name": "YouTube Studio & Data",
        "icon": "▶️",
        "scope_note": "Channel statistics, video insights, Shorts discovery via official quota & publishing.",
    },
    {
        "slug": "tiktok",
        "name": "TikTok",
        "icon": "🎵",
        "scope_note": "Creator stats, video list & short-form cross-posting where regionally available.",
    },
    {
        "slug": "linkedin",
        "name": "LinkedIn",
        "icon": "💼",
        "scope_note": "Profile & company/personal B2B post & carousel publishing.",
    },
    {
        "slug": "twitter",
        "name": "X (Twitter)",
        "icon": "𝕏",
        "scope_note": "Account connection, threads & short video posting.",
    },
    {
        "slug": "scrapecreators",
        "name": "Instagram Reels Index (ScrapeCreators)",
        "icon": "🎞️",
        "scope_note": "Public Instagram Reels keyword & hashtag search across external creators in your genre.",
    },
]


def _get_api_key(user_id: str = "") -> str:
    env_k = os.environ.get("COMPOSIO_API_KEY", "").strip()
    if env_k:
        return env_k
    cfg = load_env_config()
    cfg_k = str(cfg.get("COMPOSIO_API_KEY") or "").strip()
    if cfg_k:
        return cfg_k
    if user_id:
        try:
            u_ck = kalaos_backend.store.get(f"composio-ck:{user_id}")
            if isinstance(u_ck, str) and u_ck.strip():
                return u_ck.strip()
        except Exception:
            pass
    if os.path.isfile(_COMPOSIO_KEY_FILE):
        try:
            k = open(_COMPOSIO_KEY_FILE, "r", encoding="utf-8").read().strip()
            if k:
                return k
        except OSError:
            pass
    try:
        kv_k = kalaos_backend.store.get("server:composio_api_key")
        if isinstance(kv_k, str) and kv_k.strip():
            return kv_k.strip()
    except Exception:
        pass
    return ""


def _is_consumer_key(key: str) -> bool:
    return str(key or "").strip().lower().startswith("ck_")


def _parse_mcp_response(raw_bytes: bytes) -> Any:
    txt = raw_bytes.decode("utf-8", "replace").strip()
    if not txt:
        return {}
    if txt.startswith("{") or txt.startswith("["):
        return json.loads(txt)
    # SSE event stream (`event: message\ndata: {...}`)
    last_obj = None
    for line in txt.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            payload_str = line[5:].strip()
            if payload_str and payload_str != "[DONE]":
                try:
                    last_obj = json.loads(payload_str)
                except Exception:
                    pass
    return last_obj if last_obj is not None else {"raw": txt[:500]}


def _mcp_rpc(ck_key: str, method: str, params: Optional[Dict[str, Any]] = None, session_id: str = "") -> Tuple[bool, int, Any, str]:
    headers = {
        "x-consumer-api-key": ck_key,
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "User-Agent": "BrandPilotAI/2.0",
    }
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    body = {"jsonrpc": "2.0", "id": int(os.getpid()) + 1, "method": method, "params": params or {}}
    req = urllib.request.Request(
        "https://connect.composio.dev/mcp",
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20.0) as resp:
            sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id") or session_id
            data = _parse_mcp_response(resp.read())
            return True, int(resp.status or 200), data, sid
    except urllib.error.HTTPError as exc:
        err_raw = exc.read()
        try:
            err_data = _parse_mcp_response(err_raw)
        except Exception:
            err_data = {"error": err_raw.decode("utf-8", "replace")[:300]}
        return False, int(exc.code or 500), err_data, session_id
    except Exception as exc:
        return False, 0, {"error": str(exc)}, session_id


def _extract_balanced_json(txt: str) -> Optional[Any]:
    s = str(txt or "").strip()
    if not s:
        return None
    try:
        return json.loads(s)
    except Exception:
        pass
    start = s.find("{")
    if start == -1:
        return None
    depth = 0
    in_str = False
    esc_ch = False
    for idx in range(start, len(s)):
        ch = s[idx]
        if esc_ch:
            esc_ch = False
            continue
        if ch == "\\" and in_str:
            esc_ch = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if not in_str:
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(s[start : idx + 1])
                    except Exception:
                        return None
    return None


def _get_mcp_session(ck_key: str, user_id: str, force_new: bool = False) -> Tuple[bool, str, Any]:
    sid_key = f"composio-mcp-sid:{user_id}" if user_id else ""
    with _MCP_SID_LOCK:
        sid = "" if force_new else (str(kalaos_backend.store.get(sid_key) or "") if sid_key else "")
        if sid:
            return True, sid, None
        ok_i, code_i, init_res, new_sid = _mcp_rpc(
            ck_key,
            "initialize",
            {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "BrandPilotAI", "version": "2.0"}},
        )
        if not ok_i:
            return False, "", init_res
        try:
            _mcp_rpc(ck_key, "notifications/initialized", {}, session_id=new_sid)
        except Exception:
            pass
        if sid_key and new_sid:
            kalaos_backend.store.set(sid_key, new_sid)
        return True, new_sid, None


def _mcp_tool_call(ck_key: str, tool_name: str, arguments: Dict[str, Any], user_id: str = "") -> Tuple[bool, Any]:
    sid_key = f"composio-mcp-sid:{user_id}" if user_id else ""
    ok_s, sid, init_err = _get_mcp_session(ck_key, user_id, force_new=False)
    if not ok_s:
        return False, init_err

    ok_c, code_c, call_res, new_sid = _mcp_rpc(
        ck_key,
        "tools/call",
        {"name": tool_name, "arguments": arguments},
        session_id=sid,
    )
    # If cached MCP session expired (400/404), re-initialize once (locked) and retry cleanly
    if not ok_c and code_c in (400, 404):
        ok_s2, sid, init_err2 = _get_mcp_session(ck_key, user_id, force_new=True)
        if not ok_s2:
            return False, init_err2
        ok_c, code_c, call_res, new_sid = _mcp_rpc(
            ck_key,
            "tools/call",
            {"name": tool_name, "arguments": arguments},
            session_id=sid,
        )
    elif sid_key and new_sid and new_sid != sid:
        with _MCP_SID_LOCK:
            kalaos_backend.store.set(sid_key, new_sid)

    if not ok_c:
        return False, call_res
    result_obj = call_res.get("result") if isinstance(call_res, dict) else call_res
    if isinstance(result_obj, dict):
        is_err = bool(result_obj.get("isError"))
        if isinstance(result_obj.get("structuredContent"), dict) and result_obj["structuredContent"]:
            return not is_err, result_obj["structuredContent"]
        texts: List[str] = []
        for c in (result_obj.get("content") or []):
            if isinstance(c, dict) and c.get("type") == "text" and c.get("text"):
                parsed = _extract_balanced_json(c["text"])
                if isinstance(parsed, dict):
                    return not is_err, parsed
                texts.append(str(c["text"]))
        if texts:
            return not is_err, {"text": "\n".join(texts)}
    return True, result_obj


def _sanitize_key(raw: str) -> str:
    s = str(raw or "").strip().strip("\"'` ")
    s = re.sub(r"^(?:export\s+)?(?:COMPOSIO_API_KEY|COMPOSIO_ORG_API_KEY|COMPOSIO_CONSUMER_KEY)\s*=\s*", "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"^Bearer\s+", "", s, flags=re.IGNORECASE).strip()
    return s.strip("\"'` ")


def _exchange_org_key_for_project_key(org_key: str) -> Optional[str]:
    """If user pasted an Organization API Key (oak_...), fetch or create a Project API Key (ak_...)."""
    req = urllib.request.Request(
        "https://backend.composio.dev/api/v3/org/owner/project/list",
        headers={"x-org-api-key": org_key, "Accept": "application/json", "User-Agent": "BrandPilotAI/2.0"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=12.0) as resp:
            plist = json.loads(resp.read().decode("utf-8"))
        for p in (plist.get("data") or plist.get("items") or []):
            if isinstance(p, dict) and p.get("api_key"):
                return str(p["api_key"]).strip()
        creq = urllib.request.Request(
            "https://backend.composio.dev/api/v3/org/owner/project/new",
            data=json.dumps({"name": "brandpilot-ai-studio", "should_create_api_key": True}).encode("utf-8"),
            headers={"x-org-api-key": org_key, "Content-Type": "application/json", "User-Agent": "BrandPilotAI/2.0"},
            method="POST",
        )
        with urllib.request.urlopen(creq, timeout=12.0) as cresp:
            cdata = json.loads(cresp.read().decode("utf-8"))
            if isinstance(cdata, dict):
                ak = cdata.get("api_key") or (cdata.get("data") or {}).get("api_key")
                if ak:
                    return str(ak).strip()
    except Exception:
        return None
    return None


def set_server_api_key(api_key: str, user_id: str = "") -> bool:
    """Validate & persist Composio Project Key (ak_), Org Key (oak_), or Connect Consumer Key (ck_)."""
    clean = _sanitize_key(api_key)
    if len(clean) < 8:
        return False

    # 1) Support Composio Consumer Connect Keys (ck_...) via connect.composio.dev/mcp
    if _is_consumer_key(clean):
        ok_m, code_m, res_m, _ = _mcp_rpc(
            clean,
            "initialize",
            {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "BrandPilotAI", "version": "2.0"}},
        )
        if not ok_m:
            msg = res_m.get("reason") or res_m.get("error") or f"HTTP {code_m}" if isinstance(res_m, dict) else str(res_m)
            raise ValueError(f"Composio Connect rejected ck_ key ({msg}). Verify your Consumer Key on connect.composio.dev.")
        if user_id:
            kalaos_backend.store.set(f"composio-ck:{user_id}", clean)
            kalaos_backend.store.set(f"composio-mcp-sid:{user_id}", "")
            intel_db.cache_set(f"composio_mcp_conns:{user_id}", None, ttl_sec=1)
        else:
            with open(_COMPOSIO_KEY_FILE, "w", encoding="utf-8") as fh:
                fh.write(clean)
            kalaos_backend.store.set("server:composio_api_key", clean)
        return True

    # 2) Standard Project API key (ak_...) or Organization key (oak_...) via backend.composio.dev/api/v3.1
    ok, code, err_data = _composio_req("GET", "/toolkits?limit=1", api_key_override=clean)
    if not ok:
        ok, code, err_data = _composio_req("GET", "/auth_configs?limit=1", api_key_override=clean)

    if not ok and code in (401, 403):
        proj_key = _exchange_org_key_for_project_key(clean)
        if proj_key:
            clean = proj_key
            ok, code, err_data = _composio_req("GET", "/toolkits?limit=1", api_key_override=clean)

    if not ok and code in (401, 403):
        comp_msg = ""
        if isinstance(err_data, dict):
            eobj = err_data.get("error") if isinstance(err_data.get("error"), dict) else err_data
            comp_msg = str(eobj.get("message") or eobj.get("error") or "")
        hint = "Use a Consumer Key (ck_...) from connect.composio.dev, or a Project Key (ak_...) / Org Key (oak_...) from platform.composio.dev."
        raise ValueError(f"Composio rejected key ({comp_msg or f'HTTP {code}'}). {hint}")

    with open(_COMPOSIO_KEY_FILE, "w", encoding="utf-8") as fh:
        fh.write(clean)
    try:
        kalaos_backend.store.set("server:composio_api_key", clean)
    except Exception:
        pass
    os.environ["COMPOSIO_API_KEY"] = clean
    return True


def is_configured(user_id: str = "") -> bool:
    return bool(_get_api_key(user_id))


def _composio_req(
    method: str,
    path: str,
    body: Optional[Dict[str, Any]] = None,
    timeout: float = 14.0,
    api_key_override: str = "",
) -> Tuple[bool, int, Any]:
    key = api_key_override or _get_api_key()
    if not key:
        return False, 401, {"error": "COMPOSIO_API_KEY not configured"}
    url = _COMPOSIO_API_BASE + path
    raw_body = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=raw_body,
        headers={
            "x-api-key": key,
            "Content-Type": "application/json",
            "User-Agent": "BrandPilotAI/2.0",
        },
        method=method.upper(),
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            txt = resp.read().decode("utf-8", "replace")
            intel_db.log_api_usage("composio", path.split("?")[0], status_code=int(resp.status or 200))
            return True, int(resp.status or 200), json.loads(txt) if txt else {}
    except urllib.error.HTTPError as exc:
        err_txt = exc.read().decode("utf-8", "replace")
        intel_db.log_api_usage("composio", path.split("?")[0], status_code=int(exc.code or 500))
        try:
            err_json = json.loads(err_txt)
        except Exception:
            err_json = {"error": err_txt[:300]}
        return False, int(exc.code or 500), err_json
    except Exception as exc:
        return False, 0, {"error": str(exc)}


def get_or_create_auth_config(toolkit_slug: str) -> str:
    """Resolve explicit env auth_config, existing Composio auth_config, or auto-create a managed one."""
    slug = str(toolkit_slug or "").strip().lower()
    env_ac = os.environ.get(f"COMPOSIO_AUTH_CONFIG_{slug.upper()}", "").strip()
    if env_ac:
        return env_ac

    cache_k = f"composio_ac:{slug}"
    cached_ac = intel_db.cache_get(cache_k)
    if cached_ac:
        return str(cached_ac)

    ok, _, data = _composio_req("GET", f"/auth_configs?toolkit_slug={urllib.parse.quote(slug)}&limit=10")
    if ok and isinstance(data, dict):
        items = data.get("items") or data.get("data") or []
        for it in items:
            if isinstance(it, dict) and it.get("id"):
                ac_id = str(it["id"])
                intel_db.cache_set(cache_k, ac_id, ttl_sec=3600)
                return ac_id

    # Auto-create a Composio-managed OAuth config for seamless zero-setup user login
    meta = next((t for t in SUPPORTED_TOOLKITS if t["slug"] == slug), {"name": slug.title()})
    ok2, code2, res2 = _composio_req(
        "POST",
        "/auth_configs",
        {
            "toolkit": {"slug": slug},
            "auth_config": {"type": "use_composio_managed_auth", "name": f"BrandPilot {meta['name']}"},
        },
    )
    if ok2 and isinstance(res2, dict):
        ac = res2.get("auth_config") or res2
        ac_id = str(ac.get("id") or "")
        if ac_id:
            intel_db.cache_set(cache_k, ac_id, ttl_sec=3600)
            return ac_id

    err_msg = (res2.get("message") or res2.get("error") or f"HTTP {code2}") if isinstance(res2, dict) else str(res2)
    raise RuntimeError(f"Could not find or create Composio Auth Config for '{slug}': {err_msg}")


def _extract_mcp_connections(res_obj: Any) -> Dict[str, Dict[str, Any]]:
    """Extract toolkit -> connection info from COMPOSIO_MANAGE_CONNECTIONS payload (JSON or text)."""
    out: Dict[str, Dict[str, Any]] = {}
    if not isinstance(res_obj, dict):
        return out
    inner = res_obj.get("data") if isinstance(res_obj.get("data"), dict) else res_obj
    results = inner.get("results") or inner.get("connections") or res_obj.get("results") or inner
    if isinstance(results, dict):
        for k, v in results.items():
            if isinstance(v, dict):
                out[str(k).lower()] = v
    elif isinstance(results, list):
        for v in results:
            if isinstance(v, dict) and (v.get("toolkit") or v.get("app") or v.get("toolkitSlug")):
                tk = str(v.get("toolkit") or v.get("app") or v.get("toolkitSlug") or "").lower()
                out[tk] = v
    if not out and (res_obj.get("toolkit") or res_obj.get("redirect_url")):
        tk = str(res_obj.get("toolkit") or "").lower()
        if tk:
            out[tk] = res_obj
    # Text/Markdown fallback if MCP returned prose summary instead of JSON
    txt = str(res_obj.get("text") or "")
    if txt and not out:
        for line in txt.splitlines():
            low = line.lower()
            for slug in ("instagram", "youtube", "tiktok", "linkedin", "twitter"):
                if slug in low:
                    has_neg = ("not connected" in low or "no active" in low or "initiated" in low or "pending" in low or "http" in low)
                    has_pos = ("active" in low or "already connected" in low or "connected" in low) and not has_neg
                    if has_pos:
                        out[slug] = {"toolkit": slug, "status": "ACTIVE"}
    return out


_MCP_PROBE_TOOLS: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {
    "instagram": [("INSTAGRAM_GET_USER_INFO", {})],
    "youtube": [
        ("YOUTUBE_GET_CHANNEL_STATISTICS", {"id": "mine"}),
        ("YOUTUBE_LIST_USER_PLAYLISTS", {"mine": True, "maxResults": 1}),
    ],
    "linkedin": [("LINKEDIN_GET_MY_INFO", {})],
    "twitter": [("TWITTER_USER_LOOKUP_ME", {})],
    "tiktok": [("TIKTOK_GET_USER_STATS", {})],
    "scrapecreators": [("SCRAPECREATORS_SEARCH_INSTAGRAM_REELS", {"query": "trending"})],
}


def _extract_multi_accounts(err_text: str) -> List[str]:
    """Extract connected account aliases when Composio MCP reports multiple connected accounts."""
    txt = str(err_text or "")
    low = txt.lower()
    if "account" not in low or ("multiple" not in low and "specify" not in low):
        return []
    aliases = re.findall(r'-\s*"([^"]+)"', txt)
    seen: List[str] = []
    for a in aliases:
        if a and a not in seen:
            seen.append(a)
    return seen


def _is_not_connected_err(err_text: str) -> bool:
    low = str(err_text or "").lower()
    return any(
        tok in low
        for tok in (
            "no connected account",
            "no active connection",
            "not connected",
            "connection not found",
            "no connection found",
            "please connect",
            "redirect_url",
        )
    )


def _format_probe_err(first: Optional[Dict[str, Any]], res_p: Dict[str, Any]) -> str:
    """Never return an empty error string when a probe fails — capture nested error or full payload snippet."""
    if isinstance(first, dict):
        d = first.get("data") if isinstance(first.get("data"), dict) else {}
        cand = (
            first.get("error")
            or first.get("message")
            or first.get("error_message")
            or d.get("error")
            or d.get("message")
        )
        if cand:
            return str(cand)
        return json.dumps(first, ensure_ascii=False)[:350]
    inner_p = res_p.get("data") if isinstance(res_p.get("data"), dict) else res_p
    cand2 = (
        res_p.get("error")
        or res_p.get("message")
        or inner_p.get("error")
        or inner_p.get("message")
        or res_p.get("text")
    )
    if cand2:
        return str(cand2)
    return json.dumps(res_p, ensure_ascii=False)[:350]


def _unwrap_mcp_item(item: Optional[Dict[str, Any]], outer: Optional[Dict[str, Any]] = None) -> Tuple[bool, Optional[Dict[str, Any]], str]:
    """Unwrap Composio MCP result item, supporting both direct `{successful, data}` and wrapped `{response: {successful, data}}`."""
    if not isinstance(item, dict):
        return False, None, _format_probe_err(None, outer or {})
    resp = item.get("response") if isinstance(item.get("response"), dict) else item
    has_flag = "successful" in resp or "successful" in item
    is_ok = bool(resp.get("successful") if "successful" in resp else item.get("successful"))
    if not has_flag and resp.get("data") is not None and not resp.get("error") and not item.get("error"):
        is_ok = True
    if is_ok:
        payload = resp.get("data")
        if payload is None:
            payload = item.get("data")
        if payload is None:
            payload = resp
        return True, payload if isinstance(payload, dict) else {"data": payload}, ""
    return False, None, _format_probe_err(resp if resp is not item else item, outer or item)


def _save_probe_profile_summary(user_id: str, slug: str, data: Optional[Dict[str, Any]], chosen_alias: str = "") -> str:
    """Persist display label (@username / channel name) & stats immediately from a probe payload."""
    if not isinstance(data, dict) or not user_id:
        return ""
    label = ""
    labels_key = f"composio-acct-labels:{user_id}:{slug}"
    labels_map = kalaos_backend.store.get(labels_key)
    if not isinstance(labels_map, dict):
        labels_map = {}

    if slug == "instagram":
        prof = data.get("user") or data.get("profile") or data
        uname = str(prof.get("username") or "").strip()
        name = str(prof.get("name") or "").strip()
        if uname:
            label = f"@{uname.lstrip('@')}"
        elif name:
            label = name
        existing = kalaos_backend.store.get(f"composio-ig:{user_id}") or {}
        if not isinstance(existing, dict):
            existing = {}
        merged = {
            **existing,
            "username": uname or existing.get("username") or "",
            "name": name or existing.get("name") or "",
            "followers_count": prof.get("followers_count", existing.get("followers_count")),
            "follows_count": prof.get("follows_count", existing.get("follows_count")),
            "media_count": prof.get("media_count", existing.get("media_count")),
            "account_type": prof.get("account_type") or existing.get("account_type") or "",
            "profile_picture_url": prof.get("profile_picture_url") or existing.get("profile_picture_url") or "",
        }
        kalaos_backend.store.set(f"composio-ig:{user_id}", merged)
        kalaos_backend.store.set(f"ig-profile:{user_id}", merged)
    elif slug == "youtube":
        items = data.get("channels") or data.get("items") or ([data] if ("statistics" in data or "snippet" in data or "id" in data) else [])
        ch = items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else data
        sn = ch.get("snippet") or {}
        st = ch.get("statistics") or ch
        ch_id = str(ch.get("id") or sn.get("channelId") or "").strip()
        ch_title = str(sn.get("channelTitle") or sn.get("title") or ch.get("title") or "").strip()
        existing = kalaos_backend.store.get(f"composio-yt:{user_id}") or {}
        if not isinstance(existing, dict):
            existing = {}
        if not ch_title and ch_id:
            ch_title = str(existing.get("channel_title") or "")
        if not ch_title and ch_id.startswith("UC"):
            try:
                req = urllib.request.Request(f"https://www.youtube.com/channel/{urllib.parse.quote(ch_id)}", headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=4.0) as resp:
                    html = resp.read().decode("utf-8", errors="ignore")
                m_t = re.search(r'<meta\s+property="og:title"\s+content="([^"]+)"', html)
                if m_t:
                    ch_title = m_t.group(1).strip()
            except Exception:
                pass
        label = ch_title or (f"Channel {ch_id[:12]}" if ch_id else "")
        merged_yt = {
            **existing,
            "channel_id": ch_id or existing.get("channel_id") or "",
            "channel_title": ch_title or existing.get("channel_title") or label,
            "subscriber_count": st.get("subscriberCount", existing.get("subscriber_count")),
            "view_count": st.get("viewCount", existing.get("view_count")),
            "video_count": st.get("videoCount", existing.get("video_count")),
        }
        kalaos_backend.store.set(f"composio-yt:{user_id}", merged_yt)
    else:
        inner = data.get("data") if isinstance(data.get("data"), dict) else data
        uname = str(inner.get("username") or inner.get("handle") or "").strip()
        disp = str(inner.get("display_name") or inner.get("name") or f"{inner.get('localizedFirstName', '')} {inner.get('localizedLastName', '')}".strip()).strip()
        label = f"@{uname.lstrip('@')}" if uname else disp

    if label:
        labels_map[chosen_alias or "_default"] = label
        kalaos_backend.store.set(labels_key, labels_map)
    return label


def _probe_mcp_toolkit(key: str, slug: str, user_id: str) -> Dict[str, Any]:
    """Directly probe a Consumer Connect MCP toolkit using a read-only action without initiating OAuth."""
    probe_cands = _MCP_PROBE_TOOLS.get(slug) or []
    if not probe_cands:
        return {"id": f"ck_{slug}", "toolkit": slug, "status": "DISCONNECTED", "error": "", "accounts": [], "selected_account": "", "account_label": ""}

    acct_key = f"composio-acct:{user_id}:{slug}"
    accts_key = f"composio-accts:{user_id}:{slug}"
    saved_alias = str(kalaos_backend.store.get(acct_key) or "").strip()

    def _run_probe(tool_slug: str, tool_args: Dict[str, Any], account_alias: str = "") -> Tuple[bool, Optional[Dict[str, Any]], str]:
        t_item: Dict[str, Any] = {"tool_slug": tool_slug, "arguments": tool_args}
        if account_alias:
            t_item["account"] = account_alias
        ok_p, res_p = _mcp_tool_call(key, "COMPOSIO_MULTI_EXECUTE_TOOL", {"tools": [t_item]}, user_id=user_id)
        if not isinstance(res_p, dict):
            return False, None, str(res_p or "")
        inner_p = res_p.get("data") if isinstance(res_p.get("data"), dict) else res_p
        rlist = inner_p.get("results") or inner_p.get("data") or []
        first = rlist[0] if isinstance(rlist, list) and rlist and isinstance(rlist[0], dict) else None
        if first is not None:
            return _unwrap_mcp_item(first, res_p)
        if ok_p and inner_p and not inner_p.get("error"):
            return True, inner_p, ""
        return False, None, _format_probe_err(None, res_p)

    ok = False
    data: Optional[Dict[str, Any]] = None
    err_str = ""
    chosen_tool, chosen_args = probe_cands[0]

    for p_tool, p_args in probe_cands:
        chosen_tool, chosen_args = p_tool, p_args
        ok, data, err_str = _run_probe(p_tool, p_args, saved_alias)
        if ok or _extract_multi_accounts(err_str):
            break
        if saved_alias:
            # Always fall back to default (no account arg) if saved_alias failed for ANY reason!
            print(f"[ComposioMCP] probe {slug} alias={saved_alias} retry_default err={err_str[:180]}", flush=True)
            ok, data, err_str = _run_probe(p_tool, p_args, "")
            if ok or _extract_multi_accounts(err_str):
                if not _extract_multi_accounts(err_str):
                    kalaos_backend.store.set(acct_key, "")
                    saved_alias = ""
                break
        if _is_not_connected_err(err_str):
            break

    aliases = _extract_multi_accounts(err_str)
    if not ok and aliases:
        chosen = saved_alias if saved_alias in aliases else aliases[0]
        kalaos_backend.store.set(acct_key, chosen)
        kalaos_backend.store.set(accts_key, aliases)
        saved_alias = chosen
        ok2, data2, err2 = _run_probe(chosen_tool, chosen_args, chosen)
        if ok2 and data2:
            data = data2
        label = _save_probe_profile_summary(user_id, slug, data, chosen)
        print(f"[ComposioMCP] probe {slug} ACTIVE multi={aliases} chosen={chosen} label={label} verify_ok={ok2}", flush=True)
        return {
            "id": chosen,
            "toolkit": slug,
            "status": "ACTIVE",
            "redirect_url": "",
            "error": "",
            "accounts": aliases,
            "selected_account": chosen,
            "account_label": label,
            "created_at": "",
        }

    if ok:
        stored_list = kalaos_backend.store.get(accts_key) or []
        if not isinstance(stored_list, list):
            stored_list = []
        if saved_alias and saved_alias not in stored_list:
            stored_list = [saved_alias] + stored_list
        label = _save_probe_profile_summary(user_id, slug, data, saved_alias)
        print(f"[ComposioMCP] probe {slug} ACTIVE alias={saved_alias or 'default'} label={label}", flush=True)
        return {
            "id": saved_alias or f"ck_{slug}",
            "toolkit": slug,
            "status": "ACTIVE",
            "redirect_url": "",
            "error": "",
            "accounts": stored_list,
            "selected_account": saved_alias,
            "account_label": label,
            "created_at": "",
        }

    print(f"[ComposioMCP] probe {slug} disconnected err={err_str[:220]}", flush=True)
    return {
        "id": f"ck_{slug}",
        "toolkit": slug,
        "status": "DISCONNECTED",
        "redirect_url": "",
        "error": "" if _is_not_connected_err(err_str) else err_str[:220],
        "accounts": [],
        "selected_account": "",
        "account_label": "",
        "created_at": "",
    }


def set_selected_account(user_id: str, toolkit_slug: str, account_alias: str) -> None:
    slug = str(toolkit_slug or "").strip().lower()
    alias = str(account_alias or "").strip()
    if not user_id or not slug:
        return
    kalaos_backend.store.set(f"composio-acct:{user_id}:{slug}", alias)
    intel_db.cache_set(f"composio_mcp_conns:{user_id}", None, ttl_sec=1)


def list_user_connections(user_id: str, force_refresh: bool = False) -> List[Dict[str, Any]]:
    """Fetch live active/pending connected accounts for a specific BrandPilot user_id."""
    key = _get_api_key(user_id)
    if not key or not user_id:
        return []
    if _is_consumer_key(key):
        cache_k = f"composio_mcp_conns:{user_id}"
        with _MCP_SID_LOCK:
            ulock = _CONN_USER_LOCKS.setdefault(user_id, threading.Lock())
        with ulock:
            if not force_refresh:
                cached = intel_db.cache_get(cache_k)
                if isinstance(cached, list) and cached:
                    return cached
            slugs = [t["slug"] for t in SUPPORTED_TOOLKITS]
            with ThreadPoolExecutor(max_workers=len(slugs)) as pool:
                out = list(pool.map(lambda s: _probe_mcp_toolkit(key, s, user_id), slugs))
            intel_db.cache_set(cache_k, out, ttl_sec=120)
            return out

    qs = urllib.parse.urlencode({"user_ids": user_id, "limit": "50"})
    ok, _, data = _composio_req("GET", f"/connected_accounts?{qs}", api_key_override=key)
    if not ok or not isinstance(data, dict):
        return []
    items = data.get("items") or data.get("data") or []
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        tk = (
            (it.get("toolkit") or {}).get("slug")
            or it.get("toolkit_slug")
            or it.get("toolkitSlug")
            or it.get("appName")
            or it.get("appUniqueId")
            or ""
        )
        raw_st = str(it.get("status") or "ACTIVE").upper()
        out.append({
            "id": str(it.get("id") or ""),
            "toolkit": str(tk).lower(),
            "status": "ACTIVE" if raw_st in ("ACTIVE", "CONNECTED") else raw_st,
            "created_at": it.get("created_at") or it.get("createdAt") or "",
        })
    return out


def initiate_connection(user_id: str, toolkit_slug: str, callback_url: str = "") -> Dict[str, Any]:
    """Generate hosted Composio OAuth URL (`redirect_url`) for the given user_id and toolkit."""
    key = _get_api_key(user_id)
    if not key:
        raise RuntimeError("COMPOSIO_API_KEY is not configured on the server.")
    slug = str(toolkit_slug or "").strip().lower()
    if slug not in [t["slug"] for t in SUPPORTED_TOOLKITS]:
        raise ValueError(f"Unsupported social toolkit: {slug}")

    if _is_consumer_key(key):
        intel_db.cache_set(f"composio_mcp_conns:{user_id}", None, ttl_sec=1)
        att = list(kalaos_backend.store.get(f"composio-attempted:{user_id}") or [])
        if slug not in att:
            att.append(slug)
            kalaos_backend.store.set(f"composio-attempted:{user_id}", att)
        ok_m, res_m = _mcp_tool_call(key, "COMPOSIO_MANAGE_CONNECTIONS", {"toolkits": [slug]}, user_id=user_id)
        print(f"[ComposioMCP] initiate {slug} ok={ok_m} preview={str(res_m)[:350]}", flush=True)
        if not ok_m:
            raise RuntimeError(f"Composio MCP manage connection failed for {slug}: {res_m}")
        parsed = _extract_mcp_connections(res_m)
        info = parsed.get(slug) or (list(parsed.values())[0] if parsed else {})
        ca_id = str(info.get("connectedAccountId") or info.get("connected_account_id") or "")
        raw_st = str(info.get("status") or "").upper()
        rurl = str(info.get("redirect_url") or "")
        if raw_st in ("ACTIVE", "CONNECTED", "ALREADY_CONNECTED") or info.get("connected") is True or (ca_id and not rurl):
            return {"ok": True, "toolkit": slug, "already_connected": True, "redirect_url": "", "connected_account_id": ca_id}
        if not rurl:
            m_url = re.search(r"https://[^\s\"'<>]+composio\.dev[^\s\"'<>]*", json.dumps(res_m))
            if m_url:
                rurl = m_url.group(0)
        if rurl:
            return {"ok": True, "toolkit": slug, "redirect_url": rurl, "connection_request_id": ""}
        raise RuntimeError(f"No OAuth link returned for {slug}: {str(res_m)[:200]}")

    ac_id = get_or_create_auth_config(slug)
    payload: Dict[str, Any] = {
        "auth_config_id": ac_id,
        "user_id": user_id,
    }
    if callback_url:
        payload["callback_url"] = callback_url
    ok, code, res = _composio_req("POST", "/connected_accounts/link", payload, api_key_override=key)
    if not ok or not isinstance(res, dict) or not res.get("redirect_url"):
        err_msg = (res.get("message") or res.get("error") or f"HTTP {code}") if isinstance(res, dict) else str(res)
        raise RuntimeError(f"Composio link failed for {slug}: {err_msg}")
    return {
        "ok": True,
        "toolkit": slug,
        "redirect_url": res["redirect_url"],
        "connection_request_id": res.get("id") or res.get("connection_request_id") or "",
    }


def disconnect_account(user_id: str, toolkit_slug: str = "", connected_account_id: str = "") -> bool:
    """Disconnect a user's Composio account after verifying strict ownership."""
    key = _get_api_key(user_id)
    conns = list_user_connections(user_id)
    targets = [
        c for c in conns
        if (connected_account_id and c["id"] == connected_account_id)
        or (toolkit_slug and c["toolkit"] == toolkit_slug.lower())
    ]
    removed = False
    if _is_consumer_key(key):
        intel_db.cache_set(f"composio_mcp_conns:{user_id}", None, ttl_sec=1)
        if toolkit_slug:
            kalaos_backend.store.set(f"composio-acct:{user_id}:{toolkit_slug.lower()}", "")
            kalaos_backend.store.set(f"composio-accts:{user_id}:{toolkit_slug.lower()}", [])
        else:
            kalaos_backend.store.set(f"composio-ck:{user_id}", None)
        removed = True
    else:
        for c in targets:
            ok, _, _ = _composio_req("DELETE", f"/connected_accounts/{urllib.parse.quote(c['id'])}", api_key_override=key)
            if ok:
                removed = True
    if toolkit_slug.lower() == "instagram":
        kalaos_backend.store.set(f"composio-ig:{user_id}", None)
        kalaos_backend.store.set(f"ig-posts:{user_id}", None)
    elif toolkit_slug.lower() == "youtube":
        kalaos_backend.store.set(f"composio-yt:{user_id}", None)
    return removed


def _resolve_tool_slug(toolkit_slug: str, candidates: List[str]) -> str:
    """Find best matching active tool slug in Composio's registry for this toolkit."""
    cache_k = f"composio_tools:{toolkit_slug}"
    slugs = intel_db.cache_get(cache_k)
    if not isinstance(slugs, list):
        ok, _, data = _composio_req("GET", f"/tools?toolkit_slug={urllib.parse.quote(toolkit_slug)}&limit=80")
        slugs = []
        if ok and isinstance(data, dict):
            for it in (data.get("items") or data.get("data") or []):
                if isinstance(it, dict) and it.get("slug"):
                    slugs.append(str(it["slug"]))
        if slugs:
            intel_db.cache_set(cache_k, slugs, ttl_sec=6 * 3600)
    upper_map = {s.upper(): s for s in (slugs or [])}
    for cand in candidates:
        if cand.upper() in upper_map:
            return upper_map[cand.upper()]
    return candidates[0]


def execute_tool(
    user_id: str,
    toolkit_slug: str,
    candidate_slugs: List[str],
    arguments: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, Any]:
    """Execute a Composio action via either Project v3.1 API (ak_) or Consumer Connect MCP (ck_)."""
    key = _get_api_key(user_id)
    if _is_consumer_key(key):
        tk_low = toolkit_slug.strip().lower()
        saved_acct = str(kalaos_backend.store.get(f"composio-acct:{user_id}:{tk_low}") or "").strip()
        last_err = f"Composio MCP failed executing {candidate_slugs[0]}"
        for slug in candidate_slugs:
            t_item: Dict[str, Any] = {"tool_slug": slug, "arguments": arguments or {}}
            if saved_acct:
                t_item["account"] = saved_acct
            ok_m, res_m = _mcp_tool_call(
                key,
                "COMPOSIO_MULTI_EXECUTE_TOOL",
                {"tools": [t_item]},
                user_id=user_id,
            )
            if ok_m and isinstance(res_m, dict):
                inner = res_m.get("data") if isinstance(res_m.get("data"), dict) else res_m
                results = inner.get("results") or inner.get("data") or res_m.get("results") or res_m
                if isinstance(results, list) and results and isinstance(results[0], dict):
                    first = results[0]
                    ok_u, data_u, err_txt = _unwrap_mcp_item(first, res_m)
                    if ok_u and data_u is not None:
                        return True, data_u
                    last_err = err_txt
                    aliases = _extract_multi_accounts(err_txt)
                    if not aliases and saved_acct:
                        # Retry without account alias in case saved alias rotated on MCP session refresh
                        ok_d, res_d = _mcp_tool_call(
                            key,
                            "COMPOSIO_MULTI_EXECUTE_TOOL",
                            {"tools": [{"tool_slug": slug, "arguments": arguments or {}}]},
                            user_id=user_id,
                        )
                        if ok_d and isinstance(res_d, dict):
                            in_d = res_d.get("data") if isinstance(res_d.get("data"), dict) else res_d
                            dl = in_d.get("results") or in_d.get("data") or []
                            if isinstance(dl, list) and dl and isinstance(dl[0], dict):
                                ok_d2, data_d2, err_txt2 = _unwrap_mcp_item(dl[0], res_d)
                                if ok_d2 and data_d2 is not None:
                                    return True, data_d2
                                err_txt = err_txt2
                                last_err = err_txt2
                                aliases = _extract_multi_accounts(err_txt2)
                    if aliases:
                        chosen = saved_acct if saved_acct in aliases else aliases[0]
                        kalaos_backend.store.set(f"composio-acct:{user_id}:{tk_low}", chosen)
                        kalaos_backend.store.set(f"composio-accts:{user_id}:{tk_low}", aliases)
                        t_retry = {"tool_slug": slug, "arguments": arguments or {}, "account": chosen}
                        ok_r, res_r = _mcp_tool_call(
                            key,
                            "COMPOSIO_MULTI_EXECUTE_TOOL",
                            {"tools": [t_retry]},
                            user_id=user_id,
                        )
                        if ok_r and isinstance(res_r, dict):
                            in_r = res_r.get("data") if isinstance(res_r.get("data"), dict) else res_r
                            r_list = in_r.get("results") or in_r.get("data") or res_r.get("results") or []
                            if isinstance(r_list, list) and r_list and isinstance(r_list[0], dict):
                                ok_r2, data_r2, err_r2 = _unwrap_mcp_item(r_list[0], res_r)
                                if ok_r2 and data_r2 is not None:
                                    return True, data_r2
                                last_err = err_r2
                    continue
                if isinstance(inner, dict) and inner and "results" not in inner and not inner.get("error"):
                    return True, inner
            elif isinstance(res_m, dict):
                last_err = _format_probe_err(None, res_m)
        return False, {"error": last_err}

    conns = [c for c in list_user_connections(user_id) if c["toolkit"] == toolkit_slug.lower() and c["status"] == "ACTIVE"]
    if not conns:
        return False, {"error": f"No active Composio {toolkit_slug} connection for this user."}
    ca_id = conns[0]["id"]
    tool_slug = _resolve_tool_slug(toolkit_slug, candidate_slugs)
    ok, code, res = _composio_req(
        "POST",
        f"/tools/execute/{urllib.parse.quote(tool_slug)}",
        {"connected_account_id": ca_id, "arguments": arguments or {}},
        timeout=18.0,
        api_key_override=key,
    )
    if not ok:
        return False, res
    if isinstance(res, dict) and "data" in res:
        return bool(res.get("successful", True)), res.get("data")
    return True, res


def get_full_status(user_id: str, refresh: bool = False) -> Dict[str, Any]:
    """Return Composio configuration status + connected social platforms + synced summaries."""
    configured = is_configured(user_id)
    conns = list_user_connections(user_id, force_refresh=refresh) if configured else []
    conn_by_tk: Dict[str, Dict[str, Any]] = {}
    for c in conns:
        tk = c["toolkit"]
        if tk not in conn_by_tk or c["status"] == "ACTIVE":
            conn_by_tk[tk] = c

    ig_data = kalaos_backend.store.get(f"composio-ig:{user_id}") or {}
    yt_data = kalaos_backend.store.get(f"composio-yt:{user_id}") or {}

    toolkits_out: List[Dict[str, Any]] = []
    for meta in SUPPORTED_TOOLKITS:
        slug = meta["slug"]
        c = conn_by_tk.get(slug)
        extra = {}
        if slug == "instagram" and isinstance(ig_data, dict):
            extra = {
                "username": ig_data.get("username"),
                "followers": ig_data.get("followers_count"),
                "post_count": len((kalaos_backend.store.get(f"ig-posts:{user_id}") or {}).get("posts") or []),
                "synced_at": ig_data.get("synced_at"),
                "best_posting_window": ig_data.get("best_posting_window"),
            }
        elif slug == "youtube" and isinstance(yt_data, dict):
            extra = {
                "channel_title": yt_data.get("channel_title"),
                "subscribers": yt_data.get("subscriber_count"),
                "video_count": yt_data.get("video_count"),
                "synced_at": yt_data.get("synced_at"),
            }
        labels_map = kalaos_backend.store.get(f"composio-acct-labels:{user_id}:{slug}") or {}
        if not isinstance(labels_map, dict):
            labels_map = {}
        acct_lbl = (c.get("account_label") if c else "") or labels_map.get(c.get("selected_account", "") if c else "") or labels_map.get("_default", "")
        if not acct_lbl and extra:
            if extra.get("username"):
                acct_lbl = f"@{str(extra['username']).lstrip('@')}"
            elif extra.get("channel_title"):
                acct_lbl = str(extra["channel_title"])
        toolkits_out.append({
            **meta,
            "connected": bool(c and c["status"] == "ACTIVE"),
            "status": c["status"] if c else "DISCONNECTED",
            "connected_account_id": c["id"] if c else "",
            "selected_account": c.get("selected_account", "") if c else "",
            "account_label": acct_lbl,
            "account_labels": labels_map,
            "accounts": c.get("accounts") or [],
            "error": c.get("error", "") if c else "",
            **extra,
        })

    return {
        "configured": configured,
        "toolkits": toolkits_out,
        "setup_hint": (
            "" if configured
            else "Set COMPOSIO_API_KEY in Railway / .env (or save it in the Setup box) so every user can log in with their Instagram, YouTube, TikTok, LinkedIn & X accounts via Composio OAuth."
        ),
    }


def _compute_best_posting_window(posts: List[Dict[str, Any]]) -> str:
    """Estimate user's top-performing IST posting hour from real engagement across synced posts."""
    hour_scores: Dict[int, List[float]] = {}
    for p in posts:
        ts = str(p.get("timestamp") or "")
        if len(ts) < 13:
            continue
        try:
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            ist_hour = (dt.hour + 5 + (1 if dt.minute >= 30 else 0)) % 24
            ins = p.get("insights") or {}
            score = float(p.get("likes") or 0) + float(p.get("comments") or 0) * 3.0 + float(ins.get("saved") or 0) * 4.0 + float(ins.get("shares") or 0) * 4.0
            hour_scores.setdefault(ist_hour, []).append(score)
        except Exception:
            continue
    if not hour_scores:
        return ""
    best_h = max(hour_scores.keys(), key=lambda h: sum(hour_scores[h]) / max(1, len(hour_scores[h])))
    return f"{best_h:02d}:00 IST (Derived from your synced account analytics)"


def _is_auth_expired_error(err_val: Any) -> bool:
    txt = str(err_val or "").lower()
    return any(
        tok in txt
        for tok in (
            "190",
            "oauthexception",
            "session has expired",
            "error validating access token",
            "invalid oauth",
            "token expired",
            "expired",
            "unauthorized",
            "401",
            "not connected",
            "no active connection",
            "connection not found",
        )
    )


def _summarize_posts_insights(posts: List[Dict[str, Any]]) -> Dict[str, Any]:
    total_likes = 0
    total_comments = 0
    total_reach = 0
    total_views = 0
    total_saves = 0
    total_shares = 0
    has_likes = has_comments = has_reach = has_views = has_saves = has_shares = False
    for p in posts:
        if not isinstance(p, dict):
            continue
        if p.get("likes") is not None:
            total_likes += int(p["likes"] or 0)
            has_likes = True
        if p.get("comments") is not None:
            total_comments += int(p["comments"] or 0)
            has_comments = True
        ins = p.get("insights") or {}
        if ins.get("reach") is not None:
            total_reach += int(ins["reach"] or 0)
            has_reach = True
        v_raw = ins.get("views") if ins.get("views") is not None else ins.get("plays")
        if v_raw is not None:
            total_views += int(v_raw or 0)
            has_views = True
        if ins.get("saved") is not None:
            total_saves += int(ins["saved"] or 0)
            has_saves = True
        if ins.get("shares") is not None:
            total_shares += int(ins["shares"] or 0)
            has_shares = True

    unavailable: List[str] = []
    if posts:
        if not has_reach:
            unavailable.append("reach")
        if not has_views:
            unavailable.append("views")
        if not has_saves:
            unavailable.append("saved")
        if not has_shares:
            unavailable.append("shares")

    eng_total = total_likes + total_comments + total_saves + total_shares
    avg_er: Optional[float] = None
    if has_reach and total_reach > 0:
        avg_er = round((eng_total / float(total_reach)) * 100.0, 2)

    return {
        "post_count": len(posts),
        "likes": total_likes if has_likes else None,
        "comments": total_comments if has_comments else None,
        "reach": total_reach if has_reach else None,
        "views": total_views if has_views else None,
        "saved": total_saves if has_saves else None,
        "shares": total_shares if has_shares else None,
        "avg_engagement_rate": avg_er,
        "unavailable_metrics": unavailable,
    }


def _extract_ig_insights_rows(i_data: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    rows = []
    if isinstance(i_data, dict):
        rows = i_data.get("data") or i_data.get("insights") or []
    elif isinstance(i_data, list):
        rows = i_data
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "").strip()
        if not name:
            continue
        vals = row.get("values")
        if isinstance(vals, list) and vals:
            # Sum recent daily values when multi-day account insights are returned
            numeric_vals = [float(v.get("value")) for v in vals if isinstance(v, dict) and isinstance(v.get("value"), (int, float))]
            if len(numeric_vals) > 1:
                out[name] = int(round(sum(numeric_vals)))
            elif isinstance(vals[0], dict) and vals[0].get("value") is not None:
                out[name] = vals[0].get("value")
        elif isinstance(row.get("total_value"), dict) and row["total_value"].get("value") is not None:
            out[name] = row["total_value"].get("value")
        elif row.get("value") is not None:
            out[name] = row.get("value")
    return out


def sync_instagram_account(user_id: str) -> Dict[str, Any]:
    """Sync connected Instagram Business/Creator profile, account insights, and post metrics via Composio."""
    ok_u, u_data = execute_tool(
        user_id,
        "instagram",
        ["INSTAGRAM_GET_USER_INFO", "INSTAGRAM_GET_IG_USER_PROFILE", "INSTAGRAM_GET_ME"],
        {},
    )
    if not ok_u or not isinstance(u_data, dict):
        err_msg = str((u_data.get("error") if isinstance(u_data, dict) else u_data) or "Failed to read Instagram profile")
        raise RuntimeError(
            ("Instagram token expired or permissions revoked — please Reconnect Instagram. Details: " + err_msg)
            if _is_auth_expired_error(err_msg)
            else f"Failed to read Instagram profile via Composio: {err_msg}"
        )

    prof = u_data.get("user") or u_data.get("profile") or u_data
    ig_uid = str(prof.get("id") or prof.get("user_id") or "").strip()

    # Fetch media across compatible Composio Instagram argument schemas
    raw_media: List[Any] = []
    media_error = ""
    media_arg_candidates: List[Dict[str, Any]] = []
    if ig_uid:
        media_arg_candidates.extend([{"ig_user_id": ig_uid, "limit": 25}, {"user_id": ig_uid, "limit": 25}])
    media_arg_candidates.extend([{"ig_user_id": "me", "limit": 25}, {"limit": 25}, {}])

    for m_args in media_arg_candidates:
        ok_m, m_data = execute_tool(
            user_id,
            "instagram",
            ["INSTAGRAM_GET_IG_USER_MEDIA", "INSTAGRAM_LIST_ALL_IG_MEDIA", "INSTAGRAM_GET_USER_MEDIA"],
            m_args,
        )
        if ok_m and isinstance(m_data, dict):
            cand = m_data.get("data") or m_data.get("media") or m_data.get("items") or []
            if isinstance(cand, list):
                raw_media = cand
                media_error = ""
                break
        elif ok_m and isinstance(m_data, list):
            raw_media = m_data
            media_error = ""
            break
        elif isinstance(m_data, dict) and m_data.get("error"):
            media_error = str(m_data.get("error"))

    # Optional Account-Level Insights (gracefully records unavailable metrics if personal/IG-login restricted)
    account_insights: Dict[str, Any] = {}
    account_insights_note = ""
    if ig_uid:
        for acct_metrics in ("reach,profile_views,accounts_engaged,total_interactions", "reach,profile_views", "reach"):
            ok_ai, ai_data = execute_tool(
                user_id,
                "instagram",
                ["INSTAGRAM_GET_IG_USER_INSIGHTS", "INSTAGRAM_GET_USER_INSIGHTS"],
                {"ig_user_id": ig_uid, "metric": acct_metrics, "period": "day", "metric_type": "total_value"},
            )
            if not ok_ai:
                ok_ai, ai_data = execute_tool(
                    user_id,
                    "instagram",
                    ["INSTAGRAM_GET_IG_USER_INSIGHTS", "INSTAGRAM_GET_USER_INSIGHTS"],
                    {"ig_user_id": ig_uid, "metric": acct_metrics, "period": "day"},
                )
            if ok_ai and ai_data:
                extracted_ai = _extract_ig_insights_rows(ai_data)
                if extracted_ai:
                    account_insights = extracted_ai
                    break
            elif isinstance(ai_data, dict) and ai_data.get("error"):
                account_insights_note = str(ai_data.get("error"))[:180]

    posts: List[Dict[str, Any]] = []
    for m in raw_media[:25]:
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or "").strip()
        mtype = str(m.get("media_type") or "").upper()
        caption = str(m.get("caption") or "")[:500]
        ins_map: Dict[str, Any] = {}
        ins_note = ""
        if mid:
            metric_sets = (
                ("reach,saved,shares,views,total_interactions", "reach,saved,shares,plays", "reach,saved,shares", "reach")
                if mtype in ("VIDEO", "REELS")
                else ("reach,saved,shares,total_interactions", "reach,saved,shares", "reach")
            )
            for metric_str in metric_sets:
                ok_i, i_data = execute_tool(
                    user_id,
                    "instagram",
                    ["INSTAGRAM_GET_IG_MEDIA_INSIGHTS"],
                    {"ig_media_id": mid, "metric": metric_str},
                )
                if not ok_i:
                    ok_i, i_data = execute_tool(
                        user_id,
                        "instagram",
                        ["INSTAGRAM_GET_IG_MEDIA_INSIGHTS"],
                        {"media_id": mid, "metric": metric_str},
                    )
                if ok_i and i_data:
                    ins_map = _extract_ig_insights_rows(i_data)
                    if ins_map:
                        ins_note = ""
                        break
                elif isinstance(i_data, dict) and i_data.get("error"):
                    ins_note = str(i_data.get("error"))[:160]

        posts.append({
            "id": mid,
            "type": m.get("media_type"),
            "product": m.get("media_product_type"),
            "caption": caption,
            "permalink": m.get("permalink"),
            "timestamp": m.get("timestamp"),
            "thumb": m.get("thumbnail_url") if mtype in ("VIDEO", "REELS") else (m.get("media_url") or m.get("thumbnail_url") or ""),
            "likes": m.get("like_count"),
            "comments": m.get("comments_count"),
            "genre": kalaos_backend._classify_genre(caption),
            "insights": ins_map,
            "insights_unavailable_reason": (ins_note or "Restricted or unavailable for this media type") if not ins_map else "",
        })

    synced_at = datetime.now(timezone.utc).isoformat()
    best_win = _compute_best_posting_window(posts)
    agg = _summarize_posts_insights(posts)
    summary = {
        "username": prof.get("username"),
        "name": prof.get("name"),
        "followers_count": prof.get("followers_count"),
        "follows_count": prof.get("follows_count"),
        "media_count": prof.get("media_count"),
        "account_type": prof.get("account_type"),
        "profile_picture_url": prof.get("profile_picture_url"),
        "best_posting_window": best_win,
        "account_insights": account_insights,
        "account_insights_note": account_insights_note,
        "aggregated": agg,
        "media_error": media_error,
        "needs_reconnect": bool(media_error and _is_auth_expired_error(media_error)),
        "synced_at": synced_at,
    }
    kalaos_backend.store.set(f"composio-ig:{user_id}", summary)
    kalaos_backend.store.set(f"ig-profile:{user_id}", summary)
    kalaos_backend.store.set(f"ig-posts:{user_id}", {"syncedAt": synced_at, "posts": posts, "mediaError": media_error})
    return {"ok": True, "profile": summary, "post_count": len(posts), "posts": posts, "media_error": media_error}


def get_instagram_insights_payload(user_id: str) -> Dict[str, Any]:
    """Return real Instagram profile, insights, aggregated metrics, and error/reconnect state."""
    comp_status = get_full_status(user_id, refresh=False) if is_configured(user_id) else {"configured": False, "toolkits": []}
    ig_tk = next((t for t in (comp_status.get("toolkits") or []) if t.get("slug") == "instagram"), None)
    direct_st = kalaos_backend.ig_status(user_id)
    comp_ig = kalaos_backend.store.get(f"composio-ig:{user_id}") or {}
    ig_prof = kalaos_backend.store.get(f"ig-profile:{user_id}") or comp_ig or direct_st.get("profile") or {}
    posts_obj = kalaos_backend.store.get(f"ig-posts:{user_id}") or {"syncedAt": None, "posts": []}
    posts = posts_obj.get("posts") or []
    agg = _summarize_posts_insights(posts)

    comp_connected = bool(ig_tk and ig_tk.get("connected"))
    direct_connected = bool(direct_st.get("connected") and not direct_st.get("tokenExpired"))
    connected = comp_connected or direct_connected
    token_expired = bool(direct_st.get("tokenExpired")) or bool(
        isinstance(comp_ig, dict) and comp_ig.get("needs_reconnect")
    ) or bool(ig_tk and _is_auth_expired_error(ig_tk.get("error")))

    err_msg = (
        (direct_st.get("error") or "")
        or (ig_tk.get("error") if ig_tk else "")
        or (posts_obj.get("mediaError") or "")
        or (comp_ig.get("media_error") if isinstance(comp_ig, dict) else "")
    )

    return {
        "ok": True,
        "connected": connected,
        "source": "composio" if comp_connected else ("direct_oauth" if direct_connected else "none"),
        "composioConfigured": bool(comp_status.get("configured")),
        "directConfigured": bool(direct_st.get("configured")),
        "connectUrl": direct_st.get("connectUrl"),
        "tokenExpired": token_expired,
        "needsReconnect": token_expired or bool(err_msg and _is_auth_expired_error(err_msg)),
        "error": err_msg,
        "username": (ig_prof.get("username") if isinstance(ig_prof, dict) else None) or direct_st.get("username") or "",
        "profile": ig_prof if isinstance(ig_prof, dict) else {},
        "accountInsights": (ig_prof.get("account_insights") if isinstance(ig_prof, dict) else {}) or {},
        "accountInsightsNote": (ig_prof.get("account_insights_note") if isinstance(ig_prof, dict) else "") or "",
        "aggregated": agg,
        "syncedAt": posts_obj.get("syncedAt") or (ig_prof.get("synced_at") if isinstance(ig_prof, dict) else None),
        "posts": posts,
    }


def sync_youtube_account(user_id: str) -> Dict[str, Any]:
    """Sync the user's connected YouTube channel statistics & recent videos via Composio."""
    ok_c, c_data = execute_tool(
        user_id,
        "youtube",
        ["YOUTUBE_GET_CHANNEL_STATISTICS", "YOUTUBE_LIST_USER_PLAYLISTS", "YOUTUBE_LIST_CHANNEL_VIDEOS"],
        {"mine": True},
    )
    if not ok_c or not isinstance(c_data, dict):
        ok_p, p_data = execute_tool(user_id, "youtube", ["YOUTUBE_LIST_USER_PLAYLISTS"], {"mine": True, "maxResults": 5})
        if ok_p and isinstance(p_data, dict) and (p_data.get("items") or []):
            ch_id_found = str(((p_data.get("items") or [{}])[0].get("snippet") or {}).get("channelId") or "")
            if ch_id_found:
                ok_c, c_data = execute_tool(user_id, "youtube", ["YOUTUBE_GET_CHANNEL_STATISTICS"], {"id": ch_id_found})
            else:
                ok_c, c_data = True, p_data
    if not ok_c or not isinstance(c_data, dict):
        raise RuntimeError(f"Failed to read YouTube channel via Composio: {c_data}")

    items = c_data.get("channels") or c_data.get("items") or [c_data]
    ch = items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else c_data
    sn = ch.get("snippet") or {}
    st = ch.get("statistics") or ch
    ch_id = ch.get("id") or ""
    ch_title = str(sn.get("channelTitle") or sn.get("title") or ch.get("title") or "").strip()

    videos: List[Dict[str, Any]] = []
    if ch_id:
        ok_v, v_data = execute_tool(
            user_id,
            "youtube",
            ["YOUTUBE_LIST_CHANNEL_VIDEOS", "YOUTUBE_SEARCH_YOU_TUBE"],
            {"channelId": ch_id, "maxResults": 15},
        )
        if ok_v and isinstance(v_data, dict):
            videos = (v_data.get("items") or v_data.get("videos") or [])[:15]
            if not ch_title and videos:
                v0 = videos[0] if isinstance(videos[0], dict) else {}
                ch_title = str((v0.get("snippet") or {}).get("channelTitle") or v0.get("channelTitle") or "").strip()
    if not ch_title:
        existing_yt = kalaos_backend.store.get(f"composio-yt:{user_id}") or {}
        if isinstance(existing_yt, dict):
            ch_title = str(existing_yt.get("channel_title") or "")

    synced_at = datetime.now(timezone.utc).isoformat()
    summary = {
        "channel_id": ch_id,
        "channel_title": ch_title or (f"YouTube Channel ({ch_id[:10]})" if ch_id else "Connected YouTube Channel"),
        "subscriber_count": st.get("subscriberCount"),
        "view_count": st.get("viewCount"),
        "video_count": st.get("videoCount"),
        "videos": videos,
        "synced_at": synced_at,
    }
    kalaos_backend.store.set(f"composio-yt:{user_id}", summary)
    return {"ok": True, **summary}


def discover_instagram_reels_authenticated(user_id: str, genre: str, niche: str, limit: int = 12) -> List[Dict[str, Any]]:
    """Use connected Composio Instagram / ScrapeCreators account to discover real public Reels."""
    conns = {c["toolkit"] for c in list_user_connections(user_id) if c["status"] == "ACTIVE"}
    if "instagram" not in conns and "scrapecreators" not in conns:
        return []

    out: List[Dict[str, Any]] = []
    raw_niche = re.sub(r"[^a-zA-Z0-9]", "", f"{niche}".split()[0]).lower() if niche else ""
    raw_genre = re.sub(r"[^a-zA-Z0-9]", "", f"{genre}".split()[0]).lower() if genre else ""
    candidates: List[str] = []
    for c_tag in (raw_niche, raw_genre, "reels", "trending"):
        if c_tag and c_tag not in candidates:
            candidates.append(c_tag)
    chosen_tag = candidates[0] if candidates else "trending"
    media_rows: List[Dict[str, Any]] = []
    last_ig_err = ""

    if "instagram" in conns:
        ok_u, u_data = execute_tool(user_id, "instagram", ["INSTAGRAM_GET_USER_INFO"], {})
        prof = (u_data.get("user") or u_data) if (ok_u and isinstance(u_data, dict)) else {}
        ig_uid = str(prof.get("id") or prof.get("user_id") or "")
        if ig_uid:
            for tag in candidates[:2]:
                ok_h, h_data = execute_tool(
                    user_id,
                    "instagram",
                    ["INSTAGRAM_GET_IG_HASHTAG_SEARCH", "INSTAGRAM_SEARCH_HASHTAGS"],
                    {"ig_user_id": ig_uid, "q": tag},
                )
                if not ok_h:
                    ok_h, h_data = execute_tool(
                        user_id,
                        "instagram",
                        ["INSTAGRAM_GET_IG_HASHTAG_SEARCH", "INSTAGRAM_SEARCH_HASHTAGS"],
                        {"user_id": ig_uid, "q": tag},
                    )
                tag_items = (h_data.get("data") or []) if (ok_h and isinstance(h_data, dict)) else []
                if not tag_items:
                    last_ig_err = str(h_data)[:200] if h_data else "empty"
                    continue
                tag_id = str(tag_items[0].get("id") or "")
                if not tag_id:
                    continue
                ok_m, m_data = execute_tool(
                    user_id,
                    "instagram",
                    ["INSTAGRAM_GET_IG_HASHTAG_TOP_MEDIA", "INSTAGRAM_GET_IG_HASHTAG_RECENT_MEDIA"],
                    {"ig_hashtag_id": tag_id, "ig_user_id": ig_uid},
                )
                rows = (m_data.get("data") or []) if (ok_m and isinstance(m_data, dict)) else []
                if rows:
                    media_rows = rows
                    chosen_tag = tag
                    break

    if not media_rows and _is_consumer_key(_get_api_key(user_id)):
        # Try ScrapeCreators via Composio MCP when user connected ScrapeCreators for public IG Reels search
        sc_q = re.sub(r"[/|,&]+", " ", f"{genre} {niche}".strip()).strip() or genre or "trending"
        ok_sc, sc_res = execute_tool(
            user_id,
            "scrapecreators",
            ["SCRAPECREATORS_SEARCH_INSTAGRAM_REELS", "SCRAPECREATORS_SEARCH_INSTAGRAM_HASHTAG_POSTS"],
            {"query": sc_q, "hashtag": chosen_tag},
        )
        if ok_sc and isinstance(sc_res, dict):
            sc_items = sc_res.get("reels") or sc_res.get("posts") or sc_res.get("items") or sc_res.get("data") or []
            if isinstance(sc_items, list):
                for m in sc_items[:limit]:
                    if not isinstance(m, dict):
                        continue
                    code_s = m.get("shortcode") or m.get("code") or ""
                    p_url = str(m.get("permalink") or m.get("url") or (f"https://www.instagram.com/reel/{code_s}/" if code_s else "")).strip()
                    if not p_url:
                        continue
                    owner = m.get("owner") if isinstance(m.get("owner"), dict) else {}
                    uname_s = str(owner.get("username") or m.get("username") or "Creator").lstrip("@")
                    cap_s = str((m.get("caption") or {}).get("text") if isinstance(m.get("caption"), dict) else (m.get("caption") or m.get("title") or f"{genre} Trending Reel"))[:120]
                    raw_views = m.get("play_count") if m.get("play_count") is not None else m.get("view_count")
                    out.append({
                        "platform": "Instagram Reels",
                        "title": cap_s,
                        "creator_name": f"@{uname_s}",
                        "creator_url": f"https://www.instagram.com/{uname_s}/",
                        "original_url": p_url,
                        "thumbnail_url": str(m.get("thumbnail_url") or m.get("display_url") or ""),
                        "published_at": str(m.get("taken_at") or m.get("timestamp") or "")[:10],
                        "duration_sec": int(m.get("video_duration") or 30),
                        "views": int(raw_views) if raw_views is not None else None,
                        "likes": int(m["like_count"]) if m.get("like_count") is not None else None,
                        "comments": int(m["comment_count"]) if m.get("comment_count") is not None else None,
                        "engagement_rate": None,
                        "creator_size": "unknown",
                        "reason": f"Public Instagram Reel discovered for {genre} {niche} via Composio ScrapeCreators",
                        "source": "Composio ScrapeCreators Instagram Reels",
                    })
                if out:
                    print(f"[ComposioMCP] discover_ig_reels scrapecreators found={len(out)}", flush=True)
                    return out
    if last_ig_err:
        print(f"[ComposioMCP] discover_ig_hashtag err={last_ig_err}", flush=True)

    for idx, m in enumerate(media_rows[:limit], start=1):
        if not isinstance(m, dict) or not m.get("permalink"):
            continue
        likes = m.get("like_count")
        comments = m.get("comments_count")
        out.append({
            "platform": "Instagram Reels" if m.get("media_type") == "VIDEO" else "Instagram Post",
            "title": str(m.get("caption") or f"#{chosen_tag} Trending Reel")[:120],
            "creator_name": f"#{chosen_tag} Creator",
            "creator_url": str(m.get("permalink") or ""),
            "original_url": str(m.get("permalink") or ""),
            "thumbnail_url": str(m.get("thumbnail_url") or m.get("media_url") or ""),
            "published_at": str(m.get("timestamp") or "")[:10],
            "duration_sec": 30,
            "views": None,
            "likes": int(likes) if likes is not None else None,
            "comments": int(comments) if comments is not None else None,
            "engagement_rate": None,
            "creator_size": "unknown",
            "reason": f"Live Instagram #{chosen_tag} hashtag discovery via connected Composio IG account",
            "source": f"Composio Instagram Graph (#{chosen_tag})",
        })

    # Fallback 1: Public web index for real clickable instagram.com/reel/... links in this genre/niche
    if len(out) < 4:
        try:
            q_terms = " ".join(p for p in (genre, niche, "trending reel") if p).strip()
            q = urllib.parse.quote_plus(f"site:instagram.com/reel {q_terms}")
            req = urllib.request.Request(f"https://html.duckduckgo.com/html/?q={q}", headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                html_s = resp.read().decode("utf-8", errors="ignore")[:120000]
            seen_urls = {r["original_url"] for r in out}
            links = re.findall(r'href="([^"]*instagram\.com/reel/[^"&]+)"[^>]*>(.*?)</a>', html_s, flags=re.IGNORECASE | re.DOTALL)
            for raw_u, raw_t in links:
                if "uddg=" in raw_u:
                    qs = urllib.parse.parse_qs(urllib.parse.urlparse(raw_u).query)
                    clean_u = (qs.get("uddg") or [""])[0]
                else:
                    clean_u = raw_u
                clean_u = clean_u.split("?")[0].rstrip("/") + "/"
                if "instagram.com/reel/" not in clean_u or clean_u in seen_urls:
                    continue
                seen_urls.add(clean_u)
                title_txt = re.sub(r"<[^>]+>", " ", raw_t).strip()
                title_txt = re.sub(r"\s+", " ", title_txt)[:120] or f"{genre} Trending Instagram Reel"
                out.append({
                    "platform": "Instagram Reels",
                    "title": title_txt,
                    "creator_name": "Instagram Creator",
                    "creator_url": clean_u,
                    "original_url": clean_u,
                    "thumbnail_url": "",
                    "published_at": "",
                    "duration_sec": 30,
                    "views": None,
                    "likes": None,
                    "comments": None,
                    "engagement_rate": None,
                    "creator_size": "unknown",
                    "reason": f"Public Instagram Reel web-indexed for {genre} {niche}".strip(),
                    "source": "Instagram Reels Web Index (Views hidden by Meta)",
                })
                if len(out) >= limit:
                    break
        except Exception:
            pass

    # Note: Never substitute the user's own uploaded ig-posts into Genre Trending Discovery.
    print(f"[ComposioMCP] discover_ig_reels genre={genre} niche={niche} found={len(out)}", flush=True)
    return out


def discover_youtube_shorts_authenticated(user_id: str, query: str, max_res: int = 15) -> List[Dict[str, Any]]:
    """Use connected Composio YouTube account to search & fetch verified video stats."""
    conns = [c for c in list_user_connections(user_id) if c["toolkit"] == "youtube" and c["status"] == "ACTIVE"]
    if not conns:
        return []
    clean_q = re.sub(r"[/|,&]+", " ", str(query or "")).strip()
    clean_q = re.sub(r"\s+", " ", clean_q)
    ok_s, s_data = execute_tool(
        user_id,
        "youtube",
        ["YOUTUBE_SEARCH_YOU_TUBE"],
        {"q": f"{clean_q} #shorts", "type": "video", "videoDuration": "short", "maxResults": min(25, max_res)},
    )
    items = (s_data.get("items") or s_data.get("results") or s_data.get("videos") or []) if (ok_s and isinstance(s_data, dict)) else []
    vid_ids = [str((it.get("id") or {}).get("videoId") or it.get("videoId") or (it.get("id") if isinstance(it.get("id"), str) else "") or "") for it in items if isinstance(it, dict)]
    vid_ids = [v for v in vid_ids if v]
    if not vid_ids:
        return []

    ok_d, d_data = execute_tool(
        user_id,
        "youtube",
        ["YOUTUBE_GET_VIDEO_DETAILS_BATCH"],
        {"id": ",".join(vid_ids[:20])},
    )
    det_rows = (d_data.get("items") or d_data.get("videos") or d_data.get("results") or []) if (ok_d and isinstance(d_data, dict)) else []
    out: List[Dict[str, Any]] = []
    for row in det_rows:
        if not isinstance(row, dict):
            continue
        sn = row.get("snippet") or {}
        st = row.get("statistics") or {}
        vid_id = str(row.get("id") or "")
        views = int(st["viewCount"]) if st.get("viewCount") is not None else None
        likes = int(st["likeCount"]) if st.get("likeCount") is not None else None
        comments = int(st["commentCount"]) if st.get("commentCount") is not None else None
        er = round(((likes or 0) + (comments or 0)) / views * 100.0, 2) if views and likes is not None else None
        thumbs = sn.get("thumbnails") or {}
        t_url = (thumbs.get("high") or thumbs.get("medium") or thumbs.get("default") or {}).get("url", "")
        out.append({
            "platform": "YouTube Shorts",
            "title": str(sn.get("title") or ""),
            "creator_name": str(sn.get("channelTitle") or ""),
            "creator_url": f"https://www.youtube.com/channel/{sn.get('channelId','')}",
            "original_url": f"https://www.youtube.com/shorts/{vid_id}",
            "thumbnail_url": t_url,
            "published_at": str(sn.get("publishedAt") or "")[:10],
            "duration_sec": 45,
            "views": views,
            "likes": likes,
            "comments": comments,
            "engagement_rate": er,
            "creator_size": "unknown",
            "source": "Composio Authenticated YouTube OAuth",
        })
    return out
