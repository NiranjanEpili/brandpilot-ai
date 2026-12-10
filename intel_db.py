"""Relational SQLite database layer & migrations for BrandPilot AI Trend Intelligence Engine.

Provides durable, user-isolated storage for:
- Multi-account social profiles & preferences
- Genre/sub-niche taxonomy & configurable trend scoring weights
- Trend records & historical trend snapshots (for velocity computation)
- Trending audio tracks & Reels/Shorts video discovery records + AI analyses
- 30-day Content Calendars & granular calendar entries (drag/move/lock/status/revisions)
- Saved trends/audio/videos, generation history, API usage logs, caching & rate limiting
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, "brandpilot.db")

_INIT_LOCK = threading.Lock()
_INITIALIZED = False

DEFAULT_GENRE_TAXONOMY: List[Dict[str, Any]] = [
    {
        "slug": "food",
        "name": "Food",
        "sub_niches": ["Street Food", "Home Recipes", "Quick High-Protein Meals", "Cafe & Restaurant Reviews", "Regional Cuisine", "Healthy Desserts"],
        "keywords": ["recipe", "food", "cooking", "restaurant", "cafe", "street food", "snack", "breakfast", "protein meal", "khana"],
    },
    {
        "slug": "fashion",
        "name": "Fashion",
        "sub_niches": ["Streetwear", "Ethnic & Festive Wear", "Budget Styling", "Capsule Wardrobe", "Menswear", "Sneakers & Accessories"],
        "keywords": ["outfit", "ootd", "fashion", "styling", "saree", "kurta", "streetwear", "sneakers", "wardrobe"],
    },
    {
        "slug": "fitness",
        "name": "Fitness",
        "sub_niches": ["Fat Loss", "Home Workouts", "Strength Training", "Yoga & Mobility", "Running & Endurance", "Nutrition"],
        "keywords": ["workout", "gym", "fitness", "fat loss", "muscle", "protein", "yoga", "running", "mobility"],
    },
    {
        "slug": "beauty",
        "name": "Beauty",
        "sub_niches": ["Skincare Routines", "Acne & Pigmentation", "Indian Skin Makeup", "Haircare", "Ingredient Breakdowns", "Product Dupes"],
        "keywords": ["skincare", "serum", "sunscreen", "makeup", "acne", "haircare", "glow", "beauty", "dupes"],
    },
    {
        "slug": "gaming",
        "name": "Gaming",
        "sub_niches": ["Mobile Esports", "PC Builds & Setups", "Valorant / FPS", "Indie Reviews", "Game News & Leaks", "Streaming Clips"],
        "keywords": ["gaming", "bgmi", "valorant", "esports", "gta", "pc build", "playstation", "gameplay"],
    },
    {
        "slug": "technology",
        "name": "Technology",
        "sub_niches": ["AI Tools & Workflows", "Smartphones & Gadgets", "Coding & Dev", "SaaS & Automation", "Camera & Creator Gear", "Tech News"],
        "keywords": ["ai tools", "smartphone", "iphone", "android", "tech", "gadget", "automation", "software", "chatgpt", "gemini"],
    },
    {
        "slug": "education",
        "name": "Education",
        "sub_niches": ["Career & Interviews", "Study Hacks", "Competitive Exams", "English & Communication", "Skill Building", "Study Abroad"],
        "keywords": ["study", "exam", "career", "interview", "resume", "learning", "students", "upskill", "productivity"],
    },
    {
        "slug": "travel",
        "name": "Travel",
        "sub_niches": ["Budget Trips", "Weekend Getaways", "Luxury Stays", "Solo Travel", "International Visas & Guides", "Hidden Gems"],
        "keywords": ["travel", "trip", "itinerary", "getaway", "hotel", "flights", "trek", "mountain", "beach"],
    },
    {
        "slug": "business",
        "name": "Business",
        "sub_niches": ["Personal Finance", "D2C Brands", "Creator Monetization", "Marketing & Growth", "Startups & Bootstrapping", "Real Estate & Wealth"],
        "keywords": ["business", "startup", "marketing", "finance", "investing", "d2c", "brand", "money", "ecommerce"],
    },
    {
        "slug": "entertainment",
        "name": "Entertainment",
        "sub_niches": ["Pop Culture & Cinema", "Standup & Comedy Skits", "Relatable POV", "Music & Dance", "Cricket & Sports", "Podcast Clips"],
        "keywords": ["entertainment", "cinema", "bollywood", "comedy", "meme", "cricket", "music", "podcast"],
    },
]

DEFAULT_SCORING_WEIGHTS: Dict[str, float] = {
    "genre_relevance": 0.30,
    "growth_velocity": 0.25,
    "freshness": 0.20,
    "engagement_performance": 0.15,
    "regional_relevance": 0.10,
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=20.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    """Create schema tables and apply idempotent SQLite migrations."""
    global _INITIALIZED
    if _INITIALIZED:
        return
    with _INIT_LOCK:
        if _INITIALIZED:
            return
        conn = _connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    applied_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS account_profiles (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    account_name TEXT NOT NULL,
                    instagram_username TEXT DEFAULT '',
                    instagram_url TEXT DEFAULT '',
                    youtube_url TEXT DEFAULT '',
                    website_url TEXT DEFAULT '',
                    category TEXT DEFAULT 'Creator',
                    industry TEXT DEFAULT '',
                    genre TEXT NOT NULL,
                    niche TEXT DEFAULT '',
                    sub_niche TEXT DEFAULT '',
                    target_country TEXT DEFAULT 'India',
                    region TEXT DEFAULT '',
                    age_group TEXT DEFAULT '18-34',
                    gender TEXT DEFAULT 'All',
                    audience_interests_json TEXT DEFAULT '[]',
                    pain_points_json TEXT DEFAULT '[]',
                    preferred_language TEXT DEFAULT 'Hinglish',
                    platforms_json TEXT DEFAULT '["Instagram","YouTube"]',
                    objectives_json TEXT DEFAULT '["Increase reach","Increase engagement"]',
                    brand_personality TEXT DEFAULT 'Relatable',
                    posts_per_week INTEGER DEFAULT 5,
                    preferred_days_json TEXT DEFAULT '["Mon","Tue","Wed","Thu","Fri"]',
                    preferred_time TEXT DEFAULT '19:00 IST (Estimate)',
                    content_formats_json TEXT DEFAULT '["Reels","Shorts","Carousels"]',
                    campaign_objective TEXT DEFAULT '',
                    is_default INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_profiles_user ON account_profiles(user_id, updated_at DESC);

                CREATE TABLE IF NOT EXISTS genre_taxonomy (
                    slug TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    sub_niches_json TEXT NOT NULL,
                    keywords_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS trend_records (
                    id TEXT PRIMARY KEY,
                    fingerprint TEXT UNIQUE NOT NULL,
                    name TEXT NOT NULL,
                    genre TEXT NOT NULL,
                    niche TEXT DEFAULT '',
                    country TEXT DEFAULT 'India',
                    region TEXT DEFAULT '',
                    source TEXT NOT NULL,
                    source_type TEXT DEFAULT 'live_feed',
                    detected_at TEXT NOT NULL,
                    lifecycle TEXT DEFAULT 'Rising',
                    confidence REAL DEFAULT 0.72,
                    relevance_score REAL DEFAULT 0.0,
                    metrics_json TEXT DEFAULT '{}',
                    raw_payload_json TEXT DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_trends_lookup ON trend_records(genre, country, updated_at DESC);

                CREATE TABLE IF NOT EXISTS trend_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trend_id TEXT NOT NULL,
                    snapshot_at TEXT NOT NULL,
                    signal_score REAL DEFAULT 0.0,
                    mention_count INTEGER DEFAULT 0,
                    metrics_json TEXT DEFAULT '{}',
                    FOREIGN KEY(trend_id) REFERENCES trend_records(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_snapshots_trend ON trend_snapshots(trend_id, snapshot_at DESC);

                CREATE TABLE IF NOT EXISTS audio_records (
                    id TEXT PRIMARY KEY,
                    fingerprint TEXT UNIQUE NOT NULL,
                    title TEXT NOT NULL,
                    artist TEXT NOT NULL,
                    artwork_url TEXT DEFAULT '',
                    platform TEXT DEFAULT 'Instagram Reels & YouTube Shorts',
                    country TEXT DEFAULT 'India',
                    region TEXT DEFAULT '',
                    genre TEXT DEFAULT '',
                    language TEXT DEFAULT 'Hindi',
                    ranking INTEGER DEFAULT 0,
                    ranking_label TEXT DEFAULT 'Provider-derived ranking',
                    usage_count INTEGER,
                    popularity_growth TEXT DEFAULT 'Provider signal',
                    first_detected_at TEXT NOT NULL,
                    last_updated_at TEXT NOT NULL,
                    lifecycle TEXT DEFAULT 'Rising',
                    source TEXT NOT NULL,
                    preview_url TEXT DEFAULT '',
                    original_url TEXT DEFAULT '',
                    ai_insights_json TEXT DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS idx_audio_filter ON audio_records(country, genre, language, last_updated_at DESC);

                CREATE TABLE IF NOT EXISTS video_records (
                    id TEXT PRIMARY KEY,
                    fingerprint TEXT UNIQUE NOT NULL,
                    platform TEXT NOT NULL,
                    title TEXT NOT NULL,
                    creator_name TEXT DEFAULT '',
                    creator_url TEXT DEFAULT '',
                    creator_size TEXT DEFAULT 'unknown',
                    original_url TEXT NOT NULL,
                    thumbnail_url TEXT DEFAULT '',
                    country TEXT DEFAULT 'India',
                    region TEXT DEFAULT '',
                    genre TEXT DEFAULT '',
                    sub_niche TEXT DEFAULT '',
                    language TEXT DEFAULT 'English',
                    published_at TEXT DEFAULT '',
                    duration_sec INTEGER DEFAULT 0,
                    views INTEGER,
                    likes INTEGER,
                    comments INTEGER,
                    engagement_rate REAL,
                    ranking INTEGER DEFAULT 0,
                    growth_signal TEXT DEFAULT '',
                    reason TEXT DEFAULT '',
                    source TEXT NOT NULL,
                    raw_meta_json TEXT DEFAULT '{}',
                    fetched_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_video_filter ON video_records(platform, country, genre, fetched_at DESC);

                CREATE TABLE IF NOT EXISTS video_analyses (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    video_id TEXT NOT NULL,
                    profile_id TEXT DEFAULT '',
                    analysis_json TEXT NOT NULL,
                    recreation_json TEXT DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_video_analyses_user ON video_analyses(user_id, video_id);

                CREATE TABLE IF NOT EXISTS content_calendars (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    profile_id TEXT DEFAULT '',
                    title TEXT NOT NULL,
                    range_type TEXT DEFAULT '30d',
                    start_date TEXT NOT NULL,
                    end_date TEXT NOT NULL,
                    timezone TEXT DEFAULT 'Asia/Kolkata',
                    evergreen_only INTEGER DEFAULT 0,
                    research_summary_json TEXT DEFAULT '{}',
                    balance_summary_json TEXT DEFAULT '{}',
                    scoring_weights_json TEXT DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_calendars_user ON content_calendars(user_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS calendar_entries (
                    id TEXT PRIMARY KEY,
                    calendar_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    day_number INTEGER NOT NULL,
                    publish_date TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content_pillar TEXT DEFAULT 'Educational',
                    primary_platform TEXT DEFAULT 'Instagram',
                    primary_format TEXT DEFAULT 'Reels',
                    status TEXT DEFAULT 'Planned',
                    locked INTEGER DEFAULT 0,
                    trend_name TEXT DEFAULT '',
                    trend_source TEXT DEFAULT '',
                    entry_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(calendar_id) REFERENCES content_calendars(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_cal_entries ON calendar_entries(calendar_id, day_number ASC);
                CREATE INDEX IF NOT EXISTS idx_cal_entries_user_date ON calendar_entries(user_id, publish_date ASC);

                CREATE TABLE IF NOT EXISTS saved_items (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    item_type TEXT NOT NULL,
                    item_key TEXT NOT NULL,
                    title TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(user_id, item_type, item_key)
                );
                CREATE INDEX IF NOT EXISTS idx_saved_user ON saved_items(user_id, item_type, created_at DESC);

                CREATE TABLE IF NOT EXISTS generation_history (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    module TEXT NOT NULL,
                    action TEXT NOT NULL,
                    input_summary TEXT DEFAULT '',
                    status TEXT DEFAULT 'success',
                    latency_ms INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_gen_history_user ON generation_history(user_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS api_usage_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    provider TEXT NOT NULL,
                    endpoint TEXT NOT NULL,
                    user_id TEXT DEFAULT '',
                    status_code INTEGER DEFAULT 200,
                    cached INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS cache_store (
                    cache_key TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS rate_limits (
                    bucket_key TEXT PRIMARY KEY,
                    count INTEGER NOT NULL,
                    window_reset REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS error_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    module TEXT NOT NULL,
                    message TEXT NOT NULL,
                    context_json TEXT DEFAULT '{}',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS studio_projects (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    status TEXT DEFAULT 'draft',
                    timeline_json TEXT NOT NULL,
                    version INTEGER DEFAULT 1,
                    history_json TEXT DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_studio_proj_owner ON studio_projects(owner_id, updated_at DESC);

                CREATE TABLE IF NOT EXISTS studio_assets (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    stored_name TEXT NOT NULL,
                    orig_name TEXT NOT NULL,
                    rel_path TEXT NOT NULL,
                    size_bytes INTEGER DEFAULT 0,
                    duration REAL DEFAULT 0.0,
                    width INTEGER DEFAULT 1080,
                    height INTEGER DEFAULT 1920,
                    meta_json TEXT DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_studio_assets_owner ON studio_assets(owner_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS studio_exports (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    project_id TEXT DEFAULT '',
                    job_id TEXT NOT NULL,
                    title TEXT DEFAULT '',
                    mp4_path TEXT NOT NULL,
                    mp4_url TEXT NOT NULL,
                    duration REAL DEFAULT 0.0,
                    size_bytes INTEGER DEFAULT 0,
                    quality TEXT DEFAULT '1080p',
                    timeline_json TEXT DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_studio_exports_owner ON studio_exports(owner_id, created_at DESC);
                """
            )
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations (version, name, applied_at) VALUES (1, 'initial_trend_intel_schema', ?)",
                (utc_now_iso(),),
            )
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations (version, name, applied_at) VALUES (2, 'studio_projects_assets_exports', ?)",
                (utc_now_iso(),),
            )
            for g in DEFAULT_GENRE_TAXONOMY:
                conn.execute(
                    "INSERT OR IGNORE INTO genre_taxonomy (slug, name, sub_niches_json, keywords_json) VALUES (?, ?, ?, ?)",
                    (g["slug"], g["name"], json.dumps(g["sub_niches"]), json.dumps(g["keywords"])),
                )
            conn.commit()
            _INITIALIZED = True
        finally:
            conn.close()


