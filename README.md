# Pilot AI / BrandPilot AI

An AI-powered **social media management, creator intelligence, and autonomous video editing SaaS platform**.

- **Production Frontend (Vercel):** https://brandpilot-ai-gamma.vercel.app/
- **Main BrandPilot SaaS Portal (`/`):** Creator Brain, 30-Day AI Content Calendar, Instagram Insights & Socials, Trending Reels/Shorts & Audio Discovery, Script Studio, Deal Desk, and Media Kit (`static/brandpilot.html`).
- **Pilot AI Video Director Studio (`/studio`):** Full multi-scene AI video editor with chunked Whisper ASR, dialogue-preserving Talking Head editing, Auto Pilot 2.0, scene-level 4-source B-Roll controls, Captik word-level captions (`.SRT` / `.ASS`), Premiere/Resolve `.XML` export, and FFmpeg MP4 rendering (`static/index.html`).

---

## 1. System Architecture

```text
┌─────────────────────────────────────────────────────────────────────────┐
│                       Vercel Edge / Static Hosting                      │
│   /            -> public/index.html         (static/brandpilot.html)    │
│   /studio      -> public/studio/index.html  (static/index.html)         │
│   /api/*, /uploads/*, /exports/*, /kit/*, /scope/*                      │
│                -> Rewritten to Railway Backend Service                  │
└───────────────────────────────────┬─────────────────────────────────────┘
                                    │ HTTPS
                                    ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                Python 3.12 Backend (server.py on Railway)               │
│                                                                         │
│  ┌──────────────────────┐  ┌──────────────────────┐  ┌───────────────┐ │
│  │ Auth & Security      │  │ Video & AI Pipeline  │  │ Creator Intel │ │
│  │ - kalaos_backend.py  │  │ - brief_pipeline.py  │  │ - intel_api.py│ │
│  │ - security_utils.py  │  │ - asr_engine.py      │  │ - intel_db.py │ │
│  │ - HMAC Signed URLs   │  │ - assets_audio.py    │  │ - composio    │ │
│  │ - SSRF / MIME Guards │  │ - motion_renderer.py │  │ - IG Insights │ │
│  └──────────────────────┘  └──────────┬───────────┘  └───────────────┘ │
│                                       ▼                                 │
│  ┌──────────────────────────────────────────────────────────────────┐   │
│  │ Persistent Tenant Storage (data/) & Bounded Render Queue          │  │
│  │ - SQLite DB (intel_db.py: projects, assets, exports, ig_cache)    │  │
│  │ - Per-tenant files: data/tenants/<owner_id>/raw, broll, exports   │  │
│  │ - ThreadPoolExecutor (max_workers=2) + Job Cancellation Events    │  │
│  └──────────────────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## 2. Core Features & Workflows

### A. Video Editing & Auto Pilot 2.0 (`/studio`)
1. **Progressive Mode Selection:**
   - **Auto Pilot (Recommended):** `POST /api/autopilot/analyze` inspects source video duration, dimensions, audio presence, speech segments, silence density (`silence_trimmable_sec`), words-per-minute, and topic/goal to recommend an editing style (`Talking Head`, `Creative Edit`, `Documentary`, or `Explainer`), caption style, cut suggestions, and aspect ratio while preserving 100% of original spoken dialogue.
   - **Manual Style Presets & Advanced Controls:** Choose explicit presets and expand advanced options (`trim_silences`, `remove_fillers`, `enhance_voice`, `language_polish`, explicit `rewrite_script` opt-in).
2. **Script Preservation & Chunked Whisper ASR (`asr_engine.py`):**
   - Large videos are split and transcribed in chunks with accurate timeline offsets preserved across chunks.
   - Spoken dialogue from the uploaded raw video is treated as the source of truth; unauthorized replacement scripts are never inserted unless `rewrite_script` is explicitly requested by the user.
3. **Scene-Level 4-Source B-Roll System (`assets_audio.py`, `static/index.html`):**
   - Add, replace, remove, trim (`source_start`), toggle original dialogue retention (`preserve_original_audio`), and preview B-roll directly per scene card.
   - Four supported sources per scene:
     1. Personal media upload (`/api/upload_broll`)
     2. Workspace media library (`/api/broll/library`)
     3. Stock footage search (`/api/broll/search` via Pexels / Pixabay)
     4. AI-powered contextual B-roll suggestions (`/api/broll/suggest`)
4. **Formats, Captions & Exports (`timeline_schema.py`, `motion_renderer.py`):**
   - Supported output ratios:
     - `9:16` (`1080×1920` — Instagram Reels / YouTube Shorts)
     - `16:9` (`1920×1080` — YouTube Landscape)
     - `1:1` (`1080×1080` — Square Social Feed)
     - `4:5` (`1080×1350` — Portrait Social Feed)
   - Quality scaling (`1080p` Full HD or `720p` Fast Export), safe-zone overlays (`safe_zones`), `-14 LUFS` loudness normalization, word-timed `.SRT` / `.ASS` captions, motion contact sheets, and Premiere/DaVinci Resolve `.XML` timeline export (`/api/export/xml`).
   - Built-in Undo/Redo (`Ctrl/Cmd+Z`, `Ctrl/Cmd+Shift+Z`), multi-project switcher, project duplication, and auto-saved server persistence (`studio_projects`).

### B. BrandPilot SaaS Dashboard & Creator Intelligence (`/`)
- **Instagram & Social OAuth (`composio_service.py`, `kalaos_backend.py`):** Connect Instagram Business/Creator and YouTube accounts via Composio OAuth or direct Meta Graph API; includes token verification, cached sync status, retry/reconnect flows, and unavailable-metric handling without fabricated analytics.
- **30-Day AI Content Calendar (`intel_calendar.py`):** Analyzes connected accounts, public Instagram profile links, or niche/tone prompts to build structured multi-day content plans exportable to scripts/videos.
- **Trending Reels, Shorts & Audio Discovery (`intel_sources.py`, `intel_api.py`):** Genre/niche/region discovery with AI hook breakdown and one-click handoff into Script Studio or Video Studio.
- **Creator Collaborations (`static/brandpilot.html`, `kalaos_backend.py`):** Deal Desk, shareable creator Media Kits (`/kit`), and 128-bit scoped collaboration links (`/scope`).

---

## 3. Multi-Tenant Security, Isolation & Quotas

Implemented across `security_utils.py`, `kalaos_backend.py`, `intel_db.py`, and `server.py`:

- **Session & Registered Auth Isolation:**
  - Guest Studio sessions bootstrap via `POST /api/studio/session` (signed HMAC `X-Studio-Session` token scoped to a `gst_<id>` workspace).
  - Registered users authenticate via `Authorization: Bearer <token>` (`usr_<id>`).
  - Protected studio, project, job, media, and account endpoints validate `owner_id` ownership on every request and block cross-tenant reads/writes/cancellations (`401`/`403`/`404`).
  - Logging out in `static/brandpilot.html` clears both account auth (`bp_token`, `brandpilot_token`) and local studio state (`pilot_studio_project_v1`, `pilot_studio_session_v1`).
- **Expiring HMAC-Signed Media URLs:**
  - Uploaded raw videos, B-roll files, and exported MP4/SRT/ASS/XML assets live under `data/tenants/<owner_id>/` and are served only with valid HMAC-SHA256 `?uid=&exp=&sig=` signatures (14,400s TTL), `X-Content-Type-Options: nosniff`, `CSP: sandbox` (on media files), and traversal checks. Unsigned requests receive `403`.
- **Upload & URL Hardening (`security_utils.py`):**
  - Rejects SVG/HTML/script payloads and validates real container magic bytes + FFprobe/OpenCV decoding (`validate_media_upload`), returning `415` on invalid uploads.
  - `is_safe_public_http_url` resolves DNS and blocks loopback, link-local (`169.254.169.254`), private RFC1918, multicast, and non-HTTP(S) schemes before `yt-dlp` or remote media downloads (`422`).
- **Secret Redaction & CORS:**
  - `redact_sensitive` scrubs Bearer tokens, API keys, and signatures from error responses and structured error IDs (`_send_error_json`).
  - CORS restricts cross-origin requests to configured production origins plus `localhost` / `127.0.0.1`.
- **Quotas & Render Worker Pool (`server.py`):**
  - Max single upload size: `250 MB` (`MAX_UPLOAD_BYTES`)
  - Max workspace storage per tenant: `1.5 GB` (`MAX_TENANT_STORAGE_BYTES`)
  - Daily render quota tracking (`25` renders/day checked against tenant export records)
  - Bounded `ThreadPoolExecutor(max_workers=2)` with duplicate-job prevention, scratch cleanup, and cooperative cancellation (`POST /api/job/<id>/cancel`).

---

## 4. Repository Structure

```text
.
├── server.py                     # Main HTTP API server, tenant media handler, job executor
├── security_utils.py             # HMAC URL signing, SSRF URL guard, upload inspection, redaction
├── kalaos_backend.py             # Registered & guest auth, IG Graph/Composio sync, kit/scope, GD/export/delete
├── intel_db.py                   # SQLite persistence (studio_projects, studio_assets, studio_exports, IG & intel cache)
├── intel_api.py                  # /api/intel/* and /api/composio/* endpoint router
├── intel_calendar.py             # 30-day AI content calendar generator
├── intel_sources.py              # YouTube & Instagram discovery connectors
├── composio_service.py           # Composio OAuth & Instagram/YouTube API wrapper
├── brief_pipeline.py             # Storyboard generation, Auto Pilot 2.0, clipper, copilot & B-roll suggestions
├── timeline_schema.py            # Canonical timeline schema, formats (9:16, 16:9, 1:1, 4:5), QA checks
├── motion_renderer.py            # FFmpeg/OpenCV timeline video renderer & multi-scene compositor
├── assets_audio.py               # B-roll/stock asset resolver, voice preview TTS, audio ducking & mastering
├── asr_engine.py                 # Chunked Whisper ASR & timestamp preservation
├── reference_extractor.py        # Reference video/audio extraction via yt-dlp + SSRF guard
├── llm_router.py                 # Multi-provider LLM/Whisper routing & fallback logic
├── live_research.py              # Topic/trend research utilities
├── engine.py                     # Core pipeline utilities
├── static/
│   ├── brandpilot.html           # Main BrandPilot SaaS web app (served at /)
│   ├── index.html                # Pilot AI Video Director Studio (served at /studio)
│   ├── intel_studio.js           # Creator Intelligence, Calendar & IG Insights UI logic
│   └── kalaos.html               # Alternate workspace UI shell
├── assets/
│   ├── procedural_bg.py          # Procedural motion background generator
│   ├── music/                    # Bundled royalty-free background loops (lofi_chill.wav, phonk_hustle.wav)
│   └── sfx/                      # 20 bundled transition & UI SFX WAV assets
├── Dockerfile                    # Container image (Python 3.12-slim + FFmpeg + Chromium + fonts)
├── requirements.txt              # Python dependencies
├── start.sh                      # Local Mac/Linux startup script
├── vercel.json                   # Vercel build/static mapping & Railway reverse-proxy rewrites
├── railway.json                  # Railway Dockerfile deploy & /api/health check config
├── fly.toml                      # Optional Fly.io config
├── render.yaml                   # Optional Render.com config
├── .env.example                  # Documented environment variable template
├── .gitignore                    # Excludes .env, api_keys.json, cookies.txt, data/, uploads/, exports/, venv/
├── BrandPilot_AI_Complete_Documentation.pdf
└── BrandPilot_AI_Presentation.pptx
```

---

## 5. API Reference (Summary)

### Studio Auth, Projects & Account
| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `POST` | `/api/studio/session` | Bootstrap anonymous guest studio session (`gst_*` HMAC token) |
| `POST` | `/api/register`, `/api/login` | Register or log in to a full BrandPilot user account (`usr_*`) |
| `GET` / `POST` | `/api/projects` | List tenant studio projects or save/create a project |
| `GET` / `PATCH` / `DELETE` | `/api/projects/<id>` | Load (with revision history), rename/update, or delete a project |
| `POST` | `/api/projects/<id>/duplicate` | Duplicate an existing studio project within the owner's workspace |
| `GET` | `/api/draft/latest` | Load latest saved timeline draft for the current owner |
| `GET` | `/api/exports`, `/api/usage` | List owner export history and current storage/render quota usage |
| `GET` / `POST` | `/api/account/export`, `/api/account/delete` | Export user data JSON or permanently delete registered account & workspace data |

### Video Processing, B-Roll & Rendering
| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `POST` | `/api/upload`, `/api/upload_broll` | Upload raw talking-head video or B-roll assets (magic-byte + FFprobe validated) |
| `GET` | `/api/broll/library`, `DELETE /api/assets/<id>` | List or remove uploaded workspace media assets |
| `POST` | `/api/broll/suggest`, `/api/broll/search` | AI scene B-roll ideas & stock video search |
| `POST` | `/api/autopilot/analyze` | Auto Pilot 2.0 video/audio analysis & editing style recommendation |
| `POST` | `/api/storyboard` | Generate storyboard from brief or uploaded raw video (chunked ASR, original script preserved) |
| `POST` | `/api/storyboard/edit`, `/api/copilot/edit` | Apply scene/B-roll edits or AI Copilot instructions & persist project |
| `POST` | `/api/render` | Queue bounded MP4 render job; poll `GET /api/job/<id>` or cancel via `POST /api/job/<id>/cancel` |
| `POST` | `/api/captions/update`, `/api/export/xml` | Regenerate `.SRT`/`.ASS` word captions or export Premiere/Resolve `.XML` |
| `POST` | `/api/clipper/analyze`, `/api/reference/extract` | Viral clip ranking from long videos & SSRF-protected reference extraction |

### Creator Intelligence, Calendar & Social Integrations
| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/api/health`, `/api/config`, `/api/capabilities` | Health check, runtime LLM/FFmpeg capabilities, and stack status |
| `GET` / `POST` | `/api/instagram/status`, `/api/instagram/insights`, `/api/instagram/sync` | Direct Instagram connection status, insights & manual refresh |
| `GET` / `POST` | `/api/composio/status`, `/api/composio/connect`, `/api/composio/sync` | Composio OAuth connection, callback handling, and account sync |
| `GET` / `POST` | `/api/intel/videos/discover`, `/api/intel/audio/discover` | Trending Shorts/Reels & trending audio discovery by genre/region |
| `GET` / `POST` | `/api/intel/calendar`, `/api/intel/calendar/generate` | Generate, inspect, update, and export 30-day AI content calendars |

