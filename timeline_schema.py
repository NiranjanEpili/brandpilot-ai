"""Canonical timeline JSON schema, validation, and 8-point QA checks."""

from __future__ import annotations

import copy
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

FFMPEG_BIN = "/opt/homebrew/bin/ffmpeg" if os.path.exists("/opt/homebrew/bin/ffmpeg") else "ffmpeg"
FFPROBE_BIN = "/opt/homebrew/bin/ffprobe" if os.path.exists("/opt/homebrew/bin/ffprobe") else "ffprobe"

SCHEMA_VERSION = "1.0"

VALID_GOALS = ("teach", "sell", "entertain")
VALID_VIBES = ("energetic", "premium", "funny", "calm", "educational")
VALID_PLATFORMS = ("instagram_reels", "youtube_shorts", "youtube_16_9", "instagram_square", "instagram_4_5")
VALID_LANGUAGES = (
    "hinglish",
    "hindi",
    "english-in",
    "english-us",
    "english-uk",
    "english",
    "tamil",
    "telugu",
    "marathi",
    "gujarati",
    "bengali",
    "punjabi",
    "spanish",
    "french",
    "arabic",
    "japanese",
)
VALID_VOICE_GENDERS = ("male", "female")
VALID_THEMES = ("creator-lime", "hormozi-gold", "luxury-noir", "cyber-neon", "editorial-cream")
THEME_PALETTES = {
    "creator-lime": {"bg": "#0D0F12", "card_bg": "#F6F4EC", "accent": "#C5F849", "text": "#FFFFFF"},
    "hormozi-gold": {"bg": "#0B0B0E", "card_bg": "#17171C", "accent": "#FACC15", "text": "#FFFFFF"},
    "luxury-noir": {"bg": "#09090B", "card_bg": "#18181B", "accent": "#E2B857", "text": "#FAFAFA"},
    "cyber-neon": {"bg": "#070B19", "card_bg": "#0F172A", "accent": "#22D3EE", "text": "#F8FAFC"},
    "editorial-cream": {"bg": "#F6F4EC", "card_bg": "#FFFFFF", "accent": "#1F2937", "text": "#111827"},
}
VALID_BEAT_ROLES = ("hook", "value", "proof", "cta")
VALID_ASSET_TYPES = ("user_clip", "stock_video", "motion_card", "ai_clip")
VALID_CARD_TYPES = (
    "checklist",
    "big_emoji",
    "stat_counter",
    "browser_mockup",
    "title_card",
    "progress_ring",
    "split_compare",
    "kinetic_quote",
    "paper_board",
    "diagram_flow",
    "wrapped_card",
    "collage_assemble",
    "comment_pop",
    "notification_drop",
    "type_box",
    "graph_draw",
    "depth_text",
    "around_words",
    "character_host",
    "none",
)
VALID_TEXT_ANIMS = (
    "ae-pop-bounce",
    "ae-typewriter-glow",
    "ae-slide-box",
    "word-karaoke",
    "two-tier-lime",
    "hormozi-pop",
    "slide-up",
    "behind-subject",
    "duo",
    "kinetic",
    "live-word",
    "marker",
    "stack",
)
VALID_BRIEF_MODES = ("brief_ai", "raw_broll", "clipper")
VALID_WORKFLOW_MODES = VALID_BRIEF_MODES
VALID_MOTIONS = ("punch-in", "slow-zoom-in", "static")
VALID_TRANSITIONS = (
    "cut",
    "fade",
    "dissolve",
    "wipeleft",
    "wiperight",
    "slideup",
    "slidedown",
    "smoothleft",
    "circleopen",
    "radial",
    "flash",
    "filmburn",
    "tear",
)
VALID_EFFECTS = ("none", "flash", "filmburn", "tear", "circle", "cards", "ring", "highlight", "burst")
VALID_SFX = (
    "pop", "swoosh", "whoosh_soft", "whoosh_fast", "paper_slide", "page_flip",
    "punch", "ding", "tick", "snap", "shutter", "typing", "text_pop",
    "notification", "sparkle", "cash_register", "glitch", "data_blip",
    "riser", "boom", "none",
)
VALID_MUSIC_CHOICES = ("lofi", "phonk", "custom", "reference", "none")
VALID_REF_SOURCE_TYPES = ("none", "url", "file")
VALID_REF_MODES = ("none", "bgm_only", "bgm_and_pacing")

_BEAT_ROLE_ALIASES = {
    "intro": "hook",
    "opener": "hook",
    "attention": "hook",
    "body": "value",
    "tip": "value",
    "steps": "value",
    "explain": "value",
    "solution": "value",
    "example": "proof",
    "result": "proof",
    "social_proof": "proof",
    "demo": "proof",
    "outro": "cta",
    "call_to_action": "cta",
    "closing": "cta",
}

_CARD_TYPE_ALIASES = {
    "boring_emoji": "big_emoji",
    "emoji": "big_emoji",
    "stats": "stat_counter",
    "counter": "stat_counter",
    "browser": "browser_mockup",
    "mockup": "browser_mockup",
    "title": "title_card",
    "ring": "progress_ring",
    "progress": "progress_ring",
    "compare": "split_compare",
    "before_after": "split_compare",
    "quote": "kinetic_quote",
    "paper": "paper_board",
    "paperboard": "paper_board",
    "collage": "paper_board",
    "vox": "paper_board",
    "vox_collage": "paper_board",
    "explainer": "paper_board",
    "diagram": "diagram_flow",
    "flow": "diagram_flow",
    "flowchart": "diagram_flow",
    "nodes": "diagram_flow",
    "wrapped": "wrapped_card",
    "recap": "wrapped_card",
    "spotify_wrapped": "wrapped_card",
    "collage_broll": "collage_assemble",
    "halftone": "collage_assemble",
    "cutout": "collage_assemble",
    "comment": "comment_pop",
    "dm": "comment_pop",
    "review": "comment_pop",
    "notification": "notification_drop",
    "alert": "notification_drop",
    "type": "type_box",
    "prompt": "type_box",
    "search": "type_box",
    "graph": "graph_draw",
    "chart": "graph_draw",
    "trend": "graph_draw",
    "depth": "depth_text",
    "around": "around_words",
    "character": "character_host",
    "avatar": "character_host",
    "animated_character": "character_host",
    "mascot": "character_host",
    "": "none",
}

