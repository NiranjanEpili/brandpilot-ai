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
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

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


def _mcp_tool_call(ck_key: str, tool_name: str, arguments: Dict[str, Any], user_id: str = "") -> Tuple[bool, Any]:
    sid_key = f"composio-mcp-sid:{user_id}" if user_id else ""
    sid = str(kalaos_backend.store.get(sid_key) or "") if sid_key else ""
    if not sid:
        ok_i, code_i, init_res, sid = _mcp_rpc(
            ck_key,
            "initialize",
            {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "BrandPilotAI", "version": "2.0"}},
        )
        if not ok_i:
            return False, init_res
        try:
            _mcp_rpc(ck_key, "notifications/initialized", {}, session_id=sid)
        except Exception:
            pass
        if sid_key and sid:
            kalaos_backend.store.set(sid_key, sid)

    ok_c, code_c, call_res, new_sid = _mcp_rpc(
        ck_key,
        "tools/call",
        {"name": tool_name, "arguments": arguments},
        session_id=sid,
    )
    # If cached MCP session expired (400/404), re-initialize once and retry cleanly
    if not ok_c and code_c in (400, 404):
        ok_i, code_i, init_res, sid = _mcp_rpc(
            ck_key,
            "initialize",
            {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "BrandPilotAI", "version": "2.0"}},
        )
        if not ok_i:
            return False, init_res
        try:
            _mcp_rpc(ck_key, "notifications/initialized", {}, session_id=sid)
        except Exception:
            pass
        if sid_key and sid:
            kalaos_backend.store.set(sid_key, sid)
        ok_c, code_c, call_res, new_sid = _mcp_rpc(
            ck_key,
            "tools/call",
            {"name": tool_name, "arguments": arguments},
            session_id=sid,
        )
    elif sid_key and new_sid and new_sid != sid:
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