---

## 6. Environment Variables

Copy `.env.example` to `.env` for local development, or configure these in Railway service variables:

| Variable | Required | Description |
| :--- | :--- | :--- |
| `GROQ_API_KEY` / `GEMINI_API_KEY` / `NVIDIA_API_KEY` | At least one LLM key | LLM & Whisper ASR providers (`LLM_KEYS_JSON` also supported for multi-key pooling) |
| `LLM_BASE_URL`, `LLM_API_KEY`, `FAST_MODEL`, `SMART_MODEL` | Optional | Custom OpenAI-compatible endpoint (defaults in `.env.example` use `https://api.groq.com/openai/v1` and `llama-3.3-70b-versatile`) |
| `AUTH_SECRET` | **Recommended in Prod** | Secret key for signing user tokens, guest studio sessions, and HMAC media URLs |
| `PEXELS_API_KEY`, `PIXABAY_API_KEY` | Optional | Stock B-roll video & image search keys |
| `COMPOSIO_API_KEY` | Optional | Enables Composio OAuth social integrations (Instagram / YouTube) |
| `INSTAGRAM_APP_ID`, `INSTAGRAM_APP_SECRET`, `INSTAGRAM_ACCESS_TOKEN`, `INSTAGRAM_REDIRECT_URL` | Optional | Direct Meta/Instagram Graph API OAuth credentials |
| `YOUTUBE_DATA_API_KEY`, `RAPIDAPI_TRENDS_KEY`, `SERPAPI_KEY`, `TIKTOK_RESEARCH_API_KEY` | Optional | Trend discovery and creator research providers |
| `HOST`, `PORT` | Optional | Server bind host and port (default `0.0.0.0:8000`) |
| `YTDLP_COOKIES_FROM_BROWSER` / `YTDLP_COOKIES_FILE` | Optional | Browser/Netscape cookie source for `yt-dlp` extraction |

