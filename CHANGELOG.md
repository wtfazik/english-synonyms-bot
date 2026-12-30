# Changelog

Notable changes to **english-synonyms-bot** are documented here.

## Unreleased

### Added
- **Open-source readiness & governance:** `pyproject.toml`, `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`, GitHub issue/PR templates, Dependabot config, CI lint/compile/secret-hygiene checks, and configurable `BACKUP_HOST_DIR` in `compose.yaml`.
- **Polling heartbeat check:** Periodic `<db>.heartbeat` writer in `app/bot.py` and optional freshness check in `app/health.py`.
- **Interactive `/help` center (`app/help_ui.py`):** Role-aware sections (hiding admin docs from regular users), updated private-access pre-start text without fixed user-count limits, and polished copy.
- **Expanded Admin Console (`app/admin_ui.py`):** Dedicated Merriam-Webster probe panel, Cache & Maintenance tab, unified API health check (Gemini + Deepgram + MW + open-source APIs + SQLite), `/broadcast` command, and clickable user profile links.
- **Role-based E2E tests (`tests/test_e2e_roles.py`):** End-to-end coverage of regular user and admin journeys, per-model Gemini cooldowns, and partial-outage cache safety.

### Fixed
- Gemini `429` cooldowns tracked per `(key, model)` instead of disabling a key across fallback models; removed global generation lock so concurrent users do not block each other.
- Prevented partial-outage cache poisoning in FreeDictionaryAPI, `dictionaryapi.dev`, and Datamuse; added exact headword frequency lookup (`sp=<word>&md=f&max=1`).
- LanguageTool `/check` reports exact statuses (`ok`, `too_long`, `no_latin`, `rate_limited`, `error`) instead of a single vague message.
- Added global `@dp.error()` handler, fixed missing `parse_mode="HTML"` in `/settings` updates, aligned `/practice` prompt to `1–20s`, hid admin commands from non-admin error hints, made `/translation` and `/daily` case-insensitive, upgraded `/allow` welcome message, and recorded daily activity on in-card quiz answers.
- Cleaned card button layout: full-width `Проверить себя` row, direct `Произнести` button next to `Аудио`, and removed `copy_text` clutter from cards.

### Earlier Milestones
- **Deepgram Nova-3 STT Pronunciation Scoring (`app/pronunciation.py`) & Merriam-Webster v3 (`app/mw.py`)** (`3cab77e`).
- **Startup resilience fix (`82506ec`)**: Guarded `register_telegram` against `TelegramAPIError` and long `RetryAfter` stalls; guarded POSIX `0600` test assertions on Windows CI.
- **Deepgram Aura-2 TTS (`33821d6`, `cb36dac`, `35a4ba3`)**: Multi-key failover, SQLite audio cache, `/dgkey` persistent `0600` runtime store, `0.80×` default pace, `/say`, per-word/example audio picker, and Deepgram admin dashboard.
- **Open-source lexical layer (`ff4a0d3`)**: Bundled CEFR-J v1.5 & Octanove C1/C2 CSVs, FreeDictionaryAPI.com, `dictionaryapi.dev`, Datamuse, Tatoeba examples, LanguageTool `/check`, `/vocab`, `/progress`, self-repair feedback, Gemini card cache, and `THIRD_PARTY_NOTICES.md`.
- **Core bot foundation**: `aiogram` 3, Pydantic v2 strict schema, invite-only access control, timezone-aware daily scheduler, atomic SQLite WAL persistence, online backups, and Docker Compose healthcheck.