PRO_EDIT_SKILLS: List[Dict[str, Any]] = [
    {
        "id": "billboard",
        "name": "Billboard",
        "tagline": "Bold high-contrast kinetic headlines & punchy cuts",
        "category": "Lapoz/Orion",
        "source_repo": "Lapoz / OrionEdits",
        "accent": "#FACC15",
        "theme": "hormozi-gold",
        "caption_style": "hormozi-pop",
        "transition_mode": "dynamic",
        "vibe": "energetic",
        "cut_pace_sec": 1.8,
        "preferred_cards": ["stat_counter", "kinetic_quote", "title_card"],
        "color_grade": {"contrast": 1.14, "saturation": 1.15, "brightness": -0.01, "gamma": 0.96},
        "skill_prompt": "Use ultra-punchy 2-4 word billboard headlines, bold metric callouts, high-contrast gold highlights, and fast 1.8s rhythm.",
    },
    {
        "id": "vox_collage",
        "name": "Vox Collage",
        "tagline": "Editorial paper cutouts, marker highlights & visual journalism",
        "category": "Lapoz/Orion",
        "source_repo": "Lapoz / Vox Style",
        "accent": "#EAB308",
        "theme": "editorial-cream",
        "caption_style": "ae-slide-box",
        "transition_mode": "wipe",
        "vibe": "educational",
        "cut_pace_sec": 2.6,
        "preferred_cards": ["paper_board", "split_compare", "kinetic_quote"],
        "color_grade": {"contrast": 1.10, "saturation": 1.08, "brightness": 0.01, "gamma": 0.98},
        "skill_prompt": "Structure as an editorial Vox explainer with textured paper_board cutouts, before/after split comparisons, and clear marker highlights.",
    },
    {
        "id": "layercut",
        "name": "Layercut",
        "tagline": "Snappy creator-grade multi-layer B-rolls & pop bounce",
        "category": "Lapoz/Orion",
        "source_repo": "Lapoz / OrionEdits",
        "accent": "#C5F849",
        "theme": "creator-lime",
        "caption_style": "ae-pop-bounce",
        "transition_mode": "dynamic",
        "vibe": "energetic",
        "cut_pace_sec": 2.0,
        "preferred_cards": ["checklist", "progress_ring", "big_emoji"],
        "color_grade": {"contrast": 1.12, "saturation": 1.14, "brightness": 0.0, "gamma": 0.97},
        "skill_prompt": "Alternate fast layered B-roll cuts with crisp checklists and progress_ring visual anchors every ~2s.",
    },
    {
        "id": "spiral",
        "name": "Spiral",
        "tagline": "High-momentum cyber glow & radial camera motion",
        "category": "Lapoz/Orion",
        "source_repo": "Lapoz / OrionEdits",
        "accent": "#22D3EE",
        "theme": "cyber-neon",
        "caption_style": "ae-typewriter-glow",
        "transition_mode": "circle",
        "vibe": "energetic",
        "cut_pace_sec": 1.9,
        "preferred_cards": ["progress_ring", "stat_counter", "kinetic_quote"],
        "color_grade": {"contrast": 1.13, "saturation": 1.16, "brightness": -0.02},
        "skill_prompt": "Deliver futuristic high-momentum pacing with glowing neon accents, radial/circle transitions, and futuristic stat/progress cards.",
    },
    {
        "id": "eclipse",
        "name": "Eclipse",
        "tagline": "Dark luxury noir aesthetic with gold-trimmed clarity",
        "category": "Lapoz/Orion",
        "source_repo": "Lapoz / OrionEdits",
        "accent": "#E2B857",
        "theme": "luxury-noir",
        "caption_style": "ae-slide-box",
        "transition_mode": "fade",
        "vibe": "premium",
        "cut_pace_sec": 3.2,
        "preferred_cards": ["kinetic_quote", "title_card", "split_compare"],
        "color_grade": {"contrast": 1.18, "saturation": 1.08, "brightness": -0.03, "gamma": 0.95},
        "skill_prompt": "Craft an authoritative luxury noir narrative with deliberate 3.2s pacing, refined quotes, and understated dark-gold contrast.",
    },
    {
        "id": "aurora",
        "name": "Aurora",
        "tagline": "Frosted glassmorphism, calm rhythm & ambient depth",
        "category": "Lapoz/Orion",
        "source_repo": "Lapoz / OrionEdits",
        "accent": "#38BDF8",
        "theme": "cyber-neon",
        "caption_style": "slide-up",
        "transition_mode": "fade",
        "vibe": "calm",
        "cut_pace_sec": 3.4,
        "preferred_cards": ["progress_ring", "paper_board", "title_card"],
        "color_grade": {"contrast": 1.04, "saturation": 1.02, "brightness": 0.01},
        "skill_prompt": "Maintain a calm, soothing glassmorphic visual flow with smooth fades, breathing room, and clean visual takeaways.",
    },
    {
        "id": "explainer",
        "name": "Explainer",
        "tagline": "Structured step-by-step teaching cards & clean diagrams",
        "category": "Lapoz/Orion",
        "source_repo": "Lapoz / OrionEdits",
        "accent": "#C5F849",
        "theme": "creator-lime",
        "caption_style": "ae-slide-box",
        "transition_mode": "wipe",
        "vibe": "educational",
        "cut_pace_sec": 2.8,
        "preferred_cards": ["checklist", "paper_board", "split_compare"],
        "color_grade": {"contrast": 1.06, "saturation": 1.03, "brightness": 0.01},
        "skill_prompt": "Break down the topic into clear teachable steps using checklists, paper_board notes, and before/after comparisons.",
    },
    {
        "id": "retro",
        "name": "Retro",
        "tagline": "Warm analog film tone & nostalgic typewriter cadence",
        "category": "Lapoz/Orion",
        "source_repo": "Lapoz / OrionEdits",
        "accent": "#F59E0B",
        "theme": "hormozi-gold",
        "caption_style": "ae-typewriter-glow",
        "transition_mode": "fade",
        "vibe": "premium",
        "cut_pace_sec": 3.0,
        "preferred_cards": ["kinetic_quote", "paper_board", "title_card"],
        "color_grade": {"contrast": 1.09, "saturation": 0.94, "brightness": -0.02},
        "skill_prompt": "Write like an evocative analog mini-documentary with warm nostalgia, typewriter reveals, and memorable quote cards.",
    },
    {
        "id": "hinglish_viral",
        "name": "Hinglish Viral",
        "tagline": "Captik-style rapid Hinglish hooks & word-by-word karaoke",
        "category": "Lapoz/Orion",
        "source_repo": "Captik / OrionEdits",
        "accent": "#C5F849",
        "theme": "creator-lime",
        "caption_style": "word-karaoke",
        "transition_mode": "dynamic",
        "vibe": "energetic",
        "cut_pace_sec": 1.6,
        "preferred_cards": ["big_emoji", "stat_counter", "checklist"],
        "color_grade": {"contrast": 1.10, "saturation": 1.12, "brightness": 0.0},
        "skill_prompt": "Write ultra-relatable conversational Hinglish with a sub-2s scroll-stopping hook, word-karaoke energy, and snappy 1.6s cuts.",
    },
    {
        "id": "explainroo_fast",
        "name": "ExplainRoo Fast",
        "tagline": "Ultra-crisp 2-min brief-to-film explainer pacing + punchy SFX cues",
        "category": "Awesome Video Skills",
        "source_repo": "vincentsch/explainroo",
        "accent": "#C5F849",
        "theme": "creator-lime",
        "caption_style": "ae-slide-box",
        "transition_mode": "wipe",
        "vibe": "educational",
        "cut_pace_sec": 2.2,
        "preferred_cards": ["title_card", "checklist", "paper_board"],
        "color_grade": {"contrast": 1.07, "saturation": 1.04, "brightness": 0.01},
        "skill_prompt": "ExplainRoo brief-to-film structure: open with a sharp 2s problem hook, keep every beat visual with checklists/paper_board cards, and pair beat transitions with crisp swoosh/pop SFX.",
    },
    {
        "id": "onetake_continuity",
        "name": "OneTake Motif",
        "tagline": "Unified continuous camera motif across beats & smooth motion bridges",
        "category": "Awesome Video Skills",
        "source_repo": "feitangyuan/onetake",
        "accent": "#E2B857",
        "theme": "luxury-noir",
        "caption_style": "ae-slide-box",
        "transition_mode": "fade",
        "vibe": "premium",
        "cut_pace_sec": 3.2,
        "preferred_cards": ["kinetic_quote", "browser_mockup", "progress_ring"],
        "color_grade": {"contrast": 1.10, "saturation": 0.98, "brightness": -0.01},
        "skill_prompt": "OneTake continuous camera motif: every beat grows naturally out of the prior frame with smooth slow-zoom-in motion, fade/dissolve bridges, and a recurring visual subject across scenes.",
    },
    {
        "id": "papercut_shorts",
        "name": "Papercut Shorts",
        "tagline": "Tactile cream/contrast papercut vertical explainer + kinetic highlights",
        "category": "Awesome Video Skills",
        "source_repo": "0xS4N4TG/papercut-explainer",
        "accent": "#EAB308",
        "theme": "editorial-cream",
        "caption_style": "word-karaoke",
        "transition_mode": "wipe",
        "vibe": "educational",
        "cut_pace_sec": 2.4,
        "preferred_cards": ["paper_board", "kinetic_quote", "split_compare"],
        "color_grade": {"contrast": 1.08, "saturation": 0.96, "brightness": 0.02},
        "skill_prompt": "Papercut Explainer vertical reel: layered construction-paper_board cutouts, warm cream editorial contrast, word-by-word highlight captions, tape-pull wipe transitions, and a clear keyword CTA.",
    },
    {
        "id": "broll_loop_pro",
        "name": "B-Roll Loop Pro",
        "tagline": "Disciplined alternating A-roll/B-roll loop cadence + silence jump-cuts",
        "category": "Awesome Video Skills",
        "source_repo": "erduo1998-cell/erduo-broll-loop-engineering",
        "accent": "#C5F849",
        "theme": "creator-lime",
        "caption_style": "ae-pop-bounce",
        "transition_mode": "dynamic",
        "vibe": "energetic",
        "cut_pace_sec": 1.9,
        "preferred_cards": ["checklist", "stat_counter", "paper_board"],
        "color_grade": {"contrast": 1.09, "saturation": 1.07, "brightness": 0.0},
        "skill_prompt": "Erduo B-Roll Loop Engineering: alternate A-roll speaker presence with topic-grounded B-roll cutaways every ~1.9s, strip dead-air pauses via jump-cuts, and anchor key claims with stat/checklist cards.",
    },
    {
        "id": "guizang_launch",
        "name": "Guizang Promo",
        "tagline": "SaaS/product demo high-impact promo deck + bold neon hook",
        "category": "Awesome Video Skills",
        "source_repo": "op7418/guizang-product-video-skill",
        "accent": "#22D3EE",
        "theme": "cyber-neon",
        "caption_style": "hormozi-pop",
        "transition_mode": "dynamic",
        "vibe": "energetic",
        "cut_pace_sec": 2.0,
        "preferred_cards": ["stat_counter", "split_compare", "browser_mockup"],
        "color_grade": {"contrast": 1.14, "saturation": 1.15, "brightness": -0.02},
        "skill_prompt": "Guizang Product Video Skill: structure as a crisp 4-beat Hook -> Problem/Proof -> Solution/Stat -> CTA product launch promo featuring browser_mockup UI frames, split_compare before/after, and bold stat_counter metrics.",
    },
    {
        "id": "chatcut_talking_head",
        "name": "Talking-Head Polish",
        "tagline": "Filler/silence removal + dynamic punch-ins + contextual B-roll cutaways",
        "category": "ChatCut Skills",
        "source_repo": "chatcut.io/skills",
        "accent": "#C5F849",
        "theme": "creator-lime",
        "caption_style": "ae-pop-bounce",
        "transition_mode": "dynamic",
        "vibe": "energetic",
        "cut_pace_sec": 2.2,
        "preferred_cards": ["checklist", "paper_board", "stat_counter"],
        "color_grade": {"contrast": 1.11, "saturation": 1.10, "brightness": 0.01, "gamma": 0.97},
        "skill_prompt": "ChatCut Talking-Head Polish: clean spoken fillers and dead-air silences, apply dynamic punch-ins on key insights, and cut away to contextual B-roll every ~2.2s.",
    },
    {
        "id": "chatcut_ugc_ad",
        "name": "UGC Product Ad",
        "tagline": "Scroll-stop problem hook -> product demo/B-roll -> proof stat -> CTA",
        "category": "ChatCut Skills",
        "source_repo": "chatcut.io/skills",
        "accent": "#FACC15",
        "theme": "hormozi-gold",
        "caption_style": "hormozi-pop",
        "transition_mode": "dynamic",
        "vibe": "energetic",
        "cut_pace_sec": 1.8,
        "preferred_cards": ["stat_counter", "split_compare", "big_emoji"],
        "color_grade": {"contrast": 1.11, "saturation": 1.10, "brightness": 0.0},
        "skill_prompt": "ChatCut UGC Product Ad: 4-beat Hook Problem (<2.5s) -> Product Reveal/B-Roll Demo -> Social Proof Stat -> Direct Offer CTA with authentic creator energy.",
    },
    {
        "id": "chatcut_app_promo",
        "name": "SaaS / App Promo",
        "tagline": "Coral/acid kinetic titles + UI spotlight + workflow checklist + stats",
        "category": "ChatCut Skills",
        "source_repo": "chatcut.io/skills",
        "accent": "#22D3EE",
        "theme": "cyber-neon",
        "caption_style": "ae-slide-box",
        "transition_mode": "wipe",
        "vibe": "energetic",
        "cut_pace_sec": 2.0,
        "preferred_cards": ["browser_mockup", "checklist", "stat_counter"],
        "color_grade": {"contrast": 1.12, "saturation": 1.12, "brightness": -0.01},
        "skill_prompt": "ChatCut SaaS / App Promo: kinetic feature hook -> browser_mockup UI spotlight -> workflow checklist -> impact stat_counter -> launch CTA.",
    },
    {
        "id": "chatcut_whiteboard",
        "name": "Whiteboard Doodle",
        "tagline": "Warm paper_board educational clarity + step-by-step explainer pacing",
        "category": "ChatCut Skills",
        "source_repo": "chatcut.io/skills",
        "accent": "#EAB308",
        "theme": "editorial-cream",
        "caption_style": "ae-slide-box",
        "transition_mode": "wipe",
        "vibe": "educational",
        "cut_pace_sec": 2.7,
        "preferred_cards": ["paper_board", "checklist", "split_compare"],
        "color_grade": {"contrast": 1.05, "saturation": 0.96, "brightness": 0.02},
        "skill_prompt": "ChatCut Whiteboard Doodle: warm paper_board educational clarity, step-by-step explainer pacing, and clear visual comparison diagrams.",
    },
    {
        "id": "chatcut_acid_motion",
        "name": "Acid Graphic Kinetic",
        "tagline": "High-energy neon contrast motion cards & punchy word-karaoke",
        "category": "ChatCut Skills",
        "source_repo": "chatcut.io/skills",
        "accent": "#C5F849",
        "theme": "creator-lime",
        "caption_style": "word-karaoke",
        "transition_mode": "dynamic",
        "vibe": "energetic",
        "cut_pace_sec": 1.6,
        "preferred_cards": ["kinetic_quote", "stat_counter", "progress_ring"],
        "color_grade": {"contrast": 1.15, "saturation": 1.16, "brightness": -0.02},
        "skill_prompt": "ChatCut Acid Graphic Kinetic: high-energy acid-lime/neon contrast motion cards, rapid 1.6s beats, and punchy word-karaoke typography.",
    },
    {
        "id": "chatcut_short_film",
        "name": "AI Short Film",
        "tagline": "Cinematic vignette narrative beats + smooth fades + atmospheric score",
        "category": "ChatCut Skills",
        "source_repo": "chatcut.io/skills",
        "accent": "#E2B857",
        "theme": "luxury-noir",
        "caption_style": "slide-up",
        "transition_mode": "fade",
        "vibe": "calm",
        "cut_pace_sec": 3.5,
        "preferred_cards": ["kinetic_quote", "title_card", "paper_board"],
        "color_grade": {"contrast": 1.12, "saturation": 0.92, "brightness": -0.03},
        "skill_prompt": "ChatCut AI Short Film: cinematic vignette narrative beats, unhurried 3.5s visual storytelling, smooth fades, and atmospheric pacing.",
    },
    {
        "id": "howseen_motion",
        "name": "Howseen Motion",
        "tagline": "Beat-locked deterministic HTML motion graphics + SFX peak snaps",
        "category": "Awesome Video Skills",
        "source_repo": "howseen-ai/claude-motion-design",
        "accent": "#22D3EE",
        "theme": "cyber-neon",
        "caption_style": "ae-pop-bounce",
        "transition_mode": "dynamic",
        "vibe": "energetic",
        "cut_pace_sec": 1.8,
        "preferred_cards": ["stat_counter", "progress_ring", "kinetic_quote"],
        "color_grade": {"contrast": 1.15, "saturation": 1.18, "brightness": -0.01, "gamma": 0.96},
        "skill_prompt": "Howseen Motion Design: deterministic beat-locked HTML/SVG kinetic motion graphics synced with SFX peak snaps every ~1.8s.",
    },
    {
        "id": "iart_wrapped",
        "name": "Wrapped & Diagram",
        "tagline": "Progressive node/edge diagram flow + Spotify Wrapped data recap cards",
        "category": "Awesome Video Skills",
        "source_repo": "iart-ai/explainer-video-skills",
        "accent": "#C5F849",
        "theme": "creator-lime",
        "caption_style": "ae-slide-box",
        "transition_mode": "wipe",
        "vibe": "educational",
        "cut_pace_sec": 2.6,
        "preferred_cards": ["diagram_flow", "wrapped_card", "stat_counter"],
        "color_grade": {"contrast": 1.09, "saturation": 1.08, "brightness": 0.01},
        "skill_prompt": "iart / Kanvis Explainer: progressive connected diagram_flow node boxes and bold Spotify Wrapped style wrapped_card data recaps.",
    },
    {
        "id": "reelmimic_clone",
        "name": "ReelMimic Skeleton",
        "tagline": "Clones exact shot structure, timing & visual vibe from reference reels",
        "category": "Awesome Video Skills",
        "source_repo": "edenfunf/reelmimic",
        "accent": "#FACC15",
        "theme": "hormozi-gold",
        "caption_style": "hormozi-pop",
        "transition_mode": "dynamic",
        "vibe": "energetic",
        "cut_pace_sec": 2.0,
        "preferred_cards": ["title_card", "stat_counter", "kinetic_quote"],
        "color_grade": {"contrast": 1.10, "saturation": 1.08, "brightness": 0.0},
        "skill_prompt": "ReelMimic Shot Skeleton: clone the exact shot structure, beat durations, camera motions, and visual rhythm extracted from the reference Reel.",
    },
    {
        "id": "gbro_collage",
        "name": "Halftone Collage",
        "tagline": "Flat vivid color fields + stop-motion halftone cutout collage B-roll",
        "category": "Awesome Video Skills",
        "source_repo": "pyang5166/gbro-collage-broll",
        "accent": "#7A6BFF",
        "theme": "editorial-cream",
        "caption_style": "ae-pop-bounce",
        "transition_mode": "wipe",
        "vibe": "energetic",
        "cut_pace_sec": 2.1,
        "preferred_cards": ["collage_assemble", "paper_board", "split_compare"],
        "color_grade": {"contrast": 1.13, "saturation": 1.22, "brightness": 0.01, "gamma": 0.97},
        "skill_prompt": "Gbro Halftone Collage: saturated flat color fields (#7A6BFF / #E11D48 / #0D9488) with tactile stop-motion cutout collage_assemble B-roll beats.",
    },
    {
        "id": "viral_decomposer",
        "name": "Viral Blueprint",
        "tagline": "Structured Hook -> Friction -> Climax -> Takeaway decomposer framing",
        "category": "Awesome Video Skills",
        "source_repo": "sharon-laicc/viral-video-decomposer",
        "accent": "#FACC15",
        "theme": "hormozi-gold",
        "caption_style": "ae-pop-bounce",
        "transition_mode": "dynamic",
        "vibe": "energetic",
        "cut_pace_sec": 2.0,
        "preferred_cards": ["kinetic_quote", "diagram_flow", "wrapped_card"],
        "color_grade": {"contrast": 1.11, "saturation": 1.07, "brightness": 0.0},
        "skill_prompt": "Viral Video Decomposer: structured Hook -> Friction/Tension -> Climax/Proof -> Takeaway/CTA blueprint engineered for maximum watch-time retention.",
    },
    {
        "id": "winhao_music_mv",
        "name": "Music MV Stage",
        "tagline": "Full beat-synced code-drawn lyric stage & smooth camera sweeps",
        "category": "Awesome Video Skills",
        "source_repo": "Win-Hao/music-mv",
        "accent": "#A855F7",
        "theme": "cyber-neon",
        "caption_style": "word-karaoke",
        "transition_mode": "circle",
        "vibe": "energetic",
        "cut_pace_sec": 2.2,
        "preferred_cards": ["kinetic_quote", "progress_ring", "wrapped_card"],
        "color_grade": {"contrast": 1.14, "saturation": 1.16, "brightness": -0.02},
        "skill_prompt": "Win-Hao Music MV Stage: beat-synced lyric stage framing, word-karaoke typography, and smooth orbital/radial camera sweeps locked to music tempo.",
    },
    {
        "id": "creator_editing_os",
        "name": "Creator Editing OS",
        "tagline": "Agency talking-head & motion playbook: Stack/Duo captions, Flash/FilmBurn/Tear",
        "category": "Creator Editing OS",
        "source_repo": "BrandPilot × Creator Editing OS",
        "accent": "#C5F849",
        "theme": "creator-lime",
        "caption_style": "stack",
        "transition_mode": "dynamic",
        "vibe": "energetic",
        "cut_pace_sec": 2.0,
        "preferred_cards": ["checklist", "stat_counter", "kinetic_quote", "diagram_flow"],
        "color_grade": {"contrast": 1.09, "saturation": 1.08, "brightness": 0.0},
        "skill_prompt": (
            "Creator Editing OS Playbook: hook lands in first 0.2s with loud register; 2-6 spoken words on screen (numbers as digits); "
            "never repeat the same card twice in a row; ration 2-3 standout effects (flash, filmburn, tear, circle) spaced >=5s apart; "
            "stack/duo kinetic captions in chest-safe zone; interactive comment/link CTA close."
        ),
    },
    {
        "id": "documentary_os",
        "name": "Documentary Cut",
        "tagline": "Fast story-led B-roll cuts (1.8s), Marker highlighter & Film Burn joins",
        "category": "Creator Editing OS",
        "source_repo": "BrandPilot × Creator Editing OS",
        "accent": "#E2B857",
        "theme": "luxury-noir",
        "caption_style": "marker",
        "transition_mode": "dynamic",
        "vibe": "premium",
        "cut_pace_sec": 1.8,
        "preferred_cards": ["kinetic_quote", "stat_counter", "paper_board"],
        "color_grade": {"contrast": 1.12, "saturation": 0.96, "brightness": -0.02, "gamma": 0.98},
        "skill_prompt": (
            "Creator Editing OS Documentary Style: fast 1.8s visual rhythm led by real B-roll & archive cuts, "
            "Marker highlighter captions on key lines, Film Burn joins, counter races on real numbers, and quiet cinematic score."
        ),
    },
    {
        "id": "collage_explainer",
        "name": "Collage Explainer",
        "tagline": "Paper canvas, torn tape, stickers & step-by-step checklists",
        "category": "Creator Editing OS",
        "source_repo": "BrandPilot × Creator Editing OS",
        "accent": "#C5F849",
        "theme": "editorial-cream",
        "caption_style": "kinetic",
        "transition_mode": "dynamic",
        "vibe": "energetic",
        "cut_pace_sec": 2.4,
        "preferred_cards": ["paper_board", "collage_assemble", "type_box", "checklist"],
        "color_grade": {"contrast": 1.07, "saturation": 1.04, "brightness": 0.01},
        "skill_prompt": (
            "Creator Editing OS Collage Explainer (style.collage): tactile paper canvas, torn tape headlines, "
            "kinetic words landing word-by-word, checklists, chat/comment pops, and paper-tear scene transitions."
        ),
    },
    {
        "id": "soft_aesthetic",
        "name": "Soft Aesthetic",
        "tagline": "Dreamy editorial serif + butter-cream accents & polaroid bursts",
        "category": "Creator Editing OS",
        "source_repo": "BrandPilot × Creator Editing OS",
        "accent": "#F3D58D",
        "theme": "editorial-cream",
        "caption_style": "duo",
        "transition_mode": "fade",
        "vibe": "premium",
        "cut_pace_sec": 2.6,
        "preferred_cards": ["depth_text", "kinetic_quote", "around_words"],
        "color_grade": {"contrast": 1.04, "saturation": 0.96, "brightness": 0.02, "gamma": 1.03},
        "skill_prompt": (
            "Creator Editing OS Soft Aesthetic (style.soft): Duo editorial serif+italic captions, warm butter accent, "
            "polaroid photo bursts, subtle gold-light highlight sweeps, calm music bed, and soft paper-slide SFX."
        ),
    },
]

