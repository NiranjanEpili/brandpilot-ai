"""AI-Powered 30-Day Content Calendar Engine, Entry Actions, Exports & Background Trend Scheduler.

Connects Account Profiles, Real-Time Trend Research, Trending Audio Discovery,
and Trending Video Discovery into a strategic, niche-specific, multi-platform 7/15/30/Custom-day calendar.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime, timedelta, timezone
import io
import json
import re
import secrets
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import urllib.parse
import urllib.request

import intel_db
import intel_sources
import llm_router

PILLAR_ROTATION = [
    "Trending",
    "Educational",
    "Entertainment",
    "Brand Building",
    "Community Engagement",
    "Promotional",
    "Conversion",
]

EVERGREEN_PILLAR_ROTATION = [
    "Educational",
    "Authority & Myth-Busting",
    "Community Engagement",
    "Brand Building",
    "Entertainment & Relatable",
    "Case Study / Proof",
    "Conversion",
]

FORMAT_BY_PLATFORM: Dict[str, List[str]] = {
    "Instagram": ["Reels", "Carousels", "Stories", "Static Posts"],
    "YouTube": ["Shorts", "Long-form Video", "Community Post"],
    "Facebook": ["Reels", "Posts", "Stories"],
    "LinkedIn": ["Carousels", "Text Posts", "Video"],
    "TikTok": ["Short Video", "Photo Carousel"],
    "X": ["Thread", "Short Video Post"],
    "Pinterest": ["Idea Pin", "Video Pin"],
}


def _date_list(start_str: str, days_count: int) -> List[Dict[str, Any]]:
    try:
        base = datetime.strptime(start_str[:10], "%Y-%m-%d")
    except Exception:
        base = datetime.now(timezone.utc)
    out: List[Dict[str, Any]] = []
    for i in range(days_count):
        dt = base + timedelta(days=i)
        out.append({
            "day_number": i + 1,
            "publish_date": dt.strftime("%Y-%m-%d"),
            "weekday": dt.strftime("%a"),
        })
    return out


def _posting_time_label(profile: Dict[str, Any], has_ig_analytics: bool) -> str:
    pref = str(profile.get("preferred_time") or "19:00").strip()
    if has_ig_analytics:
        return f"{pref} (Account insights-informed)"
    if "estimate" in pref.lower():
        return pref
    return f"{pref} (Estimated best window — connect account analytics for personalized timing)"


def _build_default_entry(
    slot: Dict[str, Any],
    profile: Dict[str, Any],
    pillar: str,
    platform: str,
    fmt: str,
    trend_item: Optional[Dict[str, Any]],
    audio_item: Optional[Dict[str, Any]],
    posting_label: str,
) -> Dict[str, Any]:
    genre = profile.get("genre") or "Creator"
    niche = profile.get("niche") or genre
    topic = trend_item.get("name") if trend_item else f"{niche} mistake people still make"
    audio_txt = (
        f"{audio_item['title']} — {audio_item['artist']} ({audio_item.get('source', '')})"
        if audio_item
        else "Clean voiceover + subtle lo-fi bed"
    )
    return {
        "day_number": slot["day_number"],
        "publish_date": slot["publish_date"],
        "weekday": slot["weekday"],
        "primary_platform": platform,
        "primary_format": fmt,
        "status": "Planned",
        "locked": False,
        "attached_audio": audio_item or {},
        "attached_video": {},
        "strategy": {
            "day_number": slot["day_number"],
            "publish_date": slot["publish_date"],
            "content_title": f"{pillar}: {str(topic)[:68]}",
            "main_content_concept": f"Break down {topic} specifically for {profile.get('age_group','18-34')} {niche} followers in {profile.get('target_country','India')}.",
            "content_pillar": pillar,
            "strategic_objective": (profile.get("objectives") or ["Increase reach"])[0],
            "target_audience_segment": f"{profile.get('target_country','India')} {profile.get('age_group','18-34')} ({niche})",
            "relevant_trend": trend_item.get("name") if trend_item else f"Evergreen {niche} core problem",
            "reason_for_topic": f"Directly connects live {genre} interest with audience pain point.",
            "trend_source": trend_item.get("source") if trend_item else "Evergreen Niche Intelligence",
            "trend_freshness": trend_item.get("lifecycle") if trend_item else "Evergreen",
            "expected_response": "High saves & comments from target demographic.",
        },
        "platform_adaptations": {
            "Instagram": {"format": "Reels" if fmt == "Shorts" else fmt, "angle": f"Fast {profile.get('preferred_language','Hinglish')} hook + visual proof"},
            "YouTube": {"format": "Shorts" if "Reel" in fmt else fmt, "angle": "Search-friendly title + step-by-step payoff"},
            "Facebook": {"format": "Reels / Native Post", "angle": "Community question in first 2 lines"},
            "LinkedIn": {"format": "Carousel / Insight Post", "angle": "Professional takeaway & framework"},
        },
        "hooks": {
            "primary_hook": f"Stop scrolling if you're in {niche} — here is what actually works right now.",
            "alt_hook_1": f"Nobody talks about this {genre} shift in {profile.get('target_country','India')}...",
            "alt_hook_2": f"3 things I wish I knew before starting {niche}.",
            "visual_opening": "Close-up pattern interrupt + bold 3-word kinetic banner.",
            "first_3_sec_strategy": "Deliver tension + visual contrast before second 2.5.",
            "curiosity_trigger": "Open loop contrasting common myth vs real observation.",
            "retention_strategy": "Numbered payoff every 5 seconds with on-screen b-roll cutaways.",
        },
        "execution": {
            "video": {
                "video_title": f"{str(topic)[:55]} Explained",
                "recommended_duration": "32-45s",
                "opening_hook": f"Wait — most people get {niche} completely wrong.",
                "scene_breakdown": [
                    {"scene": 1, "dialogue_vo": "Open with the surprising hook.", "visual_instruction": "Tight face framing + rapid zoom", "camera_angle": "Eye-level MCU", "editing_note": "Jump cut at 1.8s", "transition": "Whip pan", "on_screen_text": "STOP DOING THIS", "broll_suggestion": f"{niche} mistake shot"},
                    {"scene": 2, "dialogue_vo": "Explain the core insight with proof.", "visual_instruction": "Split-screen comparison / live example", "camera_angle": "Overhead / Screen", "editing_note": "Add whoosh SFX", "transition": "Slide up", "on_screen_text": "THE REAL FIX", "broll_suggestion": f"{genre} workflow demo"},
                    {"scene": 3, "dialogue_vo": "Deliver the payoff and ask for a save/comment.", "visual_instruction": "Checklist card + clear CTA", "camera_angle": "Medium shot", "editing_note": "End card chime", "transition": "Clean cut", "on_screen_text": "SAVE THIS", "broll_suggestion": "Final result reveal"},
                ],
                "bgm_recommendation": audio_txt,
                "ending_payoff": "Clear actionable 1-minute takeaway.",
                "cta": "Comment your biggest struggle below & save this for later.",
            },
            "carousel": {
                "slides": [
                    f"Slide 1: The {niche} Blueprint Most People Miss",
                    "Slide 2: Why conventional advice fails in 2026",
                    "Slide 3: Step 1 — Audit your current setup",
                    "Slide 4: Step 2 — Apply the 80/20 framework",
                    "Slide 5: Real example & benchmark",
                    "Slide 6: Quick checklist to save",
                    "Slide 7: Save + Share this carousel or DM for template!",
                ],
                "visual_design_direction": f"{profile.get('brand_personality','Clean')} editorial layout with high-contrast headline cards.",
            },
            "static_post": {
                "creative_concept": f"High-contrast infographic comparing myth vs truth in {niche}.",
                "headline": f"Stop Guessing in {niche}",
                "supporting_copy": "3 practical rules that compound every week.",
                "visual_direction": "Clean 4:5 card with scannable bullet callouts.",
            },
            "stories": {
                "story_sequence": ["Frame 1: Behind-the-scenes setup", "Frame 2: Poll on biggest challenge", "Frame 3: Link / DM CTA"],
                "interactive_poll_or_question": f"What's harder in {niche} right now? (A) Consistency (B) Strategy",
                "engagement_sticker": "Poll + Question Box",
                "final_cta": "Reply with 'GUIDE' to get today's checklist.",
            },
        },
        "publishing": {
            "caption": f"{topic} — broken down cleanly for {niche} creators & brands in {profile.get('target_country','India')}. Which point surprised you most?",
            "cta": "Save this post and share with one friend who needs this.",
            "hashtags": [f"#{genre.replace(' ', '')}", f"#{niche.replace(' ', '')[:20]}", "#ContentStrategy", "#CreatorGrowth", "#2026Trends"],
            "seo_keywords": [genre.lower(), niche.lower(), f"{niche.lower()} tips 2026"],
            "searchable_phrases": [f"how to grow in {niche.lower()}", f"{genre.lower()} strategy 2026"],
            "suggested_audio": audio_txt,
            "thumbnail_concept": "Expressive reaction + 3-word bold contrast label on clean background.",
            "best_posting_time": posting_label,
            "first_comment": "Drop 'YES' if you want Part 2 with real templates!",
            "repurposing_instructions": "Clip first 20s for YT Shorts & X video; convert key steps into a LinkedIn 5-slide carousel.",
        },
    }


def _plan_master_editorial_arcs(
    slots: List[Dict[str, Any]],
    profile: Dict[str, Any],
    trends: List[Dict[str, Any]],
    ai_synth: Dict[str, Any],
    evergreen_only: bool,
) -> Dict[int, Dict[str, str]]:
    """Stage 1: Plan N distinct, non-repetitive daily angles across weekly arcs in one shot."""
    lang = str(profile.get("preferred_language") or "Hinglish")
    brief_note = str(profile.get("_custom_brief_ctx") or "").strip()
    trends_list = [f"- {t.get('name')} ({t.get('source')})" for t in (trends or [])[:12]]
    prompt = (
        f"Plan a high-performing {len(slots)}-day social media editorial calendar for:\n"
        f"Account: {profile.get('account_name')} | Genre={profile.get('genre')} | Niche={profile.get('niche')} {profile.get('sub_niche')}\n"
        f"Audience: {profile.get('target_country')} {profile.get('region')} | Age={profile.get('age_group')} | Language={lang} | Tone={profile.get('brand_personality')}\n"
        + (f"Creator Audit / Custom Request: {brief_note[:700]}\n" if brief_note else "")
        + f"Trends available ({'IGNORE trends, evergreen only' if evergreen_only else 'blend naturally'}):\n"
        + ("\n".join(trends_list) if trends_list else "- Focus on high-retention evergreen audience problems")
        + f"\nKey Questions/Angles: {json.dumps(ai_synth)[:400]}\n\n"
        f"Rules:\n"
        f"1. Every single day (Day 1 to Day {len(slots)}) MUST have a DIFFERENT, concrete, hyper-specific topic angle (NO repeating formats like '3 tools' twice in the same week).\n"
        f"2. Mix weekly narrative arcs: Week 1 = Scroll-stopping pain/discovery & viral hooks; Week 2 = Deep tactical workflows & teardown; Week 3 = Contrarian opinions, myths & BTS; Week 4 = Proof, case studies & lead conversion.\n"
        f"3. Write every `hook_seed` and `angle` natively in {lang} style (if Hinglish: crisp relatable Roman Hindi+English like real Indian creators, zero textbook corporate English).\n"
        f'Return ONLY JSON: {{"plan":[{{"day":1,"series":"Week 1: Pain/Discovery","angle":"Specific concrete topic","hook_seed":"Punchy 8-12 word hook"}}]}}'
    )
    res = llm_router.generate_json(
        system="You are a Top 1% Viral Creator Strategist. Never output generic filler or duplicate ideas. Output compact JSON only.",
        user=prompt,
        temperature=0.6,
        max_tokens=2400,
        timeout=14.0,
    )
    plan_map: Dict[int, Dict[str, str]] = {}
    if isinstance(res, dict) and isinstance(res.get("plan"), list):
        for item in res["plan"]:
            if isinstance(item, dict) and item.get("day"):
                d_num = int(item["day"])
                plan_map[d_num] = {
                    "series": str(item.get("series") or ""),
                    "angle": str(item.get("angle") or ""),
                    "hook_seed": str(item.get("hook_seed") or ""),
                }
    return plan_map


def _generate_batch_entries(
    slots: List[Dict[str, Any]],
    profile: Dict[str, Any],
    trends: List[Dict[str, Any]],
    audios: List[Dict[str, Any]],
    videos: List[Dict[str, Any]],
    ai_synth: Dict[str, Any],
    evergreen_only: bool,
    has_ig_analytics: bool,
    master_plan: Optional[Dict[int, Dict[str, str]]] = None,
) -> List[Dict[str, Any]]:
    """Generate a strategic batch via structured LLM JSON with master-plan coherence & automatic retry."""
    platforms = profile.get("platforms") or ["Instagram", "YouTube"]
    formats = profile.get("content_formats") or ["Reels", "Shorts", "Carousels"]
    pillar_seq = EVERGREEN_PILLAR_ROTATION if evergreen_only else PILLAR_ROTATION
    posting_label = _posting_time_label(profile, has_ig_analytics)
    lang = str(profile.get("preferred_language") or "Hinglish")
    persona = str(profile.get("brand_personality") or "Relatable")
    m_plan = master_plan or {}

    slot_specs: List[Dict[str, Any]] = []
    for s in slots:
        d = s["day_number"] - 1
        pillar = pillar_seq[d % len(pillar_seq)]
        plat = platforms[d % len(platforms)]
        fmt_choices = FORMAT_BY_PLATFORM.get(plat, formats)
        fmt = fmt_choices[d % len(fmt_choices)]
        tr = trends[d % len(trends)] if (trends and not evergreen_only) else None
        au = audios[d % len(audios)] if audios else None
        vid = videos[d % len(videos)] if videos else None
        arc = m_plan.get(s["day_number"]) or {}
        slot_specs.append({
            **s,
            "pillar": pillar,
            "platform": plat,
            "format": fmt,
            "trend": tr,
            "audio": au,
            "video": vid,
            "arc_angle": arc.get("angle", ""),
            "arc_hook": arc.get("hook_seed", ""),
            "arc_series": arc.get("series", ""),
        })

    trends_ctx = [
        f"Day {x['day_number']} ({x['publish_date']} {x['weekday']}): Arc={x['arc_series'] or x['pillar']} | Primary={x['platform']} {x['format']} | "
        + (f"Assigned Unique Topic='{x['arc_angle']}' | Seed Hook='{x['arc_hook']}' | " if x["arc_angle"] else "")
        + f"Trend='{x['trend']['name'] if x['trend'] else 'Evergreen core pain-point'}' (Source={x['trend']['source'] if x['trend'] else 'Evergreen Niche'}, Freshness={x['trend']['lifecycle'] if x['trend'] else 'Evergreen'}) | "
        + f"Audio='{x['audio']['title'] + ' - ' + x['audio']['artist'] if x['audio'] else 'Original Voiceover'}' | "
        + f"Reference Format='{x['video']['title'] if x['video'] else 'Dynamic POV breakdown'}'"
        for x in slot_specs
    ]

    brief_note = str(profile.get("_custom_brief_ctx") or "").strip()
    lang_rule = (
        "Write ALL content_title, hooks, spoken dialogue (`vo`), captions, carousel_slides & story_question in natural, conversational Roman Hinglish (how top Indian creators actually talk — e.g. 'Bhai yeh 1 workflow...', 'Agar tum bhi...', 'Real talk:'). Keep technical terms in English."
        if lang.lower() == "hinglish"
        else f"Write ALL content_title, hooks, spoken dialogue (`vo`), captions, carousel_slides & story_question natively in {lang} matching a {persona} creator voice."
    )
    user_prompt = (
        f"Profile: {profile.get('account_name')} ({profile.get('category')}) | Genre={profile.get('genre')} | Niche={profile.get('niche')} {profile.get('sub_niche')}\n"
        f"Audience: {profile.get('target_country')} {profile.get('region')} | Age={profile.get('age_group')} | Language={lang} | Persona={persona}\n"
        + (f"Account Audit & User Brief (MUST FOLLOW): {brief_note[:750]}\n" if brief_note else "")
        + f"Objectives={json.dumps(profile.get('objectives'))} | Evergreen={evergreen_only}\n\n"
        "Assigned days:\n"
        + "\n".join(trends_ctx)
        + f"\n\nStrict Quality Rules:\n"
        f"1. {lang_rule}\n"
        f"2. BANNED CLICHÉS: NEVER use 'Stop scrolling', 'Stop wasting', 'In today\\'s video', 'reclaim your time', '3 things I wish I knew', 'secret to 10x', 'game-changer'.\n"
        f"3. Every `script_steps` MUST have 4 shootable scenes (0-3s Hook -> Problem/Context -> Step-by-Step Proof -> Payoff + CTA) with ACTUAL word-for-word spoken lines a creator reads on mic.\n"
        f"4. Tailor IG/YT/FB/LI angles differently (never duplicate copy across platforms). Give 5 concrete carousel slides (not generic placeholders).\n"
        'Return ONLY valid JSON: {"entries":[{"day_number":1,"publish_date":"YYYY-MM-DD","primary_platform":"Instagram","primary_format":"Reels",'
        '"strategy":{"content_title":"...","main_content_concept":"...","content_pillar":"...","strategic_objective":"...","target_audience_segment":"...","relevant_trend":"...","reason_for_topic":"...","trend_source":"...","trend_freshness":"...","expected_response":"..."},'
        '"platform_adaptations":{"Instagram":{"format":"Reels","angle":"..."},"YouTube":{"format":"Shorts","angle":"..."},"Facebook":{"format":"Reels","angle":"..."},"LinkedIn":{"format":"Carousel","angle":"..."}},'
        '"hooks":{"primary_hook":"...","alt_hook_1":"...","alt_hook_2":"...","visual_opening":"...","first_3_sec_strategy":"...","curiosity_trigger":"...","retention_strategy":"..."},'
        '"script_steps":[{"scene":1,"vo":"word-for-word spoken hook","visual":"...","camera":"...","text":"3-word screen text","broll":"..."},{"scene":2,"vo":"word-for-word spoken line","visual":"...","camera":"...","text":"...","broll":"..."},{"scene":3,"vo":"word-for-word solution/proof","visual":"...","camera":"...","text":"...","broll":"..."},{"scene":4,"vo":"payoff & CTA","visual":"...","camera":"...","text":"...","broll":"..."}],'
        '"carousel_slides":["Slide 1: Hook headline","Slide 2: ...","Slide 3: ...","Slide 4: ...","Slide 5 CTA: ..."],'
        '"static_headline":"...","static_copy":"...","story_question":"...",'
        '"publishing":{"caption":"Multi-line engaging human caption with question CTA","cta":"...","hashtags":["#nicheTag"],"seo_keywords":["kw"],"searchable_phrases":["phrase"],"suggested_audio":"...","thumbnail_concept":"...","first_comment":"...","repurposing_instructions":"..."}}]}'
    )

    ai_entries = None
    for attempt in range(2):
        parsed = llm_router.generate_json(
            system="You are an elite Viral Social Media Creative Director. Output ONLY compact, valid, shoot-ready JSON in the creator's exact voice & language.",
            user=user_prompt,
            temperature=0.55 if attempt == 0 else 0.7,
            max_tokens=2800,
            timeout=15.0 if attempt == 0 else 12.0,
        )
        cand = (parsed or {}).get("entries") if isinstance(parsed, dict) else None
        if isinstance(cand, list) and cand:
            ai_entries = cand
            break
    out: List[Dict[str, Any]] = []
    for idx, spec in enumerate(slot_specs):
        raw_e = ai_entries[idx] if (isinstance(ai_entries, list) and idx < len(ai_entries) and isinstance(ai_entries[idx], dict)) else None
        base_e = _build_default_entry(spec, profile, spec["pillar"], spec["platform"], spec["format"], spec["trend"], spec["audio"], posting_label)
        if raw_e:
            strat = {**base_e["strategy"], **(raw_e.get("strategy") or {})}
            strat["day_number"] = spec["day_number"]
            strat["publish_date"] = spec["publish_date"]
            if spec["trend"] and not evergreen_only:
                strat["trend_source"] = strat.get("trend_source") or spec["trend"].get("source", "")
                strat["trend_freshness"] = spec["trend"].get("lifecycle", "Rising")
            pub = {**base_e["publishing"], **(raw_e.get("publishing") or {})}
            pub["best_posting_time"] = posting_label
            if spec["audio"] and not pub.get("suggested_audio"):
                pub["suggested_audio"] = f"{spec['audio']['title']} — {spec['audio']['artist']}"

            # Expand compact script_steps / carousel_slides / static / stories into full nested execution schema
            exec_obj = json.loads(json.dumps(base_e["execution"]))
            if isinstance(raw_e.get("execution"), dict):
                exec_obj = {**exec_obj, **raw_e["execution"]}
            steps = raw_e.get("script_steps")
            if isinstance(steps, list) and steps:
                exec_obj["video"]["video_title"] = strat.get("content_title") or exec_obj["video"]["video_title"]
                exec_obj["video"]["opening_hook"] = (raw_e.get("hooks") or {}).get("primary_hook") or exec_obj["video"]["opening_hook"]
                exec_obj["video"]["cta"] = pub.get("cta") or exec_obj["video"]["cta"]
                exec_obj["video"]["bgm_recommendation"] = pub.get("suggested_audio") or exec_obj["video"]["bgm_recommendation"]
                exec_obj["video"]["scene_breakdown"] = [
                    {
                        "scene": sc.get("scene") or (si + 1),
                        "dialogue_vo": str(sc.get("vo") or sc.get("dialogue_vo") or ""),
                        "visual_instruction": str(sc.get("visual") or sc.get("visual_instruction") or ""),
                        "camera_angle": str(sc.get("camera") or sc.get("camera_angle") or "Eye-level"),
                        "editing_note": "Jump cut + Beat sync",
                        "transition": "Slide" if si > 0 else "Cut",
                        "on_screen_text": str(sc.get("text") or sc.get("on_screen_text") or ""),
                        "broll_suggestion": str(sc.get("broll") or sc.get("broll_suggestion") or ""),
                    }
                    for si, sc in enumerate(steps) if isinstance(sc, dict)
                ]
            if isinstance(raw_e.get("carousel_slides"), list) and raw_e["carousel_slides"]:
                exec_obj["carousel"]["slides"] = [str(x) for x in raw_e["carousel_slides"]]
            if raw_e.get("static_headline"):
                exec_obj["static_post"]["headline"] = str(raw_e["static_headline"])
                exec_obj["static_post"]["supporting_copy"] = str(raw_e.get("static_copy") or strat.get("main_content_concept") or "")
            if raw_e.get("story_question"):
                exec_obj["stories"]["interactive_poll_or_question"] = str(raw_e["story_question"])
                exec_obj["stories"]["final_cta"] = str(pub.get("cta") or exec_obj["stories"]["final_cta"])

            merged = {
                **base_e,
                "primary_platform": str(raw_e.get("primary_platform") or spec["platform"]),
                "primary_format": str(raw_e.get("primary_format") or spec["format"]),
                "strategy": strat,
                "platform_adaptations": {**base_e["platform_adaptations"], **(raw_e.get("platform_adaptations") or {})},
                "hooks": {**base_e["hooks"], **(raw_e.get("hooks") or {})},
                "execution": exec_obj,
                "publishing": pub,
            }
            out.append(merged)
        else:
            out.append(base_e)
    return out


def generate_content_calendar(
    *,
    user_id: str,
    profile: Dict[str, Any],
    range_type: str = "30d",
    start_date: str = "",
    end_date: str = "",
    evergreen_only: bool = False,
    refresh_trends: bool = True,
    scoring_weights: Optional[Dict[str, float]] = None,
    progress_cb: Optional[Any] = None,
) -> Dict[str, Any]:
    """Generate and persist a full 7/15/30/Custom-day content calendar grounded in live research."""
    t0 = time.time()
    if progress_cb:
        progress_cb(12, "Researching live trends & trending audio...")
    cinfo = intel_sources._country_info(profile.get("target_country") or "India")
    now_local = datetime.now(timezone.utc) + timedelta(hours=5, minutes=30) if cinfo["geo"] == "IN" else datetime.now(timezone.utc)
    if not start_date:
        start_date = now_local.strftime("%Y-%m-%d")

    rt = str(range_type or "30d").lower()
    if rt == "7d":
        days_count = 7
    elif rt == "15d":
        days_count = 15
    elif rt == "custom" and start_date and end_date:
        try:
            d1 = datetime.strptime(start_date[:10], "%Y-%m-%d")
            d2 = datetime.strptime(end_date[:10], "%Y-%m-%d")
            days_count = max(1, min(31, (d2 - d1).days + 1))
        except Exception:
            days_count = 14
    else:
        rt = "30d"
        days_count = 30

    slots = _date_list(start_date, days_count)
    end_dt_str = slots[-1]["publish_date"]

    # Centralized Trend Intelligence: fetch live trends (which already includes YT Shorts) + audios in parallel
    with ThreadPoolExecutor(max_workers=2) as ex:
        fut_tr = ex.submit(
            intel_sources.research_trends_for_account,
            genre=profile.get("genre") or "Technology",
            niche=profile.get("niche") or "",
            sub_niche=profile.get("sub_niche") or "",
            country=profile.get("target_country") or "India",
            region=profile.get("region") or "",
            language=profile.get("preferred_language") or "Hinglish",
            user_id=user_id,
            force_refresh=refresh_trends,
            weights=scoring_weights,
        )
        fut_au = ex.submit(
            intel_sources.discover_trending_audio,
            platform="Both",
            country=profile.get("target_country") or "India",
            region=profile.get("region") or "",
            genre=profile.get("genre") or "Technology",
            niche=profile.get("niche") or "",
            language=profile.get("preferred_language") or "Hinglish",
            top_n=20,
            user_id=user_id,
        )
        trend_res = fut_tr.result()
        audio_res = fut_au.result()

    trends = trend_res.get("trends") or []
    audios = audio_res.get("tracks") or []
    videos = [{"title": t.get("name", "")} for t in trends if t.get("source_type") == "youtube_video"]
    ai_synth = trend_res.get("ai_intelligence") or {}

    has_ig_analytics = False
    try:
        import kalaos_backend
        ig_auth = kalaos_backend.store.get(f"ig-auth:{user_id}")
        comp_ig = kalaos_backend.store.get(f"composio-ig:{user_id}")
        comp_yt = kalaos_backend.store.get(f"composio-yt:{user_id}")
        saved_brief = kalaos_backend.store.get(f"cal-brief:{user_id}:{profile.get('id','')}") or {}
        has_ig_analytics = bool(
            (isinstance(ig_auth, dict) and ig_auth.get("accessToken"))
            or (isinstance(comp_ig, dict) and comp_ig.get("username"))
            or (isinstance(comp_yt, dict) and (comp_yt.get("channel_id") or comp_yt.get("channel_title")))
        )
        if isinstance(comp_ig, dict) and comp_ig.get("best_posting_window"):
            profile = {**profile, "preferred_time": comp_ig["best_posting_window"]}
        if isinstance(comp_ig, dict) and comp_ig.get("username") and not profile.get("instagram_username"):
            profile = {**profile, "instagram_username": comp_ig["username"]}
        if isinstance(comp_yt, dict) and comp_yt.get("channel_id") and not profile.get("youtube_url"):
            profile = {**profile, "youtube_url": f"https://www.youtube.com/channel/{comp_yt['channel_id']}"}
        b_parts: List[str] = []
        if isinstance(saved_brief, dict):
            if saved_brief.get("custom_brief"):
                b_parts.append(f"User Request: {saved_brief['custom_brief']}")
            if saved_brief.get("analysis_summary"):
                b_parts.append(f"IG/Account Audit: {saved_brief['analysis_summary']}")
            if saved_brief.get("ig_handle"):
                b_parts.append(f"Instagram Handle: @{saved_brief['ig_handle']}")
        if isinstance(comp_ig, dict) and comp_ig.get("username"):
            b_parts.append(f"Connected IG: @{comp_ig.get('username')} ({comp_ig.get('followers_count') or '?'} followers, {comp_ig.get('account_type') or ''})")
        if isinstance(comp_yt, dict) and comp_yt.get("channel_title"):
            b_parts.append(f"Connected YT: {comp_yt.get('channel_title')} ({comp_yt.get('subscriber_count') or '?'} subs)")
        if profile.get("campaign_objective"):
            b_parts.append(f"Campaign Goal: {profile.get('campaign_objective')}")
        if b_parts:
            profile = {**profile, "_custom_brief_ctx": " | ".join(b_parts)}
    except Exception:
        pass

    if progress_cb:
        progress_cb(30, f"Planning {days_count} unique weekly narrative arcs...")
    master_plan = _plan_master_editorial_arcs(slots, profile, trends, ai_synth, evergreen_only)

    # Partition into reliable 2-day chunks (never truncates JSON) across 5 workers (~15-22s total for 30d)
    batches = [slots[i : i + 2] for i in range(0, len(slots), 2)]
    all_entries: List[Dict[str, Any]] = []
    if progress_cb:
        progress_cb(42, f"Writing word-for-word scripts & hooks ({len(batches)} batches)...")
    done_cnt = 0
    def _run_batch(b: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        nonlocal done_cnt
        res = _generate_batch_entries(b, profile, trends, audios, videos, ai_synth, evergreen_only, has_ig_analytics, master_plan=master_plan)
        done_cnt += 1
        if progress_cb:
            pct = 42 + int((done_cnt / max(1, len(batches))) * 54)
            progress_cb(pct, f"Drafted {min(days_count, done_cnt * 2)}/{days_count} days...")
        return res

    with ThreadPoolExecutor(max_workers=min(5, max(1, len(batches)))) as ex:
        results = list(ex.map(_run_batch, batches))
    for chunk in results:
        all_entries.extend(chunk)
    all_entries.sort(key=lambda e: int(e.get("day_number") or 0))

    pillar_counts: Dict[str, int] = {}
    for e in all_entries:
        p = str((e.get("strategy") or {}).get("content_pillar") or "Educational")
        pillar_counts[p] = pillar_counts.get(p, 0) + 1

    cal_meta = {
        "id": "cal_" + secrets.token_hex(6),
        "profile_id": profile.get("id") or "",
        "title": f"{days_count}-Day {'Evergreen ' if evergreen_only else ''}{profile.get('genre','')} Strategy ({profile.get('account_name','')})",
        "range_type": rt,
        "start_date": start_date,
        "end_date": end_dt_str,
        "timezone": cinfo["tz"],
        "evergreen_only": evergreen_only,
        "research_summary": {
            "fetched_at": trend_res.get("fetched_at"),
            "trends_used": len(trends),
            "audios_used": len(audios),
            "videos_analyzed": len(videos),
            "top_trends": [{"name": t.get("name"), "source": t.get("source"), "score": t.get("relevance_score")} for t in trends[:6]],
            "limitations": list(set((trend_res.get("limitations") or []) + (audio_res.get("limitations") or []))),
        },
        "balance_summary": pillar_counts,
        "scoring_weights": scoring_weights or intel_db.DEFAULT_SCORING_WEIGHTS,
    }
    saved_cal = intel_db.save_calendar(user_id, cal_meta, all_entries)
    intel_db.log_generation(
        user_id,
        "content_calendar",
        f"generate_{rt}",
        summary=f"{profile.get('genre')}/{profile.get('target_country')} ({days_count}d)",
        latency_ms=int((time.time() - t0) * 1000),
    )
    return saved_cal


def perform_entry_action(
    *,
    user_id: str,
    entry_id: str,
    action: str,
    payload: Optional[Dict[str, Any]] = None,
    profile: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Perform interactive calendar actions: lock, status, move_date, duplicate, regenerate_day/hooks/captions/replace."""
    entry = intel_db.get_calendar_entry(user_id, entry_id)
    if not entry:
        raise ValueError("Calendar entry not found")
    data = payload or {}
    act = str(action or "").strip().lower()

    if act == "toggle_lock":
        entry["locked"] = not bool(entry.get("locked"))
        return intel_db.update_calendar_entry(user_id, entry_id, entry) or entry

    if act == "set_status":
        allowed = {"Planned", "In Production", "Ready for Review", "Approved", "Published"}
        st = str(data.get("status") or "Planned")
        entry["status"] = st if st in allowed else "Planned"
        return intel_db.update_calendar_entry(user_id, entry_id, entry) or entry

    if act == "move_date":
        new_date = str(data.get("publish_date") or "").strip()[:10]
        if not new_date:
            raise ValueError("Target date required")
        entry["publish_date"] = new_date
        entry.setdefault("strategy", {})["publish_date"] = new_date
        try:
            entry["weekday"] = datetime.strptime(new_date, "%Y-%m-%d").strftime("%a")
        except Exception:
            pass
        return intel_db.update_calendar_entry(user_id, entry_id, entry) or entry

    if act == "duplicate":
        target_date = str(data.get("publish_date") or entry.get("publish_date") or "")
        return intel_db.insert_duplicate_calendar_entry(user_id, entry, target_date)

    if act == "attach_audio":
        audio = data.get("audio") or {}
        entry["attached_audio"] = audio
        lbl = f"{audio.get('title','')} — {audio.get('artist','')} ({audio.get('source','')})"
        entry.setdefault("publishing", {})["suggested_audio"] = lbl
        entry.setdefault("execution", {}).setdefault("video", {})["bgm_recommendation"] = lbl
        return intel_db.update_calendar_entry(user_id, entry_id, entry) or entry

    if act == "attach_video_ref":
        entry["attached_video"] = data.get("video") or {}
        return intel_db.update_calendar_entry(user_id, entry_id, entry) or entry

    if entry.get("locked") and act in ("regenerate_day", "regenerate_hooks", "regenerate_captions", "replace_idea"):
        raise ValueError("This entry is locked. Unlock it before regenerating.")

    prof = profile or {"genre": "Technology", "niche": "AI & Creators", "target_country": "India", "preferred_language": "Hinglish", "brand_personality": "Relatable"}
    strat = entry.get("strategy") or {}

    if act == "regenerate_hooks":
        res = llm_router.generate_json(
            system="Regenerate 3 sharper, scroll-stopping, non-clickbait hooks for this calendar entry. Output JSON only.",
            user=(
                f"Title: {strat.get('content_title')} | Concept: {strat.get('main_content_concept')} | Language: {prof.get('preferred_language')}\n"
                'Return JSON: {"primary_hook":"...","alt_hook_1":"...","alt_hook_2":"...","visual_opening":"...","first_3_sec_strategy":"...","curiosity_trigger":"...","retention_strategy":"..."}'
            ),
            temperature=0.65,
            max_tokens=450,
        )
        if isinstance(res, dict) and res.get("primary_hook"):
            entry["hooks"] = {**(entry.get("hooks") or {}), **res}
        return intel_db.update_calendar_entry(user_id, entry_id, entry) or entry

    if act == "regenerate_captions":
        res = llm_router.generate_json(
            system="Regenerate high-converting publishing caption, CTA, hashtags, SEO keywords, and first comment. Output JSON only.",
            user=(
                f"Title: {strat.get('content_title')} | Concept: {strat.get('main_content_concept')} | Platform: {entry.get('primary_platform')} | Language: {prof.get('preferred_language')}\n"
                'Return JSON: {"caption":"...","cta":"...","hashtags":["#..."],"seo_keywords":["..."],"searchable_phrases":["..."],"first_comment":"..."}'
            ),
            temperature=0.6,
            max_tokens=450,
        )
        if isinstance(res, dict) and res.get("caption"):
            entry["publishing"] = {**(entry.get("publishing") or {}), **res}
        return intel_db.update_calendar_entry(user_id, entry_id, entry) or entry

    if act in ("regenerate_day", "replace_idea"):
        tr_res = intel_sources.research_trends_for_account(
            genre=prof.get("genre") or "Technology",
            niche=prof.get("niche") or "",
            country=prof.get("target_country") or "India",
            user_id=user_id,
        )
        trends = tr_res.get("trends") or []
        alt_trend = trends[(int(entry.get("day_number") or 1) + (2 if act == "replace_idea" else 0)) % len(trends)] if trends else None
        slot = {
            "day_number": int(entry.get("day_number") or 1),
            "publish_date": str(entry.get("publish_date") or datetime.now(timezone.utc).strftime("%Y-%m-%d")),
            "weekday": str(entry.get("weekday") or "Mon"),
        }
        regen = _generate_batch_entries(
            [slot],
            {**prof, "platforms": [entry.get("primary_platform") or "Instagram"]},
            [alt_trend] if alt_trend else trends,
            [entry.get("attached_audio")] if entry.get("attached_audio") else [],
            [],
            tr_res.get("ai_intelligence") or {},
            evergreen_only=(alt_trend is None),
            has_ig_analytics=False,
        )[0]
        regen["id"] = entry_id
        regen["status"] = "Planned"
        regen["locked"] = False
        return intel_db.update_calendar_entry(user_id, entry_id, regen) or regen

    raise ValueError(f"Unsupported entry action: {act}")


