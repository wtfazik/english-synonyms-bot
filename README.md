# English Synonyms Bot

[![Tests](https://github.com/wtfazik/english-synonyms-bot/actions/workflows/tests.yml/badge.svg)](https://github.com/wtfazik/english-synonyms-bot/actions/workflows/tests.yml)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)
![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)

A production-hardened, invite-only Telegram bot for Russian speakers learning English synonyms with context, CEFR guidance, dictionary cross-checks, pronunciation practice, personal vocabulary tracking, and daily spaced delivery.

Built with **Python 3.12**, **aiogram 3**, **Pydantic v2**, **httpx**, **SQLite (WAL)**, and **Docker Compose**.

> Russian setup & model evaluation notes: [SETUP_RU.md](docs/SETUP_RU.md) · [EVALUATION_RU.md](docs/EVALUATION_RU.md) · [CHANGELOG.md](CHANGELOG.md)

---

## Features

- **Context-First Synonym Cards (`RU` & `EN` input):** Ranked English equivalents of the same part of speech, core sense, usage nuances, replacement warnings, examples, and typing draft animation (`SendMessageDraft`).
- **Polysemy Handling:** Ambiguous words (e.g., `ключ`, `мир`, `hot`) display the main meaning first alongside concise secondary senses without interruptive follow-up prompts.
- **CEFR Filtering & Offline Verification (`A1`–`C2`):** Bundled `CEFR-J v1.5` and `Octanove C1/C2 v1.0` profiles verify CEFR labels offline; cards, practice sentences, and quizzes adapt strictly to selected levels.
- **Open-Source Lexical Enrichment (all optional, fail-soft, cached in SQLite):**
  - **FreeDictionaryAPI.com** & **api.dictionaryapi.dev** — IPA transcriptions, relations, and direct-link audio fallback.
  - **Datamuse API** — synonym/antonym cross-checks (flags possible antonym mistakes) and exact headword frequency tags (`sp=<word>&md=f&max=1`).
  - **Tatoeba API v1** — lazy-loaded real-world EN–RU example pairs via the `Примеры` button.
  - **LanguageTool Public API** — spelling checks on new examples and `/check` grammar checking with local `10 req/min` rate limit and honest status reporting.
  - **Merriam-Webster Collegiate Dictionary & Thesaurus v3** *(optional keys)* — verified definitions, synonyms/antonyms, and `/define`.
- **Pronunciation Synthesis & Practice (optional Deepgram keys):**
  - **Aura-2 TTS** — `/say` and per-word/example audio controls (`0.80×` default pace, `1.00×` toggle), multi-key failover, and SQLite MP3/`file_id` caching.
  - **Nova-3 STT** — `/practice <phrase>` or direct voice notes (`1–20s`, max `2 MB`, processed **strictly in memory**) scored `0–100` with word-by-word `✓`/`~`/`✗`, phonetic similarity hints, and WPM pace feedback. *Honest note: Nova-3 STT measures intelligibility and word/phonetic alignment, not phoneme-level acoustic scoring like dedicated forced aligners.*
- **Retention & Study Tools:** In-card self-check mini-quizzes, `/vocab` personal dictionary, `/progress` hub (XP, ranks, streaks, weekly strip, blitz quiz, flashcards, badges, average speech score), and role-aware interactive `/help`.
- **Admin Console (`/admin`):** Inline RichMessage/HTML dashboard covering Gemini diagnostics & per-`(key, model)` cooldowns, unified API health probe, request approvals, user management, feedback self-repair queue, Deepgram TTS/STT dashboard, Merriam-Webster probe, cache maintenance, `/dgkey`, `/mwkey`, and `/broadcast`.

---

## Commands

| Command | Access | Description |
|---|---|---|
| `/start` | All | Request access (closed by default) or pick CEFR levels |
| `/help` | Users | Role-aware interactive help center |
| `/say <phrase>` | Users | Synthesize English pronunciation (`0.80×` / `1.00×`) |
| `/practice <phrase>` | Users | Start voice pronunciation check (`0–100`) |
| `/define <word>` | Users | Dictionary, IPA, frequency, synonyms & antonyms |
| `/vocab` | Users | Personal saved vocabulary with pagination |
| `/progress` | Users | XP, streak, badges, flashcards, blitz quiz & speech stats |
| `/check <text>` | Users | English spelling/grammar check via LanguageTool |
| `/settings`, `/levels`, `/level`, `/timezone`, `/time`, `/topics`, `/translation`, `/count`, `/daily`, `/id` | Users | Learning preferences and daily scheduler setup |
| `/admin`, `/stats`, `/health`, `/requests`, `/users`, `/user`, `/history`, `/allow`, `/revoke`, `/pause`, `/resume`, `/feedback`, `/dgkey`, `/mwkey`, `/broadcast` | Admins | Management console, key stores, API probes & announcements |

---

## Architecture

| Module | Responsibility |
|---|---|
| [`app/bot.py`](app/bot.py) | `aiogram` 3 dispatcher, handlers, global `@dp.error()`, per-user queuing, voice handler, polling heartbeat |
| [`app/llm.py`](app/llm.py) | Async Gemini REST client with up to 6 key slots, per-`(key, model)` `429` cooldowns, concurrent calls, and fallback model discovery |
| [`app/schema.py`](app/schema.py) & [`app/prompts.py`](app/prompts.py) | Strict Pydantic v2 validation (`extra="forbid"`, duplicate JSON key rejection) and prompt rules |
| [`app/lexicon.py`](app/lexicon.py) & [`app/cefr.py`](app/cefr.py) | FreeDictionaryAPI, `dictionaryapi.dev`, Datamuse, Tatoeba, LanguageTool, and offline CEFR-J/Octanove lookup |
| [`app/mw.py`](app/mw.py) | Optional Merriam-Webster v3 client with markup cleanup, SQLite cache, live key probe, and `0600` runtime store |
| [`app/tts.py`](app/tts.py) & [`app/pronunciation.py`](app/pronunciation.py) | Deepgram Aura-2 TTS + Nova-3 STT failover client and deterministic `0–100` intelligibility scorer |
| [`app/cards.py`](app/cards.py) & [`app/render.py`](app/render.py) | Safe HTML renderer, card caching, streak calculation, and inline button builders |
| [`app/progress.py`](app/progress.py), [`app/admin_ui.py`](app/admin_ui.py), [`app/help_ui.py`](app/help_ui.py) | RichMessage + HTML fallback views for learners, admins, and interactive help |
| [`app/ui_transport.py`](app/ui_transport.py) | Bot API RichMessage sender with automatic HTML fallback |
| [`app/db.py`](app/db.py), [`app/lock.py`](app/lock.py), [`app/scheduler.py`](app/scheduler.py) | SQLite WAL persistence, OS single-instance lock, and atomic timezone-aware daily delivery |
| [`app/backup.py`](app/backup.py), [`app/health.py`](app/health.py), [`app/cli.py`](app/cli.py) | Online SQLite backups (`0600`, 14-day retention), integrity/heartbeat healthcheck, and local setup/eval CLI |

---

## Honest Model Evaluation

A reproducible 200-word benchmark (`100 RU + 100 EN`, [`scripts/evaluate_200.py`](scripts/evaluate_200.py), [`docs/EVALUATION_RU.md`](docs/EVALUATION_RU.md)) measured `gemini-3.5-flash-lite`:

- **193 / 200** responses passed strict Pydantic schema validation within ≤2 attempts (`7` remained invalid).
- Schema validity is explicitly **not** equated with semantic accuracy: manual spot checks found lexical errors (e.g., false synonyms or overly rigid grammar advice), which motivated external dictionary cross-checks and visible disclaimers.

---

## Quick Start

### 1. Local Setup (Python 3.12+)

Linux / macOS:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock
cp .env.example .env
```

Windows (PowerShell):

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.lock
Copy-Item .env.example .env
```

Fill in the required variables in `.env` (`TELEGRAM_BOT_TOKEN`, `ADMIN_IDS`, `GEMINI_API_KEY_1`, `GEMINI_MODEL`, `ALLOW_EXTERNAL_AI=true`). Helper commands:

```bash
python -m app.cli identify   # discover your Telegram numeric ID (stop main bot first)
python -m app.cli models     # list available Gemini generateContent models
python -m app.bot            # start the bot
```

> Never run two instances simultaneously with the same `TELEGRAM_BOT_TOKEN`.

### 2. Docker Compose Deployment

Ships with a non-root [`Dockerfile`](Dockerfile) (UID `10001`), hardened [`.dockerignore`](.dockerignore), persistent `bot-data` volume, daily SQLite backups, log rotation, and `HEALTHCHECK`.

Set `BACKUP_HOST_DIR=./backups` in `.env` (or any host path you prefer) before launching:

```bash
docker compose config --quiet
docker compose up -d --build
docker inspect --format '{{.State.Status}}:{{.State.Health.Status}}' $(docker compose ps -q bot)
```

---

## Configuration Reference

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `TELEGRAM_BOT_TOKEN` | Yes | — | Bot token from `@BotFather` |
| `ADMIN_IDS` | Yes | — | Comma-separated numeric Telegram IDs |
| `GEMINI_API_KEY_1..6` | Yes* | — | Google AI Studio key slot(s) (*or legacy `GEMINI_API_KEY`) |
| `GEMINI_ACTIVE_KEY_INDEX` | No | `1` | Starting key slot (`1`–`6`) |
| `GEMINI_MODEL` | Yes | — | Primary model ID without `models/` |
| `GEMINI_FALLBACK_MODELS` | No | — | Optional comma-separated fallback model IDs |
| `ALLOW_EXTERNAL_AI` | Yes | `false` | Must be `true` to send queries to Gemini |
| `DATABASE_PATH` | No | `data/bot.sqlite3` | SQLite WAL file path |
| `REQUEST_COOLDOWN_SECONDS` | No | `15` | Per-user request spacing |
| `MODEL_TIMEOUT_SECONDS` | No | `90` | Gemini request timeout |
| `DEEPGRAM_API_KEY_1..6` | No | — | Optional Aura-2 TTS & Nova-3 STT keys (also manageable via `/dgkey`) |
| `DEEPGRAM_MODEL` | No | `aura-2-athena-en` | Deepgram voice preset |
| `DEEPGRAM_SPEED` | No | `0.80` | Speech pace (`0.7`–`1.5` or `default`) |
| `MERRIAM_WEBSTER_DICT_KEY` / `MERRIAM_WEBSTER_THES_KEY` | No | — | Optional MW v3 non-commercial keys (also manageable via `/mwkey`) |
| `BACKUP_HOST_DIR` | No | `/data/english-synonyms/backups` | Docker Compose host directory mounted to `/app/backups` |
| `HEARTBEAT_REQUIRED` | No | `false` | Require `<db>.heartbeat` freshness in `python -m app.health` |

---

## Testing & CI

All **108** offline unit, integration, reliability, and role-based E2E tests run without network access or real API keys:

```bash
python -m unittest discover -s tests -q
python -m pip check
python -m compileall -q app scripts tests
ruff check app scripts tests
```

GitHub Actions ([`.github/workflows/tests.yml`](.github/workflows/tests.yml)) runs:
- Full test matrix on `ubuntu-latest` and `windows-latest` (Python 3.12)
- Tracked-secret/runtime-file hygiene check and `ruff check`
- Clean Docker image build verification

---

## Security, Privacy & Governance

- [Security Policy](SECURITY.md) — private vulnerability reporting, `0600` runtime key stores, in-memory voice handling, SSRF allowlist, and data minimization.
- [Contributing Guide](CONTRIBUTING.md) · [Code of Conduct](CODE_OF_CONDUCT.md) · [Changelog](CHANGELOG.md)
- [MIT License](LICENSE) · [Third-Party Datasets & API Attributions](THIRD_PARTY_NOTICES.md)