def _json_loads(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


# ---------------------------------------------------------------------------
# Cache, Rate Limiting, Usage & Error Logging
# ---------------------------------------------------------------------------
def cache_get(key: str) -> Optional[Any]:
    init_db()
    conn = _connect()
    try:
        row = conn.execute("SELECT payload_json, expires_at FROM cache_store WHERE cache_key = ?", (key,)).fetchone()
        if not row:
            return None
        if float(row["expires_at"]) < time.time():
            return None
        return _json_loads(row["payload_json"], None)
    finally:
        conn.close()


def cache_set(key: str, payload: Any, ttl_sec: int = 1800) -> None:
    init_db()
    conn = _connect()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO cache_store (cache_key, payload_json, expires_at, updated_at) VALUES (?, ?, ?, ?)",
            (key, json.dumps(payload, ensure_ascii=False), time.time() + max(10, ttl_sec), utc_now_iso()),
        )
        conn.commit()
    finally:
        conn.close()


def check_rate_limit(bucket_key: str, limit: int = 30, window_sec: int = 60) -> Tuple[bool, int]:
    """Return (allowed, retry_after_sec) using atomic SQLite window counters."""
    init_db()
    now = time.time()
    conn = _connect()
    try:
        row = conn.execute("SELECT count, window_reset FROM rate_limits WHERE bucket_key = ?", (bucket_key,)).fetchone()
        if not row or float(row["window_reset"]) <= now:
            conn.execute(
                "INSERT OR REPLACE INTO rate_limits (bucket_key, count, window_reset) VALUES (?, ?, ?)",
                (bucket_key, 1, now + window_sec),
            )
            conn.commit()
            return True, 0
        cnt = int(row["count"])
        if cnt >= limit:
            return False, max(1, int(float(row["window_reset"]) - now))
        conn.execute("UPDATE rate_limits SET count = ? WHERE bucket_key = ?", (cnt + 1, bucket_key))
        conn.commit()
        return True, 0
    finally:
        conn.close()