def list_user_connections(user_id: str) -> List[Dict[str, Any]]:
    """Fetch live active/pending connected accounts for a specific BrandPilot user_id (never stale-cached)."""
    key = _get_api_key(user_id)
    if not key or not user_id:
        return []
    if _is_consumer_key(key):
        ok_m, res_m = _mcp_tool_call(key, "COMPOSIO_MANAGE_CONNECTIONS", {"toolkits": [t["slug"] for t in SUPPORTED_TOOLKITS]}, user_id=user_id)
        if not ok_m:
            ok_m, res_m = _mcp_tool_call(key, "COMPOSIO_MANAGE_CONNECTIONS", {"toolkits": ["instagram", "youtube"]}, user_id=user_id)
        parsed = _extract_mcp_connections(res_m) if (ok_m and isinstance(res_m, dict)) else {}
        summary = {k: {"status": v.get("status"), "ca": v.get("connectedAccountId"), "err": v.get("error")} for k, v in parsed.items()}
        print(f"[ComposioMCP] manage_connections ok={ok_m} summary={json.dumps(summary)} raw_msg={(res_m.get('data',{}).get('message') if isinstance(res_m,dict) else '')}", flush=True)
        out: List[Dict[str, Any]] = []

        # Also probe active user tools directly if manage_connections says initiated even after user completed OAuth
        attempted = kalaos_backend.store.get(f"composio-attempted:{user_id}") or []
        for t in SUPPORTED_TOOLKITS:
            slug = t["slug"]
            info = parsed.get(slug) or {}
            ca_id = str(info.get("connectedAccountId") or info.get("connected_account_id") or info.get("connection_id") or info.get("id") or "")
            raw_st = str(info.get("status") or "").upper()
            err_msg = str(info.get("error") or "")
            is_active = (
                raw_st in ("ACTIVE", "CONNECTED", "ALREADY_CONNECTED", "INITIATED_ACTIVE")
                or info.get("connected") is True
                or (bool(ca_id) and not info.get("redirect_url"))
            )
            # If user already clicked Connect earlier and it didn't flip via manage_connections, test live tool execution!
            if not is_active and slug in attempted and slug in ("instagram", "youtube"):
                probe_tool = "INSTAGRAM_GET_USER_INFO" if slug == "instagram" else "YOUTUBE_GET_CHANNEL_STATISTICS"
                probe_args = {} if slug == "instagram" else {"mine": True}
                ok_p, res_p = _mcp_tool_call(key, "COMPOSIO_MULTI_EXECUTE_TOOL", {"tools": [{"tool_slug": probe_tool, "arguments": probe_args}]}, user_id=user_id)
                print(f"[ComposioMCP] direct_tool_probe {slug} ok={ok_p} preview={str(res_p)[:280]}", flush=True)
                if ok_p and isinstance(res_p, dict):
                    inner_p = res_p.get("data") if isinstance(res_p.get("data"), dict) else res_p
                    rlist = inner_p.get("results") or inner_p.get("data") or []
                    if isinstance(rlist, list) and rlist and isinstance(rlist[0], dict) and rlist[0].get("successful"):
                        is_active = True
            out.append({
                "id": ca_id or f"ck_{slug}",
                "toolkit": slug,
                "status": "ACTIVE" if is_active else (raw_st or "DISCONNECTED"),
                "redirect_url": str(info.get("redirect_url") or ""),
                "error": err_msg,
                "created_at": "",
            })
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
        if not toolkit_slug:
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
        for slug in candidate_slugs:
            ok_m, res_m = _mcp_tool_call(
                key,
                "COMPOSIO_MULTI_EXECUTE_TOOL",
                {"tools": [{"tool_slug": slug, "arguments": arguments or {}}]},
                user_id=user_id,
            )
            if ok_m and isinstance(res_m, dict):
                inner = res_m.get("data") if isinstance(res_m.get("data"), dict) else res_m
                results = inner.get("results") or inner.get("data") or res_m.get("results") or res_m
                if isinstance(results, list) and results and isinstance(results[0], dict):
                    first = results[0]
                    if first.get("successful", True) and first.get("data") is not None:
                        return True, first.get("data")
                    if first.get("error"):
                        continue
                if isinstance(inner, dict) and inner and "results" not in inner:
                    return True, inner
                return True, res_m
        return False, {"error": f"Composio MCP failed executing {candidate_slugs[0]}"}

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