def _parse_ig_handle(raw_input: str) -> Tuple[str, str]:
    """Normalize an Instagram URL or @handle into `(handle, clean_url)`."""
    s = str(raw_input or "").strip()
    if not s:
        return "", ""
    m = re.search(r"(?:https?://)?(?:www\.)?instagram\.com/([A-Za-z0-9._]+)", s, flags=re.IGNORECASE)
    if m:
        h = m.group(1).strip().strip("/")
        if h.lower() not in ("p", "reel", "reels", "stories", "explore"):
            return h, f"https://www.instagram.com/{h}/"
    h = s.split("?")[0].strip().lstrip("@").strip("/")
    h = re.sub(r"[^A-Za-z0-9._]", "", h)
    return (h, f"https://www.instagram.com/{h}/") if h else ("", "")


def _gather_ig_profile_signals(user_id: str, handle: str, clean_url: str) -> Dict[str, Any]:
    """Gather legitimate profile metadata via Composio IG (own or Business Discovery), public OG tags, and web search."""
    signals: Dict[str, Any] = {
        "handle": handle,
        "url": clean_url,
        "sources_used": [],
        "bio": "",
        "name": "",
        "followers": None,
        "media_count": None,
        "account_type": "",
        "recent_captions": [],
        "web_snippets": [],
    }
    try:
        import composio_service
        import kalaos_backend

        comp_ig = kalaos_backend.store.get(f"composio-ig:{user_id}") or {}
        own_handle = str(comp_ig.get("username") or "").lstrip("@").lower()
        ig_posts = (kalaos_backend.store.get(f"ig-posts:{user_id}") or {}).get("posts") or []

        if (not handle or (own_handle and handle.lower() == own_handle)) and isinstance(comp_ig, dict) and comp_ig.get("username"):
            signals["handle"] = comp_ig.get("username") or handle
            signals["url"] = f"https://www.instagram.com/{signals['handle'].lstrip('@')}/"
            signals["name"] = comp_ig.get("name") or ""
            signals["followers"] = comp_ig.get("followers_count")
            signals["media_count"] = comp_ig.get("media_count")
            signals["account_type"] = comp_ig.get("account_type") or ""
            signals["bio"] = comp_ig.get("biography") or ""
            signals["recent_captions"] = [str(p.get("caption") or "")[:180] for p in ig_posts[:8] if p.get("caption")]
            signals["sources_used"].append("Connected Composio Instagram Account")
            return signals

        if handle and composio_service.is_configured(user_id):
            conns = [c for c in composio_service.list_user_connections(user_id) if c["toolkit"] == "instagram" and c["status"] == "ACTIVE"]
            if conns:
                ok_u, u_data = composio_service.execute_tool(user_id, "instagram", ["INSTAGRAM_GET_USER_INFO"], {})
                prof = (u_data.get("user") or u_data) if (ok_u and isinstance(u_data, dict)) else {}
                ig_uid = str(prof.get("id") or prof.get("user_id") or "")
                if ig_uid:
                    ok_bd, bd = composio_service.execute_tool(
                        user_id,
                        "instagram",
                        ["INSTAGRAM_GET_IG_BUSINESS_DISCOVERY", "INSTAGRAM_BUSINESS_DISCOVERY"],
                        {"ig_user_id": ig_uid, "username": handle},
                    )
                    if ok_bd and isinstance(bd, dict):
                        b_prof = bd.get("business_discovery") or bd
                        if isinstance(b_prof, dict) and (b_prof.get("username") or b_prof.get("biography")):
                            signals["name"] = str(b_prof.get("name") or "")
                            signals["bio"] = str(b_prof.get("biography") or "")
                            signals["followers"] = b_prof.get("followers_count")
                            signals["media_count"] = b_prof.get("media_count")
                            m_items = ((b_prof.get("media") or {}).get("data") or []) if isinstance(b_prof.get("media"), dict) else []
                            signals["recent_captions"] = [str(m.get("caption") or "")[:180] for m in m_items[:8] if isinstance(m, dict) and m.get("caption")]
                            signals["sources_used"].append("Composio Instagram Business Discovery")
    except Exception:
        pass

    if handle and not signals["bio"]:
        try:
            req = urllib.request.Request(
                f"https://www.instagram.com/{urllib.parse.quote(handle)}/",
                headers={"User-Agent": "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"},
            )
            with urllib.request.urlopen(req, timeout=4.5) as resp:
                html_txt = resp.read().decode("utf-8", errors="ignore")[:80000]
            m_desc = re.search(r'<meta\s+(?:property="og:description"|name="description")\s+content="([^"]+)"', html_txt, flags=re.IGNORECASE)
            m_title = re.search(r'<meta\s+property="og:title"\s+content="([^"]+)"', html_txt, flags=re.IGNORECASE)
            if m_title and "login" not in m_title.group(1).lower():
                signals["name"] = m_title.group(1).split("(@")[0].strip()
            if m_desc and "create an account" not in m_desc.group(1).lower():
                signals["bio"] = m_desc.group(1).strip()
                signals["sources_used"].append("Public Instagram Metadata")
        except Exception:
            pass

        try:
            q = urllib.parse.quote_plus(f'"{handle}" instagram')
            req_s = urllib.request.Request(f"https://html.duckduckgo.com/html/?q={q}", headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req_s, timeout=4.5) as resp:
                sr = resp.read().decode("utf-8", errors="ignore")[:90000]
            snips = re.findall(r'class="result__snippet"[^>]*>(.*?)</a>', sr, flags=re.DOTALL)
            clean_snips = [re.sub(r"<[^>]+>", " ", s).strip() for s in snips[:4] if s.strip()]
            if clean_snips:
                signals["web_snippets"] = clean_snips
                signals["sources_used"].append("Public Web Search Signals")
        except Exception:
            pass

    return signals


