"""Live Web, News & Visual Entity Reference Analyzer for BrandPilot AI.

Analyzes a user's topic or full script before storyboard/video generation,
extracts core subjects & named entities, and fetches up-to-date 2026 facts,
Google News RSS headlines, Wikipedia summaries, and Wikimedia Commons reference images.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional

import llm_router

_UA = "BrandPilotAI/2.0 (https://brandpilot-ai-gamma.vercel.app)"


def _http_get_bytes(url: str, timeout: float = 6.0) -> Optional[bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except Exception:
        return None


def _heuristic_extract_terms(text: str) -> Dict[str, List[str]]:
    """Fast regex fallback to extract named entities and core search queries from a script/topic."""
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return {"queries": ["creator studio trends"], "entities": []}

    # Detect capitalized phrases / brands / versions (e.g. "iPhone 17", "OpenAI", "Claude Sonnet", "D2C")
    raw_caps = re.findall(r"\b(?:[A-Z][a-zA-Z0-9.+_-]{1,24}(?:\s+[A-Z0-9][a-zA-Z0-9.+_-]{0,18}){0,2})\b", clean)
    stop_caps = {"The", "This", "That", "And", "For", "With", "You", "Your", "Are", "How", "Why", "What", "When", "Bhai", "Aaj", "Bas", "Agar", "Lekin"}
    entities: List[str] = []
    for item in raw_caps:
        tok = item.strip()
        if tok in stop_caps or len(tok) < 3:
            continue
        if tok.lower() not in [e.lower() for e in entities]:
            entities.append(tok)
        if len(entities) >= 5:
            break

    words = [
        w for w in re.findall(r"[A-Za-z0-9]{3,}", clean)
        if w.lower() not in {"the", "and", "for", "with", "that", "this", "hai", "hain", "karo", "kya", "mein", "aur", "aaj", "bhai", "wale", "kaise", "video", "reel", "reels"}
    ]
    q_main = " ".join(words[:6]) if words else clean[:60]
    queries = [q_main]
    if entities:
        queries.append(" ".join(entities[:3]))
    return {"queries": queries[:2], "entities": entities}


def analyze_script_concepts(topic_or_script: str, audience: str = "") -> Dict[str, List[str]]:
    """Analyze the entire topic/script to pull core search queries and concrete visual entities."""
    clean = re.sub(r"\s+", " ", str(topic_or_script or "")).strip()
    if not clean:
        return {"queries": [], "entities": []}

    parsed = llm_router.generate_json(
        system="Extract search queries for latest facts/news and concrete visual entities from a video topic or script. Output ONLY JSON.",
        user=(
            f"Text: {clean[:1800]}\nAudience: {audience[:120]}\n"
            'Return JSON: {"queries": ["2 concise English news/fact search queries with year 2026 if relevant"], '
            '"entities": ["up to 5 real brands, people, products, places, or visual objects mentioned or implied"]}'
        ),
        temperature=0.2,
        max_tokens=240,
        timeout=5.5,
    )
    if isinstance(parsed, dict):
        qs = [str(q).strip() for q in (parsed.get("queries") or []) if str(q).strip()][:3]
        ents = [str(e).strip() for e in (parsed.get("entities") or []) if str(e).strip()][:6]
        if qs or ents:
            return {"queries": qs or [clean[:60]], "entities": ents}
    return _heuristic_extract_terms(clean)


def fetch_google_news_rss(query: str, limit: int = 4) -> List[Dict[str, str]]:
    """Fetch latest Google News RSS headlines & dates for live script grounding."""
    if not query:
        return []
    q_enc = urllib.parse.quote_plus(query[:120])
    url = f"https://news.google.com/rss/search?q={q_enc}&hl=en-IN&gl=IN&ceid=IN:en"
    raw = _http_get_bytes(url, timeout=5.0)
    if not raw:
        return []
    out: List[Dict[str, str]] = []
    try:
        root = ET.fromstring(raw)
        for item in root.findall(".//item")[:limit]:
            title = (item.findtext("title") or "").strip()
            pub = (item.findtext("pubDate") or "").strip()[:16]
            src_el = item.find("source")
            source = (src_el.text or "").strip() if src_el is not None else ""
            if title:
                out.append({"title": title, "published": pub, "source": source})
    except Exception:
        pass
    return out


def fetch_wikipedia_context(entity: str) -> Optional[Dict[str, str]]:
    """Search Wikipedia for an entity and return a concise factual summary + hero image URL if present."""
    if not entity or len(entity) < 2:
        return None
    q_enc = urllib.parse.quote_plus(entity[:80])
    search_url = f"https://en.wikipedia.org/w/api.php?action=opensearch&search={q_enc}&limit=1&namespace=0&format=json"
    raw = _http_get_bytes(search_url, timeout=4.5)
    if not raw:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
        titles = data[1] if isinstance(data, list) and len(data) > 1 else []
        if not titles:
            return None
        title = str(titles[0]).strip()
        slug = urllib.parse.quote(title.replace(" ", "_"))
        sum_raw = _http_get_bytes(f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}", timeout=4.5)
        if not sum_raw:
            return None
        sjson = json.loads(sum_raw.decode("utf-8"))
        extract = str(sjson.get("extract") or "").strip()
        thumb = ((sjson.get("originalimage") or {}).get("source") or (sjson.get("thumbnail") or {}).get("source") or "").strip()
        if not extract and not thumb:
            return None
        return {
            "entity": entity,
            "title": title,
            "summary": extract[:260],
            "image_url": thumb,
        }
    except Exception:
        return None


def search_wikimedia_images(query: str, limit: int = 4) -> List[Dict[str, Any]]:
    """Fetch real CC/public-domain reference images from Wikimedia Commons matching a script entity or scene."""
    if not query:
        return []
    q_enc = urllib.parse.quote_plus(query[:100])
    url = (
        f"https://commons.wikimedia.org/w/api.php?action=query&generator=search"
        f"&gsrsearch={q_enc}&gsrnamespace=6&gsrlimit={limit}"
        f"&prop=imageinfo&iiprop=url|mime|dimensions&format=json"
    )
    raw = _http_get_bytes(url, timeout=5.0)
    if not raw:
        return []
    items: List[Dict[str, Any]] = []
    try:
        pages = json.loads(raw.decode("utf-8")).get("query", {}).get("pages", {})
        for p in pages.values():
            info = (p.get("imageinfo") or [{}])[0]
            mime = str(info.get("mime") or "").lower()
            img_url = str(info.get("url") or "").strip()
            w = int(info.get("width") or 0)
            h = int(info.get("height") or 0)
            if not img_url or not any(m in mime for m in ("jpeg", "jpg", "png", "webp")):
                continue
            if w < 420 or h < 320:
                continue
            items.append({
                "title": str(p.get("title") or "").replace("File:", ""),
                "url": img_url,
                "width": w,
                "height": h,
                "source": "wikimedia_commons",
            })
    except Exception:
        pass
    return items


def fetch_latest_script_references(topic_or_script: str, audience: str = "") -> Dict[str, Any]:
    """
    Analyze full script/topic and pull live 2026 web references (Google News RSS + Wikipedia + Wikimedia photos)
    to ground both script copy and per-scene B-roll / AI visuals / characters.
    """
    concepts = analyze_script_concepts(topic_or_script, audience=audience)
    queries = concepts.get("queries") or []
    entities = concepts.get("entities") or []

    news_items: List[Dict[str, str]] = []
    wiki_facts: List[Dict[str, str]] = []
    ref_images: List[Dict[str, Any]] = []

    with ThreadPoolExecutor(max_workers=5) as ex:
        news_futs = [ex.submit(fetch_google_news_rss, q, 3) for q in queries[:2]]
        wiki_futs = [ex.submit(fetch_wikipedia_context, ent) for ent in entities[:3]]
        img_q = " ".join(entities[:2]) if entities else (queries[0] if queries else "")
        wm_fut = ex.submit(search_wikimedia_images, img_q, 4) if img_q else None

        for nf in news_futs:
            try:
                news_items.extend(nf.result(timeout=6.0) or [])
            except Exception:
                pass
        for wf in wiki_futs:
            try:
                res = wf.result(timeout=6.0)
                if res:
                    wiki_facts.append(res)
                    if res.get("image_url"):
                        ref_images.append({
                            "entity": res["entity"],
                            "title": res["title"],
                            "url": res["image_url"],
                            "source": "wikipedia",
                        })
            except Exception:
                pass
        if wm_fut is not None:
            try:
                for item in wm_fut.result(timeout=6.0) or []:
                    ref_images.append(item)
            except Exception:
                pass

    # Deduplicate news titles & build concise prompt grounding block
    seen_t = set()
    uniq_news: List[Dict[str, str]] = []
    for n in news_items:
        k = n["title"].lower()
        if k not in seen_t:
            seen_t.add(k)
            uniq_news.append(n)
    uniq_news = uniq_news[:5]

    lines: List[str] = []
    if entities:
        lines.append(f"Detected Entities/Subjects: {', '.join(entities)}")
    if uniq_news:
        lines.append("Latest Live 2026 Web/News Headlines:")
        for n in uniq_news:
            lines.append(f"  - {n['title']} ({n.get('source') or 'News'}, {n.get('published') or 'Recent'})")
    if wiki_facts:
        lines.append("Verified Entity Reference Context:")
        for w in wiki_facts[:3]:
            lines.append(f"  - {w['title']}: {w['summary']}")

    return {
        "analyzed_at": datetime.now(timezone.utc).isoformat(),
        "queries": queries,
        "entities": entities,
        "news_headlines": uniq_news,
        "wiki_facts": wiki_facts,
        "reference_images": ref_images[:8],
        "prompt_context": "\n".join(lines).strip(),
    }
