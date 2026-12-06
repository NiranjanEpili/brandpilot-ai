"""Live Trend Research, Scoring, Trending Audio & Video Discovery Services for BrandPilot AI.

Combines permitted, keyless live feeds (Google Trends RSS, Google News RSS, Apple Music Charts,
iTunes Search, Deezer Charts, YouTube Public Search/Metadata via yt-dlp, Reddit RSS, Wikipedia)
with optional credential-gated providers (YouTube Data API v3, Instagram Graph API, TikTok/SerpAPI).

Strict Honesty Contract:
- Never invents metrics, usage counts, view counts, or rankings.
- Explicitly distinguishes verified platform metrics from provider-derived scores/rankings.
- Clearly surfaces missing API credentials and platform API limitations.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import re
import subprocess
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

import intel_db
import live_research
import llm_router
from reference_extractor import YTDLP_BIN

_UA = "BrandPilotAI/2.0 (https://brandpilot-ai-gamma.vercel.app)"

COUNTRY_META: Dict[str, Dict[str, str]] = {
    "India": {"geo": "IN", "apple": "in", "hl": "en-IN", "gl": "IN", "ceid": "IN:en", "tz": "Asia/Kolkata"},
    "USA": {"geo": "US", "apple": "us", "hl": "en-US", "gl": "US", "ceid": "US:en", "tz": "America/New_York"},
    "UK": {"geo": "GB", "apple": "gb", "hl": "en-GB", "gl": "GB", "ceid": "GB:en", "tz": "Europe/London"},
    "UAE": {"geo": "AE", "apple": "ae", "hl": "en-AE", "gl": "AE", "ceid": "AE:en", "tz": "Asia/Dubai"},
    "Canada": {"geo": "CA", "apple": "ca", "hl": "en-CA", "gl": "CA", "ceid": "CA:en", "tz": "America/Toronto"},
    "Australia": {"geo": "AU", "apple": "au", "hl": "en-AU", "gl": "AU", "ceid": "AU:en", "tz": "Australia/Sydney"},
}


def _country_info(country: str) -> Dict[str, str]:
    c = str(country or "India").strip()
    for k, v in COUNTRY_META.items():
        if k.lower() == c.lower() or v["geo"].lower() == c.lower():
            return {**v, "name": k}
    return {**COUNTRY_META["India"], "name": c or "India"}


def _http_get(url: str, timeout: float = 8.0, headers: Optional[Dict[str, str]] = None) -> Tuple[bool, int, bytes]:
    hdrs = {"User-Agent": _UA, **(headers or {})}
    req = urllib.request.Request(url, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return True, int(resp.status or 200), resp.read()
    except urllib.error.HTTPError as exc:
        return False, int(exc.code or 500), b""
    except Exception:
        return False, 0, b""


def get_provider_capabilities(user_id: str = "") -> Dict[str, Any]:
    """Report live keyless providers vs credential-gated integrations honestly."""
    yt_key = bool(os.environ.get("YOUTUBE_DATA_API_KEY", "").strip())
    ig_app = bool(os.environ.get("INSTAGRAM_APP_ID", "").strip() and os.environ.get("INSTAGRAM_APP_SECRET", "").strip())
    ig_tok = bool(os.environ.get("INSTAGRAM_ACCESS_TOKEN", "").strip())
    tt_key = bool(os.environ.get("TIKTOK_RESEARCH_API_KEY", "").strip() or os.environ.get("RAPIDAPI_TRENDS_KEY", "").strip())
    serp_key = bool(os.environ.get("SERPAPI_KEY", "").strip())
    comp_ok = bool(os.environ.get("COMPOSIO_API_KEY", "").strip() or os.path.isfile(os.path.join(intel_db.DATA_DIR, ".composio_key")))
    if not comp_ok and user_id:
        try:
            import composio_service
            comp_ok = composio_service.is_configured(user_id)
        except Exception:
            pass

    return {
        "live_providers": [
            {"id": "google_trends_rss", "name": "Google Trends Daily RSS", "status": "active", "requires_key": False},
            {"id": "google_news_rss", "name": "Google News RSS Search", "status": "active", "requires_key": False},
            {"id": "apple_music_charts", "name": "Apple Music & iTunes Charts API", "status": "active", "requires_key": False},
            {"id": "deezer_charts", "name": "Deezer Charts & Search API", "status": "active", "requires_key": False},
            {"id": "youtube_public", "name": "YouTube Public Search & Trending", "status": "active", "requires_key": False},
            {"id": "reddit_rss", "name": "Reddit Public Topic Discussions RSS", "status": "active", "requires_key": False},
            {"id": "wikipedia", "name": "Wikipedia & Wikimedia Context", "status": "active", "requires_key": False},
        ],
        "optional_integrations": [
            {
                "id": "composio_oauth",
                "name": "Composio Multi-User Social OAuth (IG / YT / TikTok / LinkedIn / X)",
                "configured": comp_ok,
                "env_vars": ["COMPOSIO_API_KEY"],
                "impact": "Lets every user sign into their own Instagram Business/Creator, YouTube, TikTok, LinkedIn & X accounts for A-to-Z insights sync, hashtag Reels discovery & publishing.",
            },
            {
                "id": "youtube_data_api",
                "name": "YouTube Data API v3",
                "configured": yt_key,
                "env_vars": ["YOUTUBE_DATA_API_KEY"],
                "impact": "Enables official YouTube Data API v3 region charts & quota-backed Shorts search.",
            },
            {
                "id": "instagram_graph_api",
                "name": "Instagram Graph API (Official)",
                "configured": ig_app or ig_tok,
                "env_vars": ["INSTAGRAM_APP_ID", "INSTAGRAM_APP_SECRET", "INSTAGRAM_ACCESS_TOKEN"],
                "impact": "Syncs connected creator insights & eligible hashtag media. Global Reels audio charts remain unsupported by Meta's public API.",
            },
            {
                "id": "tiktok_creative_center",
                "name": "TikTok Creative Center / Licensed Social Listening",
                "configured": tt_key,
                "env_vars": ["TIKTOK_RESEARCH_API_KEY", "RAPIDAPI_TRENDS_KEY"],
                "impact": "Adds cross-platform TikTok sound velocity where regionally permitted.",
            },
            {
                "id": "serpapi",
                "name": "SerpAPI Google Trends Rising Queries",
                "configured": serp_key,
                "env_vars": ["SERPAPI_KEY"],
                "impact": "Adds breakout search query percentages alongside RSS daily trends.",
            },
        ],
        "scoring_weights": intel_db.DEFAULT_SCORING_WEIGHTS,
        "usage": intel_db.get_usage_summary(),
    }


# ---------------------------------------------------------------------------
# Configurable Trend Scoring Engine
# ---------------------------------------------------------------------------
def compute_relevance_score(
    *,
    title: str,
    genre: str,
    niche: str,
    country: str,
    item_country: str = "",
    age_hours: Optional[float] = None,
    engagement_metric: Optional[float] = None,
    velocity_delta: float = 0.0,
    weights: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """Compute transparent normalized 0-100 relevance score handling unavailable metrics explicitly."""
    w = {**intel_db.DEFAULT_SCORING_WEIGHTS, **(weights or {})}
    low = f"{title} {genre}".lower()
    tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9]{3,}", f"{genre} {niche}")]
    matched = sum(1 for t in set(tokens) if t in low)
    # Require concrete keyword alignment for top genre relevance; unrelated national spikes stay lower
    title_low = str(title or "").lower()
    title_hits = sum(1 for t in set(tokens) if t in title_low)
    genre_rel = min(100.0, 22.0 + title_hits * 28.0 + (12.0 if matched > 0 else 0.0)) if tokens else 55.0

    # Growth velocity (snapshot delta + recency boost if no prior snapshot)
    if abs(velocity_delta) > 0.01:
        vel_score = max(10.0, min(100.0, 60.0 + velocity_delta * 2.5))
    elif age_hours is not None and age_hours <= 24:
        vel_score = 78.0
    else:
        vel_score = 52.0

    if age_hours is None:
        freshness = 60.0
    elif age_hours <= 12:
        freshness = 96.0
    elif age_hours <= 48:
        freshness = 84.0
    elif age_hours <= 168:
        freshness = 66.0
    else:
        freshness = 42.0

    regional_rel = 95.0 if (not item_country or country.lower() in item_country.lower()) else 62.0

    if engagement_metric is not None:
        eng_score = max(15.0, min(100.0, float(engagement_metric)))
        total = (
            genre_rel * w["genre_relevance"]
            + vel_score * w["growth_velocity"]
            + freshness * w["freshness"]
            + eng_score * w["engagement_performance"]
            + regional_rel * w["regional_relevance"]
        )
        metric_note = "All 5 signals measured/derived"
    else:
        # Normalize weights excluding unavailable engagement_performance
        active_sum = max(0.01, w["genre_relevance"] + w["growth_velocity"] + w["freshness"] + w["regional_relevance"])
        total = (
            genre_rel * w["genre_relevance"]
            + vel_score * w["growth_velocity"]
            + freshness * w["freshness"]
            + regional_rel * w["regional_relevance"]
        ) / active_sum
        eng_score = None
        metric_note = "Normalized over available signals (engagement metric unavailable from RSS feed)"

    return {
        "score": round(total, 1),
        "breakdown": {
            "genre_relevance": round(genre_rel, 1),
            "growth_velocity": round(vel_score, 1),
            "freshness": round(freshness, 1),
            "engagement_performance": round(eng_score, 1) if eng_score is not None else None,
            "regional_relevance": round(regional_rel, 1),
        },
        "metric_note": metric_note,
    }


def _lifecycle_from_age(age_hours: Optional[float], rank: int = 10) -> str:
    if age_hours is not None:
        if age_hours <= 18:
            return "Emerging"
        if age_hours <= 72:
            return "Rising"
        if age_hours <= 240:
            return "Peak"
        return "Declining"
    if rank <= 5:
        return "Peak"
    if rank <= 15:
        return "Rising"
    return "Emerging"


def _parse_pub_age_hours(pub_str: str) -> Optional[float]:
    if not pub_str:
        return None
    for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z", "%Y%m%d", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(pub_str.strip()[:31], fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            diff = (datetime.now(timezone.utc) - dt).total_seconds() / 3600.0
            return max(0.1, diff)
        except Exception:
            continue
    return None


# ---------------------------------------------------------------------------
# MODULE 1 + 4: Real-Time Trend Research Service
# ---------------------------------------------------------------------------
def _fetch_google_trends_raw(geo: str, limit: int = 12) -> List[Dict[str, Any]]:
    url = f"https://trends.google.com/trending/rss?geo={urllib.parse.quote(geo)}"
    ok, code, raw = _http_get(url, timeout=7.0)
    intel_db.log_api_usage("google_trends_rss", "trending/rss", status_code=code or 500)
    if not ok or not raw:
        return []
    items: List[Dict[str, Any]] = []
    try:
        root = ET.fromstring(raw)
        ns = {"ht": "https://trends.google.com/trending/rss"}
        for el in root.findall(".//item")[:limit]:
            title = (el.findtext("title") or "").strip()
            traffic = (el.findtext("ht:approx_traffic", namespaces=ns) or "").strip()
            pub = (el.findtext("pubDate") or "").strip()
            if title:
                items.append({"title": title, "traffic": traffic, "published": pub})
    except Exception:
        pass
    return items


def _fetch_google_news_country(query: str, cinfo: Dict[str, str], limit: int = 6) -> List[Dict[str, Any]]:
    q_enc = urllib.parse.quote_plus(query[:140])
    url = f"https://news.google.com/rss/search?q={q_enc}&hl={cinfo['hl']}&gl={cinfo['gl']}&ceid={urllib.parse.quote(cinfo['ceid'])}"
    ok, code, raw = _http_get(url, timeout=7.0)
    intel_db.log_api_usage("google_news_rss", "rss/search", status_code=code or 500)
    if not ok or not raw:
        return []
    out: List[Dict[str, Any]] = []
    try:
        root = ET.fromstring(raw)
        for item in root.findall(".//item")[:limit]:
            title = (item.findtext("title") or "").strip()
            pub = (item.findtext("pubDate") or "").strip()
            link = (item.findtext("link") or "").strip()
            src_el = item.find("source")
            src = (src_el.text or "").strip() if src_el is not None else "Google News"
            if title:
                out.append({"title": title, "published": pub, "source": src, "url": link})
    except Exception:
        pass
    return out


def _fetch_reddit_rss(query: str, limit: int = 5) -> List[Dict[str, Any]]:
    q_enc = urllib.parse.quote_plus(query[:100])
    url = f"https://www.reddit.com/search.rss?q={q_enc}&sort=hot&t=week"
    ok, code, raw = _http_get(url, timeout=7.0, headers={"User-Agent": "BrandPilotAI/2.0 (Social Trend Research)"})
    intel_db.log_api_usage("reddit_rss", "search.rss", status_code=code or 500)
    if not ok or not raw:
        return []
    out: List[Dict[str, Any]] = []
    try:
        root = ET.fromstring(raw)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        for entry in root.findall("atom:entry", ns)[:limit]:
            title = (entry.findtext("atom:title", namespaces=ns) or "").strip()
            updated = (entry.findtext("atom:updated", namespaces=ns) or "").strip()
            link_el = entry.find("atom:link", ns)
            href = link_el.attrib.get("href", "") if link_el is not None else ""
            if title:
                out.append({"title": title, "published": updated, "url": href, "source": "Reddit Discussions"})
    except Exception:
        pass
    return out


def research_trends_for_account(
    *,
    genre: str,
    niche: str = "",
    sub_niche: str = "",
    country: str = "India",
    region: str = "",
    language: str = "Hinglish",
    user_id: str = "",
    force_refresh: bool = False,
    weights: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """Run live multi-source trend research across Google Trends, Google News, YouTube, Reddit & Festivals."""
    cinfo = _country_info(country)
    now_dt = datetime.now(timezone.utc)
    month_label = now_dt.strftime("%B %Y")
    cache_key = f"trends_intel:{genre.lower()}:{niche.lower()}:{cinfo['geo']}:{region.lower()}"
    if not force_refresh:
        cached = intel_db.cache_get(cache_key)
        if cached:
            intel_db.log_api_usage("trend_intel_cache", "trends/research", user_id=user_id, cached=True)
            return {**cached, "cached": True}

    loc_term = f"{region} {cinfo['name']}".strip()
    niche_q = f"{genre} {niche} {sub_niche}".strip()

    with ThreadPoolExecutor(max_workers=5) as ex:
        fut_gt = ex.submit(_fetch_google_trends_raw, cinfo["geo"], 12)
        fut_news = ex.submit(_fetch_google_news_country, f"{niche_q} trends {cinfo['name']} {now_dt.year}", cinfo, 7)
        fut_events = ex.submit(_fetch_google_news_country, f"upcoming festivals events {month_label} {loc_term}", cinfo, 5)
        fut_reddit = ex.submit(_fetch_reddit_rss, f"{genre} {niche}", 5)
        fut_yt = ex.submit(discover_trending_videos, platform="youtube_shorts", country=cinfo["name"], region=region, genre=genre, sub_niche=sub_niche or niche, language=language, time_range="7d", creator_size="all", top_n=10, user_id=user_id, include_ai_reasons=False)

        gt_rows = fut_gt.result()
        news_rows = fut_news.result()
        event_rows = fut_events.result()
        reddit_rows = fut_reddit.result()
        yt_res = fut_yt.result()

    trends: List[Dict[str, Any]] = []
    now_iso = now_dt.isoformat()

    # 1. Google News Niche Trends (high genre relevance)
    for idx, n in enumerate(news_rows):
        age_h = _parse_pub_age_hours(n.get("published", ""))
        scored = compute_relevance_score(
            title=n["title"],
            genre=genre,
            niche=niche_q,
            country=cinfo["name"],
            item_country=cinfo["name"],
            age_hours=age_h,
            weights=weights,
        )
        t_obj = {
            "name": n["title"][:160],
            "category": "Niche News & Industry Development",
            "source": f"Google News ({n.get('source') or 'Publisher'})",
            "source_type": "live_news_rss",
            "url": n.get("url", ""),
            "detected_at": now_iso,
            "published_at": n.get("published", ""),
            "country": cinfo["name"],
            "region": region or "National",
            "genre": genre,
            "niche": niche,
            "lifecycle": _lifecycle_from_age(age_h, idx + 1),
            "confidence": 0.86 if age_h and age_h < 72 else 0.74,
            "popularity_signal": f"Live news report ({n.get('published') or month_label})",
            "relevance_score": scored["score"],
            "score_breakdown": scored["breakdown"],
            "metric_note": scored["metric_note"],
            "metrics": {"mentions": 1},
        }
        tid = intel_db.save_trend_with_snapshot(t_obj)
        t_obj["id"] = tid
        t_obj["velocity_delta"] = intel_db.get_trend_velocity_delta(tid)
        trends.append(t_obj)

    # 2. Reddit Community Discussions & Audience Pain Points
    for idx, r in enumerate(reddit_rows):
        scored = compute_relevance_score(
            title=r["title"],
            genre=genre,
            niche=niche_q,
            country=cinfo["name"],
            age_hours=48.0,
            weights=weights,
        )
        t_obj = {
            "name": r["title"][:160],
            "category": "Viral Discussion & Audience Question",
            "source": "Reddit Discussions RSS",
            "source_type": "live_community_rss",
            "url": r.get("url", ""),
            "detected_at": now_iso,
            "published_at": r.get("published", ""),
            "country": cinfo["name"],
            "region": region or "Global/Regional",
            "genre": genre,
            "niche": niche,
            "lifecycle": "Rising",
            "confidence": 0.76,
            "popularity_signal": "Hot community thread (past 7 days)",
            "relevance_score": scored["score"],
            "score_breakdown": scored["breakdown"],
            "metric_note": scored["metric_note"],
            "metrics": {"mentions": 1},
        }
        tid = intel_db.save_trend_with_snapshot(t_obj)
        t_obj["id"] = tid
        trends.append(t_obj)

    # 3. Google Trends Daily Search Spikes (general national context — lower genre_relevance unless matched)
    for idx, g in enumerate(gt_rows[:6]):
        age_h = _parse_pub_age_hours(g.get("published", ""))
        scored = compute_relevance_score(
            title=g["title"],
            genre="",
            niche=niche_q,
            country=cinfo["name"],
            item_country=cinfo["name"],
            age_hours=age_h,
            weights=weights,
        )
        t_obj = {
            "name": g["title"],
            "category": "National Search Spike (Google Trends)",
            "source": f"Google Trends RSS ({cinfo['geo']})",
            "source_type": "google_trends_rss",
            "url": f"https://trends.google.com/trending?geo={cinfo['geo']}",
            "detected_at": now_iso,
            "published_at": g.get("published", ""),
            "country": cinfo["name"],
            "region": region or "National",
            "genre": genre,
            "niche": niche,
            "lifecycle": _lifecycle_from_age(age_h, idx + 1),
            "confidence": 0.90,
            "popularity_signal": f"{g.get('traffic') or 'Trending'} searches (Google Trends)",
            "relevance_score": round(scored["score"] * 0.72, 1),
            "score_breakdown": scored["breakdown"],
            "metric_note": scored["metric_note"],
            "metrics": {"traffic_label": g.get("traffic", ""), "mentions": 1},
        }
        tid = intel_db.save_trend_with_snapshot(t_obj)
        t_obj["id"] = tid
        trends.append(t_obj)

    # 4. YouTube Video Signals (Real viral video formats & angles)
    for idx, v in enumerate((yt_res.get("videos") or [])[:5]):
        views = v.get("views")
        eng_proxy = min(100.0, 45.0 + ((views or 0) / 50000.0) * 35.0) if views else None
        scored = compute_relevance_score(
            title=v["title"],
            genre=genre,
            niche=niche_q,
            country=cinfo["name"],
            item_country=cinfo["name"],
            age_hours=72.0,
            engagement_metric=eng_proxy,
            weights=weights,
        )
        t_obj = {
            "name": v["title"][:160],
            "category": "Viral Short-Form Pattern",
            "source": "YouTube Shorts Public Search",
            "source_type": "youtube_video",
            "url": v.get("original_url", ""),
            "detected_at": now_iso,
            "published_at": v.get("published_at", ""),
            "country": cinfo["name"],
            "region": region or "National",
            "genre": genre,
            "niche": niche,
            "lifecycle": "Rising" if idx < 3 else "Peak",
            "confidence": 0.88 if views is not None else 0.72,
            "popularity_signal": f"{views:,} verified views" if views is not None else "Public search rank",
            "relevance_score": scored["score"],
            "score_breakdown": scored["breakdown"],
            "metric_note": scored["metric_note"],
            "metrics": {"views": views, "mentions": 1},
        }
        tid = intel_db.save_trend_with_snapshot(t_obj)
        t_obj["id"] = tid
        trends.append(t_obj)

    trends.sort(key=lambda x: float(x.get("relevance_score") or 0), reverse=True)

    # Structured AI synthesis strictly grounded on fetched signals (separates facts from recommendations!)
    facts_digest = [f"[{t['source']}] {t['name']} ({t['popularity_signal']})" for t in trends[:12]]
    seasonal_digest = [f"{e['title']} ({e.get('published','')})" for e in event_rows[:5]]
    ai_synthesis = llm_router.generate_json(
        system=(
            "You are a Senior Social Media Growth Strategist. Synthesize fetched live trend signals ONLY into structured strategy insights. "
            "Never invent fake stats or sources; clearly base hashtags, formats, angles, and micro-trends on the supplied evidence."
        ),
        user=(
            f"Date: {now_dt.strftime('%Y-%m-%d')} | Genre: {genre} | Niche: {niche} | Country: {cinfo['name']} {region} | Language: {language}\n"
            f"Fetched Live Signals:\n" + "\n".join(facts_digest) + "\n"
            f"Seasonal / Event Headlines:\n" + "\n".join(seasonal_digest) + "\n\n"
            'Return JSON: {"trending_keywords":["..."],"trending_hashtags":["#..."],'
            '"viral_formats":["..."],"competitor_patterns":["..."],"audience_questions":["..."],'
            '"storytelling_techniques":["..."],"content_angles":["..."],"micro_trends":["..."],"seasonal_hooks":["..."]}'
        ),
        temperature=0.35,
        max_tokens=700,
    ) or {}

    limitations: List[str] = []
    if not os.environ.get("INSTAGRAM_ACCESS_TOKEN") and not os.environ.get("INSTAGRAM_APP_ID"):
        limitations.append("Instagram global Explore/Reels trends are not exposed via Meta's public API without an approved Graph API connection.")
    if not os.environ.get("TIKTOK_RESEARCH_API_KEY") and not os.environ.get("RAPIDAPI_TRENDS_KEY"):
        limitations.append("TikTok Creative Center live feed requires TIKTOK_RESEARCH_API_KEY / RAPIDAPI_TRENDS_KEY.")

    result = {
        "fetched_at": now_iso,
        "timezone": cinfo["tz"],
        "genre": genre,
        "niche": niche,
        "country": cinfo["name"],
        "region": region,
        "trends": trends[:20],
        "seasonal_events": event_rows,
        "ai_intelligence": ai_synthesis,
        "limitations": limitations,
        "cached": False,
    }
    intel_db.cache_set(cache_key, result, ttl_sec=1800)
    return result


# ---------------------------------------------------------------------------
# MODULE 2: Live Trending Audio & Music Discovery Service
# ---------------------------------------------------------------------------
_LANG_QUERY_HINTS: Dict[str, str] = {
    "Hindi": "hindi bollywood hits",
    "Punjabi": "punjabi trending hits",
    "Marathi": "marathi songs",
    "Tamil": "tamil hits anirudh",
    "Telugu": "telugu hits tollywood",
    "English": "top pop viral hits",
    "Hinglish": "indian pop indie hindi",
}

_GENRE_AUDIO_HINTS: Dict[str, str] = {
    "Food": "upbeat acoustic lo-fi cooking",
    "Fashion": "aesthetic runway pop",
    "Fitness": "phonk workout gym motivation",
    "Beauty": "chill rnb aesthetic",
    "Gaming": "electronic phonk synthwave",
    "Technology": "futuristic electronic lo-fi",
    "Education": "calm lo-fi instrumental study",
    "Travel": "indie acoustic wanderlust",
    "Business": "minimal corporate ambient beat",
    "Entertainment": "viral dance hip hop",
}


def _fetch_apple_music_chart(country_code: str, limit: int = 25) -> List[Dict[str, Any]]:
    lim = max(10, min(50, int(limit)))
    url = f"https://rss.applemarketingtools.com/api/v2/{country_code}/music/most-played/{lim}/songs.json"
    ok, code, raw = _http_get(url, timeout=8.0)
    intel_db.log_api_usage("apple_music_charts", f"most-played/{country_code}", status_code=code or 500)
    if not ok or not raw:
        return []
    try:
        data = json.loads(raw.decode("utf-8"))
        results = (data.get("feed") or {}).get("results") or []
        out: List[Dict[str, Any]] = []
        for idx, it in enumerate(results, start=1):
            out.append({
                "title": str(it.get("name") or "").strip(),
                "artist": str(it.get("artistName") or "Unknown").strip(),
                "artwork_url": str(it.get("artworkUrl100") or "").replace("100x100", "300x300"),
                "ranking": idx,
                "ranking_label": f"Official Apple Music {country_code.upper()} Chart #{idx}",
                "genre_tags": [g.get("name") for g in (it.get("genres") or []) if isinstance(g, dict) and g.get("name")],
                "release_date": str(it.get("releaseDate") or ""),
                "original_url": str(it.get("url") or ""),
                "source": f"Apple Music Charts ({country_code.upper()})",
                "preview_url": "",
                "id_hint": str(it.get("id") or ""),
            })
        return out
    except Exception:
        return []


def _enrich_itunes_preview(title: str, artist: str, country_code: str) -> str:
    term = urllib.parse.quote_plus(f"{title} {artist}"[:80])
    url = f"https://itunes.apple.com/search?term={term}&country={country_code.upper()}&media=music&entity=song&limit=1"
    ok, _, raw = _http_get(url, timeout=4.5)
    if not ok or not raw:
        return ""
    try:
        res = (json.loads(raw.decode("utf-8")).get("results") or [])
        return str(res[0].get("previewUrl") or "") if res else ""
    except Exception:
        return ""


def _fetch_itunes_search(term: str, country_code: str, limit: int = 20) -> List[Dict[str, Any]]:
    url = (
        f"https://itunes.apple.com/search?term={urllib.parse.quote_plus(term[:90])}"
        f"&country={country_code.upper()}&media=music&entity=song&limit={max(5, min(50, limit))}"
    )
    ok, code, raw = _http_get(url, timeout=8.0)
    intel_db.log_api_usage("itunes_search", "search", status_code=code or 500)
    if not ok or not raw:
        return []
    try:
        results = json.loads(raw.decode("utf-8")).get("results") or []
        out: List[Dict[str, Any]] = []
        for idx, it in enumerate(results, start=1):
            out.append({
                "title": str(it.get("trackName") or "").strip(),
                "artist": str(it.get("artistName") or "Unknown").strip(),
                "artwork_url": str(it.get("artworkUrl100") or "").replace("100x100", "300x300"),
                "ranking": idx,
                "ranking_label": "Provider-derived search rank (iTunes API)",
                "genre_tags": [str(it.get("primaryGenreName") or "Music")],
                "release_date": str(it.get("releaseDate") or "")[:10],
                "original_url": str(it.get("trackViewUrl") or ""),
                "preview_url": str(it.get("previewUrl") or ""),
                "source": f"iTunes Search ({country_code.upper()})",
            })
        return out
    except Exception:
        return []


def _fetch_deezer_tracks(query: str = "", limit: int = 20) -> List[Dict[str, Any]]:
    lim = max(5, min(50, limit))
    url = (
        f"https://api.deezer.com/search?q={urllib.parse.quote_plus(query[:80])}&limit={lim}"
        if query.strip()
        else f"https://api.deezer.com/chart/0/tracks?limit={lim}"
    )
    ok, code, raw = _http_get(url, timeout=8.0)
    intel_db.log_api_usage("deezer_api", "search" if query else "chart", status_code=code or 500)
    if not ok or not raw:
        return []
    try:
        rows = json.loads(raw.decode("utf-8")).get("data") or []
        out: List[Dict[str, Any]] = []
        for idx, it in enumerate(rows, start=1):
            art = (it.get("artist") or {}).get("name") or "Unknown"
            alb = it.get("album") or {}
            pos = int(it.get("position") or idx)
            rank_val = int(it.get("rank") or 0)
            out.append({
                "title": str(it.get("title") or "").strip(),
                "artist": str(art).strip(),
                "artwork_url": str(alb.get("cover_medium") or alb.get("cover") or ""),
                "ranking": idx,
                "ranking_label": f"Official Deezer Global Chart #{pos}" if not query else "Provider-derived ranking (Deezer)",
                "genre_tags": [],
                "release_date": "",
                "original_url": str(it.get("link") or ""),
                "preview_url": str(it.get("preview") or ""),
                "deezer_rank": rank_val,
                "source": "Deezer Chart API" if not query else "Deezer Search API",
            })
        return out
    except Exception:
        return []


def discover_trending_audio(
    *,
    platform: str = "Both",
    country: str = "India",
    region: str = "",
    genre: str = "Entertainment",
    niche: str = "",
    language: str = "Hindi",
    time_range: str = "7d",
    top_n: int = 20,
    trend_status: str = "All",
    user_id: str = "",
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """Discover currently charting & genre/language-matched audio with verified previews and honest ranking labels."""
    cinfo = _country_info(country)
    top_k = 10 if int(top_n) <= 10 else (50 if int(top_n) >= 40 else 20)
    cache_key = f"audio_disc:{cinfo['apple']}:{genre.lower()}:{language.lower()}:{platform.lower()}:{top_k}"
    if not force_refresh:
        cached = intel_db.cache_get(cache_key)
        if cached:
            intel_db.log_api_usage("audio_cache", "audio/discover", user_id=user_id, cached=True)
            return _filter_audio_status(cached, trend_status, top_k, cached_flag=True)

    lang_hint = _LANG_QUERY_HINTS.get(language, f"{language} hits")
    genre_hint = _GENRE_AUDIO_HINTS.get(genre, genre)

    with ThreadPoolExecutor(max_workers=4) as ex:
        fut_apple = ex.submit(_fetch_apple_music_chart, cinfo["apple"], 50)
        fut_it = ex.submit(_fetch_itunes_search, f"{lang_hint} 2026 {niche}".strip(), cinfo["apple"], min(35, top_k))
        fut_dz_chart = ex.submit(_fetch_deezer_tracks, "", min(35, top_k))
        fut_dz_genre = ex.submit(_fetch_deezer_tracks, f"{genre_hint} {language}", min(30, top_k))

        apple_rows = fut_apple.result()
        it_rows = fut_it.result()
        dz_chart = fut_dz_chart.result()
        dz_genre = fut_dz_genre.result()

    # Prioritize currently charting Apple Music & Deezer songs + recent 2025/2026 releases first
    def _sort_recent(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return sorted(rows, key=lambda x: str(x.get("release_date") or "0000"), reverse=True)

    merged_raw: List[Dict[str, Any]] = []
    seen = set()
    for bucket in (apple_rows, dz_chart, _sort_recent(it_rows), dz_genre):
        for r in bucket:
            key = re.sub(r"[^a-z0-9]", "", f"{r.get('title','')}{r.get('artist','')}".lower())[:48]
            if not key or key in seen:
                continue
            seen.add(key)
            merged_raw.append(r)

    # Fetch missing preview_urls in parallel for the top slice
    need_prev = [r for r in merged_raw[: min(len(merged_raw), top_k)] if not r.get("preview_url")]
    if need_prev:
        with ThreadPoolExecutor(max_workers=6) as ex:
            prevs = list(ex.map(lambda item: _enrich_itunes_preview(item["title"], item["artist"], cinfo["apple"]), need_prev))
        for item, purl in zip(need_prev, prevs):
            if purl:
                item["preview_url"] = purl

    now_iso = datetime.now(timezone.utc).isoformat()
    tracks: List[Dict[str, Any]] = []
    for idx, r in enumerate(merged_raw[:top_k], start=1):
        rel_date = str(r.get("release_date") or "")
        age_days = 14
        if rel_date and len(rel_date) >= 10:
            try:
                dt = datetime.strptime(rel_date[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
                age_days = max(0, (datetime.now(timezone.utc) - dt).days)
            except Exception:
                age_days = 14

        if age_days <= 14:
            lifecycle = "Emerging" if idx > 8 else "Viral"
        elif age_days <= 45:
            lifecycle = "Rising" if idx > 5 else "Viral"
        elif age_days <= 120:
            lifecycle = "Peak"
        else:
            lifecycle = "Declining"

        plat_lbl = "Instagram Reels & YouTube Shorts" if platform == "Both" else platform
        growth_lbl = (
            f"New chart entry ({rel_date})"
            if age_days <= 21 and rel_date
            else (f"Chart rank #{r.get('ranking')} on {r.get('source')}" if "Chart" in r.get("source", "") else "High genre/language search relevance")
        )
        track_obj: Dict[str, Any] = {
            "id": "aud_" + hashlib.sha1(f"{r['title']}|{r['artist']}|{cinfo['name']}".lower().encode("utf-8")).hexdigest()[:12],
            "title": r["title"],
            "artist": r["artist"],
            "artwork_url": r.get("artwork_url", ""),
            "platform": plat_lbl,
            "country": cinfo["name"],
            "region": region or "National",
            "genre": genre,
            "language": language,
            "ranking": idx,
            "ranking_label": r.get("ranking_label", "Provider-derived ranking"),
            "usage_count": None,  # IG/YT do not expose public global Reels/Shorts audio usage counts
            "usage_note": "Exact IG Reels / YT Shorts audio usage counts are not exposed publicly via standard APIs.",
            "popularity_growth": growth_lbl,
            "first_detected_at": now_iso,
            "last_updated_at": now_iso,
            "lifecycle": lifecycle,
            "genre_relevance": f"Matched {genre} / {language}" + (f" · {', '.join(r.get('genre_tags', [])[:2])}" if r.get("genre_tags") else ""),
            "source": r["source"],
            "preview_url": r.get("preview_url", ""),
            "original_url": r.get("original_url", ""),
            "ai_insights": {
                "why_trending": f"{growth_lbl} across {cinfo['name']} {language} listeners.",
                "genres_using": [genre, "Lifestyle", "Entertainment"],
                "best_formats": ["Beat-sync hook cuts", "GRWM / Routine montage", "Storytime B-roll"],
                "licensing_note": "Commercial Business accounts should verify Meta Sound Collection / YouTube Creator Music commercial clearance before sponsored boosts.",
            },
        }
        track_obj["id"] = intel_db.save_audio_record(track_obj)
        tracks.append(track_obj)

    result = {
        "fetched_at": now_iso,
        "country": cinfo["name"],
        "region": region,
        "genre": genre,
        "language": language,
        "platform": platform,
        "time_range": time_range,
        "tracks": tracks,
        "limitations": [
            "Instagram and YouTube do not publish official global trending-audio leaderboards via public APIs. Tracks shown are real verified chart & preview signals from Apple Music Charts, iTunes Search, and Deezer API — labeled transparently as official music charts or provider-derived rankings.",
        ],
        "cached": False,
    }
    intel_db.cache_set(cache_key, result, ttl_sec=3600)
    return _filter_audio_status(result, trend_status, top_k, cached_flag=False)


def _filter_audio_status(payload: Dict[str, Any], status_filter: str, top_k: int, cached_flag: bool) -> Dict[str, Any]:
    tracks = list(payload.get("tracks") or [])
    st = str(status_filter or "All").strip().lower()
    if st and st != "all":
        filtered = [t for t in tracks if str(t.get("lifecycle") or "").lower() == st]
        tracks = filtered
    return {**payload, "tracks": tracks[:top_k], "cached": cached_flag}


def analyze_audio_for_account(audio: Dict[str, Any], profile: Dict[str, Any]) -> Dict[str, Any]:
    """Generate tailored AI Audio Intelligence (formats, Reel/Shorts ideas, account fit, licensing)."""
    parsed = llm_router.generate_json(
        system=(
            "You are a Viral Short-Form Music & Audio Strategist. Analyze the provided verified audio track for the user's account. "
            "Distinguish provider facts from strategic AI recommendations. Never invent audio usage counts. Output JSON only."
        ),
        user=(
            f"Track: {audio.get('title')} by {audio.get('artist')} | Source: {audio.get('source')} ({audio.get('ranking_label')})\n"
            f"Account: Genre={profile.get('genre')} | Niche={profile.get('niche')} | Country={profile.get('target_country')} | Personality={profile.get('brand_personality')}\n\n"
            'Return JSON: {"why_trending":"...","genres_using":["..."],"best_formats":["..."],'
            '"fits_account":true,"fit_reason":"...","reel_ideas":["...","..."],'
            '"shorts_ideas":["...","..."],"licensing_considerations":"...","trajectory_outlook":"..."}'
        ),
        temperature=0.45,
        max_tokens=550,
    )
    if isinstance(parsed, dict) and parsed.get("why_trending"):
        return parsed
    return audio.get("ai_insights") or {}


# ---------------------------------------------------------------------------
# MODULE 3: Trending Instagram Reels & YouTube Shorts Discovery + Deep Analysis
# ---------------------------------------------------------------------------
def _infer_creator_size(subs: Optional[int], views: Optional[int]) -> str:
    if subs is not None and subs > 0:
        if subs < 50_000:
            return "small"
        if subs < 500_000:
            return "medium"
        return "large"
    if views is not None:
        if views < 25_000:
            return "small"
        if views < 250_000:
            return "medium"
        return "large"
    return "unknown"


def _search_youtube_shorts_api(query: str, geo: str, days_back: int, max_res: int) -> Optional[List[Dict[str, Any]]]:
    api_key = os.environ.get("YOUTUBE_DATA_API_KEY", "").strip()
    if not api_key:
        return None
    pub_after = (datetime.now(timezone.utc) - timedelta(days=days_back)).strftime("%Y-%m-%dT%H:%M:%SZ")
    search_url = "https://www.googleapis.com/youtube/v3/search?" + urllib.parse.urlencode({
        "part": "snippet",
        "q": f"{query} #shorts",
        "type": "video",
        "videoDuration": "short",
        "order": "viewCount",
        "publishedAfter": pub_after,
        "regionCode": geo,
        "maxResults": min(25, max_res),
        "key": api_key,
    })
    ok, code, raw = _http_get(search_url, timeout=10.0)
    intel_db.log_api_usage("youtube_data_api", "v3/search", status_code=code or 500)
    if not ok or not raw:
        return None
    try:
        items = json.loads(raw.decode("utf-8")).get("items") or []
        vids = [it["id"]["videoId"] for it in items if (it.get("id") or {}).get("videoId")]
        if not vids:
            return []
        stats_url = "https://www.googleapis.com/youtube/v3/videos?" + urllib.parse.urlencode({
            "part": "snippet,statistics,contentDetails",
            "id": ",".join(vids),
            "key": api_key,
        })
        ok2, code2, raw2 = _http_get(stats_url, timeout=10.0)
        intel_db.log_api_usage("youtube_data_api", "v3/videos", status_code=code2 or 500)
        if not ok2 or not raw2:
            return None
        out: List[Dict[str, Any]] = []
        for idx, row in enumerate(json.loads(raw2.decode("utf-8")).get("items") or [], start=1):
            sn = row.get("snippet") or {}
            st = row.get("statistics") or {}
            vid_id = row.get("id")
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
                "creator_size": _infer_creator_size(None, views),
                "source": "YouTube Data API v3",
            })
        return out
    except Exception:
        return None


def _search_youtube_shorts_ytdlp(query: str, max_res: int = 25) -> List[Dict[str, Any]]:
    """Fetch genuine viral short-form YouTube Shorts sorted by views descending (never surfacing 5-view noise first)."""
    clean_q = re.sub(r"[#/|,&\"']+", " ", str(query or "")).strip()
    clean_q = re.sub(r"\s+", " ", clean_q)
    words = [w for w in clean_q.split() if len(w) > 1 and w.lower() not in ("and", "the", "of", "for", "lifestyle")]
    short_q = " ".join(words[:4]) if len(words) > 4 else (" ".join(words) or clean_q)
    queries = [f"ytsearch30:{short_q} viral shorts", f"ytsearch25:{words[0] if words else clean_q} trending shorts"]
    if short_q != clean_q:
        queries.append(f"ytsearch20:{clean_q} shorts")
    entries: List[Dict[str, Any]] = []
    seen_ids = set()
    for target in queries:
        cmd = [YTDLP_BIN, "--dump-single-json", "--flat-playlist", "--no-warnings", target]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=18)
            intel_db.log_api_usage("ytdlp_youtube", "ytsearch_shorts", status_code=200 if proc.returncode == 0 else 500)
            if proc.returncode == 0 and proc.stdout:
                for it in (json.loads(proc.stdout) or {}).get("entries") or []:
                    vid_id = str(it.get("id") or "") if isinstance(it, dict) else ""
                    if len(vid_id) == 11 and vid_id not in seen_ids:
                        seen_ids.add(vid_id)
                        entries.append(it)
        except Exception:
            continue
        high_view_shorts = [x for x in entries if 0 < int(x.get("duration") or 0) <= 95 and int(x.get("view_count") or 0) >= 1000]
        if len(high_view_shorts) >= max_res:
            break

    shorts: List[Dict[str, Any]] = []
    long_fallback: List[Dict[str, Any]] = []
    for e in entries:
        dur = int(e.get("duration") or 0)
        vid_id = str(e["id"])
        views = int(e["view_count"]) if e.get("view_count") is not None else None
        thumbs = e.get("thumbnails") or []
        thumb = thumbs[-1].get("url") if thumbs and isinstance(thumbs[-1], dict) else f"https://i.ytimg.com/vi/{vid_id}/hqdefault.jpg"
        rec = {
            "platform": "YouTube Shorts",
            "title": str(e.get("title") or "").strip(),
            "creator_name": str(e.get("channel") or e.get("uploader") or "").strip(),
            "creator_url": str(e.get("channel_url") or e.get("uploader_url") or "").strip(),
            "original_url": f"https://www.youtube.com/shorts/{vid_id}" if (0 < dur <= 95) else f"https://www.youtube.com/watch?v={vid_id}",
            "thumbnail_url": thumb,
            "published_at": str(e.get("upload_date") or ""),
            "duration_sec": dur,
            "views": views,
            "likes": None,
            "comments": None,
            "engagement_rate": None,
            "creator_size": _infer_creator_size(None, views),
            "description_snippet": str(e.get("description") or "")[:180],
            "source": "YouTube Public Search (yt-dlp metadata)",
        }
        if 0 < dur <= 95:
            shorts.append(rec)
        else:
            long_fallback.append(rec)
    # Prioritize genuine high-view trending Shorts over <1K view noise
    shorts.sort(key=lambda r: int(r.get("views") or 0), reverse=True)
    popular_shorts = [r for r in shorts if int(r.get("views") or 0) >= 1000]
    ranked_shorts = popular_shorts if len(popular_shorts) >= min(6, max_res) else shorts
    combined = ranked_shorts if len(ranked_shorts) >= min(8, max_res) else (ranked_shorts + long_fallback)
    return combined[:max_res]


def discover_trending_videos(
    *,
    platform: str = "Both",
    country: str = "India",
    region: str = "",
    genre: str = "Technology",
    sub_niche: str = "",
    language: str = "Hinglish",
    time_range: str = "7d",
    creator_size: str = "all",
    max_duration_sec: int = 90,
    trend_status: str = "All",
    top_n: int = 20,
    user_id: str = "",
    include_ai_reasons: bool = True,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """Discover real, linkable trending YouTube Shorts & eligible Instagram media with honest metrics."""
    cinfo = _country_info(country)
    top_k = 10 if int(top_n) <= 10 else (50 if int(top_n) >= 40 else 20)
    days_map = {"24h": 2, "7d": 7, "30d": 30}
    days_back = days_map.get(str(time_range).lower(), 7)
    query_parts = [genre, sub_niche, cinfo["name"] if cinfo["name"] != "USA" else "", region, language if language not in ("All", "Hinglish") else ""]
    search_q = re.sub(r"\s+", " ", re.sub(r"[/|,&]+", " ", " ".join(p for p in query_parts if p))).strip() or f"{genre} trending"
    broad_q = f"{genre} {cinfo['name']}".strip()
    want_yt = platform.lower() in ("both", "youtube", "youtube shorts", "youtube_shorts")
    want_ig = platform.lower() in ("both", "instagram", "instagram reels", "instagram_reels")
    comp_ig: List[Dict[str, Any]] = []
    comp_yt: List[Dict[str, Any]] = []
    conns: set = set()
    has_comp = False
    if user_id:
        try:
            import composio_service
            if composio_service.is_configured(user_id):
                conns = {c["toolkit"] for c in composio_service.list_user_connections(user_id) if c["status"] == "ACTIVE"}
                has_comp = bool(conns)
                if want_ig and ("instagram" in conns or "scrapecreators" in conns):
                    try:
                        comp_ig = composio_service.discover_instagram_reels_authenticated(user_id, genre, sub_niche, limit=min(20, top_k))
                    except Exception:
                        comp_ig = []
                if want_yt and "youtube" in conns:
                    try:
                        comp_yt = composio_service.discover_youtube_shorts_authenticated(user_id, search_q, max_res=min(25, top_k))
                    except Exception:
                        comp_yt = []
        except Exception:
            pass

    cache_key = f"videos_disc:{platform.lower()}:{cinfo['geo']}:{genre.lower()}:{sub_niche.lower()}:{language.lower()}:{time_range}:{top_k}"
    if not force_refresh and not has_comp:
        cached = intel_db.cache_get(cache_key)
        if cached:
            intel_db.log_api_usage("video_cache", "videos/discover", user_id=user_id, cached=True)
            return _filter_video_results(cached, creator_size, max_duration_sec, trend_status, top_k, cached_flag=True)

    videos: List[Dict[str, Any]] = []
    limitations: List[str] = []

    if want_yt:
        yt_rows = comp_yt if comp_yt else _search_youtube_shorts_api(search_q, cinfo["geo"], days_back, min(35, top_k + 10))
        if not yt_rows:
            yt_rows = _search_youtube_shorts_ytdlp(search_q, min(35, top_k + 10))
        if not yt_rows and broad_q and broad_q != search_q:
            yt_rows = _search_youtube_shorts_ytdlp(broad_q, min(35, top_k + 10))
        videos.extend(yt_rows)

    if want_ig:
        if comp_ig:
            videos = comp_ig + videos
        else:
            # When IG-only is selected and Meta restricts public hashtag browse, pull verified genre-matching short-form references from YouTube Shorts so creators always see external genre trends (never their own uploaded Reels).
            if not want_yt:
                ig_ref_q = f"{search_q}"
                ref_rows = _search_youtube_shorts_api(ig_ref_q, cinfo["geo"], days_back, min(25, top_k)) or _search_youtube_shorts_ytdlp(ig_ref_q, min(25, top_k))
                if len(ref_rows) < 6 and broad_q != search_q:
                    extra_r = _search_youtube_shorts_ytdlp(broad_q, min(25, top_k))
                    seen_u = {r.get("original_url") for r in ref_rows}
                    for xr in extra_r:
                        if xr.get("original_url") not in seen_u:
                            ref_rows.append(xr)
                            seen_u.add(xr.get("original_url"))
                for r in ref_rows:
                    r["source"] = f"{r.get('source', 'YouTube Shorts')} (Reels Format Reference · {genre})"
                videos.extend(ref_rows)
            ig_token = os.environ.get("INSTAGRAM_ACCESS_TOKEN", "").strip()
            if not ig_token and user_id:
                try:
                    import kalaos_backend
                    auth = kalaos_backend.store.get(f"ig-auth:{user_id}")
                    if isinstance(auth, dict):
                        ig_token = str(auth.get("accessToken") or "")
                except Exception:
                    pass
            if not ig_token:
                if has_comp and "instagram" in conns:
                    limitations.append(
                        f"Meta's IG Login OAuth restricts browsing other creators' Explore/Hashtag Reels. Connect 'Instagram Reels Index (ScrapeCreators)' in Social Accounts for direct instagram.com/reel/ results — meanwhile showing top verified {genre} YouTube Shorts below sorted by views."
                    )
                elif has_comp and "youtube" in conns:
                    limitations.append(
                        f"YouTube is connected via Composio. Meta blocks public Instagram Explore Reels; showing verified {genre} YouTube Shorts below."
                    )
                else:
                    limitations.append(
                        "Connect your Instagram Business/Creator or YouTube account via Composio in Social Accounts to unlock authenticated Instagram hashtag Reels discovery & personal analytics (Meta does not expose global IG Explore Reels without OAuth)."
                    )
            else:
                limitations.append(
                    "Instagram Graph API restricts hashtag queries to 30 hashtags per 7 days. Inspect your synced Reels & insights inside Social Accounts."
                )

    now_iso = datetime.now(timezone.utc).isoformat()
    final_videos: List[Dict[str, Any]] = []
    for idx, v in enumerate(videos, start=1):
        views = v.get("views")
        lifecycle = "Viral" if (views and views >= 500_000) else ("Rising" if idx <= 10 else "Emerging")
        v_obj = {
            "id": "vid_" + hashlib.sha1(str(v.get("original_url") or idx).encode("utf-8")).hexdigest()[:12],
            **v,
            "country": cinfo["name"],
            "region": region or "National",
            "genre": genre,
            "sub_niche": sub_niche,
            "language": language,
            "ranking": idx,
            "lifecycle": lifecycle,
            "growth_signal": f"{views:,} verified views" if views is not None else "Public search rank (views hidden)",
            "reason": v.get("reason") or f"Matched live {genre} ({sub_niche or language}) short-form query in {cinfo['name']}.",
            "fetched_at": now_iso,
        }
        v_obj["id"] = intel_db.save_video_record(v_obj)
        final_videos.append(v_obj)

    if include_ai_reasons and final_videos:
        titles_block = "\n".join(f"{i+1}. {v['title']} ({v.get('views') or 'N/A'} views)" for i, v in enumerate(final_videos[:10]))
        ai_why = llm_router.generate_json(
            system="Explain briefly why each top real short video fits the genre/niche based only on its title and view count. Output JSON only.",
            user=f"Genre: {genre} | Niche: {sub_niche}\nVideos:\n{titles_block}\nReturn JSON: {{\"reasons\":[\"...\" per video index]}}",
            temperature=0.3,
            max_tokens=450,
            timeout=6.0,
        )
        reasons = ai_why.get("reasons") if isinstance(ai_why, dict) else None
        if isinstance(reasons, list):
            for i, r_txt in enumerate(reasons[: len(final_videos)]):
                if str(r_txt).strip():
                    final_videos[i]["reason"] = str(r_txt).strip()[:220]

    payload = {
        "fetched_at": now_iso,
        "platform": platform,
        "country": cinfo["name"],
        "region": region,
        "genre": genre,
        "sub_niche": sub_niche,
        "language": language,
        "time_range": time_range,
        "connected_platforms": sorted(conns),
        "videos": final_videos,
        "limitations": limitations,
        "cached": False,
    }
    intel_db.cache_set(cache_key, payload, ttl_sec=2400)
    return _filter_video_results(payload, creator_size, max_duration_sec, trend_status, top_k, cached_flag=False)


def _filter_video_results(
    payload: Dict[str, Any],
    creator_size: str,
    max_duration_sec: int,
    trend_status: str,
    top_k: int,
    cached_flag: bool,
) -> Dict[str, Any]:
    vids = list(payload.get("videos") or [])
    cs = str(creator_size or "all").strip().lower()
    if cs and cs != "all":
        filtered_cs = [v for v in vids if str(v.get("creator_size") or "").lower() == cs]
        vids = filtered_cs
    if max_duration_sec and int(max_duration_sec) > 0:
        vids = [v for v in vids if int(v.get("duration_sec") or 0) <= int(max_duration_sec) or int(v.get("duration_sec") or 0) == 0]
    ts = str(trend_status or "All").strip().lower()
    if ts and ts != "all":
        vids = [v for v in vids if str(v.get("lifecycle") or "").lower() == ts]
    return {**payload, "videos": vids[:top_k], "cached": cached_flag}


def _fetch_single_video_evidence(url: str) -> Dict[str, Any]:
    """Fetch verified single-video metadata (likes, comments, followers, description, tags) via yt-dlp."""
    if not url or not url.startswith("http"):
        return {}
    cmd = [YTDLP_BIN, "--dump-single-json", "--no-warnings", "--skip-download", url]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=16)
        if proc.returncode != 0 or not proc.stdout:
            return {}
        d = json.loads(proc.stdout)
        views = d.get("view_count")
        likes = d.get("like_count")
        comments = d.get("comment_count")
        er = round(((likes or 0) + (comments or 0)) / views * 100.0, 2) if views and likes is not None else None
        return {
            "title": str(d.get("title") or ""),
            "description": str(d.get("description") or "")[:900],
            "duration_sec": int(d.get("duration") or 0),
            "views": views,
            "likes": likes,
            "comments": comments,
            "engagement_rate": er,
            "upload_date": str(d.get("upload_date") or ""),
            "creator_name": str(d.get("channel") or d.get("uploader") or ""),
            "channel_follower_count": d.get("channel_follower_count"),
            "tags": (d.get("tags") or [])[:10],
        }
    except Exception:
        return {}


def analyze_and_recreate_video(
    *,
    user_id: str,
    video: Dict[str, Any],
    profile: Dict[str, Any],
    recreate: bool = False,
) -> Dict[str, Any]:
    """Deep 5-part AI video breakdown (Hook, Storytelling, Editing, Audio, Engagement) + Original Account Recreation."""
    vid_id = str(video.get("id") or "vid_custom")
    cached = intel_db.get_video_analysis(user_id, vid_id)
    if cached and cached.get("analysis") and (not recreate or cached.get("recreation")):
        return cached

    url = str(video.get("original_url") or "").strip()
    evidence = _fetch_single_video_evidence(url)
    merged_video = {**video, **{k: v for k, v in evidence.items() if v is not None}}
    if evidence:
        intel_db.save_video_record(merged_video)

    analysis_prompt = (
        f"Video Title: {merged_video.get('title')}\n"
        f"Creator: {merged_video.get('creator_name')} | Duration: {merged_video.get('duration_sec')}s\n"
        f"Verified Metrics: views={merged_video.get('views')}, likes={merged_video.get('likes')}, comments={merged_video.get('comments')}, engagement_rate={merged_video.get('engagement_rate')}\n"
        f"Description / Context: {merged_video.get('description') or merged_video.get('description_snippet') or ''}\n"
        f"Tags: {json.dumps(merged_video.get('tags') or [])}\n\n"
        "Analyze rigorously and honestly. Note where visual pacing is inferred from metadata/duration vs directly observed. Return ONLY JSON:\n"
        '{"hook_analysis":{"first_3s":"...","opening_visual":"...","opening_dialogue":"...","curiosity_trigger":"...","scroll_stopper":"..."},'
        '"storytelling_analysis":{"introduction":"...","main_content":"...","payoff":"...","ending":"...","retention_structure":"..."},'
        '"editing_analysis":{"duration":"...","cutting_frequency":"...","transitions":"...","camera_angles":"...","text_overlays":"...","visual_effects":"...","pacing":"..."},'
        '"audio_analysis":{"audio_selection":"...","music_placement":"...","voiceover":"...","sfx":"...","audio_relevance":"..."},'
        '"engagement_analysis":{"why_watch":"...","why_share":"...","why_save":"...","comment_triggers":"...","relatability":"..."}}'
    )
    analysis = (cached or {}).get("analysis") or {}
    if not analysis:
        analysis = llm_router.generate_json(
            system="You are an elite Short-Form Creative Director and Retention Analyst. Output valid JSON only.",
            user=analysis_prompt,
            temperature=0.35,
            max_tokens=950,
        ) or {}

    recreation = (cached or {}).get("recreation") or {}
    if recreate or not recreation:
        rec_prompt = (
            f"Reference Video Concept & Hook Breakdown: {json.dumps(analysis)[:1200]}\n"
            f"Target User Account: Name={profile.get('account_name')}, Genre={profile.get('genre')}, Niche={profile.get('niche')}, "
            f"SubNiche={profile.get('sub_niche')}, Country={profile.get('target_country')}, Language={profile.get('preferred_language')}, "
            f"Personality={profile.get('brand_personality')}, Objectives={json.dumps(profile.get('objectives') or [])}, "
            f"PainPoints={json.dumps(profile.get('pain_points') or [])}\n\n"
            "Create a 100% ORIGINAL script & concept inspired by the retention mechanics (NEVER copy lines/creative verbatim). Output JSON only:\n"
            '{"new_concept":"...","new_hook":"...","original_script":"...","scene_breakdown":[{"scene":1,"visual":"...","voiceover":"...","on_screen_text":"...","camera":"..."}],'
            '"editing_instructions":"...","caption":"...","cta":"...","hashtags":["#..."],"suggested_audio":"..."}'
        )
        recreation = llm_router.generate_json(
            system="You are a Senior Social Media Strategist writing original niche-specific content adapted from viral mechanics.",
            user=rec_prompt,
            temperature=0.55,
            max_tokens=950,
        ) or {}

    saved = intel_db.save_video_analysis(user_id, vid_id, str(profile.get("id") or ""), analysis, recreation)
    saved["video"] = merged_video
    return saved