---

## 7. Local Development Setup

### Prerequisites
- Python **3.12+**
- **FFmpeg** & **FFprobe** installed in `PATH` (`brew install ffmpeg` on macOS)

### Quick Start
```bash
git clone https://github.com/NiranjanEpili/brandpilot-ai.git
cd brandpilot-ai

cp .env.example .env
# Edit .env with your GROQ_API_KEY / GEMINI_API_KEY / AUTH_SECRET

python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

./start.sh
```
Open:
- **BrandPilot SaaS App:** http://localhost:8000/
- **Pilot AI Video Studio:** http://localhost:8000/studio

---

## 8. Deployment (Vercel + Railway)

1. **Backend (Railway):**
   - Configured via `Dockerfile` + `railway.json`.
   - Mount a persistent Railway Volume at `/app/data` so SQLite databases, tenant uploads, project revisions, and MP4 exports persist across redeployments.
   - Healthcheck path: `/api/health`.
2. **Frontend (Vercel):**
   - Configured via `vercel.json`: copies `static/brandpilot.html` -> `public/index.html`, `static/index.html` -> `public/studio/index.html`, and `static/*` -> `public/static/*`.
   - Rewrites `/api/*`, `/uploads/*`, `/exports/*`, `/kit/*`, and `/scope/*` to the Railway backend service.

---

## 9. Verification Commands

Compile all Python modules and verify frontend script syntax / DOM ID uniqueness:
```bash
venv/bin/python3 -m py_compile *.py
node -e '
const fs = require("fs");
for (const f of ["static/index.html", "static/brandpilot.html"]) {
  const html = fs.readFileSync(f, "utf8");
  for (const b of html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/gi)) {
    if (b[1].trim()) new Function(b[1]);
  }
}
new Function(fs.readFileSync("static/intel_studio.js", "utf8"));
console.log("JS syntax OK");
'
```