def analyze_profile_and_brief(
    *,
    user_id: str,
    instagram_input: str = "",
    custom_brief: str = "",
    apply_to_profile_id: str = "",
) -> Dict[str, Any]:
    """Analyze an Instagram profile URL/handle and/or custom user niche prompt, then update active calendar profile."""
    raw_ig = str(instagram_input or "").strip()
    raw_brief = str(custom_brief or "").strip()
    if not raw_ig and not raw_brief:
        raise ValueError("Please enter an Instagram profile link/@username or type your niche & content requirements.")

    handle, clean_url = _parse_ig_handle(raw_ig)
    existing = intel_db.get_profile(user_id, apply_to_profile_id) if apply_to_profile_id else None
    if not existing:
        profs = intel_db.list_profiles(user_id)
        existing = profs[0] if profs else {}

    signals = _gather_ig_profile_signals(user_id, handle, clean_url) if handle else {"handle": "", "url": "", "sources_used": []}
    if raw_brief:
        signals["sources_used"].append("Custom User Brief")

    valid_genres = [g["name"] for g in (intel_db.list_genres() or []) if g.get("name")] or ["Food", "Fashion", "Fitness", "Beauty", "Gaming", "Technology", "Education", "Travel", "Business", "Entertainment"]
    prompt = (
        f"Instagram Input: {raw_ig or 'None'}\n"
        f"Collected Real Account Signals: {json.dumps(signals, ensure_ascii=False)[:1800]}\n"
        f"User Typed Niche/Requirements: {raw_brief or 'None'}\n"
        f"Existing Profile Context: account={existing.get('account_name','')}, country={existing.get('target_country','India')}, language={existing.get('preferred_language','Hinglish')}\n"
        f"Allowed Genres (pick closest exact string): {json.dumps(valid_genres)}\n\n"
        "Analyze the creator/brand and infer a precise social media strategy profile.\n"
        "If public Instagram metadata wasn't accessible and user typed a brief, rely honestly on the typed brief + handle without inventing fake follower counts.\n"
        'Return ONLY valid JSON: {"account_name":"...","category":"Creator|Business|Personal Brand","industry":"...","genre":"one of Allowed Genres","niche":"2-5 words","sub_niche":"2-5 words","target_country":"India|USA|UK|UAE|Canada|Australia","region":"City/State or empty","age_group":"18-24|18-34|25-44|All Ages","preferred_language":"Hinglish|Hindi|English|...","brand_personality":"Relatable|Premium|Professional|Educational|Entertaining|Funny|Bold|Inspirational","audience_interests":["..."],"pain_points":["..."],"platforms":["Instagram","YouTube"],"objectives":["..."],"content_formats":["Reels","Carousels","Shorts"],"campaign_objective":"1-sentence strategy goal","analysis_summary":"2 crisp sentences explaining detected niche, style, target audience & content angle."}'
    )
    parsed = llm_router.generate_json(
        system="You are an expert Social Media Account Auditor & Content Strategist. Output ONLY clean JSON.",
        user=prompt,
        temperature=0.3,
        max_tokens=1200,
        timeout=14.0,
    ) or {}

    chosen_genre = str(parsed.get("genre") or "").strip()
    if chosen_genre not in valid_genres:
        chosen_genre = next((g for g in valid_genres if g.lower() == chosen_genre.lower()), existing.get("genre") or "Technology")

    up_payload: Dict[str, Any] = {
        **(existing or {}),
        "id": (existing or {}).get("id") or None,
        "account_name": str(parsed.get("account_name") or signals.get("name") or (f"@{handle}" if handle else "") or existing.get("account_name") or "Brand Account"),
        "instagram_username": f"@{handle}" if handle else (existing.get("instagram_username") or ""),
        "instagram_url": clean_url or (existing.get("instagram_url") or ""),
        "category": str(parsed.get("category") or existing.get("category") or "Creator"),
        "industry": str(parsed.get("industry") or existing.get("industry") or chosen_genre),
        "genre": chosen_genre,
        "niche": str(parsed.get("niche") or raw_brief[:40] or existing.get("niche") or chosen_genre),
        "sub_niche": str(parsed.get("sub_niche") or existing.get("sub_niche") or ""),
        "target_country": str(parsed.get("target_country") or existing.get("target_country") or "India"),
        "region": str(parsed.get("region") if parsed.get("region") is not None else (existing.get("region") or "")),
        "age_group": str(parsed.get("age_group") or existing.get("age_group") or "18-34"),
        "preferred_language": str(parsed.get("preferred_language") or existing.get("preferred_language") or "Hinglish"),
        "brand_personality": str(parsed.get("brand_personality") or existing.get("brand_personality") or "Relatable"),
        "audience_interests": parsed.get("audience_interests") or existing.get("audience_interests") or [chosen_genre],
        "pain_points": parsed.get("pain_points") or existing.get("pain_points") or ["Consistent high-retention content"],
        "platforms": parsed.get("platforms") or existing.get("platforms") or ["Instagram", "YouTube"],
        "objectives": parsed.get("objectives") or existing.get("objectives") or ["Increase reach", "Increase engagement"],
        "content_formats": parsed.get("content_formats") or existing.get("content_formats") or ["Reels", "Carousels", "Shorts"],
        "campaign_objective": str(parsed.get("campaign_objective") or raw_brief[:160] or existing.get("campaign_objective") or ""),
        "is_default": True,
    }
    saved_prof = intel_db.upsert_profile(user_id, up_payload)

    analysis_summary = str(parsed.get("analysis_summary") or "").strip() or (
        f"Configured {saved_prof['genre']} ({saved_prof['niche']}) strategy for {saved_prof['account_name']} in {saved_prof['preferred_language']}."
    )
    brief_record = {
        "instagram_input": raw_ig,
        "ig_handle": handle,
        "custom_brief": raw_brief,
        "analysis_summary": analysis_summary,
        "sources_used": signals.get("sources_used") or ["Custom User Brief"],
        "followers": signals.get("followers"),
        "bio": signals.get("bio", "")[:240],
        "analyzed_at": intel_db.utc_now_iso(),
    }
    try:
        import kalaos_backend
        kalaos_backend.store.set(f"cal-brief:{user_id}:{saved_prof['id']}", brief_record)
    except Exception:
        pass

    return {
        "profile": saved_prof,
        "profiles": intel_db.list_profiles(user_id),
        "analysis": brief_record,
    }


