# English Synonyms Bot

A private, production-hardened Telegram bot for Russian speakers learning English synonyms with context, CEFR guidance, polysemy disambiguation, and spaced daily delivery. Built with **Python 3.12**, **aiogram 3**, **Pydantic v2**, **httpx**, **SQLite (WAL)**, and **Google Gemini API**.

> Detailed Russian setup and model evaluation notes: [SETUP_RU.md](docs/SETUP_RU.md) · [EVALUATION_RU.md](docs/EVALUATION_RU.md)

---

## Key Features

- **Context-First Vocabulary Cards (`RU` & `EN` input):** Returns core meaning, 1–5 ranked English equivalents of the same part of speech, approximate CEFR tags, usage nuances, natural examples, and replacement warnings.
- **Polysemy Handling Without Interruptive Prompts:** Ambiguous words (e.g., `ключ`, `мир`, `when`) return the primary sense first alongside concise alternative senses in one compact HTML message.
- **CEFR Level Filtering (`A1`–`C2`):** Users toggle multiple target levels via inline keyboards; cards, practice sentences, and quizzes strictly adapt to the selected levels.
- **Zero-Cost In-Card Self-Check Quiz:** Generates a fill-in-the-blank mini-quiz from the already generated card without making an extra Gemini API call.
- **Personal Daily Scheduler:** Timezone-aware (`zoneinfo`) delivery at a user's chosen local time, topic focus, translation mode (`full` / `short` / `none`), and word count (`1`–`5`), with DST edge-case handling.
- **Invite-Only Access Control & Admin Tools:** Closed by default; users request access via `/start` and admins approve/revoke by numeric Telegram ID (`/allow`, `/revoke`, `/requests`, `/users`, `/stats`, `/user`, `/history`, `/pause`, `/resume`, `/health`).

---

## Architecture & Engineering Highlights

| Component | Module | Responsibility |
|---|---|---|
| Bot & Access Flow | [`app/bot.py`](app/bot.py) | `aiogram` handlers, inline UI, per-user cooldown & request queue (max 3), admin controls, graceful lifecycle |
| LLM Client & Failover | [`app/llm.py`](app/llm.py) | Async Gemini REST client (`httpx`), automatic key rotation across up to 6 slots on `429`/`401`/`403`, bounded retries on `5xx`/timeouts, JSON repair attempt |
| Strict Validation | [`app/schema.py`](app/schema.py) | Pydantic v2 models (`extra="forbid"`), duplicate JSON key rejection, single-card `collection` normalization |
| Prompt Engineering | [`app/prompts.py`](app/prompts.py) | System rules enforcing semantic accuracy, part-of-speech alignment, and prompt-injection isolation |
| HTML Renderer | [`app/render.py`](app/render.py) | Safe HTML escaping for model/user strings, CEFR filtering, hidden-word leakage guard for tips/warnings |
| Persistence & Locks | [`app/db.py`](app/db.py), [`app/lock.py`](app/lock.py) | SQLite WAL storage (`users`, `history`, `deliveries`), NFKC/ё-normalization, OS file lock preventing duplicate polling processes |
| Reliable Scheduler | [`app/scheduler.py`](app/scheduler.py) | Atomic slot reservation prior to Telegram send; avoids duplicate spam on ambiguous network timeouts |
| Backups & Healthcheck | [`app/backup.py`](app/backup.py), [`app/health.py`](app/health.py) | Online SQLite backup API snapshots (14-day retention, `0600` permissions) and container health verification |

---

## Honest Model Evaluation

A reproducible 200-word benchmark (`100 RU + 100 EN`, see [`scripts/evaluate_200.py`](scripts/evaluate_200.py) and [`docs/EVALUATION_RU.md`](docs/EVALUATION_RU.md)) measured structural and linguistic quality on `gemini-3.5-flash-lite`:

- **193 / 200** responses passed strict Pydantic schema validation within ≤2 attempts (`7` remained invalid).
- Structural pass rate is explicitly **not** equated with semantic accuracy: manual spot checks caught real lexical errors (e.g., antonyms/false synonyms or overly rigid grammar notes), which drove targeted prompt hardening and user-facing accuracy disclaimers.

---

## Quick Start

### 1. Local Setup (Windows / Linux / macOS)

Requires **Python 3.12+**, a bot token from `@BotFather`, and a Google AI Studio API key.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.lock
Copy-Item .env.example .env
```

On Linux/macOS:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock
cp .env.example .env
```

Fill in `.env` (`TELEGRAM_BOT_TOKEN`, `ADMIN_IDS`, `GEMINI_API_KEY_1`, `GEMINI_MODEL`, `ALLOW_EXTERNAL_AI=true`). See [SETUP_RU.md](docs/SETUP_RU.md) for discovering your Telegram user ID via `python -m app.cli identify` and listing available Gemini models via `python -m app.cli models`.

Run the bot:

```bash
python -m app.bot
```

> Never run two instances simultaneously with the same `TELEGRAM_BOT_TOKEN`.

### 2. Docker Compose Deployment

The repository ships with a non-root [`Dockerfile`](Dockerfile) (UID `10001`), [`.dockerignore`](.dockerignore) excluding secrets/tests/data from the build context, and [`compose.yaml`](compose.yaml) with persistent volume `bot-data`, backup bind mount, log rotation, and container `HEALTHCHECK`.

```bash
docker compose config --quiet
docker compose up -d --build
```

Inspect container health and verify backup integrity:

```bash
docker inspect english-synonyms-bot-1 --format '{{.State.Status}}:{{.State.Health.Status}}'
docker exec english-synonyms-bot-1 python -m app.health
```

---

## Testing & Verification

All 49 unit, integration, reliability, and failure-mode tests run offline with mocked Telegram and Gemini transports:

```bash
python -m unittest discover -s tests -v
```

Coverage includes access control & admin guards, per-user queuing, Telegram draft/menu network-error resilience, DST/timezone scheduling, atomic delivery reservation on network timeouts, `429` multi-key failover without sleep, `503` recovery, duplicate JSON key rejection, SQLite online backup integrity checks, and OS instance locking.

CI runs automatically on `ubuntu-latest` and `windows-latest` via [`.github/workflows/tests.yml`](.github/workflows/tests.yml).

---

## Security, Privacy & Cost Notes

- `.env`, `.env.*`, SQLite databases, backups, and evaluation outputs are excluded via [`.gitignore`](.gitignore) and [`.dockerignore`](.dockerignore).
- All user-supplied and model-generated text is HTML-escaped before sending to Telegram.
- Only the learner's query word, chosen CEFR levels, and topic preferences are sent to Gemini; Telegram user IDs and bot tokens are never sent to the LLM.
- Gemini API quotas and billing depend on your Google AI Studio / Cloud project configuration.

---

## License

[MIT](LICENSE) · Third-party datasets & API attributions: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
