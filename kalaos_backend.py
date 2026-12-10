"""BrandPilot AI Backend — Unified Creator OS + AI Video & Motion Director Studio.

Handles:
- Multi-user Email + Password auth (PBKDF2-SHA256 + HMAC Bearer tokens)
- Durable local JSON store (data/brandpilot_db.json) with optional Supabase KV sync
- All BrandPilot AI Creator Studio & Growth actions routed via llm_router (Groq + Google Gemini + NVIDIA NIM)
- Live Trend Radar (Google Trends IN/US/UK + YouTube Trending IN)
- Public Media Kit (/kit, /api/kit) & Scope-Lock (/scope, /api/scope) HTML pages
- Official Instagram Connect (read-only OAuth & insights sync)
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import llm_router

import copy

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
os.makedirs(DATA_DIR, exist_ok=True)
LOCAL_DB_PATH = os.path.join(DATA_DIR, "brandpilot_db.json")
_LEGACY_DB_PATH = os.path.join(DATA_DIR, "kalaos_db.json")
if not os.path.exists(LOCAL_DB_PATH) and os.path.isfile(_LEGACY_DB_PATH):
    try:
        with open(_LEGACY_DB_PATH, "r", encoding="utf-8") as _src, open(LOCAL_DB_PATH, "w", encoding="utf-8") as _dst:
            _dst.write(_src.read())
    except OSError:
        pass

AUTH_SECRET = os.environ.get("AUTH_SECRET", "")
if not AUTH_SECRET:
    # Persist a per-install secret in data/ so restarts keep user sessions valid
    _secret_path = os.path.join(DATA_DIR, ".auth_secret")
    if os.path.isfile(_secret_path):
        try:
            AUTH_SECRET = open(_secret_path, "r", encoding="utf-8").read().strip()
        except OSError:
            AUTH_SECRET = ""
    if not AUTH_SECRET:
        AUTH_SECRET = secrets.token_hex(32)
        try:
            with open(_secret_path, "w", encoding="utf-8") as _sf:
                _sf.write(AUTH_SECRET)
        except OSError:
            pass

SUPABASE_URL = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_KEY = os.environ.get("SUPABASE_SERVICE_KEY", "").strip()

IG_APP_ID = os.environ.get("INSTAGRAM_APP_ID", "").strip()
IG_APP_SECRET = os.environ.get("INSTAGRAM_APP_SECRET", "").strip()
IG_REDIRECT = os.environ.get("INSTAGRAM_REDIRECT_URL", "http://localhost:8000/api/instagram/callback").strip()
IG_GRAPH = "https://graph.instagram.com/v21.0"

_DB_LOCK = threading.Lock()
_LOGIN_LOCK = threading.Lock()
_LOGIN_ATTEMPTS: Dict[str, Tuple[int, float]] = {}

_TREND_LOCK = threading.Lock()
_TREND_CACHE: Dict[str, Any] = {"at": 0.0, "data": None}
_TREND_TTL_SEC = 45 * 60
_TREND_MIN_REFRESH_SEC = 120

DEFAULT_STATE: Dict[str, Any] = {
    "creator": {
        "name": "",
        "handle": "",
        "niche": "Beauty & Skincare",
        "city": "",
        "followers": 0,
        "avgViews": 0,
        "platform": "Instagram Reels",
        "hinglish": 65,
        "wpm": 145,
        "slang": "",
        "banlist": "",
        "email": "",
        "voice": "Friendly educator",
    },
    "scripts": [],
    "deals": [],
    "rules": [],
    "ideas": [],
    "usageMult": 0,
    "creditsUsed": 0,
    "creditsTotal": 500,
    "onboarded": False,
    "kit": {},
}


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TOKEN_TTL_SEC = 30 * 24 * 3600  # 30 days


def _hash_password(password: str, salt_hex: Optional[str] = None) -> Tuple[str, str]:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
    return salt.hex(), dk.hex()


def _sign_user_token(user_id: str) -> str:
    exp = int(time.time()) + _TOKEN_TTL_SEC
    payload = f"{user_id}.{exp}"
    sig = hmac.new(AUTH_SECRET.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_token(auth_header: str) -> Optional[str]:
    t = re.sub(r"^Bearer\s+", "", str(auth_header or ""), flags=re.IGNORECASE).strip()
    parts = t.split(".")
    if len(parts) != 3:
        return None
    user_id, exp_str, sig = parts
    if not user_id or not exp_str.isdigit():
        return None
    if int(exp_str) < int(time.time()):
        return None
    payload = f"{user_id}.{exp_str}"
    expected_sig = hmac.new(AUTH_SECRET.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None
    return user_id


def sign_guest_token(guest_id: Optional[str] = None) -> str:
    """Issue a signed isolated studio guest token (`gst_<hex>.<exp>.<sig>`)."""
    gid = str(guest_id or ("gst_" + secrets.token_hex(8)))
    if not gid.startswith("gst_"):
        gid = "gst_" + secrets.token_hex(8)
    return _sign_user_token(gid)


def verify_studio_token(auth_header: str) -> Optional[str]:
    """Verify either an authenticated user token (`usr_*`) or a signed studio guest token (`gst_*`)."""
    return verify_token(auth_header)


def verify_registered_token(auth_header: str) -> Optional[str]:
    """Verify strictly a registered account token (`usr_*`), rejecting guest tokens on account/social routes."""
    uid = verify_token(auth_header)
    if uid and not str(uid).startswith("gst_"):
        return uid
    return None


def export_user_data(user_id: str) -> Dict[str, Any]:
    """Return a sanitized portable JSON export of a user's BrandPilot profile, state, and metadata."""
    state = get_user_state(user_id)
    ig_prof = store.get(f"ig-profile:{user_id}")
    ig_posts = store.get(f"ig-posts:{user_id}")
    return {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "user_id": user_id,
        "state": state,
        "instagram_profile": ig_prof if isinstance(ig_prof, dict) else None,
        "instagram_posts_count": len((ig_posts or {}).get("posts") or []) if isinstance(ig_posts, dict) else 0,
    }


def delete_user_account(user_id: str) -> Dict[str, Any]:
    """Permanently delete user credentials, OAuth tokens, saved state, and profiles from KV store."""
    users = store.get("users")
    removed_email = ""
    if isinstance(users, dict):
        for em, rec in list(users.items()):
            if isinstance(rec, dict) and rec.get("user_id") == user_id:
                removed_email = em
                users.pop(em, None)
        if removed_email:
            store.set("users", users)
    for k in (
        f"state:{user_id}",
        f"ig-auth:{user_id}",
        f"ig-profile:{user_id}",
        f"ig-posts:{user_id}",
        f"composio-ig:{user_id}",
        f"public-kit:user:{user_id}",
    ):
        store.set(k, None)
    return {"deleted": True, "user_id": user_id, "email_removed": bool(removed_email)}