_PRO_EDIT_SKILLS_BY_ID: Dict[str, Dict[str, Any]] = {s["id"]: s for s in PRO_EDIT_SKILLS}


def get_pro_edit_skills() -> List[Dict[str, Any]]:
    """Return deep copies of the 9 signature Pro Edit Skills (Lapoz/Orion/Captik)."""
    return copy.deepcopy(PRO_EDIT_SKILLS)


def get_pro_edit_skill(skill_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """Lookup a single signature Pro Edit Skill by id (case-insensitive)."""
    key = str(skill_id or "").strip().lower().replace("-", "_").replace(" ", "_")
    if key in _PRO_EDIT_SKILLS_BY_ID:
        return copy.deepcopy(_PRO_EDIT_SKILLS_BY_ID[key])
    return None

_LANGUAGE_ALIASES = {
    "hinglish": "hinglish",
    "hindi": "hindi",
    "hi": "hindi",
    "hi-in": "hindi",
    "english-in": "english-in",
    "en-in": "english-in",
    "english (india)": "english-in",
    "indian english": "english-in",
    "english-us": "english-us",
    "en-us": "english-us",
    "english (us)": "english-us",
    "us english": "english-us",
    "english-uk": "english-uk",
    "en-gb": "english-uk",
    "en-uk": "english-uk",
    "english (uk)": "english-uk",
    "uk english": "english-uk",
    "british english": "english-uk",
    "english": "english",
    "en": "english",
    "tamil": "tamil",
    "ta": "tamil",
    "ta-in": "tamil",
    "telugu": "telugu",
    "te": "telugu",
    "te-in": "telugu",
    "marathi": "marathi",
    "mr": "marathi",
    "mr-in": "marathi",
    "gujarati": "gujarati",
    "gu": "gujarati",
    "gu-in": "gujarati",
    "bengali": "bengali",
    "bangla": "bengali",
    "bn": "bengali",
    "bn-in": "bengali",
    "punjabi": "punjabi",
    "pa": "punjabi",
    "pa-in": "punjabi",
    "spanish": "spanish",
    "es": "spanish",
    "es-es": "spanish",
    "french": "french",
    "fr": "french",
    "fr-fr": "french",
    "arabic": "arabic",
    "ar": "arabic",
    "ar-sa": "arabic",
    "japanese": "japanese",
    "ja": "japanese",
    "ja-jp": "japanese",
}

_THEME_ALIASES = {
    "creator-lime": "creator-lime",
    "creator_lime": "creator-lime",
    "lime": "creator-lime",
    "hormozi-gold": "hormozi-gold",
    "hormozi_gold": "hormozi-gold",
    "gold": "hormozi-gold",
    "luxury-noir": "luxury-noir",
    "luxury_noir": "luxury-noir",
    "noir": "luxury-noir",
    "cyber-neon": "cyber-neon",
    "cyber_neon": "cyber-neon",
    "cyber": "cyber-neon",
    "editorial-cream": "editorial-cream",
    "editorial_cream": "editorial-cream",
    "cream": "editorial-cream",
}


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_license_meta(
    source: str = "",
    url: str = "",
    license_str: str = "",
    recorded_at: Optional[str] = None,
) -> Dict[str, str]:
    """Create a canonical license_meta dictionary."""
    return {
        "source": str(source or ""),
        "url": str(url or ""),
        "license": str(license_str or ""),
        "recorded_at": str(recorded_at if recorded_at is not None else ""),
    }


def normalize_platform(platform: Optional[str]) -> str:
    """Normalize user or UI platform labels to canonical identifiers."""
    raw = str(platform or "").strip().lower()
    if not raw:
        return "instagram_reels"
    if any(tok in raw for tok in ("1:1", "1_1", "square")):
        return "instagram_square"
    if any(tok in raw for tok in ("4:5", "4_5", "feed")):
        return "instagram_4_5"
    if any(tok in raw for tok in ("16:9", "16_9", "landscape", "horizontal", "youtube_16_9")):
        return "youtube_16_9"
    if "short" in raw:
        return "youtube_shorts"
    if "youtube" in raw and "9:16" not in raw and "vertical" not in raw:
        return "youtube_16_9"
    if any(tok in raw for tok in ("reel", "instagram", "ig", "9:16", "9_16", "vertical", "portrait", "tiktok")):
        return "instagram_reels"
    return "instagram_reels"


def normalize_language(language: Optional[str]) -> str:
    """Normalize language label to a canonical supported language identifier."""
    raw = str(language or "").strip().lower().replace("_", "-")
    if not raw:
        return "hinglish"
    if raw in _LANGUAGE_ALIASES:
        return _LANGUAGE_ALIASES[raw]
    for alias, canon in _LANGUAGE_ALIASES.items():
        if len(alias) >= 4 and alias in raw:
            return canon
    return "hinglish"


def normalize_voice_gender(gender: Optional[str]) -> str:
    """Normalize voice gender to male or female."""
    raw = str(gender or "").strip().lower()
    if raw in ("female", "f", "woman", "girl"):
        return "female"
    return "male"


def normalize_theme(theme: Optional[str]) -> str:
    """Normalize visual brand theme name."""
    raw = str(theme or "").strip().lower().replace("_", "-")
    if raw in _THEME_ALIASES:
        return _THEME_ALIASES[raw]
    for alias, canon in _THEME_ALIASES.items():
        if len(alias) >= 4 and alias in raw:
            return canon
    return "creator-lime"


def normalize_goal(goal: Optional[str]) -> str:
    """Normalize brief goal to teach, sell, or entertain."""
    raw = str(goal or "").strip().lower()
    if raw in VALID_GOALS:
        return raw
    if any(tok in raw for tok in ("teach", "educat", "tutorial", "how", "explain", "guide")):
        return "teach"
    if any(tok in raw for tok in ("sell", "convert", "launch", "promo", "offer", "product", "sales")):
        return "sell"
    if any(tok in raw for tok in ("entertain", "fun", "story", "meme", "viral", "comedy")):
        return "entertain"
    return "teach"


def normalize_vibe(vibe: Optional[str]) -> str:
    """Normalize brief vibe string."""
    raw = str(vibe or "").strip().lower()
    if raw in VALID_VIBES:
        return raw
    if any(tok in raw for tok in ("energ", "hype", "fast", "punch", "bold")):
        return "energetic"
    if any(tok in raw for tok in ("prem", "clean", "minimal", "studio", "luxury", "sleek")):
        return "premium"
    if any(tok in raw for tok in ("fun", "witty", "humor", "meme", "playful")):
        return "funny"
    return raw or "energetic"


def parse_target_duration(value: Any, default: float = 30.0) -> float:
    """Parse duration or length values such as 30, '30s', '45 sec' into a bounded float."""
    if value is None or value == "":
        return float(default)
    if isinstance(value, (int, float)):
        parsed = float(value)
    else:
        match = re.search(r"(\d+(?:\.\d+)?)", str(value))
        parsed = float(match.group(1)) if match else float(default)
    if parsed <= 0:
        return float(default)
    return round(max(5.0, min(300.0, parsed)), 2)


def get_format_for_platform(platform: Optional[str], fps: int = 30) -> Dict[str, int]:
    """Return canonical width/height/fps format dictionary for a platform."""
    norm = normalize_platform(platform)
    safe_fps = int(fps) if fps and int(fps) > 0 else 30
    if norm == "youtube_16_9":
        return {"width": 1920, "height": 1080, "fps": safe_fps}
    if norm == "instagram_square":
        return {"width": 1080, "height": 1080, "fps": safe_fps}
    if norm == "instagram_4_5":
        return {"width": 1080, "height": 1350, "fps": safe_fps}
    return {"width": 1080, "height": 1920, "fps": safe_fps}


def get_safe_area(width: int, height: int) -> Dict[str, int]:
    """Return pixel safe-area bounds avoiding platform UI chrome (Reels/Shorts/YouTube)."""
    w = max(int(width or 1080), 320)
    h = max(int(height or 1920), 320)
    if h >= w:
        left = int(round(w * 0.056))
        right = int(round(w * 0.870))
        top = int(round(h * 0.115))
        bottom = int(round(h * 0.802))
        min_font = 42
    else:
        left = int(round(w * 0.052))
        right = int(round(w * 0.948))
        top = int(round(h * 0.074))
        bottom = int(round(h * 0.870))
        min_font = 36
    return {
        "left": left,
        "right": right,
        "top": top,
        "bottom": bottom,
        "max_text_width": max(right - left, 100),
        "max_text_height": max(bottom - top, 100),
        "min_font_size": min_font,
    }


def _coerce_float(value: Any, default: float) -> float:
    try:
        val = float(value)
        if val != val:  # NaN check
            return default
        return val
    except (TypeError, ValueError):
        return default


def _coerce_int(value: Any, default: int) -> int:
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return default


def _normalize_license_meta(meta: Any) -> Dict[str, str]:
    if not isinstance(meta, dict):
        return make_license_meta()
    return {
        "source": str(meta.get("source") or ""),
        "url": str(meta.get("url") or ""),
        "license": str(meta.get("license") or ""),
        "recorded_at": str(meta.get("recorded_at") or ""),
    }


def _normalize_brief(brief: Any) -> Dict[str, Any]:
    src = brief if isinstance(brief, dict) else {}
    topic = str(src.get("topic") or src.get("prompt") or src.get("title") or "AI Video Studio Workflow").strip()
    raw_duration = src.get("target_duration")
    if raw_duration is None or raw_duration == "":
        raw_duration = src.get("length")
    target_duration = parse_target_duration(raw_duration, default=30.0)
    if float(target_duration).is_integer():
        target_duration = int(target_duration)
    raw_voice_id = src.get("voice_id")
    voice_id = str(raw_voice_id).strip() if isinstance(raw_voice_id, str) and raw_voice_id.strip() else None
    raw_skill_id = str(src.get("skill_id") or "").strip().lower().replace("-", "_").replace(" ", "_")
    skill_id = raw_skill_id if raw_skill_id in _PRO_EDIT_SKILLS_BY_ID else None
    raw_vis_mode = str(src.get("visual_mode") or "auto").strip().lower().replace("-", "_")
    visual_mode = raw_vis_mode if raw_vis_mode in ("auto", "broll", "ai_video", "animated_character") else "auto"
    out_brief: Dict[str, Any] = {
        "topic": topic or "AI Video Studio Workflow",
        "goal": normalize_goal(src.get("goal")),
        "audience": str(src.get("audience") or "Creators & founders").strip(),
        "vibe": normalize_vibe(src.get("vibe")),
        "platform": normalize_platform(src.get("platform")),
        "language": normalize_language(src.get("language")),
        "voice_id": voice_id,
        "voice_gender": normalize_voice_gender(src.get("voice_gender")),
        "theme": normalize_theme(src.get("theme")),
        "target_duration": target_duration,
        "visual_mode": visual_mode,
    }
    if skill_id:
        out_brief["skill_id"] = skill_id
    if "remove_fillers" in src:
        out_brief["remove_fillers"] = bool(src.get("remove_fillers"))
    if "rewrite_script" in src:
        out_brief["rewrite_script"] = bool(src.get("rewrite_script"))
    if "auto_pilot" in src:
        out_brief["auto_pilot"] = bool(src.get("auto_pilot"))
    if src.get("recommended_skill_id"):
        out_brief["recommended_skill_id"] = str(src.get("recommended_skill_id"))
    return out_brief


def _normalize_reference(ref: Any) -> Dict[str, Any]:
    """Normalize reference media & beat-sync metadata block."""
    src = ref if isinstance(ref, dict) else {}
    source_str = str(src.get("source") or "").strip()
    raw_stype = str(src.get("source_type") or "").strip().lower()
    if raw_stype not in VALID_REF_SOURCE_TYPES:
        if source_str.startswith(("http://", "https://")):
            source_type = "url"
        elif source_str:
            source_type = "file"
        else:
            source_type = "none"
    else:
        source_type = raw_stype

    raw_mode = str(src.get("mode") or "").strip().lower()
    if raw_mode not in VALID_REF_MODES:
        mode = "bgm_only" if source_type != "none" else "none"
    else:
        mode = raw_mode

    raw_beats = src.get("beat_times")
    beat_times: List[float] = []
    if isinstance(raw_beats, list):
        for b in raw_beats:
            val = _coerce_float(b, -1.0)
            if val >= 0.0:
                beat_times.append(round(val, 3))
        beat_times = sorted(set(beat_times))

    out: Dict[str, Any] = {
        "source": source_str,
        "source_type": source_type,
        "mode": mode,
        "use_viral_drop": bool(src.get("use_viral_drop", True)),
        "viral_drop_start": max(0.0, round(_coerce_float(src.get("viral_drop_start"), 0.0), 3)),
        "reduce_vocals": bool(src.get("reduce_vocals", False)),
        "beat_sync": bool(src.get("beat_sync", True)),
        "bpm": max(0.0, round(_coerce_float(src.get("bpm"), 0.0), 2)),
        "beat_times": beat_times,
        "detected_avg_cut_sec": max(0.0, round(_coerce_float(src.get("detected_avg_cut_sec"), 0.0), 3)),
    }
    for extra_key in ("audio_path", "full_audio_path", "title"):
        if isinstance(src.get(extra_key), str) and src[extra_key].strip():
            out[extra_key] = src[extra_key].strip()
    if "vocal_reduced" in src:
        out["vocal_reduced"] = bool(src["vocal_reduced"])
    if "clone_style" in src:
        out["clone_style"] = bool(src["clone_style"])
    if "mimic_blueprint" in src:
        out["mimic_blueprint"] = bool(src["mimic_blueprint"])
    if isinstance(src.get("viral_mechanism"), str) and src["viral_mechanism"].strip():
        out["viral_mechanism"] = src["viral_mechanism"].strip()
    if isinstance(src.get("shot_breakdown"), list):
        out["shot_breakdown"] = copy.deepcopy(src["shot_breakdown"])
    if isinstance(src.get("shot_blueprint"), dict):
        out["shot_blueprint"] = copy.deepcopy(src["shot_blueprint"])
    if isinstance(src.get("style_profile"), dict):
        out["style_profile"] = copy.deepcopy(src["style_profile"])
    if isinstance(src.get("license_meta"), dict):
        out["license_meta"] = _normalize_license_meta(src["license_meta"])
    return out


def _normalize_format(fmt: Any, platform: str) -> Dict[str, int]:
    default_fmt = get_format_for_platform(platform)
    if not isinstance(fmt, dict) or not fmt:
        return default_fmt
    w = _coerce_int(fmt.get("width"), default_fmt["width"])
    h = _coerce_int(fmt.get("height"), default_fmt["height"])
    fps = _coerce_int(fmt.get("fps"), default_fmt["fps"])
    if w <= 0:
        w = default_fmt["width"]
    if h <= 0:
        h = default_fmt["height"]
    if fps <= 0:
        fps = 30
    # Ensure even dimensions for yuv420p H.264 compatibility
    w = w - (w % 2) if w >= 2 else default_fmt["width"]
    h = h - (h % 2) if h >= 2 else default_fmt["height"]
    return {"width": w, "height": h, "fps": fps}


def _normalize_card_data(card_type: str, card_data: Any, on_screen_text: str) -> Dict[str, Any]:
    data = copy.deepcopy(card_data) if isinstance(card_data, dict) else {}
    if card_type == "checklist":
        items = data.get("items")
        if not isinstance(items, list) or not items:
            items = [on_screen_text or "Hook in <3s", "Tight pacing", "Captions + -14 LUFS"]
        data["items"] = [str(x).strip() for x in items if str(x).strip()][:5]
        data.setdefault("title", on_screen_text or "Creator Checklist")
    elif card_type == "big_emoji":
        data.setdefault("emoji", "🚀")
        data.setdefault("title", on_screen_text or "Key Takeaway")
        data.setdefault("subtitle", "")
    elif card_type == "stat_counter":
        data.setdefault("value", data.get("number", "3x"))
        data.setdefault("label", on_screen_text or "Higher Retention")
    elif card_type == "browser_mockup":
        data.setdefault("url", "studio.local/workflow")
        data.setdefault("title", on_screen_text or "Brief -> Render")
        if not isinstance(data.get("bullets"), list):
            data["bullets"] = ["1. Script & Storyboard", "2. Motion Cards + Captions", "3. Master MP4 Export"]
    elif card_type == "title_card":
        data.setdefault("title", on_screen_text or "Creator Studio")
        data.setdefault("subtitle", "")
    elif card_type == "progress_ring":
        raw_pct = data.get("percent", data.get("value", 85))
        pct = max(0, min(100, _coerce_int(re.sub(r"[^\d.]", "", str(raw_pct)) or 85, 85)))
        data["percent"] = pct
        data.setdefault("label", on_screen_text or "Retention Score")
        data.setdefault("subtitle", "")
    elif card_type == "split_compare":
        data.setdefault("title", on_screen_text or "Before vs After")
        data.setdefault("before_label", "BEFORE")
        data.setdefault("before_text", "Slow cuts & no captions")
        data.setdefault("after_label", "AFTER")
        data.setdefault("after_text", "Hook <3s + kinetic graphics")
    elif card_type == "kinetic_quote":
        data.setdefault("quote", on_screen_text or "Clarity beats complexity.")
        data.setdefault("author", "Creator OS")
        data.setdefault("highlight", "")
    elif card_type == "paper_board":
        data.setdefault("title", on_screen_text or "Key Breakdown")
        data.setdefault("highlight", "")
        if not isinstance(data.get("points"), list) or not data["points"]:
            data["points"] = [on_screen_text or "Core insight", "Visual proof & data", "Clear next step"]
        data["points"] = [str(x).strip() for x in data["points"] if str(x).strip()][:4]
        data.setdefault("badge", "NOTE")
    elif card_type == "diagram_flow":
        data.setdefault("title", on_screen_text or "Workflow Flow")
        data.setdefault("highlight", "")
        if not isinstance(data.get("nodes"), list) or not data["nodes"]:
            data["nodes"] = ["Trigger", "Process", "Output"]
        data["nodes"] = [str(x).strip() for x in data["nodes"] if str(x).strip()][:5]
    elif card_type == "wrapped_card":
        data.setdefault("badge", "TOP RESULT")
        data.setdefault("metric", str(data.get("value") or "3.4x"))
        data.setdefault("headline", on_screen_text or "Creator Growth")
        data.setdefault("subtext", "Verified impact")
    elif card_type == "collage_assemble":
        data.setdefault("title", on_screen_text or "Visual Breakdown")
        data.setdefault("accent_color", "#7A6BFF")
        if not isinstance(data.get("elements"), list) or not data["elements"]:
            data["elements"] = ["Core Idea", "Visual Proof", "Takeaway"]
        data["elements"] = [str(x).strip() for x in data["elements"] if str(x).strip()][:5]
    elif card_type == "comment_pop":
        data.setdefault("handle", "@creator_feedback")
        data.setdefault("comment", on_screen_text or "Game changer for our Reels!")
        data.setdefault("tag", "COMMENT")
    elif card_type == "notification_drop":
        data.setdefault("app", "BrandPilot Alert")
        data.setdefault("title", on_screen_text or "New Milestone Reached")
        data.setdefault("subtitle", "Just now · Verified")
    elif card_type == "type_box":
        data.setdefault("prompt", on_screen_text or "Create viral Hinglish reel")
        data.setdefault("tag", "PROMPT")
        data.setdefault("ghost", "press enter to generate")
    elif card_type == "graph_draw":
        data.setdefault("title", on_screen_text or "Retention Trajectory")
        data.setdefault("metric", "+3.2x")
        data.setdefault("direction", "up")
    elif card_type == "depth_text":
        data.setdefault("headline", on_screen_text or "TRUTH TRIGGERS")
        data.setdefault("lead", "")
    elif card_type == "around_words":
        words = data.get("words")
        if not isinstance(words, list) or not words:
            words = [w for w in (on_screen_text or "Hook Script Edit").split() if w][:4]
        data["words"] = [str(w).strip() for w in words if str(w).strip()][:5]
    elif card_type == "character_host":
        data.setdefault("mood", "excited")
        data.setdefault("line", on_screen_text or "Let's break this down!")
        data.setdefault("badge", "LIVE HOST")
        data.setdefault("highlight", "")
    return data


def _normalize_scene(
    scene: Any,
    idx: int,
    total_scenes: int,
    raw_footage: Optional[str],
    default_text_anim: str,
) -> Dict[str, Any]:
    s = copy.deepcopy(scene) if isinstance(scene, dict) else {}

    scene_id = _coerce_int(s.get("id"), idx + 1)
    if scene_id <= 0:
        scene_id = idx + 1

    raw_role = str(s.get("beat_role") or "").strip().lower()
    raw_role = _BEAT_ROLE_ALIASES.get(raw_role, raw_role)
    if raw_role not in VALID_BEAT_ROLES:
        if idx == 0:
            beat_role = "hook"
        elif total_scenes >= 3 and idx == total_scenes - 1:
            beat_role = "cta"
        else:
            beat_role = "value"
    else:
        beat_role = raw_role

    raw_asset = str(s.get("asset_type") or "").strip().lower()
    raw_card = str(s.get("card_type") or "").strip().lower()
    raw_card = _CARD_TYPE_ALIASES.get(raw_card, raw_card)

    if raw_asset not in VALID_ASSET_TYPES:
        if raw_card and raw_card != "none":
            asset_type = "motion_card"
        elif raw_footage and not s.get("card_type"):
            asset_type = "user_clip"
        else:
            asset_type = "stock_video"
    else:
        asset_type = raw_asset

    if raw_card not in VALID_CARD_TYPES:
        card_type = "title_card" if asset_type == "motion_card" else "none"
    else:
        card_type = raw_card
    if asset_type == "motion_card" and card_type == "none":
        card_type = "title_card"

    source_start = max(0.0, round(_coerce_float(s.get("source_start"), 0.0), 3))
    raw_source_end = s.get("source_end")
    raw_duration = s.get("duration")

    if raw_duration is not None and _coerce_float(raw_duration, 0.0) > 0:
        duration = round(max(0.5, min(120.0, _coerce_float(raw_duration, 3.0))), 3)
    elif raw_source_end is not None and _coerce_float(raw_source_end, 0.0) > source_start:
        duration = round(max(0.5, min(120.0, _coerce_float(raw_source_end, source_start + 3.0) - source_start)), 3)
    else:
        duration = 2.5 if beat_role == "hook" else 3.5

    if raw_source_end is not None and _coerce_float(raw_source_end, -1.0) >= source_start:
        source_end = round(_coerce_float(raw_source_end, source_start + duration), 3)
        if asset_type == "user_clip" and source_end <= source_start:
            source_end = round(source_start + duration, 3)
    else:
        source_end = round(source_start + duration, 3) if asset_type == "user_clip" else 0.0

    image = s.get("image")
    image_str = str(image).strip() if isinstance(image, str) and image.strip() else None

    clip = s.get("clip")
    clip_str = str(clip).strip() if isinstance(clip, str) and clip.strip() else None
    if asset_type == "user_clip" and clip_str is None and image_str is None and raw_footage:
        clip_str = raw_footage

    vo_audio = s.get("voiceover_audio")
    vo_audio_str = str(vo_audio).strip() if isinstance(vo_audio, str) and vo_audio.strip() else None

    on_screen_text = str(s.get("on_screen_text") or "").strip()
    keyword_highlight = str(s.get("keyword_highlight") or "").strip()
    voiceover_text = str(s.get("voiceover_text") or "").strip()
    ui_callout = str(s.get("ui_callout") or "").strip()

    text_anim = str(s.get("textAnim") or default_text_anim).strip()
    if text_anim not in VALID_TEXT_ANIMS:
        text_anim = default_text_anim if default_text_anim in VALID_TEXT_ANIMS else "two-tier-lime"

    motion = str(s.get("motion") or "").strip().lower()
    if motion not in VALID_MOTIONS:
        if asset_type == "motion_card":
            motion = "static"
        elif beat_role == "hook":
            motion = "punch-in"
        else:
            motion = "slow-zoom-in"

    transition = str(s.get("transition") or "cut").strip().lower()
    if transition not in VALID_TRANSITIONS:
        transition = "cut"

    effect = str(s.get("effect") or "none").strip().lower().replace("fx.", "")
    if effect not in VALID_EFFECTS:
        effect = "none"

    sfx = str(s.get("sfx") or "none").strip().lower()
    if sfx not in VALID_SFX:
        sfx = "none"

    card_data = _normalize_card_data(card_type, s.get("card_data"), on_screen_text)
    license_meta = _normalize_license_meta(s.get("license_meta"))

    normalized: Dict[str, Any] = {
        "id": scene_id,
        "beat_role": beat_role,
        "duration": duration,
        "source_start": source_start,
        "source_end": source_end,
        "asset_type": asset_type,
        "clip": clip_str,
        "image": image_str,
        "card_type": card_type,
        "card_data": card_data,
        "voiceover_text": voiceover_text,
        "voiceover_audio": vo_audio_str,
        "on_screen_text": on_screen_text,
        "keyword_highlight": keyword_highlight,
        "textAnim": text_anim,
        "motion": motion,
        "transition": transition,
        "effect": effect,
        "sfx": sfx,
        "ui_callout": ui_callout,
        "license_meta": license_meta,
    }
    if isinstance(s.get("text_box"), dict):
        normalized["text_box"] = copy.deepcopy(s["text_box"])
    if isinstance(s.get("search_query"), str) and s["search_query"].strip():
        normalized["search_query"] = s["search_query"].strip()[:160]
    if isinstance(s.get("ai_prompt"), str) and s["ai_prompt"].strip():
        normalized["ai_prompt"] = s["ai_prompt"].strip()[:320]
    if isinstance(s.get("reference_entity"), str) and s["reference_entity"].strip():
        normalized["reference_entity"] = s["reference_entity"].strip()[:100]
    if isinstance(s.get("reference_image"), str) and s["reference_image"].strip():
        normalized["reference_image"] = s["reference_image"].strip()[:512]
    if s.get("preserve_original_audio"):
        normalized["preserve_original_audio"] = True
    if isinstance(s.get("broll_meta"), dict):
        normalized["broll_meta"] = copy.deepcopy(s["broll_meta"])
    if s.get("audio_from_raw"):
        normalized["audio_from_raw"] = True
        normalized["raw_audio_start"] = max(0.0, round(_coerce_float(s.get("raw_audio_start"), 0.0), 3))
        normalized["raw_audio_end"] = max(
            normalized["raw_audio_start"] + 0.1,
            round(_coerce_float(s.get("raw_audio_end"), normalized["raw_audio_start"] + duration), 3),
        )
    return normalized


def create_empty_timeline(brief: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Return a canonical skeleton timeline dictionary."""
    norm_brief = _normalize_brief(brief)
    fmt = get_format_for_platform(norm_brief["platform"])
    return {
        "version": SCHEMA_VERSION,
        "brief": norm_brief,
        "format": fmt,
        "raw_footage": None,
        "reference": _normalize_reference(None),
        "scenes": [],
        "music": {
            "choice": "lofi",
            "file": None,
            "volume": 0.15,
            "license_meta": make_license_meta(),
        },
        "captions": {
            "enabled": True,
            "style": "two-tier-lime",
            "word_timestamps": [],
        },
        "render_options": {
            "progress_bar": True,
            "viewfinder_brackets": True,
            "normalize_audio": True,
            "target_lufs": -14,
        },
        "qa_report": {
            "passed": False,
            "checks": [],
        },
    }


def validate_timeline(timeline: dict) -> dict:
    """Validate and normalize a timeline dict, filling safe canonical defaults."""
    if not isinstance(timeline, dict):
        raise TypeError("timeline must be a dict")

    out = copy.deepcopy(timeline)
    brief = _normalize_brief(out.get("brief"))
    fmt = _normalize_format(out.get("format"), brief["platform"])
    reference = _normalize_reference(out.get("reference"))

    raw_footage = out.get("raw_footage")
    raw_footage_str = str(raw_footage).strip() if isinstance(raw_footage, str) and raw_footage.strip() else None

    raw_captions = out.get("captions") if isinstance(out.get("captions"), dict) else {}
    cap_style = str(raw_captions.get("style") or "two-tier-lime").strip()
    if cap_style not in VALID_TEXT_ANIMS:
        cap_style = "two-tier-lime"

    raw_timestamps = raw_captions.get("word_timestamps")
    clean_timestamps: List[Dict[str, Any]] = []
    if isinstance(raw_timestamps, list):
        for item in raw_timestamps:
            if not isinstance(item, dict):
                continue
            word = str(item.get("word") if item.get("word") is not None else item.get("text") or "").strip()
            if not word:
                continue
            st = max(0.0, round(_coerce_float(item.get("start"), 0.0), 3))
            en = max(st, round(_coerce_float(item.get("end"), st + 0.2), 3))
            entry: Dict[str, Any] = {"word": word, "start": st, "end": en}
            if "scene_id" in item:
                entry["scene_id"] = _coerce_int(item.get("scene_id"), 1)
            if item.get("highlight"):
                entry["highlight"] = True
            clean_timestamps.append(entry)

    captions = {
        "enabled": bool(raw_captions.get("enabled", True)),
        "style": cap_style,
        "word_timestamps": clean_timestamps,
    }
    if isinstance(raw_captions.get("ass_path"), str) and raw_captions["ass_path"].strip():
        captions["ass_path"] = raw_captions["ass_path"].strip()
    if "generate_ass" in raw_captions:
        captions["generate_ass"] = bool(raw_captions["generate_ass"])

    raw_scenes = out.get("scenes")
    scenes: List[Dict[str, Any]] = []
    if isinstance(raw_scenes, list):
        seen_ids = set()
        for idx, sc in enumerate(raw_scenes):
            norm_sc = _normalize_scene(sc, idx, len(raw_scenes), raw_footage_str, cap_style)
            if norm_sc["id"] in seen_ids:
                norm_sc["id"] = max(seen_ids, default=0) + 1
            seen_ids.add(norm_sc["id"])
            scenes.append(norm_sc)

    raw_music = out.get("music") if isinstance(out.get("music"), dict) else {}
    music_choice = str(raw_music.get("choice") or "lofi").strip().lower()
    if music_choice not in VALID_MUSIC_CHOICES:
        music_choice = "lofi"
    music_file = raw_music.get("file")
    music_file_str = str(music_file).strip() if isinstance(music_file, str) and music_file.strip() else None
    if music_choice == "none":
        music_file_str = None
    music_vol = round(max(0.0, min(1.0, _coerce_float(raw_music.get("volume"), 0.15))), 3)
    music = {
        "choice": music_choice,
        "file": music_file_str,
        "volume": music_vol,
        "license_meta": _normalize_license_meta(raw_music.get("license_meta")),
    }

    raw_opts = out.get("render_options") if isinstance(out.get("render_options"), dict) else {}
    target_lufs = _coerce_float(raw_opts.get("target_lufs"), -14.0)
    target_lufs = max(-30.0, min(-5.0, target_lufs))
    if target_lufs.is_integer():
        target_lufs = int(target_lufs)
    qual = str(raw_opts.get("export_quality") or "1080p").strip().lower()
    if qual not in ("720p", "1080p"):
        qual = "1080p"
    render_options = {
        "progress_bar": bool(raw_opts.get("progress_bar", True)),
        "viewfinder_brackets": bool(raw_opts.get("viewfinder_brackets", True)),
        "safe_zones": bool(raw_opts.get("safe_zones", False)),
        "export_quality": qual,
        "normalize_audio": bool(raw_opts.get("normalize_audio", True)),
        "target_lufs": target_lufs,
        "enhance_voice": bool(raw_opts.get("enhance_voice", True)),
        "language_polish": bool(raw_opts.get("language_polish", True)),
        "remove_fillers": bool(
            raw_opts.get("remove_fillers", brief.get("remove_fillers", out.get("remove_fillers", False)))
        ),
    }

    wf_mode = str(out.get("workflow_mode") or ("raw_broll" if raw_footage_str else "brief_ai")).strip().lower()
    if wf_mode not in VALID_WORKFLOW_MODES:
        wf_mode = "raw_broll" if raw_footage_str else "brief_ai"

    raw_brolls = out.get("broll_clips") if isinstance(out.get("broll_clips"), list) else []
    raw_suggestions = out.get("broll_suggestions") if isinstance(out.get("broll_suggestions"), list) else []

    raw_qa = out.get("qa_report") if isinstance(out.get("qa_report"), dict) else {}
    qa_checks = raw_qa.get("checks") if isinstance(raw_qa.get("checks"), list) else []
    qa_report = {
        "passed": bool(raw_qa.get("passed", False)),
        "checks": copy.deepcopy(qa_checks),
    }

    result: Dict[str, Any] = {
        "version": SCHEMA_VERSION,
        "workflow_mode": wf_mode,
        "brief": brief,
        "format": fmt,
        "raw_footage": raw_footage_str,
        "reference": reference,
        "scenes": scenes,
        "music": music,
        "captions": captions,
        "render_options": render_options,
        "qa_report": qa_report,
    }
    if isinstance(out.get("research"), dict):
        result["research"] = copy.deepcopy(out["research"])
    if out.get("project_id"):
        result["project_id"] = str(out["project_id"])[:64]
    if out.get("owner_id"):
        result["owner_id"] = str(out["owner_id"])[:64]
    if out.get("project_title"):
        result["project_title"] = str(out["project_title"])[:160]
    if isinstance(out.get("asr_status"), dict):
        result["asr_status"] = copy.deepcopy(out["asr_status"])
    if isinstance(out.get("transcript"), str):
        result["transcript"] = out["transcript"]
    if raw_brolls:
        result["broll_clips"] = copy.deepcopy(raw_brolls)
    if raw_suggestions:
        result["broll_suggestions"] = copy.deepcopy(raw_suggestions)
    return result


def _probe_mp4(output_mp4: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Run ffprobe on output_mp4 and return parsed JSON or error message."""
    if not os.path.exists(output_mp4):
        return None, f"MP4 file not found: {output_mp4}"
    if os.path.getsize(output_mp4) < 1024:
        return None, f"MP4 file is too small ({os.path.getsize(output_mp4)} bytes)"
    cmd = [FFPROBE_BIN, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", output_mp4]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=15)
        return json.loads(res.stdout), None
    except Exception as exc:
        return None, f"ffprobe failed: {exc}"


def _probe_audio_mean_db(output_mp4: str) -> Optional[float]:
    """Quickly inspect audio mean volume via ffmpeg volumedetect."""
    cmd = [FFMPEG_BIN, "-v", "info", "-i", output_mp4, "-vn", "-af", "volumedetect", "-f", "null", "-"]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        match = re.search(r"mean_volume:\s*([-\d\.]+)\s*dB", res.stderr)
        if match:
            return float(match.group(1))
    except Exception:
        pass
    return None


def _check_hook(scenes: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not scenes:
        return {
            "id": "hook_within_3s",
            "name": "Hook Within 3s",
            "passed": False,
            "status": "fail",
            "detail": "Timeline has no scenes.",
        }
    first = scenes[0]
    role = str(first.get("beat_role") or "").lower()
    dur = _coerce_float(first.get("duration"), 0.0)
    has_hook_content = bool(
        str(first.get("on_screen_text") or "").strip()
        or str(first.get("voiceover_text") or "").strip()
        or (isinstance(first.get("card_data"), dict) and any(first["card_data"].values()))
    )
    ok = role == "hook" and 0.5 <= dur <= 3.0 and has_hook_content
    if role != "hook":
        detail = f"Scene 1 beat_role is '{role}' (expected 'hook')."
    elif dur > 3.0 or dur < 0.5:
        detail = f"Hook duration is {dur:.2f}s (must be 0.5s - 3.0s)."
    elif not has_hook_content:
        detail = "Hook scene has no voiceover or on-screen text."
    else:
        detail = f"Hook beat is {dur:.2f}s (<= 3.0s) with hook copy present."
    return {
        "id": "hook_within_3s",
        "name": "Hook Within 3s",
        "passed": ok,
        "status": "pass" if ok else "fail",
        "detail": detail,
    }


def _check_safe_area(scenes: List[Dict[str, Any]], fmt: Dict[str, Any]) -> Dict[str, Any]:
    w = _coerce_int(fmt.get("width"), 1080)
    h = _coerce_int(fmt.get("height"), 1920)
    safe = get_safe_area(w, h)
    issues: List[str] = []

    for idx, sc in enumerate(scenes):
        sid = sc.get("id", idx + 1)
        box = sc.get("text_box")
        if isinstance(box, dict):
            left = _coerce_int(box.get("left"), safe["left"])
            right = _coerce_int(box.get("right"), safe["right"])
            top = _coerce_int(box.get("top"), safe["top"])
            bottom = _coerce_int(box.get("bottom"), safe["bottom"])
            if left < safe["left"] or right > safe["right"] or top < safe["top"] or bottom > safe["bottom"]:
                issues.append(f"Scene {sid} text_box ({left},{top})-({right},{bottom}) exceeds safe zone")

        on_screen = str(sc.get("on_screen_text") or "").strip()
        callout = str(sc.get("ui_callout") or "").strip()
        if len(on_screen) > 72:
            issues.append(f"Scene {sid} on_screen_text ({len(on_screen)} chars) exceeds 72-char safe wrap bound")
        if len(callout) > 48:
            issues.append(f"Scene {sid} ui_callout ({len(callout)} chars) exceeds 48-char pill bound")
        card_data = sc.get("card_data")
        if isinstance(card_data, dict) and isinstance(card_data.get("items"), list):
            items = card_data["items"]
            if len(items) > 6:
                issues.append(f"Scene {sid} checklist has {len(items)} items (max 6 for safe height)")
            for item in items:
                if len(str(item)) > 54:
                    issues.append(f"Scene {sid} checklist item exceeds 54 chars")
                    break

    ok = len(issues) == 0
    detail = (
        f"All copy and boxes fit safe zone x=[{safe['left']},{safe['right']}] y=[{safe['top']},{safe['bottom']}] on {w}x{h}."
        if ok
        else "; ".join(issues[:3])
    )
    return {
        "id": "safe_area_bounds",
        "name": "Safe-Area Text Bounds",
        "passed": ok,
        "status": "pass" if ok else "fail",
        "detail": detail,
    }


def _estimate_word_count(text: str) -> float:
    """Count words for space-separated languages and approximate CJK word units."""
    stripped = (text or "").strip()
    if not stripped:
        return 0.0
    parts = stripped.split()
    if len(parts) == 1 and len(stripped) > 8:
        # Non-space scripts (e.g. Japanese): ~2.5 chars per word unit
        return len(stripped) / 2.5
    return float(len(parts))


def _check_text_readability(
    scenes: List[Dict[str, Any]],
    captions: Dict[str, Any],
    fmt: Dict[str, Any],
    brief: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    w = _coerce_int(fmt.get("width"), 1080)
    h = _coerce_int(fmt.get("height"), 1920)
    safe = get_safe_area(w, h)
    issues: List[str] = []

    if isinstance(brief, dict) and brief.get("theme"):
        theme = str(brief.get("theme")).strip().lower()
        if theme not in VALID_THEMES:
            issues.append(f"Unknown brief.theme '{theme}'")

    if not scenes:
        issues.append("No scenes to evaluate text readability")

    font_size = captions.get("font_size")
    if font_size is not None and _coerce_int(font_size, 0) < safe["min_font_size"]:
        issues.append(f"Caption font_size {font_size}px < minimum {safe['min_font_size']}px")

    visual_text_count = 0
    for idx, sc in enumerate(scenes):
        sid = sc.get("id", idx + 1)
        on_screen = str(sc.get("on_screen_text") or "").strip()
        keyword = str(sc.get("keyword_highlight") or "").strip()
        vo = str(sc.get("voiceover_text") or "").strip()
        dur = max(_coerce_float(sc.get("duration"), 1.0), 0.1)
        anim = str(sc.get("textAnim") or "two-tier-lime")

        if on_screen or keyword:
            visual_text_count += 1
        if len(on_screen.split()) > 12:
            issues.append(f"Scene {sid} on_screen_text has {len(on_screen.split())} words (max 12 for quick scan)")
        if len(keyword.split()) > 4:
            issues.append(f"Scene {sid} keyword_highlight has {len(keyword.split())} words (max 4)")
        if anim not in VALID_TEXT_ANIMS:
            issues.append(f"Scene {sid} invalid textAnim '{anim}'")
        if vo and (_estimate_word_count(vo) / dur) > 5.0:
            issues.append(f"Scene {sid} voiceover pacing {_estimate_word_count(vo)/dur:.1f} wps exceeds 5.0 wps")

    if scenes and visual_text_count == 0 and not captions.get("enabled", True):
        issues.append("No on-screen text and captions are disabled")

    ok = len(issues) == 0
    detail = (
        f"{visual_text_count}/{len(scenes)} scenes have punchy readable copy within scan-time limits."
        if ok
        else "; ".join(issues[:3])
    )
    return {
        "id": "text_readability",
        "name": "Text Readability & Size",
        "passed": ok,
        "status": "pass" if ok else "fail",
        "detail": detail,
    }


def _check_audio_music_balance(
    scenes: List[Dict[str, Any]],
    music: Dict[str, Any],
    render_options: Dict[str, Any],
    probe_data: Optional[Dict[str, Any]],
    output_mp4: Optional[str],
    reference: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    issues: List[str] = []
    choice = str(music.get("choice") or "").strip().lower()
    if choice not in VALID_MUSIC_CHOICES:
        issues.append(f"Invalid music.choice '{choice}'")

    if isinstance(reference, dict) and reference:
        stype = str(reference.get("source_type") or "none").strip().lower()
        rmode = str(reference.get("mode") or "none").strip().lower()
        if stype not in VALID_REF_SOURCE_TYPES:
            issues.append(f"Invalid reference.source_type '{stype}'")
        if rmode not in VALID_REF_MODES:
            issues.append(f"Invalid reference.mode '{rmode}'")
        if _coerce_float(reference.get("bpm"), 0.0) < 0.0:
            issues.append("reference.bpm cannot be negative")
        if _coerce_float(reference.get("viral_drop_start"), 0.0) < 0.0:
            issues.append("reference.viral_drop_start cannot be negative")
        beats = reference.get("beat_times")
        if isinstance(beats, list) and any(_coerce_float(b, -1.0) < 0.0 for b in beats):
            issues.append("reference.beat_times contains negative timestamp")

    vol = _coerce_float(music.get("volume"), -1.0)
    has_speech = any(
        bool(str(sc.get("voiceover_text") or "").strip()) or sc.get("asset_type") == "user_clip"
        for sc in scenes
    )
    if choice != "none":
        if has_speech and not (0.05 <= vol <= 0.25):
            issues.append(f"Music volume {vol:.2f} outside 0.05-0.25 speech balance range")
        elif not has_speech and not (0.0 <= vol <= 1.0):
            issues.append(f"Music volume {vol:.2f} out of range [0.0, 1.0]")

    norm_audio = bool(render_options.get("normalize_audio", False))
    target_lufs = _coerce_float(render_options.get("target_lufs"), 0.0)
    if not norm_audio:
        issues.append("render_options.normalize_audio is disabled (expected -14 LUFS normalization)")
    elif not (-16.0 <= target_lufs <= -12.0):
        issues.append(f"target_lufs={target_lufs} outside broadcast range [-16, -12]")

    audio_note = ""
    if output_mp4 and probe_data:
        audio_streams = [s for s in probe_data.get("streams", []) if s.get("codec_type") == "audio"]
        if (has_speech or choice != "none") and not audio_streams:
            issues.append("Rendered MP4 contains no audio stream")
        elif audio_streams:
            mean_db = _probe_audio_mean_db(output_mp4)
            if mean_db is not None:
                audio_note = f", measured mean={mean_db:.1f} dB"
                if mean_db < -65.0 and (has_speech or choice != "none"):
                    issues.append(f"Audio track appears silent (mean_volume={mean_db:.1f} dB)")

    ok = len(issues) == 0
    detail = (
        f"music={choice} (vol={vol:.2f}), normalize={norm_audio} (target={target_lufs} LUFS){audio_note}."
        if ok
        else "; ".join(issues[:3])
    )
    return {
        "id": "audio_music_balance",
        "name": "Audio & Music Balance",
        "passed": ok,
        "status": "pass" if ok else "fail",
        "detail": detail,
    }


def _check_captions_sync(
    scenes: List[Dict[str, Any]],
    captions: Dict[str, Any],
    output_mp4: Optional[str],
) -> Dict[str, Any]:
    enabled = bool(captions.get("enabled", False))
    style = str(captions.get("style") or "")
    timestamps = captions.get("word_timestamps")
    total_dur = sum(max(_coerce_float(sc.get("duration"), 0.0), 0.0) for sc in scenes)
    issues: List[str] = []

    if not enabled:
        return {
            "id": "captions_sync",
            "name": "Captions Sync & Present",
            "passed": True,
            "status": "pass",
            "detail": "Captions disabled by user toggle (clean caption-free render).",
        }
    if style not in VALID_TEXT_ANIMS:
        issues.append(f"Unsupported caption style '{style}'")

    has_any_text = any(
        bool(str(sc.get("on_screen_text") or "").strip()) or bool(str(sc.get("voiceover_text") or "").strip())
        for sc in scenes
    )
    has_vo_audio = any(bool(sc.get("voiceover_audio")) for sc in scenes)

    if isinstance(timestamps, list) and len(timestamps) > 0:
        prev_start = -1.0
        for i, item in enumerate(timestamps):
            if not isinstance(item, dict):
                issues.append(f"word_timestamps[{i}] is not a dict")
                break
            st = _coerce_float(item.get("start"), -1.0)
            en = _coerce_float(item.get("end"), -1.0)
            word = str(item.get("word") if item.get("word") is not None else item.get("text") or "").strip()
            if not word:
                issues.append(f"word_timestamps[{i}] missing word text")
                break
            if st < 0 or en < st:
                issues.append(f"word_timestamps[{i}] invalid timing start={st}, end={en}")
                break
            if st + 1e-3 < prev_start:
                issues.append(f"word_timestamps[{i}] out of order ({st} < {prev_start})")
                break
            if total_dur > 0 and en > total_dur + 1.5:
                issues.append(f"word_timestamps[{i}] end={en:.2f}s exceeds timeline duration {total_dur:.2f}s")
                break
            prev_start = st
    else:
        if has_any_text and (output_mp4 is not None or has_vo_audio):
            issues.append("captions.word_timestamps empty while audio/render output is present")
        elif not has_any_text:
            issues.append("No caption or voiceover text found in scenes")

    ok = len(issues) == 0
    if ok:
        ts_count = len(timestamps) if isinstance(timestamps, list) else 0
        detail = (
            f"Captions enabled ({style}), {ts_count} synced word timestamps across {total_dur:.2f}s."
            if ts_count > 0
            else f"Captions enabled ({style}); storyboard scene copy ready for timestamp sync."
        )
    else:
        detail = "; ".join(issues[:3])
    return {
        "id": "captions_sync",
        "name": "Captions Sync & Present",
        "passed": ok,
        "status": "pass" if ok else "fail",
        "detail": detail,
    }


def _is_valid_license_meta(meta: Any) -> Tuple[bool, str]:
    if not isinstance(meta, dict):
        return False, "missing license_meta dict"
    source = str(meta.get("source") or "").strip()
    lic = str(meta.get("license") or "").strip()
    rec = str(meta.get("recorded_at") or "").strip()
    if not source or source.lower() in ("pending", "pending_resolution", "unknown"):
        return False, f"invalid source='{source}'"
    if not lic or lic.lower() in ("pending", "unknown"):
        return False, f"invalid license='{lic}'"
    if not rec:
        return False, "missing recorded_at"
    if "url" not in meta:
        return False, "missing url field"
    return True, "ok"


def _check_license_tracking(scenes: List[Dict[str, Any]], music: Dict[str, Any]) -> Dict[str, Any]:
    issues: List[str] = []
    if not scenes:
        issues.append("No scenes present to verify asset licenses")

    for idx, sc in enumerate(scenes):
        sid = sc.get("id", idx + 1)
        ok, reason = _is_valid_license_meta(sc.get("license_meta"))
        if not ok:
            issues.append(f"Scene {sid} ({sc.get('asset_type', '?')}): {reason}")

    choice = str(music.get("choice") or "none").strip().lower()
    if choice != "none":
        ok_m, reason_m = _is_valid_license_meta(music.get("license_meta"))
        if not ok_m:
            issues.append(f"Music ({choice}): {reason_m}")

    ok = len(issues) == 0
    detail = (
        f"License metadata recorded on all {len(scenes)} scene asset(s)"
        + (f" + music ({choice})." if choice != "none" else ".")
        if ok
        else "; ".join(issues[:3])
    )
    return {
        "id": "license_tracking",
        "name": "License Metadata Tracked",
        "passed": ok,
        "status": "pass" if ok else "fail",
        "detail": detail,
    }


def _check_mp4_spec(
    scenes: List[Dict[str, Any]],
    music: Dict[str, Any],
    output_mp4: Optional[str],
    probe_data: Optional[Dict[str, Any]],
    probe_err: Optional[str],
) -> Dict[str, Any]:
    expected_dur = sum(max(_coerce_float(sc.get("duration"), 0.0), 0.0) for sc in scenes)
    if output_mp4 is None:
        ok = expected_dur > 0 and len(scenes) > 0
        return {
            "id": "mp4_spec",
            "name": "MP4 Stream & Spec",
            "passed": ok,
            "status": "skipped" if ok else "fail",
            "detail": (
                f"No output_mp4 supplied (pre-render storyboard; expected ~{expected_dur:.2f}s)."
                if ok
                else "No output_mp4 supplied and timeline has zero duration."
            ),
        }

    if probe_err or not probe_data:
        return {
            "id": "mp4_spec",
            "name": "MP4 Stream & Spec",
            "passed": False,
            "status": "fail",
            "detail": probe_err or "Failed to probe output MP4.",
        }

    issues: List[str] = []
    streams = probe_data.get("streams", [])
    v_streams = [s for s in streams if s.get("codec_type") == "video"]
    a_streams = [s for s in streams if s.get("codec_type") == "audio"]

    if not v_streams:
        issues.append("No video stream found")
        v_codec = "none"
        pix_fmt = "none"
    else:
        v = v_streams[0]
        v_codec = str(v.get("codec_name") or "")
        pix_fmt = str(v.get("pix_fmt") or "")
        vw = _coerce_int(v.get("width"), 0)
        vh = _coerce_int(v.get("height"), 0)
        if v_codec != "h264":
            issues.append(f"Video codec is '{v_codec}' (expected 'h264')")
        if pix_fmt != "yuv420p":
            issues.append(f"Pixel format is '{pix_fmt}' (expected 'yuv420p')")
        if vw <= 0 or vh <= 0:
            issues.append(f"Invalid video dimensions {vw}x{vh}")

    needs_audio = (
        str(music.get("choice") or "none").lower() != "none"
        or any(
            bool(str(sc.get("voiceover_text") or "").strip())
            or sc.get("asset_type") == "user_clip"
            or str(sc.get("sfx") or "none").lower() != "none"
            for sc in scenes
        )
    )
    a_codec = "none"
    if needs_audio and not a_streams:
        issues.append("No audio stream found")
    elif a_streams:
        a = a_streams[0]
        a_codec = str(a.get("codec_name") or "")
        sample_rate = _coerce_int(a.get("sample_rate"), 0)
        if a_codec != "aac":
            issues.append(f"Audio codec is '{a_codec}' (expected 'aac')")
        if sample_rate < 22050:
            issues.append(f"Low audio sample_rate={sample_rate}")

    mp4_dur = _coerce_float(probe_data.get("format", {}).get("duration"), 0.0)
    if mp4_dur <= 0.2:
        issues.append(f"MP4 duration is invalid ({mp4_dur:.2f}s)")
    elif expected_dur > 0:
        # Allow xfade overlap reduction up to ~0.6s per transition or 35% margin
        num_xfades = sum(1 for sc in scenes[1:] if str(sc.get("transition") or "cut").lower() != "cut")
        tolerance = max(2.5, num_xfades * 0.8 + 0.25 * expected_dur)
        if abs(mp4_dur - expected_dur) > tolerance or mp4_dur < expected_dur * 0.45:
            issues.append(f"MP4 duration {mp4_dur:.2f}s mismatches expected {expected_dur:.2f}s")

    ok = len(issues) == 0
    detail = (
        f"MP4 verified: {v_codec}/{pix_fmt}, audio={a_codec}, duration={mp4_dur:.2f}s (expected ~{expected_dur:.2f}s)."
        if ok
        else "; ".join(issues[:3])
    )
    return {
        "id": "mp4_spec",
        "name": "MP4 Stream & Spec",
        "passed": ok,
        "status": "pass" if ok else "fail",
        "detail": detail,
    }


def _check_aspect_ratio(
    brief: Dict[str, Any],
    fmt: Dict[str, Any],
    probe_data: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    platform = normalize_platform(brief.get("platform"))
    w = _coerce_int(fmt.get("width"), 0)
    h = _coerce_int(fmt.get("height"), 0)
    issues: List[str] = []

    if w <= 0 or h <= 0:
        issues.append(f"Invalid format dimensions {w}x{h}")
    else:
        ratio = w / float(h)
        if platform == "youtube_16_9":
            target_ratio = 16.0 / 9.0
            if abs(ratio - target_ratio) > 0.03:
                issues.append(f"Format {w}x{h} (ratio {ratio:.3f}) is not 16:9 for {platform}")
        else:
            target_ratio = 9.0 / 16.0
            if abs(ratio - target_ratio) > 0.03:
                issues.append(f"Format {w}x{h} (ratio {ratio:.3f}) is not 9:16 for {platform}")

    if probe_data:
        v_streams = [s for s in probe_data.get("streams", []) if s.get("codec_type") == "video"]
        if v_streams:
            vw = _coerce_int(v_streams[0].get("width"), 0)
            vh = _coerce_int(v_streams[0].get("height"), 0)
            if (vw, vh) != (w, h):
                issues.append(f"Rendered MP4 dimensions {vw}x{vh} != timeline format {w}x{h}")

    ok = len(issues) == 0
    detail = (
        f"Format {w}x{h} matches {platform} ({'16:9' if platform == 'youtube_16_9' else '9:16'})."
        if ok
        else "; ".join(issues[:3])
    )
    return {
        "id": "aspect_ratio",
        "name": "Aspect Ratio Validation",
        "passed": ok,
        "status": "pass" if ok else "fail",
        "detail": detail,
    }


def run_qa_checks(timeline: dict, output_mp4: Optional[str] = None) -> dict:
    """Run the 8-point QA checklist on a timeline and optional rendered MP4."""
    if not isinstance(timeline, dict):
        raise TypeError("timeline must be a dict")

    brief = timeline.get("brief") if isinstance(timeline.get("brief"), dict) else {}
    fmt = timeline.get("format") if isinstance(timeline.get("format"), dict) else {}
    reference = timeline.get("reference") if isinstance(timeline.get("reference"), dict) else {}
    scenes = timeline.get("scenes") if isinstance(timeline.get("scenes"), list) else []
    music = timeline.get("music") if isinstance(timeline.get("music"), dict) else {}
    captions = timeline.get("captions") if isinstance(timeline.get("captions"), dict) else {}
    render_options = timeline.get("render_options") if isinstance(timeline.get("render_options"), dict) else {}

    probe_data: Optional[Dict[str, Any]] = None
    probe_err: Optional[str] = None
    if output_mp4 is not None:
        probe_data, probe_err = _probe_mp4(output_mp4)

    checks = [
        _check_hook(scenes),
        _check_safe_area(scenes, fmt),
        _check_text_readability(scenes, captions, fmt, brief=brief),
        _check_audio_music_balance(scenes, music, render_options, probe_data, output_mp4, reference=reference),
        _check_captions_sync(scenes, captions, output_mp4),
        _check_license_tracking(scenes, music),
        _check_mp4_spec(scenes, music, output_mp4, probe_data, probe_err),
        _check_aspect_ratio(brief, fmt, probe_data),
    ]

    passed_count = sum(1 for c in checks if c["passed"])
    all_passed = passed_count == len(checks)
    return {
        "passed": all_passed,
        "passed_count": passed_count,
        "total_checks": len(checks),
        "checked_at": utc_now_iso(),
        "checks": checks,
    }