def export_calendar(cal: Dict[str, Any], fmt: str = "csv") -> Tuple[str, str, str]:
    """Return (content_type, filename, payload_text) for csv/json/markdown export."""
    clean_fmt = str(fmt or "csv").lower()
    entries = cal.get("entries") or []
    base_name = f"brandpilot_calendar_{cal.get('start_date','plan')}"

    if clean_fmt == "json":
        return "application/json; charset=utf-8", f"{base_name}.json", json.dumps(cal, indent=2, ensure_ascii=False)

    if clean_fmt == "md":
        lines = [f"# {cal.get('title', 'Content Calendar')}", f"Range: {cal.get('start_date')} to {cal.get('end_date')} ({cal.get('timezone')})", ""]
        for e in entries:
            s = e.get("strategy") or {}
            h = e.get("hooks") or {}
            p = e.get("publishing") or {}
            lines.append(f"## Day {e.get('day_number')} ({e.get('publish_date')}) — {s.get('content_title')}")
            lines.append(f"- **Platform / Format:** {e.get('primary_platform')} · {e.get('primary_format')} | **Pillar:** {s.get('content_pillar')} | **Status:** {e.get('status')}")
            lines.append(f"- **Trend:** {s.get('relevant_trend')} ({s.get('trend_source')})")
            lines.append(f"- **Primary Hook:** {h.get('primary_hook')}")
            lines.append(f"- **Caption:** {p.get('caption')}")
            lines.append(f"- **CTA:** {p.get('cta')}")
            lines.append(f"- **Suggested Audio:** {p.get('suggested_audio')}\n")
        return "text/markdown; charset=utf-8", f"{base_name}.md", "\n".join(lines)

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "Day", "Publish Date", "Weekday", "Status", "Platform", "Format", "Pillar",
        "Title", "Trend", "Trend Source", "Primary Hook", "Caption", "CTA",
        "Hashtags", "Suggested Audio", "Best Posting Time",
    ])
    for e in entries:
        s = e.get("strategy") or {}
        h = e.get("hooks") or {}
        p = e.get("publishing") or {}
        writer.writerow([
            e.get("day_number"),
            e.get("publish_date"),
            e.get("weekday", ""),
            e.get("status", "Planned"),
            e.get("primary_platform", ""),
            e.get("primary_format", ""),
            s.get("content_pillar", ""),
            s.get("content_title", ""),
            s.get("relevant_trend", ""),
            s.get("trend_source", ""),
            h.get("primary_hook", ""),
            p.get("caption", ""),
            p.get("cta", ""),
            " ".join(p.get("hashtags") or []),
            p.get("suggested_audio", ""),
            p.get("best_posting_time", ""),
        ])
    return "text/csv; charset=utf-8", f"{base_name}.csv", buf.getvalue()