def register_user(name: str, email: str, password: str) -> Tuple[int, Dict[str, Any]]:
    clean_name = str(name or "").strip()
    clean_email = str(email or "").strip().lower()
    pw = str(password or "")

    if not clean_name:
        return 400, {"error": "Please enter your name."}
    if not _EMAIL_RE.match(clean_email):
        return 400, {"error": "Please enter a valid email address."}
    if len(pw) < 6:
        return 400, {"error": "Password must be at least 6 characters."}

    users = store.get("users")
    if not isinstance(users, dict):
        users = {}
    if clean_email in users:
        return 409, {"error": "An account with this email already exists. Please sign in."}

    user_id = "usr_" + secrets.token_hex(8)
    salt_hex, pw_hash = _hash_password(pw)
    users[clean_email] = {
        "user_id": user_id,
        "name": clean_name,
        "email": clean_email,
        "salt": salt_hex,
        "pw_hash": pw_hash,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    store.set("users", users)

    init_state = copy.deepcopy(DEFAULT_STATE)
    init_state["creator"]["name"] = clean_name
    init_state["creator"]["email"] = clean_email
    store.set(f"state:{user_id}", init_state)

    return 201, {
        "token": _sign_user_token(user_id),
        "user": {"id": user_id, "name": clean_name, "email": clean_email},
    }


def login_user(ip: str, email: str, password: str) -> Tuple[int, Dict[str, Any]]:
    now = time.time()
    with _LOGIN_LOCK:
        rec = _LOGIN_ATTEMPTS.get(ip)
        if rec and rec[1] < now:
            _LOGIN_ATTEMPTS.pop(ip, None)
            rec = None
        if rec and rec[0] >= 10:
            return 429, {"error": "Too many attempts — please wait 5 minutes."}

    clean_email = str(email or "").strip().lower()
    pw = str(password or "")
    users = store.get("users")
    if isinstance(users, dict) and clean_email in users:
        u = users[clean_email]
        _, candidate = _hash_password(pw, u.get("salt"))
        if hmac.compare_digest(candidate, str(u.get("pw_hash") or "")):
            with _LOGIN_LOCK:
                _LOGIN_ATTEMPTS.pop(ip, None)
            uid = u["user_id"]
            return 200, {
                "token": _sign_user_token(uid),
                "user": {"id": uid, "name": u.get("name", ""), "email": clean_email},
            }

    with _LOGIN_LOCK:
        rec = _LOGIN_ATTEMPTS.get(ip)
        cnt = (rec[0] + 1) if rec else 1
        _LOGIN_ATTEMPTS[ip] = (cnt, now + 300.0)
    return 401, {"error": "Invalid email or password."}


def get_user_state(user_id: str) -> Dict[str, Any]:
    s = store.get(f"state:{user_id}")
    if not isinstance(s, dict):
        s = copy.deepcopy(DEFAULT_STATE)
    s["_storage"] = store.mode()
    return s


def set_user_state(user_id: str, body: Dict[str, Any]) -> None:
    if isinstance(body, dict):
        body.pop("_storage", None)
    store.set(f"state:{user_id}", body)


def publish_kit(user_id: str, body: Dict[str, Any]) -> None:
    payload = body or {}
    handle = str((payload.get("creator") or {}).get("handle") or "").strip().lstrip("@").lower()
    if handle:
        store.set(f"public-kit:{handle}", payload)
    store.set(f"public-kit:user:{user_id}", payload)
    store.set("public-kit:latest", payload)


# ---------------------------------------------------------------------------
# Durable KV Store (Supabase optional, durable workspace JSON default)
# ---------------------------------------------------------------------------
class _KVStore:
    def __init__(self) -> None:
        self.last_durable = True

    def mode(self) -> str:
        if SUPABASE_URL and SUPABASE_KEY:
            return "supabase" if self.last_durable else "degraded"
        return "local-durable"

    def get(self, key: str) -> Any:
        if SUPABASE_URL and SUPABASE_KEY:
            try:
                url = f"{SUPABASE_URL}/rest/v1/kv?key=eq.{urllib.parse.quote(key)}&select=value"
                req = urllib.request.Request(
                    url,
                    headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"},
                )
                with urllib.request.urlopen(req, timeout=8) as resp:
                    rows = json.loads(resp.read().decode("utf-8"))
                    if isinstance(rows, list) and rows:
                        return rows[0].get("value")
            except Exception:
                pass
        with _DB_LOCK:
            if not os.path.isfile(LOCAL_DB_PATH):
                return None
            try:
                with open(LOCAL_DB_PATH, "r", encoding="utf-8") as fh:
                    db = json.load(fh)
                return db.get(key)
            except Exception:
                return None

    def set(self, key: str, value: Any) -> None:
        if SUPABASE_URL and SUPABASE_KEY:
            try:
                req = urllib.request.Request(
                    f"{SUPABASE_URL}/rest/v1/kv",
                    data=json.dumps({"key": key, "value": value}).encode("utf-8"),
                    headers={
                        "apikey": SUPABASE_KEY,
                        "Authorization": f"Bearer {SUPABASE_KEY}",
                        "Content-Type": "application/json",
                        "Prefer": "resolution=merge-duplicates",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=8) as resp:
                    if 200 <= resp.status < 300:
                        self.last_durable = True
                        return
                self.last_durable = False
            except Exception:
                self.last_durable = False

        with _DB_LOCK:
            db: Dict[str, Any] = {}
            if os.path.isfile(LOCAL_DB_PATH):
                try:
                    with open(LOCAL_DB_PATH, "r", encoding="utf-8") as fh:
                        db = json.load(fh)
                except Exception:
                    db = {}
            db[key] = value
            tmp_path = LOCAL_DB_PATH + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as fh:
                json.dump(db, fh, ensure_ascii=False, indent=2)
            os.replace(tmp_path, LOCAL_DB_PATH)


store = _KVStore()


# ---------------------------------------------------------------------------
# BrandPilot AI Prompts
# ---------------------------------------------------------------------------
def build_prompt(action: str, p: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    if action == "script":
        return (
            "You are BrandPilot AI Script Studio — an elite short-form & Hinglish Reel scriptwriter for creators and brands. "
            "You write scripts that sound natural on camera (never robotic or textbook Hindi). "
            "Rules: scroll-stopping hook under 12 spoken words with a curiosity gap; tight body 60-100 spoken words with concrete specifics and zero fluff; "
            "end with an interactive comment/DM/save CTA; caption + 6-8 hashtags; if Sponsored/Gifted/Affiliate include \"#ad\". Output JSON only.",
            f"Creator Voice DNA: {json.dumps(p.get('dna') or {})}\n"
            f"Topic/angle: {json.dumps(p.get('topic') or '')}\n"
            f"Hook archetype: {p.get('archetype', 'Contrarian')}\n"
            f"Tag: {p.get('tag', 'Organic')}\n"
            f"Winning patterns from Creator Brain: {json.dumps(p.get('rules') or [])}\n\n"
            "Return JSON: {\"hook\":\"...\",\"body\":\"...\",\"cta\":\"...\",\"caption\":\"...\","
            "\"hashtags\":[\"...\"],\"estWords\":0,\"hookScore\":0,\"hookArchetype\":\"...\"}"
        )
    if action == "hook":
        return (
            "You are the BrandPilot AI Hook Surgeon. Audit a Reel's first 3 seconds like a senior retention editor. "
            "Score 0-10 (word count <=12, curiosity gap, specificity, emotional charge). "
            "Write 4-5 sharper alternative hooks in the creator's exact voice across different archetypes. Output JSON only.",
            f"Voice DNA: {json.dumps(p.get('dna') or {})}\n"
            f"Topic: {json.dumps(p.get('topic') or '')}\n"
            f"Current hook: {json.dumps(p.get('hook') or '')}\n"
            f"Winning patterns: {json.dumps(p.get('rules') or [])}\n\n"
            "Return JSON: {\"score\":0,\"issues\":[\"...\"],\"strengths\":[\"...\"],"
            "\"alternates\":[{\"hook\":\"...\",\"archetype\":\"...\"}]}"
        )
    if action == "shield":
        return (
            "You are the BrandPilot AI ASCI/CCPA/SEBI Pre-Flight Compliance Shield for creator & brand content. "
            "You are a compliance assistant, not legal advice. Check: missing disclosure labels, banned/exaggerated claims "
            "(cure, 100% safe, no side effects, guaranteed returns, superlatives presented as fact), ASCI health/qualification rules, "
            "SEBI finfluencer rules (return guarantees, unregistered advice). Be strict but practical. Output JSON only.",
            f"Script: {json.dumps(p.get('script') or '')}\n"
            f"Tag: {p.get('tag', 'Organic')}\n"
            f"Niche: {p.get('niche', '')}\n"
            f"Est duration: {p.get('duration', 40)}s (ASCI overlay rule: >=3s if <=15s, 1/3rd of length if 15s-2m, full brand-mention if >=2m)\n\n"
            "Return JSON: {\"risk\":\"GREEN|AMBER|RED\",\"flags\":[{\"ok\":false,\"level\":\"red|amber|green\",\"issue\":\"...\",\"fix\":\"...\"}],"
            "\"requiredOverlaySec\":0,\"suggestedDisclosure\":\"...\",\"disclaimer\":\"...\"}"
        )
    if action == "repurpose":
        return (
            "You are the BrandPilot AI Multi-Format Repurposer. Convert an approved Reel script into platform-native posts. "
            "Keep disclosures. Output JSON only.",
            f"Script: {json.dumps(p.get('text') or '')}\n"
            f"Voice DNA: {json.dumps(p.get('dna') or {})}\n\n"
            "Return JSON: {\"youtube\":\"community post\",\"linkedin\":\"post\",\"x\":[\"tweet1\",\"tweet2\",\"tweet3\",\"tweet4\",\"tweet5\"],\"igCaption\":\"...\"}"
        )
    if action == "brief":
        return (
            "You are the BrandPilot AI WhatsApp Brief-to-Scope-Lock converter. "
            "Extract deal terms from a messy brand WhatsApp message. Flag underpricing and free usage-rights grabs. Output JSON only.",
            f"Brand brief: {json.dumps(p.get('brief') or '')}\n"
            f"Creator fair-rate range: {json.dumps(p.get('rate') or {})}\n"
            f"Creator: {json.dumps(p.get('dna') or {})}\n\n"
            "Return JSON: {\"brand\":\"...\",\"deliverables\":[{\"type\":\"Reel|Story|Post\",\"count\":1}],"
            "\"deadline\":\"...\",\"budgetINR\":0,\"usageRights\":\"none|repost|whitelisting|unknown\","
            "\"underpriced\":true,\"fairCounterINR\":0,\"missingTerms\":[\"...\"],"
            "\"scopeSheet\":{\"deliverables\":\"...\",\"fee\":\"...\",\"revisions\":2,\"usageRights\":\"...\",\"exclusivity\":\"...\",\"paymentTerms\":\"Net-30\"},"
            "\"counterMessage\":\"polite firm Hinglish WhatsApp reply\"}"
        )
    if action == "pitch":
        return (
            "You are the BrandPilot AI Brand Pitch Generator. Write a concise email pitch and a short WhatsApp/IG DM version "
            "for a creator pitching a brand. Reference live media kit stats and 2 tailored Reel concepts. "
            "No cringe, no desperation. Output JSON only.",
            f"Creator: {json.dumps(p.get('creator') or {})}\n"
            f"Target brand: {json.dumps(p.get('brand') or '')}\n"
            f"Product/angle: {json.dumps(p.get('product') or '')}\n"
            f"Media kit: {p.get('kitUrl', '')}\n"
            f"Verified stats: {json.dumps(p.get('stats') or {})}\n\n"
            "Return JSON: {\"email\":{\"subject\":\"...\",\"body\":\"...\"},\"dm\":\"...\",\"concepts\":[\"...\",\"...\"],\"suggestedQuoteINR\":0}"
        )
    if action == "parse":
        return (
            "You are the BrandPilot AI Snap-to-Brain vision parser. Read an Instagram Insights or YouTube Studio analytics screenshot "
            "and extract metrics into strict JSON. If a metric is not visible, use null. Output JSON only.",
            "Extract from this analytics screenshot. Return JSON: {\"platform\":\"instagram|youtube\",\"views\":0,"
            "\"reach\":0,\"nonFollowerPct\":0,\"avgWatchSec\":0,\"likes\":0,\"comments\":0,\"shares\":0,\"saves\":0,"
            "\"postedAt\":\"...\",\"notes\":\"...\"}"
        )
    if action == "ideas":
        return (
            "You are the BrandPilot AI Creator Brain idea engine. Generate 4 Reel ideas tailored to the creator's niche, voice and proven patterns. "
            "Ideas must be specific, Hinglish-native, with strong hook potential. Output JSON only.",
            f"Creator Voice DNA: {json.dumps(p.get('dna') or {})}\n"
            f"Winning patterns: {json.dumps(p.get('rules') or [])}\n\n"
            "Return JSON: {\"ideas\":[{\"t\":\"idea title as a hook\",\"arch\":\"Contrarian|Question|POV|Mistake List|Secret\",\"why\":\"one-line reason\"}]}"
        )
    if action == "insights":
        return (
            "You are the BrandPilot AI Creator Brain pattern engine. From a creator's screenshot-verified post metrics, extract 3 sharp, specific, "
            "actionable patterns (what hook style wins, watch-time ceiling, share triggers, posting patterns). Reference actual numbers. Output JSON only.",
            f"Creator: {json.dumps(p.get('dna') or {})}\n"
            f"Verified post metrics: {json.dumps(p.get('metrics') or [])}\n\n"
            "Return JSON: {\"rules\":[{\"t\":\"pattern with <b>numbers</b>\",\"m\":\"signal · metric\"}]}"
        )
    if action == "counter":
        return (
            "You are the BrandPilot AI negotiation drafter. Write a calm, firm WhatsApp counter-offer in the creator's voice, "
            "referencing their verified stats and fair-rate range. Whitelisting/paid usage always costs extra. Output JSON only.",
            f"Creator: {json.dumps(p.get('dna') or {})}\n"
            f"30-day avg views: {p.get('views', '')}\n"
            f"Fair rates — walk-away {p.get('low', '')}, target {p.get('target', '')}, anchor {p.get('anchor', '')}\n\n"
            "Return JSON: {\"message\":\"...\"}"
        )
    if action == "trend":
        return (
            "You are the BrandPilot AI Trend-to-Content engine. Given a currently trending public topic, create platform-native content angles "
            "and beat-by-beat structures for a creator, in their natural voice. "
            "Structures are creative suggestions, not measured performance data. Output JSON only.",
            f"Trending topic: {json.dumps(p.get('topic') or '')}\n"
            f"Related current headlines: {json.dumps(p.get('news') or [])}\n"
            f"Creator Voice DNA: {json.dumps(p.get('dna') or {})}\n"
            f"Creator niche: {p.get('niche', '')}\n\n"
            "Return JSON: {\"angles\":[{\"title\":\"specific content angle, Hinglish\",\"why\":\"one line why now\"}],"
            "\"structures\":[{\"platform\":\"Instagram Reel|YouTube Shorts|X (Twitter)|YouTube long-form\","
            "\"format\":\"length + shot style\",\"beats\":[\"0-3s hook: ...\",\"3-15s: ...\",\"15-30s: ...\",\"CTA: ...\"],"
            "\"hook\":\"opening line in creator voice\"}],\"sensitivity\":\"one-line caution if the topic needs care, else empty string\"}"
        )
    return None


def run_ai_action(action: str, payload: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> Tuple[int, Dict[str, Any]]:
    built = build_prompt(action, payload or {})
    if not built:
        return 400, {"error": "unknown action"}
    system, user = built
    image_b64 = (payload or {}).get("imageB64")
    max_tokens = 900 if action == "parse" else 2200
    try:
        txt, provider_used = llm_router.generate_text(
            system=system,
            user=user,
            image_b64=image_b64,
            expect_json=True,
            temperature=0.7,
            max_tokens=max_tokens,
            timeout=24.0,
            cfg=cfg,
        )
        parsed = llm_router.extract_json(txt)
        return 200, {"result": parsed if parsed is not None else txt, "provider": provider_used}
    except Exception as exc:
        return 500, {"error": str(exc)}


# ---------------------------------------------------------------------------
# Trend Radar
# ---------------------------------------------------------------------------
_TREND_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"


def _http_text(url: str, headers: Optional[Dict[str, str]] = None, timeout: float = 12.0) -> Tuple[bool, int, str]:
    hdrs = {"User-Agent": _TREND_UA}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return (200 <= resp.status < 300), resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return False, exc.code, ""
    except Exception:
        return False, 0, ""


def _parse_gt_rss(xml_str: str, limit: int = 15) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    ns = {"ht": "https://trends.google.com/trending/rss"}
    try:
        root = ET.fromstring(xml_str)
    except Exception:
        return items
    for item_el in root.findall(".//item"):
        title = (item_el.findtext("title") or "").strip()
        if not title:
            continue
        traffic = (item_el.findtext("ht:approx_traffic", default="", namespaces=ns) or "").strip()
        pub_date = (item_el.findtext("pubDate") or "").strip()
        news: List[Dict[str, str]] = []
        for n_el in item_el.findall("ht:news_item", namespaces=ns):
            nt = (n_el.findtext("ht:news_item_title", default="", namespaces=ns) or "").strip()
            nu = (n_el.findtext("ht:news_item_url", default="", namespaces=ns) or "").strip()
            ns_src = (n_el.findtext("ht:news_item_source", default="", namespaces=ns) or "").strip()
            if nt and nu:
                news.append({"title": nt, "url": nu, "source": ns_src})
            if len(news) >= 3:
                break
        items.append({"title": title, "traffic": traffic, "pubDate": pub_date, "news": news})
        if len(items) >= limit:
            break
    return items


def _fetch_gt(geo: str) -> Dict[str, Any]:
    ok, status, txt = _http_text(f"https://trends.google.com/trending/rss?geo={geo}")
    if not ok:
        return {"ok": False, "error": f"Google Trends HTTP {status or 'unreachable'}", "items": []}
    items = _parse_gt_rss(txt)
    if not items:
        return {"ok": False, "error": "No trends parsed", "items": []}
    return {"ok": True, "error": None, "items": items}


def _fetch_yt_trending() -> Dict[str, Any]:
    ok, status, html_txt = _http_text(
        "https://www.youtube.com/feed/trending?gl=IN&hl=en",
        headers={"Cookie": "SOCS=CAESEwgDEgk2NTQzMjQ4NTIaAmVuIAEaBgiA_LyaBg"},
        timeout=14.0,
    )
    if not ok:
        return {"ok": False, "error": f"YouTube HTTP {status or 'unreachable'}", "items": []}
    m = re.search(r"ytInitialData\s*=\s*(\{.*?\});\s*</script>", html_txt, flags=re.DOTALL)
    if m:
        try:
            root = json.loads(m.group(1))
            vids: List[Dict[str, str]] = []
            seen = set()

            def _walk(obj: Any) -> None:
                if isinstance(obj, dict):
                    vr = obj.get("videoRenderer")
                    if isinstance(vr, dict) and isinstance(vr.get("title"), dict):
                        runs = vr["title"].get("runs") or []
                        t = "".join(str(x.get("text") or "") for x in runs).strip()
                        if t and t not in seen:
                            seen.add(t)
                            own_runs = (vr.get("ownerText") or {}).get("runs") or []
                            vids.append({
                                "title": t,
                                "channel": "".join(str(x.get("text") or "") for x in own_runs),
                                "views": (vr.get("viewCountText") or {}).get("simpleText", ""),
                                "age": (vr.get("publishedTimeText") or {}).get("simpleText", ""),
                                "url": "https://www.youtube.com/watch?v=" + str(vr.get("videoId") or ""),
                            })
                    for v in obj.values():
                        _walk(v)
                elif isinstance(obj, list):
                    for v in obj:
                        _walk(v)

            _walk(root)
            if vids:
                return {"ok": True, "error": None, "items": vids[:12]}
        except Exception:
            pass
    return {"ok": False, "error": "YouTube served no trending data", "items": []}


def get_trends(fresh: bool = False) -> Tuple[int, Dict[str, Any]]:
    now = time.time()
    with _TREND_LOCK:
        cached_data = _TREND_CACHE.get("data")
        cached_at = float(_TREND_CACHE.get("at") or 0.0)
        if cached_data and (now - cached_at) < _TREND_TTL_SEC and not (fresh and (now - cached_at) > _TREND_MIN_REFRESH_SEC):
            return 200, {**cached_data, "cached": True, "cacheAgeSec": round(now - cached_at)}

    gt_in = _fetch_gt("IN")
    gt_us = _fetch_gt("US")
    gt_gb = _fetch_gt("GB")
    yt_in = _fetch_yt_trending()

    intl_items = [
        {**it, "country": "US"} for it in gt_us["items"]
    ] + [
        {**it, "country": "UK"} for it in gt_gb["items"]
    ]
    intl_ok = bool(gt_us["ok"] or gt_gb["ok"])
    data = {
        "fetchedAt": datetime.now(timezone.utc).isoformat(),
        "sources": [
            {"id": "gt-in", "label": "India", "icon": "🇮🇳", "signal": "Google Search trends (daily feed)", **gt_in},
            {
                "id": "gt-world",
                "label": "International (US + UK)",
                "icon": "🌍",
                "signal": "Google Search trends · US + UK daily feeds",
                "ok": intl_ok,
                "error": None if intl_ok else (gt_us["error"] or gt_gb["error"]),
                "items": intl_items,
            },
            {"id": "yt-in", "label": "YouTube · India", "icon": "▶️", "signal": "YouTube Trending page", **yt_in},
        ],
        "unavailable": [
            {
                "platform": "Instagram",
                "reason": "Instagram public trend data share nahi karta. In-app check: Explore page + Reels audio trends.",
                "link": "https://www.instagram.com/explore/",
            },
            {
                "platform": "X (Twitter)",
                "reason": "X trends ke liye login chahiye; public feed nahi. In-app check: Explore → Trending.",
                "link": "https://x.com/explore",
            },
        ],
    }

    if any(s["ok"] for s in data["sources"]):
        with _TREND_LOCK:
            _TREND_CACHE["at"] = now
            _TREND_CACHE["data"] = data
        return 200, {**data, "cached": False}

    with _TREND_LOCK:
        if _TREND_CACHE.get("data"):
            return 200, {**_TREND_CACHE["data"], "cached": True, "stale": True}
    return 200, {**data, "cached": False}


# ---------------------------------------------------------------------------
# Instagram Connect (official read-only OAuth)
# ---------------------------------------------------------------------------
_GENRE_KEYWORDS = [
    ("Finance & Investing", ["stock", "share market", "nifty", "sensex", "sip", "mutual fund", "invest", "trading", "crypto", "finance", "paisa", "paise", "portfolio", "returns", "bank", "loan", "tax", "itr", "budget paisa"]),
    ("Beauty & Skincare", ["skincare", "skin", "serum", "makeup", "beauty", "glow", "sunscreen", "moisturizer", "haircare", "facial"]),
    ("Fitness & Health", ["workout", "gym", "fitness", "protein", "diet", "weight", "yoga", "health", "exercise", "running"]),
    ("Food", ["recipe", "food", "cooking", "khana", "restaurant", "street food", "biryani", "snack", "chai", "coffee"]),
    ("Tech & Gadgets", ["iphone", "android", "gadget", "tech", "ai ", "laptop", "phone", "app review", "unboxing", "camera"]),
    ("Travel", ["travel", "trip", "destination", "flight", "hotel", "beach", "mountain", "trek", "vacation", "ghumo"]),
    ("Comedy & Memes", ["meme", "comedy", "funny", "joke", "relatable", "hasi", "prank"]),
    ("Education & Career", ["exam", "study", "career", "job", "interview", "college", "student", "upsc", "jee", "neet", "learn", "course", "skill"]),
    ("Fashion & Style", ["fashion", "outfit", "ootd", "style", "saree", "kurta", "sneaker", "wardrobe"]),
    ("Motivation", ["motivation", "mindset", "success", "discipline", "habit", "inspire", "grinding", "hustle"]),
    ("Gaming", ["gaming", "game", "bgmi", "valorant", "esports", "gameplay", "stream"]),
    ("Music & Dance", ["dance", "song", "music", "singing", "choreo", "cover", "rap"]),
    ("News & Current Affairs", ["news", "election", "government", "policy", "breaking", "modi", "parliament"]),
    ("Sports & Cricket", ["cricket", "ipl", "match", "wicket", "century", "football", "fifa", "sport", "t20", "kohli", "rohit"]),
    ("Lifestyle & Vlog", ["vlog", "daily", "routine", "lifestyle", "day in my life", "grwm", "room tour"]),
]


def _classify_genre(caption: str) -> str:
    low = " " + str(caption or "").lower() + " "
    best, best_score = "General", 0
    for genre, kws in _GENRE_KEYWORDS:
        score = sum(1 for k in kws if k in low)
        if score > best_score:
            best, best_score = genre, score
    return best


def _ig_configured() -> bool:
    return bool(IG_APP_ID and IG_APP_SECRET)


def _ig_api(path: str, params: Dict[str, str], token: str) -> Dict[str, Any]:
    qs = urllib.parse.urlencode({**params, "access_token": token})
    req = urllib.request.Request(f"{IG_GRAPH}{path}?{qs}")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="ignore")
            err_json = json.loads(body).get("error") or {}
            msg = err_json.get("message") or body or str(exc)
            code = err_json.get("code")
            if code in (190, 463, 467) or exc.code == 401 or "expired" in str(msg).lower():
                raise RuntimeError(f"INSTAGRAM_TOKEN_EXPIRED:{msg}") from exc
            raise RuntimeError(f"Instagram Graph API ({code or exc.code}): {msg}") from exc
        except RuntimeError:
            raise
        except Exception as exc2:
            raise RuntimeError(f"Instagram Graph API HTTP {exc.code}: {body[:200]}") from exc2


def _parse_expires_ms(val: Any) -> int:
    if not val:
        return 0
    if isinstance(val, (int, float)):
        num = int(val)
        return num * 1000 if 0 < num < 10_000_000_000 else num
    s = str(val).strip()
    if s.isdigit():
        num = int(s)
        return num * 1000 if 0 < num < 10_000_000_000 else num
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return int(dt.timestamp() * 1000)
    except Exception:
        return 0


def ig_status(user_id: str = "default") -> Dict[str, Any]:
    auth = store.get(f"ig-auth:{user_id}")
    comp_ig = store.get(f"composio-ig:{user_id}")
    profile = store.get(f"ig-profile:{user_id}") or (comp_ig if isinstance(comp_ig, dict) else None)
    posts = store.get(f"ig-posts:{user_id}")
    connect_url = None
    if _ig_configured():
        connect_url = (
            "https://api.instagram.com/oauth/authorize?"
            + urllib.parse.urlencode({
                "client_id": IG_APP_ID,
                "redirect_uri": IG_REDIRECT,
                "response_type": "code",
                "state": user_id,
                "scope": "instagram_business_basic,instagram_business_manage_insights",
            })
        )
    exp_ms = _parse_expires_ms(auth.get("expiresAt")) if isinstance(auth, dict) else 0
    token_expired = bool(isinstance(auth, dict) and exp_ms > 0 and exp_ms < int(time.time() * 1000)) or bool(
        isinstance(auth, dict) and auth.get("tokenExpired")
    )
    comp_uname = comp_ig.get("username") if isinstance(comp_ig, dict) else None
    is_conn = bool((isinstance(auth, dict) and auth.get("accessToken") and not token_expired) or comp_uname)
    return {
        "configured": _ig_configured() or bool(comp_uname),
        "connectUrl": connect_url,
        "connected": is_conn,
        "tokenExpired": token_expired,
        "needsReconnect": token_expired,
        "error": (auth.get("lastError") if isinstance(auth, dict) else "") or "",
        "username": (auth.get("username") if isinstance(auth, dict) else None) or comp_uname,
        "profile": profile,
        "syncedAt": (posts.get("syncedAt") if isinstance(posts, dict) else None) or (comp_ig.get("synced_at") if isinstance(comp_ig, dict) else None),
        "postCount": len(posts.get("posts") or []) if isinstance(posts, dict) else 0,
    }


def ig_sync(user_id: str = "default") -> Tuple[int, Dict[str, Any]]:
    auth = store.get(f"ig-auth:{user_id}")
    if not isinstance(auth, dict) or not auth.get("accessToken"):
        return 400, {"error": "Instagram not connected", "needsReconnect": True}
    exp_ms = _parse_expires_ms(auth.get("expiresAt"))
    if exp_ms > 0 and exp_ms < int(time.time() * 1000):
        auth["tokenExpired"] = True
        auth["lastError"] = "Instagram access token expired — please reconnect your account."
        store.set(f"ig-auth:{user_id}", auth)
        return 401, {"error": auth["lastError"], "tokenExpired": True, "needsReconnect": True}
    tok = auth["accessToken"]
    try:
        media = _ig_api(
            "/me/media",
            {"fields": "id,caption,media_type,media_product_type,media_url,thumbnail_url,permalink,timestamp,like_count,comments_count", "limit": "25"},
            tok,
        )
        posts: List[Dict[str, Any]] = []
        for m in media.get("data") or []:
            mtype = str(m.get("media_type") or "").upper()
            p: Dict[str, Any] = {
                "id": m.get("id"),
                "type": m.get("media_type"),
                "product": m.get("media_product_type"),
                "caption": str(m.get("caption") or "")[:500],
                "permalink": m.get("permalink"),
                "timestamp": m.get("timestamp"),
                "thumb": m.get("thumbnail_url") if mtype in ("VIDEO", "REELS") else (m.get("media_url") or m.get("thumbnail_url") or ""),
                "likes": m.get("like_count"),
                "comments": m.get("comments_count"),
                "genre": _classify_genre(m.get("caption") or ""),
                "insights": {},
                "insights_unavailable_reason": "",
            }
            ins_err = ""
            metric_sets = (
                (["reach", "saved", "shares", "total_interactions", "views"], ["reach", "saved", "shares", "plays"], ["reach", "saved", "shares"], ["reach"])
                if mtype in ("VIDEO", "REELS")
                else (["reach", "saved", "shares", "total_interactions"], ["reach", "saved", "shares"], ["reach"])
            )
            for metrics in metric_sets:
                try:
                    ins = _ig_api(f"/{m['id']}/insights", {"metric": ",".join(metrics)}, tok)
                    for row in ins.get("data") or []:
                        vals = row.get("values") or []
                        p["insights"][row["name"]] = vals[0].get("value") if vals else row.get("value")
                    if p["insights"]:
                        ins_err = ""
                        break
                except Exception as i_exc:
                    ins_err = str(i_exc)[:160]
                    continue
            if not p["insights"]:
                p["insights_unavailable_reason"] = ins_err or "Restricted or unavailable for this media type"
            posts.append(p)
        profile: Dict[str, Any] = {}
        try:
            profile = _ig_api("/me", {"fields": "user_id,username,name,account_type,profile_picture_url,followers_count,follows_count,media_count"}, tok)
        except Exception:
            profile = store.get(f"ig-profile:{user_id}") or {}
        if isinstance(profile, dict):
            acct_insights: Dict[str, Any] = {}
            for m_str in ("reach,profile_views,accounts_engaged,total_interactions", "reach,profile_views", "reach"):
                try:
                    ai = _ig_api("/me/insights", {"metric": m_str, "period": "day", "metric_type": "total_value"}, tok)
                    for row in ai.get("data") or []:
                        tv = (row.get("total_value") or {}).get("value")
                        vals = row.get("values") or []
                        if tv is not None:
                            acct_insights[row["name"]] = tv
                        elif vals and isinstance(vals[0], dict):
                            acct_insights[row["name"]] = vals[0].get("value")
                    if acct_insights:
                        break
                except Exception:
                    continue
            if acct_insights:
                profile["account_insights"] = acct_insights
            store.set(f"ig-profile:{user_id}", profile)
        auth["tokenExpired"] = False
        auth["lastError"] = ""
        store.set(f"ig-auth:{user_id}", auth)
        out = {"syncedAt": datetime.now(timezone.utc).isoformat(), "posts": posts}
        store.set(f"ig-posts:{user_id}", out)
        return 200, {"ok": True, "syncedAt": out["syncedAt"], "count": len(posts)}
    except Exception as exc:
        msg = str(exc)
        is_exp = "INSTAGRAM_TOKEN_EXPIRED:" in msg or "190" in msg or "expired" in msg.lower()
        clean_msg = msg.replace("INSTAGRAM_TOKEN_EXPIRED:", "").strip()
        if is_exp:
            auth["tokenExpired"] = True
            auth["lastError"] = f"Token expired or revoked: {clean_msg}"
            store.set(f"ig-auth:{user_id}", auth)
            return 401, {"error": auth["lastError"], "tokenExpired": True, "needsReconnect": True}
        return 500, {"error": clean_msg}


def ig_callback(query: Dict[str, List[str]]) -> str:
    def _fail(msg: str) -> str:
        return "/?ig=error&why=" + urllib.parse.quote(str(msg)[:140])

    if not _ig_configured():
        return _fail("Instagram app not configured yet")
    code = (query.get("code") or [""])[0]
    user_id = (query.get("state") or ["default"])[0] or "default"
    if not code:
        err = (query.get("error_description") or query.get("error_reason") or ["authorization cancelled"])[0]
        return _fail(err)
    try:
        form = urllib.parse.urlencode({
            "client_id": IG_APP_ID,
            "client_secret": IG_APP_SECRET,
            "grant_type": "authorization_code",
            "redirect_uri": IG_REDIRECT,
            "code": code,
        }).encode("utf-8")
        req = urllib.request.Request("https://api.instagram.com/oauth/access_token", data=form, method="POST")
        with urllib.request.urlopen(req, timeout=15) as resp:
            td = json.loads(resp.read().decode("utf-8"))
        long_tok = td.get("access_token")
        if not long_tok:
            return _fail(td.get("error_message") or "token exchange failed")
        expires_in = int(td.get("expires_in") or 3600)
        try:
            qs = urllib.parse.urlencode({
                "grant_type": "ig_exchange_token",
                "client_secret": IG_APP_SECRET,
                "access_token": long_tok,
            })
            with urllib.request.urlopen(f"https://graph.instagram.com/access_token?{qs}", timeout=15) as lresp:
                ld = json.loads(lresp.read().decode("utf-8"))
                if ld.get("access_token"):
                    long_tok = ld["access_token"]
                    expires_in = int(ld.get("expires_in") or expires_in)
        except Exception:
            pass
        me = _ig_api("/me", {"fields": "user_id,username,name,account_type,profile_picture_url,followers_count,follows_count,media_count"}, long_tok)
        store.set(f"ig-auth:{user_id}", {
            "accessToken": long_tok,
            "expiresAt": int(time.time() * 1000) + expires_in * 1000,
            "userId": me.get("user_id") or me.get("id"),
            "username": me.get("username"),
        })
        store.set(f"ig-profile:{user_id}", me)
        return "/?ig=connected"
    except Exception as exc:
        return _fail(str(exc))


# ---------------------------------------------------------------------------
# Public Media Kit & Scope-Lock HTML Renderers
# ---------------------------------------------------------------------------
def _esc(val: Any) -> str:
    return html.escape(str(val if val is not None else ""), quote=True)


def render_kit_html(handle: str = "") -> str:
    clean_h = str(handle or "").strip().lstrip("@").lower()
    if clean_h:
        pub = store.get(f"public-kit:{clean_h}")
    else:
        pub = store.get("public-kit:latest") or store.get("public-kit")
    if not isinstance(pub, dict) or not pub.get("creator"):
        return '<h1 style="font-family:sans-serif;padding:40px">Media kit not published yet. Open BrandPilot AI → Media Kit → Publish &amp; copy live link.</h1>'
    c = pub.get("creator") or {}
    m = pub.get("metrics") or {}
    rates_html = "".join(
        f'<div class="row"><span style="color:#5B616B">{_esc(r[0])}</span><b>{_esc(r[1])}</b></div>'
        for r in (pub.get("rates") or [])
        if isinstance(r, (list, tuple)) and len(r) >= 2
    )
    followers = int(c.get("followers") or 0)
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_esc(c.get('name'))} — Media Kit</title>
<link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;600;700;800&family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@500;700&display=swap" rel="stylesheet">
<style>body{{margin:0;font-family:Inter,sans-serif;background:#FAFAFA;color:#111318}}h1,h2,h3{{font-family:'Plus Jakarta Sans',sans-serif;letter-spacing:-.02em}}
.wrap{{max-width:860px;margin:0 auto;padding:0 20px 60px}}.hero{{background:linear-gradient(120deg,#111318,#232A3A 60%,#0F9D58 200%);color:#fff;padding:44px 20px}}
.av{{width:76px;height:76px;border-radius:22px;background:linear-gradient(135deg,#F6C177,#E37400);display:inline-grid;place-items:center;font:800 26px 'Plus Jakarta Sans';border:2px solid rgba(255,255,255,.35)}}
.chip{{display:inline-block;font-size:11px;font-weight:700;letter-spacing:.05em;text-transform:uppercase;padding:4px 11px;border-radius:100px;background:rgba(255,255,255,.14);margin:4px 6px 0 0}}
.stats{{display:grid;grid-template-columns:repeat(4,1fr);background:#fff;border:1px solid #E6E8EC;border-radius:0 0 16px 16px;overflow:hidden}}
.st{{padding:20px;text-align:center;border-right:1px solid #E6E8EC}}.st:last-child{{border:none}}.st b{{font:700 22px 'JetBrains Mono',monospace;display:block}}.st span{{font-size:11px;color:#5B616B}}
.sec{{font-size:11px;font-weight:700;letter-spacing:.09em;text-transform:uppercase;color:#9AA0AA;margin:28px 0 10px}}
.row{{display:flex;justify-content:space-between;padding:11px 2px;border-bottom:1px solid #E6E8EC;font-size:14px}}.row b{{font:600 13px 'JetBrains Mono',monospace}}
.card{{background:#fff;border:1px solid #E6E8EC;border-radius:14px;padding:18px}}
.foot{{margin-top:26px;text-align:center;font-size:11px;color:#9AA0AA}}
@media(max-width:640px){{.stats{{grid-template-columns:1fr 1fr}}.st{{border-bottom:1px solid #E6E8EC}}}}</style></head><body>
<div class="hero"><div class="wrap" style="padding:0;display:flex;gap:20px;align-items:center;flex-wrap:wrap">
<div class="av">{_esc((c.get('name') or 'K')[:2].upper())}</div>
<div style="flex:1;min-width:220px"><h1 style="font-size:28px;margin:0">{_esc(c.get('name'))}</h1>
<div style="opacity:.8;font-size:14px;margin-top:4px">@{_esc(c.get('handle'))} · {_esc(c.get('niche'))} · {_esc(c.get('city'))}</div>
<div><span class="chip">{followers:,} followers</span><span class="chip">{_esc(c.get('platform'))}</span><span class="chip" style="background:rgba(15,157,88,.3)">✓ ASCI-ready</span></div></div>
<div style="text-align:right"><b style="font:700 28px 'JetBrains Mono'">{_esc(m.get('avgViews') or '—')}</b><div style="font-size:11.5px;opacity:.7">avg views · 30-day</div><div style="font-size:10.5px;opacity:.55;margin-top:4px">Screenshot-verified{(' · ' + _esc(m.get('updated'))) if m.get('updated') else ''}</div></div>
</div></div>
<div class="wrap">
<div class="stats">
<div class="st"><b>{_esc(m.get('avgViews') or '—')}</b><span>Avg views</span></div>
<div class="st"><b>{_esc(m.get('watch') or '—')}</b><span>Avg watch</span></div>
<div class="st"><b>{_esc(m.get('shareRate') or '—')}</b><span>Share rate</span></div>
<div class="st"><b>{_esc(m.get('nf') or '—')}</b><span>Non-follower</span></div>
</div>
<div class="sec">About</div><div class="card" style="line-height:1.7;color:#5B616B;font-size:14.5px">{_esc(pub.get('about') or '')}</div>
<div class="sec">Rate card</div><div class="card">{rates_html}</div>
<div class="sec">Collaboration</div><div class="card" style="font-size:13.5px;line-height:1.9;color:#5B616B">📩 {_esc(c.get('email') or 'DM on ' + str(c.get('platform') or 'Instagram'))}<br>📋 Scope-locked confirmations only<br>⏱ Net-30 payment terms<br>🛡️ Pre-flight compliance PDF on request</div>
<div class="foot">Verified Media Kit · Built with <b>BrandPilot AI</b> ✦ · Updated {_esc(m.get('updated') or 'recently')}</div>
</div></body></html>"""


def render_scope_html(token_str: str) -> str:
    s = store.get(f"scope-{token_str}") if token_str else None
    if not isinstance(s, dict):
        return '<h1 style="font-family:sans-serif;padding:40px">Scope-lock not found.</h1>'
    sc = s.get("scope") or {}
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Scope-Lock — {_esc(s.get('brand'))}</title>
<link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@600;700;800&family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@500&display=swap" rel="stylesheet">
<style>body{{margin:0;font-family:Inter,sans-serif;background:#FAFAFA;color:#111318;padding:40px 20px}}.wrap{{max-width:680px;margin:0 auto;background:#fff;border:1px solid #E6E8EC;border-radius:18px;padding:36px}}
h1{{font-family:'Plus Jakarta Sans';font-size:22px;margin:0 0 4px;letter-spacing:-.02em}}.sub{{color:#5B616B;font-size:13px}}
table{{width:100%;border-collapse:collapse;margin-top:20px}}td{{padding:12px 4px;border-bottom:1px solid #E6E8EC;font-size:14px}}td:first-child{{font-weight:600;width:38%}}td:last-child{{font-family:'JetBrains Mono',monospace;font-size:13px}}
.foot{{font-size:11px;color:#9AA0AA;margin-top:20px;line-height:1.6}}.ok{{display:inline-block;background:#E6F4EA;color:#0F9D58;font-size:11px;font-weight:700;padding:4px 12px;border-radius:100px;text-transform:uppercase;letter-spacing:.05em}}</style></head><body>
<div class="wrap"><div style="display:flex;justify-content:space-between;align-items:center"><h1>Scope-Lock Confirmation</h1><span class="ok">BrandPilot AI</span></div>
<div class="sub">{_esc(s.get('creatorName'))} (@{_esc(s.get('creatorHandle'))}) × {_esc(s.get('brand'))} · {_esc(s.get('date'))}</div>
<table>
<tr><td>Deliverables</td><td>{_esc(sc.get('deliverables'))}</td></tr>
<tr><td>Agreed fee</td><td>{_esc(sc.get('fee'))}</td></tr>
<tr><td>Revision cap</td><td>Max {_esc(sc.get('revisions'))} revisions</td></tr>
<tr><td>Usage rights</td><td>{_esc(sc.get('usageRights'))}</td></tr>
<tr><td>Exclusivity</td><td>{_esc(sc.get('exclusivity'))}</td></tr>
<tr><td>Payment terms</td><td>{_esc(sc.get('paymentTerms'))}</td></tr>
<tr><td>Compliance</td><td>ASCI disclosure included · Pre-flight PDF on request</td></tr>
</table>
<div class="foot">Commercial confirmation summary, not a formal legal contract. Deals above ₹1L: get legal review. Generated via BrandPilot AI · token {_esc(s.get('token'))}</div>
</div></body></html>"""


def create_scope(body: Dict[str, Any], owner_id: str = "") -> Dict[str, Any]:
    tok = secrets.token_hex(16)
    store.set(f"scope-{tok}", {**body, "owner_id": owner_id, "token": tok})
    return {"token": tok, "url": f"/api/scope?t={tok}"}