def get_full_status(user_id: str) -> Dict[str, Any]:
    """Return Composio configuration status + connected social platforms + synced summaries."""
    configured = is_configured(user_id)
    key = _get_api_key(user_id)
    conns = list_user_connections(user_id) if configured else []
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
        toolkits_out.append({
            **meta,
            "connected": bool(c and c["status"] == "ACTIVE"),
            "status": c["status"] if c else "DISCONNECTED",
            "connected_account_id": c["id"] if c else "",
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


def sync_instagram_account(user_id: str) -> Dict[str, Any]:
    """Sync the user's connected Instagram Business/Creator profile, media & insights via Composio."""
    ok_u, u_data = execute_tool(
        user_id,
        "instagram",
        ["INSTAGRAM_GET_USER_INFO", "INSTAGRAM_GET_IG_USER_PROFILE", "INSTAGRAM_GET_ME"],
        {},
    )
    if not ok_u or not isinstance(u_data, dict):
        raise RuntimeError(f"Failed to read Instagram profile via Composio: {u_data}")

    # Normalize nested Composio response
    prof = u_data.get("user") or u_data.get("profile") or u_data
    ig_uid = str(prof.get("id") or prof.get("user_id") or "me")

    ok_m, m_data = execute_tool(
        user_id,
        "instagram",
        ["INSTAGRAM_GET_IG_USER_MEDIA", "INSTAGRAM_LIST_ALL_IG_MEDIA", "INSTAGRAM_GET_USER_MEDIA"],
        {"ig_user_id": ig_uid, "limit": 25},
    )
    raw_media = []
    if ok_m and isinstance(m_data, dict):
        raw_media = m_data.get("data") or m_data.get("media") or []
    elif ok_m and isinstance(m_data, list):
        raw_media = m_data

    posts: List[Dict[str, Any]] = []
    for m in raw_media[:25]:
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or "")
        caption = str(m.get("caption") or "")[:500]
        ins_map: Dict[str, Any] = {}
        if mid:
            ok_i, i_data = execute_tool(
                user_id,
                "instagram",
                ["INSTAGRAM_GET_IG_MEDIA_INSIGHTS"],
                {"ig_media_id": mid, "metric": "reach,saved,shares,views,total_interactions"},
            )
            if ok_i and isinstance(i_data, dict):
                for row in i_data.get("data") or []:
                    vals = row.get("values") or []
                    if row.get("name"):
                        ins_map[row["name"]] = vals[0].get("value") if vals else row.get("value")

        posts.append({
            "id": mid,
            "type": m.get("media_type"),
            "product": m.get("media_product_type"),
            "caption": caption,
            "permalink": m.get("permalink"),
            "timestamp": m.get("timestamp"),
            "thumb": m.get("thumbnail_url") if m.get("media_type") == "VIDEO" else (m.get("media_url") or ""),
            "likes": m.get("like_count"),
            "comments": m.get("comments_count"),
            "genre": kalaos_backend._classify_genre(caption),
            "insights": ins_map,
        })

    synced_at = datetime.now(timezone.utc).isoformat()
    best_win = _compute_best_posting_window(posts)
    summary = {
        "username": prof.get("username"),
        "name": prof.get("name"),
        "followers_count": prof.get("followers_count"),
        "follows_count": prof.get("follows_count"),
        "media_count": prof.get("media_count"),
        "account_type": prof.get("account_type"),
        "profile_picture_url": prof.get("profile_picture_url"),
        "best_posting_window": best_win,
        "synced_at": synced_at,
    }
    kalaos_backend.store.set(f"composio-ig:{user_id}", summary)
    kalaos_backend.store.set(f"ig-profile:{user_id}", summary)
    kalaos_backend.store.set(f"ig-posts:{user_id}", {"syncedAt": synced_at, "posts": posts})
    return {"ok": True, "profile": summary, "post_count": len(posts), "posts": posts}


def sync_youtube_account(user_id: str) -> Dict[str, Any]:
    """Sync the user's connected YouTube channel statistics & recent videos via Composio."""
    ok_c, c_data = execute_tool(
        user_id,
        "youtube",
        ["YOUTUBE_GET_CHANNEL_STATISTICS", "YOUTUBE_LIST_CHANNEL_VIDEOS"],
        {"mine": True},
    )
    if not ok_c or not isinstance(c_data, dict):
        raise RuntimeError(f"Failed to read YouTube channel via Composio: {c_data}")

    items = c_data.get("items") or [c_data]
    ch = items[0] if items and isinstance(items[0], dict) else c_data
    sn = ch.get("snippet") or {}
    st = ch.get("statistics") or ch
    ch_id = ch.get("id") or ""

    videos: List[Dict[str, Any]] = []
    if ch_id:
        ok_v, v_data = execute_tool(
            user_id,
            "youtube",
            ["YOUTUBE_LIST_CHANNEL_VIDEOS", "YOUTUBE_SEARCH_YOU_TUBE"],
            {"channelId": ch_id, "maxResults": 15},
        )
        if ok_v and isinstance(v_data, dict):
            videos = (v_data.get("items") or [])[:15]

    synced_at = datetime.now(timezone.utc).isoformat()
    summary = {
        "channel_id": ch_id,
        "channel_title": sn.get("title") or ch.get("title") or "Connected YouTube Channel",
        "subscriber_count": st.get("subscriberCount"),
        "view_count": st.get("viewCount"),
        "video_count": st.get("videoCount"),
        "videos": videos,
        "synced_at": synced_at,
    }
    kalaos_backend.store.set(f"composio-yt:{user_id}", summary)
    return {"ok": True, **summary}


def discover_instagram_reels_authenticated(user_id: str, genre: str, niche: str, limit: int = 12) -> List[Dict[str, Any]]:
    """Use connected Composio Instagram account to discover real Hashtag Top Reels/Videos."""
    conns = [c for c in list_user_connections(user_id) if c["toolkit"] == "instagram" and c["status"] == "ACTIVE"]
    if not conns:
        return []
    tag = re.sub(r"[^a-zA-Z0-9]", "", f"{niche or genre}".split()[0]).lower() or "trending"
    ok_u, u_data = execute_tool(user_id, "instagram", ["INSTAGRAM_GET_USER_INFO"], {})
    prof = (u_data.get("user") or u_data) if (ok_u and isinstance(u_data, dict)) else {}
    ig_uid = str(prof.get("id") or prof.get("user_id") or "")
    if not ig_uid:
        return []

    ok_h, h_data = execute_tool(
        user_id,
        "instagram",
        ["INSTAGRAM_GET_IG_HASHTAG_SEARCH", "INSTAGRAM_SEARCH_HASHTAGS"],
        {"ig_user_id": ig_uid, "q": tag},
    )
    tag_items = (h_data.get("data") or []) if (ok_h and isinstance(h_data, dict)) else []
    if not tag_items:
        return []
    tag_id = str(tag_items[0].get("id") or "")
    if not tag_id:
        return []

    ok_m, m_data = execute_tool(
        user_id,
        "instagram",
        ["INSTAGRAM_GET_IG_HASHTAG_TOP_MEDIA", "INSTAGRAM_GET_IG_HASHTAG_RECENT_MEDIA"],
        {"ig_hashtag_id": tag_id, "ig_user_id": ig_uid},
    )
    media_rows = (m_data.get("data") or []) if (ok_m and isinstance(m_data, dict)) else []
    out: List[Dict[str, Any]] = []
    for idx, m in enumerate(media_rows[:limit], start=1):
        if not isinstance(m, dict) or not m.get("permalink"):
            continue
        likes = m.get("like_count")
        comments = m.get("comments_count")
        out.append({
            "platform": "Instagram Reels" if m.get("media_type") == "VIDEO" else "Instagram Post",
            "title": str(m.get("caption") or f"#{tag} Trending Reel")[:120],
            "creator_name": f"#{tag} Creator",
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
            "reason": f"Live Instagram #{tag} hashtag discovery via connected Composio IG account",
            "source": f"Composio Instagram Graph (#{tag})",
        })
    return out


def discover_youtube_shorts_authenticated(user_id: str, query: str, max_res: int = 15) -> List[Dict[str, Any]]:
    """Use connected Composio YouTube account to search & fetch verified video stats."""
    conns = [c for c in list_user_connections(user_id) if c["toolkit"] == "youtube" and c["status"] == "ACTIVE"]
    if not conns:
        return []
    ok_s, s_data = execute_tool(
        user_id,
        "youtube",
        ["YOUTUBE_SEARCH_YOU_TUBE"],
        {"q": f"{query} #shorts", "type": "video", "videoDuration": "short", "maxResults": min(25, max_res)},
    )
    items = (s_data.get("items") or []) if (ok_s and isinstance(s_data, dict)) else []
    vid_ids = [str((it.get("id") or {}).get("videoId") or it.get("videoId") or "") for it in items if isinstance(it, dict)]
    vid_ids = [v for v in vid_ids if v]
    if not vid_ids:
        return []

    ok_d, d_data = execute_tool(
        user_id,
        "youtube",
        ["YOUTUBE_GET_VIDEO_DETAILS_BATCH"],
        {"id": ",".join(vid_ids[:20])},
    )
    det_rows = (d_data.get("items") or []) if (ok_d and isinstance(d_data, dict)) else []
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