# ---------------------------------------------------------------------------
# Background Job Scheduler for Trend & Snapshot Collection
# ---------------------------------------------------------------------------
class BackgroundTrendScheduler:
    """Lightweight daemon scheduler storing periodic trend/audio/video snapshots in SQLite."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.last_runs: Dict[str, float] = {}

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="BrandPilotTrendScheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def status(self) -> Dict[str, Any]:
        return {
            "running": bool(self._thread and self._thread.is_alive()),
            "intervals_sec": {
                "breaking_trends": 1800,
                "trending_videos": 7200,
                "trending_audio": 14400,
                "genre_intelligence": 28800,
            },
            "last_runs": {
                k: datetime.fromtimestamp(ts, timezone.utc).isoformat()
                for k, ts in self.last_runs.items()
            },
        }

    def _loop(self) -> None:
        # Stagger initial warm-up slightly so server binds port instantly
        if self._stop.wait(15.0):
            return
        while not self._stop.is_set():
            now = time.time()
            try:
                if now - self.last_runs.get("breaking_trends", 0.0) >= 1800:
                    for geo in ("IN", "US"):
                        for g in intel_sources._fetch_google_trends_raw(geo, 8):
                            scored = intel_sources.compute_relevance_score(title=g["title"], genre="General", niche="", country=geo)
                            intel_db.save_trend_with_snapshot({
                                "name": g["title"],
                                "genre": "General",
                                "country": "India" if geo == "IN" else "USA",
                                "source": f"Google Trends RSS ({geo})",
                                "relevance_score": scored["score"],
                                "metrics": {"traffic_label": g.get("traffic", ""), "mentions": 1},
                            })
                    self.last_runs["breaking_trends"] = time.time()

                if now - self.last_runs.get("trending_audio", 0.0) >= 14400:
                    intel_sources.discover_trending_audio(country="India", genre="Entertainment", language="Hindi", top_n=10)
                    self.last_runs["trending_audio"] = time.time()

                if now - self.last_runs.get("genre_intelligence", 0.0) >= 28800:
                    intel_sources.research_trends_for_account(genre="Technology", niche="AI Tools", country="India")
                    self.last_runs["genre_intelligence"] = time.time()
            except Exception as exc:
                intel_db.log_error("scheduler", str(exc))
            if self._stop.wait(300.0):
                break


scheduler = BackgroundTrendScheduler()