def log_api_usage(provider: str, endpoint: str, user_id: str = "", status_code: int = 200, cached: bool = False) -> None:
    init_db()
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO api_usage_log (provider, endpoint, user_id, status_code, cached, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (provider, endpoint, user_id, int(status_code), 1 if cached else 0, utc_now_iso()),
        )
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()


def log_error(module: str, message: str, context: Optional[Dict[str, Any]] = None) -> None:
    init_db()
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO error_logs (module, message, context_json, created_at) VALUES (?, ?, ?, ?)",
            (module, str(message)[:500], json.dumps(context or {}), utc_now_iso()),
        )
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()


def log_generation(user_id: str, module: str, action: str, summary: str = "", status: str = "success", latency_ms: int = 0) -> None:
    init_db()
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO generation_history (id, user_id, module, action, input_summary, status, latency_ms, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("gen_" + secrets.token_hex(6), user_id, module, action, summary[:240], status, int(latency_ms), utc_now_iso()),
        )
        conn.commit()
    finally:
        conn.close()


def get_usage_summary() -> Dict[str, Any]:
    init_db()
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT provider, COUNT(*) as total, SUM(cached) as cache_hits FROM api_usage_log GROUP BY provider"
        ).fetchall()
        return {
            "providers": {r["provider"]: {"calls": r["total"], "cache_hits": r["cache_hits"] or 0} for r in rows},
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Taxonomy & Profiles
# ---------------------------------------------------------------------------
def list_genres() -> List[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        rows = conn.execute("SELECT slug, name, sub_niches_json, keywords_json FROM genre_taxonomy ORDER BY name ASC").fetchall()
        return [
            {
                "slug": r["slug"],
                "name": r["name"],
                "sub_niches": _json_loads(r["sub_niches_json"], []),
                "keywords": _json_loads(r["keywords_json"], []),
            }
            for r in rows
        ]
    finally:
        conn.close()


def _row_to_profile(r: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": r["id"],
        "user_id": r["user_id"],
        "account_name": r["account_name"],
        "instagram_username": r["instagram_username"],
        "instagram_url": r["instagram_url"],
        "youtube_url": r["youtube_url"],
        "website_url": r["website_url"],
        "category": r["category"],
        "industry": r["industry"],
        "genre": r["genre"],
        "niche": r["niche"],
        "sub_niche": r["sub_niche"],
        "target_country": r["target_country"],
        "region": r["region"],
        "age_group": r["age_group"],
        "gender": r["gender"],
        "audience_interests": _json_loads(r["audience_interests_json"], []),
        "pain_points": _json_loads(r["pain_points_json"], []),
        "preferred_language": r["preferred_language"],
        "platforms": _json_loads(r["platforms_json"], ["Instagram", "YouTube"]),
        "objectives": _json_loads(r["objectives_json"], ["Increase reach"]),
        "brand_personality": r["brand_personality"],
        "posts_per_week": int(r["posts_per_week"] or 5),
        "preferred_days": _json_loads(r["preferred_days_json"], []),
        "preferred_time": r["preferred_time"],
        "content_formats": _json_loads(r["content_formats_json"], []),
        "campaign_objective": r["campaign_objective"],
        "is_default": bool(r["is_default"]),
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


def list_profiles(user_id: str) -> List[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM account_profiles WHERE user_id = ? ORDER BY is_default DESC, updated_at DESC",
            (user_id,),
        ).fetchall()
        return [_row_to_profile(r) for r in rows]
    finally:
        conn.close()


def get_profile(user_id: str, profile_id: str) -> Optional[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM account_profiles WHERE user_id = ? AND id = ?",
            (user_id, profile_id),
        ).fetchone()
        return _row_to_profile(row) if row else None
    finally:
        conn.close()


def upsert_profile(user_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
    init_db()
    now = utc_now_iso()
    pid = str(data.get("id") or "").strip()
    existing = get_profile(user_id, pid) if pid else None
    if not pid or not existing:
        pid = "prof_" + secrets.token_hex(6)

    def _list_field(key: str, default: List[str]) -> List[str]:
        val = data.get(key)
        if isinstance(val, list):
            return [str(x).strip() for x in val if str(x).strip()]
        if isinstance(val, str):
            return [x.strip() for x in val.split(",") if x.strip()]
        return default

    is_def = 1 if data.get("is_default") else 0
    conn = _connect()
    try:
        if is_def:
            conn.execute("UPDATE account_profiles SET is_default = 0 WHERE user_id = ?", (user_id,))
        else:
            cnt_row = conn.execute("SELECT COUNT(*) as c FROM account_profiles WHERE user_id = ?", (user_id,)).fetchone()
            if cnt_row and int(cnt_row["c"]) == 0:
                is_def = 1

        ig_user = str(data.get("instagram_username") or "").strip().lstrip("@")
        ig_url = str(data.get("instagram_url") or (f"https://instagram.com/{ig_user}" if ig_user else "")).strip()
        row_vals = (
            pid,
            user_id,
            str(data.get("account_name") or "Primary Brand Account").strip()[:120],
            ig_user[:80],
            ig_url[:240],
            str(data.get("youtube_url") or "").strip()[:240],
            str(data.get("website_url") or "").strip()[:240],
            str(data.get("category") or "Creator").strip()[:40],
            str(data.get("industry") or data.get("genre") or "Digital Content").strip()[:80],
            str(data.get("genre") or "Technology").strip()[:80],
            str(data.get("niche") or "AI & Creator Tools").strip()[:100],
            str(data.get("sub_niche") or "").strip()[:100],
            str(data.get("target_country") or "India").strip()[:60],
            str(data.get("region") or "").strip()[:80],
            str(data.get("age_group") or "18-34").strip()[:40],
            str(data.get("gender") or "All").strip()[:40],
            json.dumps(_list_field("audience_interests", ["Practical tips", "Trending tools"])),
            json.dumps(_list_field("pain_points", ["Lack of time", "Information overload"])),
            str(data.get("preferred_language") or "Hinglish").strip()[:50],
            json.dumps(_list_field("platforms", ["Instagram", "YouTube"])),
            json.dumps(_list_field("objectives", ["Increase reach", "Increase engagement"])),
            str(data.get("brand_personality") or "Relatable").strip()[:60],
            max(1, min(21, int(data.get("posts_per_week") or 5))),
            json.dumps(_list_field("preferred_days", ["Mon", "Tue", "Wed", "Thu", "Fri"])),
            str(data.get("preferred_time") or "19:00 IST (Estimated best window)").strip()[:80],
            json.dumps(_list_field("content_formats", ["Reels", "Shorts", "Carousels"])),
            str(data.get("campaign_objective") or "").strip()[:300],
            is_def,
            existing["created_at"] if existing else now,
            now,
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO account_profiles (
                id, user_id, account_name, instagram_username, instagram_url, youtube_url, website_url,
                category, industry, genre, niche, sub_niche, target_country, region, age_group, gender,
                audience_interests_json, pain_points_json, preferred_language, platforms_json, objectives_json,
                brand_personality, posts_per_week, preferred_days_json, preferred_time, content_formats_json,
                campaign_objective, is_default, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            row_vals,
        )
        conn.commit()
        return get_profile(user_id, pid) or {}
    finally:
        conn.close()


def delete_profile(user_id: str, profile_id: str) -> bool:
    init_db()
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM account_profiles WHERE user_id = ? AND id = ?", (user_id, profile_id))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Trends, Audio, Videos & Analyses Persistence
# ---------------------------------------------------------------------------
def save_trend_with_snapshot(trend: Dict[str, Any]) -> str:
    init_db()
    now = utc_now_iso()
    fp_raw = f"{trend.get('name','')}|{trend.get('genre','')}|{trend.get('country','')}|{trend.get('source','')}"
    fp = hashlib.sha1(fp_raw.lower().encode("utf-8")).hexdigest()[:20]
    conn = _connect()
    try:
        row = conn.execute("SELECT id FROM trend_records WHERE fingerprint = ?", (fp,)).fetchone()
        tid = row["id"] if row else ("trd_" + fp[:12])
        conn.execute(
            """
            INSERT OR REPLACE INTO trend_records (
                id, fingerprint, name, genre, niche, country, region, source, source_type,
                detected_at, lifecycle, confidence, relevance_score, metrics_json, raw_payload_json, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                tid,
                fp,
                str(trend.get("name") or "")[:200],
                str(trend.get("genre") or "General")[:80],
                str(trend.get("niche") or "")[:100],
                str(trend.get("country") or "India")[:60],
                str(trend.get("region") or "")[:80],
                str(trend.get("source") or "Live Web")[:100],
                str(trend.get("source_type") or "live_feed")[:40],
                str(trend.get("detected_at") or now),
                str(trend.get("lifecycle") or "Rising")[:30],
                float(trend.get("confidence") or 0.72),
                float(trend.get("relevance_score") or 0.0),
                json.dumps(trend.get("metrics") or {}),
                json.dumps(trend, ensure_ascii=False),
                now,
            ),
        )
        conn.execute(
            "INSERT INTO trend_snapshots (trend_id, snapshot_at, signal_score, mention_count, metrics_json) VALUES (?, ?, ?, ?, ?)",
            (
                tid,
                now,
                float(trend.get("relevance_score") or 0.0),
                int((trend.get("metrics") or {}).get("mentions") or 1),
                json.dumps(trend.get("metrics") or {}),
            ),
        )
        conn.commit()
        return tid
    finally:
        conn.close()


def get_trend_velocity_delta(trend_id: str) -> float:
    init_db()
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT signal_score FROM trend_snapshots WHERE trend_id = ? ORDER BY snapshot_at DESC LIMIT 2",
            (trend_id,),
        ).fetchall()
        if len(rows) >= 2:
            return round(float(rows[0]["signal_score"]) - float(rows[1]["signal_score"]), 2)
        return 0.0
    finally:
        conn.close()


def save_audio_record(audio: Dict[str, Any]) -> str:
    init_db()
    now = utc_now_iso()
    fp_raw = f"{audio.get('title','')}|{audio.get('artist','')}|{audio.get('country','')}|{audio.get('source','')}"
    fp = hashlib.sha1(fp_raw.lower().encode("utf-8")).hexdigest()[:20]
    conn = _connect()
    try:
        row = conn.execute("SELECT id, first_detected_at FROM audio_records WHERE fingerprint = ?", (fp,)).fetchone()
        aid = row["id"] if row else str(audio.get("id") or f"aud_{fp[:12]}")
        first_det = row["first_detected_at"] if row else str(audio.get("first_detected_at") or now)
        conn.execute(
            """
            INSERT OR REPLACE INTO audio_records (
                id, fingerprint, title, artist, artwork_url, platform, country, region, genre, language,
                ranking, ranking_label, usage_count, popularity_growth, first_detected_at, last_updated_at,
                lifecycle, source, preview_url, original_url, ai_insights_json
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                aid,
                fp,
                str(audio.get("title") or "")[:180],
                str(audio.get("artist") or "Unknown Artist")[:140],
                str(audio.get("artwork_url") or "")[:400],
                str(audio.get("platform") or "Instagram Reels & YouTube Shorts")[:80],
                str(audio.get("country") or "India")[:60],
                str(audio.get("region") or "")[:80],
                str(audio.get("genre") or "")[:80],
                str(audio.get("language") or "Hindi")[:50],
                int(audio.get("ranking") or 0),
                str(audio.get("ranking_label") or "Provider-derived ranking")[:120],
                audio.get("usage_count") if isinstance(audio.get("usage_count"), int) else None,
                str(audio.get("popularity_growth") or "")[:120],
                first_det,
                now,
                str(audio.get("lifecycle") or "Rising")[:30],
                str(audio.get("source") or "Apple Music / Deezer")[:100],
                str(audio.get("preview_url") or "")[:500],
                str(audio.get("original_url") or "")[:500],
                json.dumps(audio.get("ai_insights") or {}, ensure_ascii=False),
            ),
        )
        conn.commit()
        return aid
    finally:
        conn.close()


def save_video_record(video: Dict[str, Any]) -> str:
    init_db()
    now = utc_now_iso()
    fp_raw = f"{video.get('platform','')}|{video.get('original_url','')}"
    fp = hashlib.sha1(fp_raw.lower().encode("utf-8")).hexdigest()[:20]
    vid = str(video.get("id") or f"vid_{fp[:12]}")
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO video_records (
                id, fingerprint, platform, title, creator_name, creator_url, creator_size, original_url,
                thumbnail_url, country, region, genre, sub_niche, language, published_at, duration_sec,
                views, likes, comments, engagement_rate, ranking, growth_signal, reason, source, raw_meta_json, fetched_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                vid,
                fp,
                str(video.get("platform") or "YouTube Shorts")[:60],
                str(video.get("title") or "")[:240],
                str(video.get("creator_name") or "")[:120],
                str(video.get("creator_url") or "")[:400],
                str(video.get("creator_size") or "unknown")[:40],
                str(video.get("original_url") or "")[:500],
                str(video.get("thumbnail_url") or "")[:500],
                str(video.get("country") or "India")[:60],
                str(video.get("region") or "")[:80],
                str(video.get("genre") or "")[:80],
                str(video.get("sub_niche") or "")[:100],
                str(video.get("language") or "English")[:50],
                str(video.get("published_at") or "")[:60],
                int(video.get("duration_sec") or 0),
                video.get("views") if isinstance(video.get("views"), int) else None,
                video.get("likes") if isinstance(video.get("likes"), int) else None,
                video.get("comments") if isinstance(video.get("comments"), int) else None,
                float(video["engagement_rate"]) if video.get("engagement_rate") is not None else None,
                int(video.get("ranking") or 0),
                str(video.get("growth_signal") or "")[:140],
                str(video.get("reason") or "")[:240],
                str(video.get("source") or "YouTube")[:100],
                json.dumps(video, ensure_ascii=False),
                now,
            ),
        )
        conn.commit()
        return vid
    finally:
        conn.close()


def save_video_analysis(user_id: str, video_id: str, profile_id: str, analysis: Dict[str, Any], recreation: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    init_db()
    now = utc_now_iso()
    aid = f"va_{hashlib.sha1(f'{user_id}:{video_id}:{profile_id}'.encode('utf-8')).hexdigest()[:12]}"
    conn = _connect()
    try:
        existing = conn.execute("SELECT created_at, recreation_json FROM video_analyses WHERE id = ?", (aid,)).fetchone()
        rec_data = recreation if recreation is not None else (_json_loads(existing["recreation_json"], {}) if existing else {})
        conn.execute(
            """
            INSERT OR REPLACE INTO video_analyses (id, user_id, video_id, profile_id, analysis_json, recreation_json, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?)
            """,
            (
                aid,
                user_id,
                video_id,
                profile_id,
                json.dumps(analysis, ensure_ascii=False),
                json.dumps(rec_data, ensure_ascii=False),
                existing["created_at"] if existing else now,
                now,
            ),
        )
        conn.commit()
        return {"id": aid, "video_id": video_id, "analysis": analysis, "recreation": rec_data, "updated_at": now}
    finally:
        conn.close()


def get_video_analysis(user_id: str, video_id: str) -> Optional[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM video_analyses WHERE user_id = ? AND video_id = ? ORDER BY updated_at DESC LIMIT 1",
            (user_id, video_id),
        ).fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "video_id": row["video_id"],
            "profile_id": row["profile_id"],
            "analysis": _json_loads(row["analysis_json"], {}),
            "recreation": _json_loads(row["recreation_json"], {}),
            "updated_at": row["updated_at"],
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Content Calendars & Entries (with strict user_id ownership isolation)
# ---------------------------------------------------------------------------
def save_calendar(user_id: str, cal_meta: Dict[str, Any], entries: List[Dict[str, Any]]) -> Dict[str, Any]:
    init_db()
    now = utc_now_iso()
    cid = str(cal_meta.get("id") or ("cal_" + secrets.token_hex(6)))
    conn = _connect()
    try:
        existing = conn.execute("SELECT user_id, created_at FROM content_calendars WHERE id = ?", (cid,)).fetchone()
        if existing and existing["user_id"] != user_id:
            raise PermissionError("Calendar owned by another user")
        conn.execute(
            """
            INSERT OR REPLACE INTO content_calendars (
                id, user_id, profile_id, title, range_type, start_date, end_date, timezone,
                evergreen_only, research_summary_json, balance_summary_json, scoring_weights_json, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                cid,
                user_id,
                str(cal_meta.get("profile_id") or ""),
                str(cal_meta.get("title") or "30-Day Content Calendar")[:160],
                str(cal_meta.get("range_type") or "30d"),
                str(cal_meta.get("start_date") or now[:10]),
                str(cal_meta.get("end_date") or now[:10]),
                str(cal_meta.get("timezone") or "Asia/Kolkata"),
                1 if cal_meta.get("evergreen_only") else 0,
                json.dumps(cal_meta.get("research_summary") or {}, ensure_ascii=False),
                json.dumps(cal_meta.get("balance_summary") or {}, ensure_ascii=False),
                json.dumps(cal_meta.get("scoring_weights") or DEFAULT_SCORING_WEIGHTS),
                existing["created_at"] if existing else now,
                now,
            ),
        )
        conn.execute("DELETE FROM calendar_entries WHERE calendar_id = ? AND user_id = ?", (cid, user_id))
        for idx, ent in enumerate(entries):
            eid = str(ent.get("id") or ("day_" + secrets.token_hex(6)))
            ent["id"] = eid
            ent["calendar_id"] = cid
            strategy = ent.get("strategy") or {}
            day_num = int(strategy.get("day_number") or ent.get("day_number") or (idx + 1))
            pub_date = str(strategy.get("publish_date") or ent.get("publish_date") or now[:10])
            conn.execute(
                """
                INSERT INTO calendar_entries (
                    id, calendar_id, user_id, day_number, publish_date, title, content_pillar,
                    primary_platform, primary_format, status, locked, trend_name, trend_source, entry_json, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    eid,
                    cid,
                    user_id,
                    day_num,
                    pub_date,
                    str(strategy.get("content_title") or ent.get("title") or f"Day {day_num}")[:200],
                    str(strategy.get("content_pillar") or "Educational")[:60],
                    str(ent.get("primary_platform") or "Instagram")[:40],
                    str(ent.get("primary_format") or "Reels")[:40],
                    str(ent.get("status") or "Planned")[:40],
                    1 if ent.get("locked") else 0,
                    str(strategy.get("relevant_trend") or "")[:160],
                    str(strategy.get("trend_source") or "")[:120],
                    json.dumps(ent, ensure_ascii=False),
                    now,
                ),
            )
        conn.commit()
        return get_calendar(user_id, cid) or {}
    finally:
        conn.close()


def list_calendars(user_id: str) -> List[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        rows = conn.execute(
            """
            SELECT c.*, (SELECT COUNT(*) FROM calendar_entries e WHERE e.calendar_id = c.id) AS entry_count
            FROM content_calendars c WHERE c.user_id = ? ORDER BY c.updated_at DESC
            """,
            (user_id,),
        ).fetchall()
        return [
            {
                "id": r["id"],
                "profile_id": r["profile_id"],
                "title": r["title"],
                "range_type": r["range_type"],
                "start_date": r["start_date"],
                "end_date": r["end_date"],
                "timezone": r["timezone"],
                "evergreen_only": bool(r["evergreen_only"]),
                "entry_count": int(r["entry_count"] or 0),
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]
    finally:
        conn.close()


def get_calendar(user_id: str, calendar_id: str = "") -> Optional[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        if calendar_id:
            row = conn.execute(
                "SELECT * FROM content_calendars WHERE id = ? AND user_id = ?",
                (calendar_id, user_id),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM content_calendars WHERE user_id = ? ORDER BY updated_at DESC LIMIT 1",
                (user_id,),
            ).fetchone()
        if not row:
            return None
        erows = conn.execute(
            "SELECT * FROM calendar_entries WHERE calendar_id = ? AND user_id = ? ORDER BY publish_date ASC, day_number ASC",
            (row["id"], user_id),
        ).fetchall()
        entries: List[Dict[str, Any]] = []
        for er in erows:
            obj = _json_loads(er["entry_json"], {})
            obj["id"] = er["id"]
            obj["calendar_id"] = er["calendar_id"]
            obj["status"] = er["status"]
            obj["locked"] = bool(er["locked"])
            obj["day_number"] = int(er["day_number"])
            obj["publish_date"] = er["publish_date"]
            entries.append(obj)
        return {
            "id": row["id"],
            "user_id": row["user_id"],
            "profile_id": row["profile_id"],
            "title": row["title"],
            "range_type": row["range_type"],
            "start_date": row["start_date"],
            "end_date": row["end_date"],
            "timezone": row["timezone"],
            "evergreen_only": bool(row["evergreen_only"]),
            "research_summary": _json_loads(row["research_summary_json"], {}),
            "balance_summary": _json_loads(row["balance_summary_json"], {}),
            "scoring_weights": _json_loads(row["scoring_weights_json"], DEFAULT_SCORING_WEIGHTS),
            "entries": entries,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
    finally:
        conn.close()


def get_calendar_entry(user_id: str, entry_id: str) -> Optional[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM calendar_entries WHERE id = ? AND user_id = ?",
            (entry_id, user_id),
        ).fetchone()
        if not row:
            return None
        obj = _json_loads(row["entry_json"], {})
        obj["id"] = row["id"]
        obj["calendar_id"] = row["calendar_id"]
        obj["status"] = row["status"]
        obj["locked"] = bool(row["locked"])
        obj["day_number"] = int(row["day_number"])
        obj["publish_date"] = row["publish_date"]
        return obj
    finally:
        conn.close()


def update_calendar_entry(user_id: str, entry_id: str, updated_obj: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    init_db()
    now = utc_now_iso()
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT calendar_id FROM calendar_entries WHERE id = ? AND user_id = ?",
            (entry_id, user_id),
        ).fetchone()
        if not row:
            return None
        strategy = updated_obj.get("strategy") or {}
        day_num = int(strategy.get("day_number") or updated_obj.get("day_number") or 1)
        pub_date = str(strategy.get("publish_date") or updated_obj.get("publish_date") or now[:10])
        updated_obj["id"] = entry_id
        updated_obj["calendar_id"] = row["calendar_id"]
        conn.execute(
            """
            UPDATE calendar_entries SET
                day_number = ?, publish_date = ?, title = ?, content_pillar = ?,
                primary_platform = ?, primary_format = ?, status = ?, locked = ?,
                trend_name = ?, trend_source = ?, entry_json = ?, updated_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (
                day_num,
                pub_date,
                str(strategy.get("content_title") or updated_obj.get("title") or "Entry")[:200],
                str(strategy.get("content_pillar") or "Educational")[:60],
                str(updated_obj.get("primary_platform") or "Instagram")[:40],
                str(updated_obj.get("primary_format") or "Reels")[:40],
                str(updated_obj.get("status") or "Planned")[:40],
                1 if updated_obj.get("locked") else 0,
                str(strategy.get("relevant_trend") or "")[:160],
                str(strategy.get("trend_source") or "")[:120],
                json.dumps(updated_obj, ensure_ascii=False),
                now,
                entry_id,
                user_id,
            ),
        )
        conn.execute("UPDATE content_calendars SET updated_at = ? WHERE id = ? AND user_id = ?", (now, row["calendar_id"], user_id))
        conn.commit()
        return get_calendar_entry(user_id, entry_id)
    finally:
        conn.close()


def insert_duplicate_calendar_entry(user_id: str, source_entry: Dict[str, Any], target_date: str) -> Dict[str, Any]:
    init_db()
    now = utc_now_iso()
    new_id = "day_" + secrets.token_hex(6)
    clone = json.loads(json.dumps(source_entry))
    clone["id"] = new_id
    clone["locked"] = False
    clone["status"] = "Planned"
    clone["publish_date"] = target_date
    clone.setdefault("strategy", {})["publish_date"] = target_date
    clone["strategy"]["content_title"] = f"{clone['strategy'].get('content_title', 'Entry')} (Copy)"
    conn = _connect()
    try:
        strategy = clone["strategy"]
        conn.execute(
            """
            INSERT INTO calendar_entries (
                id, calendar_id, user_id, day_number, publish_date, title, content_pillar,
                primary_platform, primary_format, status, locked, trend_name, trend_source, entry_json, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                new_id,
                clone["calendar_id"],
                user_id,
                int(strategy.get("day_number") or clone.get("day_number") or 1),
                target_date,
                str(strategy.get("content_title") or "Copy")[:200],
                str(strategy.get("content_pillar") or "Educational")[:60],
                str(clone.get("primary_platform") or "Instagram")[:40],
                str(clone.get("primary_format") or "Reels")[:40],
                "Planned",
                0,
                str(strategy.get("relevant_trend") or "")[:160],
                str(strategy.get("trend_source") or "")[:120],
                json.dumps(clone, ensure_ascii=False),
                now,
            ),
        )
        conn.commit()
        return get_calendar_entry(user_id, new_id) or clone
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Saved Trends / Audio / Videos + History
# ---------------------------------------------------------------------------
def save_user_item(user_id: str, item_type: str, item_key: str, title: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    init_db()
    now = utc_now_iso()
    clean_type = str(item_type or "trend").strip().lower()
    if clean_type not in ("trend", "audio", "video"):
        clean_type = "trend"
    sid = "sav_" + hashlib.sha1(f"{user_id}:{clean_type}:{item_key}".encode("utf-8")).hexdigest()[:12]
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO saved_items (id, user_id, item_type, item_key, title, payload_json, created_at)
            VALUES (?,?,?,?,?,?,?)
            """,
            (sid, user_id, clean_type, str(item_key)[:200], str(title)[:200], json.dumps(payload, ensure_ascii=False), now),
        )
        conn.commit()
        return {"id": sid, "item_type": clean_type, "item_key": item_key, "title": title, "payload": payload, "created_at": now}
    finally:
        conn.close()


def list_saved_items(user_id: str, item_type: str = "") -> List[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        if item_type:
            rows = conn.execute(
                "SELECT * FROM saved_items WHERE user_id = ? AND item_type = ? ORDER BY created_at DESC",
                (user_id, item_type),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM saved_items WHERE user_id = ? ORDER BY created_at DESC",
                (user_id,),
            ).fetchall()
        return [
            {
                "id": r["id"],
                "item_type": r["item_type"],
                "item_key": r["item_key"],
                "title": r["title"],
                "payload": _json_loads(r["payload_json"], {}),
                "created_at": r["created_at"],
            }
            for r in rows
        ]
    finally:
        conn.close()


def delete_saved_item(user_id: str, saved_id: str) -> bool:
    init_db()
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM saved_items WHERE id = ? AND user_id = ?", (saved_id, user_id))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def list_generation_history(user_id: str, limit: int = 25) -> List[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM generation_history WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (user_id, max(1, min(100, int(limit)))),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Multi-Tenant Durable Studio Projects, Assets & Export History
# ---------------------------------------------------------------------------
def save_studio_project(
    owner_id: str,
    timeline: Dict[str, Any],
    project_id: Optional[str] = None,
    title: Optional[str] = None,
    expected_version: Optional[int] = None,
    status: str = "draft",
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Persist or update a user-owned studio project with optimistic version checks & 15-step history."""
    init_db()
    now = utc_now_iso()
    pid = str(project_id or timeline.get("project_id") or "").strip()
    if not pid:
        pid = "proj_" + secrets.token_hex(6)
    clean_title = str(
        title
        or timeline.get("project_title")
        or (timeline.get("brief") or {}).get("topic")
        or "Untitled Video Project"
    ).strip()[:160] or "Untitled Video Project"

    tl_copy = json.loads(json.dumps(timeline))
    tl_copy["project_id"] = pid
    tl_copy["owner_id"] = owner_id
    tl_copy["project_title"] = clean_title
    tl_raw = json.dumps(tl_copy, ensure_ascii=False)

    conn = _connect()
    try:
        existing = conn.execute("SELECT * FROM studio_projects WHERE id = ?", (pid,)).fetchone()
        if existing:
            if existing["owner_id"] != owner_id:
                return None, "Forbidden: project belongs to another workspace"
            cur_ver = int(existing["version"] or 1)
            if expected_version is not None and int(expected_version) != cur_ver:
                return None, f"Version conflict: expected v{expected_version}, latest is v{cur_ver}"
            hist = _json_loads(existing["history_json"], [])
            if not isinstance(hist, list):
                hist = []
            prev_tl = _json_loads(existing["timeline_json"], {})
            if prev_tl:
                hist.insert(0, {"version": cur_ver, "saved_at": existing["updated_at"], "title": existing["title"], "timeline": prev_tl})
            hist = hist[:15]
            new_ver = cur_ver + 1
            conn.execute(
                """
                UPDATE studio_projects
                SET title = ?, status = ?, timeline_json = ?, version = ?, history_json = ?, updated_at = ?
                WHERE id = ? AND owner_id = ?
                """,
                (clean_title, status, tl_raw, new_ver, json.dumps(hist, ensure_ascii=False), now, pid, owner_id),
            )
            conn.commit()
        else:
            new_ver = 1
            conn.execute(
                """
                INSERT INTO studio_projects (id, owner_id, title, status, timeline_json, version, history_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, '[]', ?, ?)
                """,
                (pid, owner_id, clean_title, status, tl_raw, new_ver, now, now),
            )
            conn.commit()
        row = conn.execute("SELECT * FROM studio_projects WHERE id = ? AND owner_id = ?", (pid, owner_id)).fetchone()
        return _project_row_to_dict(row, include_history=False), None
    finally:
        conn.close()


def _project_row_to_dict(row: sqlite3.Row, include_history: bool = False) -> Dict[str, Any]:
    tl = _json_loads(row["timeline_json"], {})
    hist = _json_loads(row["history_json"], []) if include_history else []
    scenes = tl.get("scenes") or []
    dur = round(sum(float(s.get("duration") or 0) for s in scenes if isinstance(s, dict)), 1)
    out: Dict[str, Any] = {
        "id": row["id"],
        "project_id": row["id"],
        "owner_id": row["owner_id"],
        "title": row["title"],
        "status": row["status"],
        "version": int(row["version"] or 1),
        "scene_count": len(scenes),
        "duration": dur,
        "timeline": tl,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    if include_history:
        out["history"] = hist
    return out


def list_studio_projects(owner_id: str, limit: int = 30) -> List[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM studio_projects WHERE owner_id = ? ORDER BY updated_at DESC LIMIT ?",
            (owner_id, max(1, min(100, int(limit)))),
        ).fetchall()
        out = []
        for r in rows:
            d = _project_row_to_dict(r, include_history=False)
            d.pop("timeline", None)  # lightweight summary list
            out.append(d)
        return out
    finally:
        conn.close()


def get_studio_project(owner_id: str, project_id: str, include_history: bool = True) -> Optional[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM studio_projects WHERE id = ? AND owner_id = ?",
            (str(project_id or ""), owner_id),
        ).fetchone()
        return _project_row_to_dict(row, include_history=include_history) if row else None
    finally:
        conn.close()


def get_latest_studio_project(owner_id: str) -> Optional[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM studio_projects WHERE owner_id = ? ORDER BY updated_at DESC LIMIT 1",
            (owner_id,),
        ).fetchone()
        return _project_row_to_dict(row, include_history=False) if row else None
    finally:
        conn.close()


def rename_studio_project(owner_id: str, project_id: str, new_title: str) -> Optional[Dict[str, Any]]:
    clean = str(new_title or "").strip()[:160]
    if not clean:
        return None
    proj = get_studio_project(owner_id, project_id, include_history=False)
    if not proj:
        return None
    tl = proj["timeline"]
    tl["project_title"] = clean
    saved, _ = save_studio_project(owner_id, tl, project_id=project_id, title=clean)
    return saved


def duplicate_studio_project(owner_id: str, project_id: str) -> Optional[Dict[str, Any]]:
    proj = get_studio_project(owner_id, project_id, include_history=False)
    if not proj:
        return None
    tl = json.loads(json.dumps(proj["timeline"]))
    tl.pop("project_id", None)
    new_title = f"{proj['title']} (Copy)"[:160]
    saved, _ = save_studio_project(owner_id, tl, project_id=None, title=new_title)
    return saved


def delete_studio_project(owner_id: str, project_id: str) -> bool:
    init_db()
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM studio_projects WHERE id = ? AND owner_id = ?", (project_id, owner_id))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def record_studio_asset(
    owner_id: str,
    kind: str,
    stored_name: str,
    orig_name: str,
    rel_path: str,
    size_bytes: int = 0,
    duration: float = 0.0,
    width: int = 1080,
    height: int = 1920,
    meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    init_db()
    now = utc_now_iso()
    aid = "ast_" + secrets.token_hex(6)
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO studio_assets (id, owner_id, kind, stored_name, orig_name, rel_path, size_bytes, duration, width, height, meta_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (aid, owner_id, kind, stored_name, orig_name[:180], rel_path, int(size_bytes), float(duration), int(width), int(height), json.dumps(meta or {}), now),
        )
        conn.commit()
        return {
            "id": aid, "owner_id": owner_id, "kind": kind, "stored_name": stored_name,
            "filename": orig_name, "original_name": orig_name, "rel_path": rel_path,
            "size_bytes": int(size_bytes), "duration": round(float(duration), 2),
            "width": int(width), "height": int(height), "meta": meta or {}, "created_at": now,
        }
    finally:
        conn.close()


def list_studio_assets(owner_id: str, kind: Optional[str] = None, limit: int = 60) -> List[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        if kind:
            rows = conn.execute(
                "SELECT * FROM studio_assets WHERE owner_id = ? AND kind = ? ORDER BY created_at DESC LIMIT ?",
                (owner_id, kind, max(1, min(100, int(limit)))),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM studio_assets WHERE owner_id = ? ORDER BY created_at DESC LIMIT ?",
                (owner_id, max(1, min(100, int(limit)))),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["meta"] = _json_loads(d.pop("meta_json", "{}"), {})
            d["filename"] = d["orig_name"]
            d["original_name"] = d["orig_name"]
            out.append(d)
        return out
    finally:
        conn.close()


def delete_studio_asset(owner_id: str, asset_id: str) -> Optional[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM studio_assets WHERE id = ? AND owner_id = ?", (asset_id, owner_id)).fetchone()
        if not row:
            return None
        conn.execute("DELETE FROM studio_assets WHERE id = ? AND owner_id = ?", (asset_id, owner_id))
        conn.commit()
        return dict(row)
    finally:
        conn.close()


def record_studio_export(
    owner_id: str,
    job_id: str,
    mp4_path: str,
    mp4_url: str,
    project_id: str = "",
    title: str = "",
    duration: float = 0.0,
    size_bytes: int = 0,
    quality: str = "1080p",
    timeline: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    init_db()
    now = utc_now_iso()
    eid = "exp_" + secrets.token_hex(6)
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO studio_exports (id, owner_id, project_id, job_id, title, mp4_path, mp4_url, duration, size_bytes, quality, timeline_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (eid, owner_id, project_id, job_id, title[:160], mp4_path, mp4_url, float(duration), int(size_bytes), quality, json.dumps(timeline or {}, ensure_ascii=False), now),
        )
        conn.commit()
        return {
            "id": eid, "owner_id": owner_id, "project_id": project_id, "job_id": job_id,
            "title": title, "mp4_path": mp4_path, "mp4_url": mp4_url,
            "duration": round(float(duration), 2), "size_bytes": int(size_bytes),
            "quality": quality, "created_at": now,
        }
    finally:
        conn.close()


def list_studio_exports(owner_id: str, limit: int = 30) -> List[Dict[str, Any]]:
    init_db()
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, owner_id, project_id, job_id, title, mp4_path, mp4_url, duration, size_bytes, quality, created_at FROM studio_exports WHERE owner_id = ? ORDER BY created_at DESC LIMIT ?",
            (owner_id, max(1, min(100, int(limit)))),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_owner_quota_usage(owner_id: str) -> Dict[str, Any]:
    init_db()
    conn = _connect()
    try:
        proj_cnt = conn.execute("SELECT COUNT(*) FROM studio_projects WHERE owner_id = ?", (owner_id,)).fetchone()[0]
        asset_row = conn.execute("SELECT COUNT(*), COALESCE(SUM(size_bytes), 0) FROM studio_assets WHERE owner_id = ?", (owner_id,)).fetchone()
        exp_row = conn.execute("SELECT COUNT(*), COALESCE(SUM(size_bytes), 0) FROM studio_exports WHERE owner_id = ?", (owner_id,)).fetchone()
        today_pfx = utc_now_iso()[:10]
        ai_today = conn.execute(
            "SELECT COUNT(*) FROM generation_history WHERE user_id = ? AND created_at LIKE ?",
            (owner_id, f"{today_pfx}%"),
        ).fetchone()[0]
        renders_today = conn.execute(
            "SELECT COUNT(*) FROM studio_exports WHERE owner_id = ? AND created_at LIKE ?",
            (owner_id, f"{today_pfx}%"),
        ).fetchone()[0]
        total_bytes = int(asset_row[1] or 0) + int(exp_row[1] or 0)
        return {
            "owner_id": owner_id,
            "projects_count": int(proj_cnt or 0),
            "assets_count": int(asset_row[0] or 0),
            "exports_count": int(exp_row[0] or 0),
            "storage_bytes": total_bytes,
            "storage_mb": round(total_bytes / (1024 * 1024), 2),
            "storage_limit_mb": 1536,
            "ai_calls_today": int(ai_today or 0),
            "renders_today": int(renders_today or 0),
            "daily_render_limit": 25,
        }
    finally:
        conn.close()


def delete_owner_workspace_data(owner_id: str) -> Dict[str, int]:
    """Delete all user-owned SQLite records safely during account deletion."""
    init_db()
    conn = _connect()
    try:
        counts = {}
        for tbl in ("studio_projects", "studio_assets", "studio_exports", "account_profiles", "content_calendars", "saved_items", "video_analyses"):
            col = "owner_id" if tbl.startswith("studio_") else "user_id"
            cur = conn.execute(f"DELETE FROM {tbl} WHERE {col} = ?", (owner_id,))
            counts[tbl] = cur.rowcount
        conn.commit()
        return counts
    finally:
        conn.close()
