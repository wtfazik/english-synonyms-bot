<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./assets/overview-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="./assets/overview-light.svg">
  <img alt="English Synonyms Bot. In a 200-word schema run on gemini-3.5-flash-lite, 193 words passed strict Pydantic validation in at most two tries and 7 failed." src="./assets/overview-light.svg" width="100%">
</picture>

# English Synonyms Bot

**Self-hosted Telegram bot for Russian speakers learning English synonyms**

[Setup guide (RU)](docs/SETUP_RU.md) / [200-word evaluation (RU)](docs/EVALUATION_RU.md) / [Changelog](CHANGELOG.md) / [CI runs](https://github.com/wtfazik/english-synonyms-bot/actions/workflows/tests.yml)

I put six Gemini API keys in `.env` and still hit HTTP 503. A quota error on the primary model cooled that key across fallback models too, and a global `asyncio.Lock` queued other learners behind every retry. Splitting cooldowns by `(key, model)` and scoping the lock to model discovery fixed both. The harder defect is linguistic: a card can pass strict JSON validation and still list `have no idea` as a synonym for `знать`.

[Read how requests flow](#request-path) / [Check the failures I fixed](#decisions-that-changed-after-checking-real-failures) / [Inspect the 200-word run](#evaluation-and-limits)

## Request path

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./assets/pipeline-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="./assets/pipeline-light.svg">
  <img alt="Request path from Telegram update through Gemini rotation, Pydantic schema check, lexicon verification, and SQLite WAL storage, with optional Deepgram audio, Merriam-Webster lookup, and health backups." src="./assets/pipeline-light.svg" width="100%">
</picture>

Each learner sends a Russian or English word. `app/bot.py` puts it in a per-user queue with a configurable cooldown (`15s` by default), calls `app/llm.py` for structured JSON, and validates the response against strict Pydantic v2 models in `app/schema.py`. Offline CEFR-J v1.5 and Octanove C1/C2 CSV tables verify approximate level tags without network calls. Optional public dictionary APIs (`freedictionaryapi.com`, `dictionaryapi.dev`, Datamuse, Tatoeba, LanguageTool) and an optional Merriam-Webster v3 key add IPA, frequency, examples, and grammar checks without blocking card delivery when an external host fails.

Audio and voice practice run on a separate branch when Deepgram keys are configured. `app/tts.py` synthesizes English at `0.80×` learner pace by default (with a `1.00×` toggle) and caches Telegram `file_id` handles in SQLite. For `/practice`, the bot downloads a 1 to 20 second voice note into `io.BytesIO` in memory, sends it to Deepgram Nova-3 without keyterm biasing, and scores word alignment and phonetic similarity in `app/pronunciation.py`.

## Decisions that changed after checking real failures

- **Gemini key rotation ([`app/llm.py`](app/llm.py)).** Earlier code cooled down an entire key on HTTP 429 and held one `asyncio.Lock` around requests. I moved cooldowns to `key_model_until[(index, model)]` and kept the lock only for fallback model discovery (`_discover_lock`).
- **Dictionary cache poisoning ([`app/lexicon.py`](app/lexicon.py)).** When one dictionary host returned 429 or 503 during a lookup, caching the empty result hid the word for days. Partial failures now use a 1-hour TTL at most, and total transient outages skip caching.
- **Misattributed word frequency ([`app/lexicon.py`](app/lexicon.py)).** `/define` previously took Datamuse frequency tags from synonym rows instead of the queried headword. It now makes a direct `sp=<word>&max=1&md=f` request and checks exact word equality.
- **Startup stall on Telegram API errors ([`app/bot.py`](app/bot.py)).** Calling `set_my_commands` directly at boot could block polling when Telegram rate-limited startup calls. `register_telegram` wraps those calls with bounded retries and lets polling start anyway.
- **Raw markup in Merriam-Webster definitions ([`app/mw.py`](app/mw.py)).** MW v3 returns inline tags such as `{bc}` and `{sx|...}`. I added `_clean_mw_text` to strip markup before rendering and saved admin-submitted keys with `0600` file permissions.
- **Noisy card buttons ([`app/cards.py`](app/cards.py)).** I removed the `CopyTextButton` from synonym cards and gave the self-check quiz button its own full-width row, keeping `CopyTextButton` only on `/id`.
- **Role-aware help and HTML escaping ([`app/help_ui.py`](app/help_ui.py), [`app/bot.py`](app/bot.py)).** Regular users previously saw mentions of `/dgkey` and `/mwkey`. Interactive `/help` now hides admin commands from non-admins, and `/settings` passes `parse_mode="HTML"` explicitly.

## Module map

| Module | Responsibility |
| :--- | :--- |
| [`app/bot.py`](app/bot.py) | `aiogram` 3 dispatcher, handlers, global `@dp.error()`, per-user queue, voice flow, polling heartbeat |
| [`app/llm.py`](app/llm.py) | Async Gemini REST client, 6 key slots, `(key, model)` cooldowns, fallback model discovery |
| [`app/schema.py`](app/schema.py) and [`app/prompts.py`](app/prompts.py) | Pydantic v2 response contracts and prompt-injection-isolated system prompts |
| [`app/lexicon.py`](app/lexicon.py) and [`app/cefr.py`](app/cefr.py) | FreeDictionaryAPI, `dictionaryapi.dev`, Datamuse, Tatoeba, LanguageTool (`10/min`), offline CEFR CSV lookup |
| [`app/mw.py`](app/mw.py) | Optional Merriam-Webster v3 client, markup cleanup, SQLite cache, live probe, `0600` key store |
| [`app/tts.py`](app/tts.py) and [`app/pronunciation.py`](app/pronunciation.py) | Deepgram Aura-2 TTS (`0.80×` / `1.00×`), Nova-3 STT failover, deterministic 0-100 alignment scorer |
| [`app/cards.py`](app/cards.py) and [`app/render.py`](app/render.py) | HTML escaping, card caching, streak math, inline keyboard builders |
| [`app/progress.py`](app/progress.py), [`app/admin_ui.py`](app/admin_ui.py), [`app/help_ui.py`](app/help_ui.py) | Native RichMessage views with HTML fallback for learner progress, admin controls, and `/help` |
| [`app/db.py`](app/db.py), [`app/lock.py`](app/lock.py), [`app/scheduler.py`](app/scheduler.py) | SQLite WAL storage, OS single-instance lock, timezone-aware daily delivery |
| [`app/backup.py`](app/backup.py), [`app/health.py`](app/health.py), [`app/cli.py`](app/cli.py) | Online SQLite snapshots (`0600`, 14-day retention), DB and heartbeat healthcheck, setup CLI |

## Commands

| Group | Commands | Access |
| :--- | :--- | :--- |
| Onboarding and help | `/start`, `/help`, `/id` | All users (access is closed by default until approved) |
| Lookup and audio | `/say <phrase>`, `/practice <phrase>`, `/define <word>`, `/check <text>` | Approved users |
| Learning state | `/vocab`, `/progress` | Approved users |
| Preferences | `/settings`, `/levels`, `/level`, `/timezone`, `/time`, `/topics`, `/translation`, `/count`, `/daily` | Approved users |
| Admin console | `/admin`, `/stats`, `/health`, `/requests`, `/users`, `/user`, `/history`, `/allow`, `/revoke`, `/pause`, `/resume`, `/feedback`, `/dgkey`, `/mwkey`, `/broadcast` | `ADMIN_IDS` only |

## Evaluation and limits

I ran 100 Russian and 100 English words sequentially against `gemini-3.5-flash-lite` (all levels A1-C2, daily-life topic, 9-second spacing). Raw JSONL logs live locally under `evaluation-results/live-200.jsonl` and stay out of Git.

| Metric | Russian | English | Total |
| :--- | ---: | ---: | ---: |
| Words tested | 100 | 100 | 200 |
| Passed strict schema in at most two tries | 95 | 98 | 193 |
| Rejected after two tries | 5 | 2 | 7 |
| Needed a format retry | 16 | 10 | 26 |
| Multi-sense responses (`collection`) | 55 | 16 | 71 |
| Example rows flagged for manual form check | 39 | 30 | 69 |
| Exercise rows flagged for manual form check | 29 | 18 | 47 |

The seven rejected words were `бедный`, `слабый`, `причина`, `проблема`, `план`, `hate`, and `loud`. Median attempt latency was about `3.7s`. One manual defect persisted even after tightening the prompt: `знать` returned `have no idea` in its primary list, and `слушать`/`listen` mixed in `hear` while `hot` mixed in `warm`. The `193/200` figure measures JSON schema compliance in that run; synonym accuracy still needs human-labelled evaluation. See [`docs/EVALUATION_RU.md`](docs/EVALUATION_RU.md) for the full notes.

Voice scoring has a similar boundary. Deepgram Nova-3 returns recognized words and confidences, which `app/pronunciation.py` compares against the target phrase without keyterm biasing. It measures word intelligibility and phonetic similarity. Phoneme-level acoustic alignment requires a separate forced-alignment model.

## Security and scope

- **Container user.** [`Dockerfile`](Dockerfile) creates and runs as non-root `UID 10001`.
- **Secrets and runtime files.** A scan of the current Git history (`git log --all -p`) found zero API keys, Telegram tokens, or private keys. `.env`, `data/`, `backups/`, `evaluation-results/`, and `*.heartbeat` stay ignored by both `.gitignore` and `.dockerignore`, and CI fails if any forbidden path is tracked.
- **Runtime key handling.** Admin `/dgkey` and `/mwkey` handlers delete the submitted Telegram message and write keys to `0600` files outside Git and backup archives.
- **Voice privacy.** `/practice` reads voice notes into `io.BytesIO` in RAM and never writes audio files to disk.
- **Public scope.** This repository ships the bot code, offline tests, Docker configuration, and evaluation notes. Production `.env`, SQLite databases, backups, and raw evaluation logs stay private. Daily Telegram delivery to a live account was not part of the automated 200-word evaluation run.

## Running locally and CI

<details>
<summary>Python 3.12+ and Docker Compose commands</summary>

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock
cp .env.example .env
python -m app.cli identify   # discover your Telegram ID (stop main bot first)
python -m app.cli models     # list Gemini models available to your key
python -m app.bot
```

On Windows PowerShell, use `.venv\Scripts\python` and `Copy-Item .env.example .env`. Never start two polling processes with the same `TELEGRAM_BOT_TOKEN`.

```bash
# Set BACKUP_HOST_DIR=./backups in .env (or your target host path)
docker compose config --quiet
docker compose up -d --build
docker inspect --format '{{.State.Status}}:{{.State.Health.Status}}' $(docker compose ps -q bot)
```

</details>

<details>
<summary>Environment variables</summary>

| Variable | Required | Default | Purpose |
| :--- | :--- | :--- | :--- |
| `TELEGRAM_BOT_TOKEN` | Yes | - | Bot token from `@BotFather` |
| `ADMIN_IDS` | Yes | - | Comma-separated numeric Telegram IDs |
| `GEMINI_API_KEY_1..6` | Yes* | - | Google AI Studio key slots (*or legacy `GEMINI_API_KEY`) |
| `GEMINI_ACTIVE_KEY_INDEX` | No | `1` | Starting key slot (`1` to `6`) |
| `GEMINI_MODEL` | Yes | - | Primary model ID without `models/` |
| `GEMINI_FALLBACK_MODELS` | No | - | Comma-separated fallback model IDs |
| `ALLOW_EXTERNAL_AI` | Yes | `false` | Must be `true` to send queries to Gemini |
| `DATABASE_PATH` | No | `data/bot.sqlite3` | SQLite WAL file path |
| `REQUEST_COOLDOWN_SECONDS` | No | `15` | Per-user request spacing |
| `MODEL_TIMEOUT_SECONDS` | No | `90` | Gemini request timeout |
| `DEEPGRAM_API_KEY_1..6` | No | - | Optional Aura-2 TTS and Nova-3 STT keys (also via `/dgkey`) |
| `DEEPGRAM_MODEL` / `DEEPGRAM_SPEED` | No | `aura-2-athena-en` / `0.80` | Voice preset and pace (`0.7` to `1.5`, or `default` for `1.0`) |
| `MERRIAM_WEBSTER_DICT_KEY` / `MERRIAM_WEBSTER_THES_KEY` | No | - | Optional MW v3 non-commercial keys (also via `/mwkey`) |
| `BACKUP_HOST_DIR` | No | `/data/english-synonyms/backups` | Host directory mounted to `/app/backups` |
| `HEARTBEAT_REQUIRED` | No | `false` | Require `<db>.heartbeat` freshness in `app.health` |

</details>

All **108** tests run offline with mocked HTTP and Telegram transports and require zero API keys:

```bash
python -m unittest discover -s tests -q
python -m pip check
python -m compileall -q app scripts tests
ruff check app scripts tests
```

GitHub Actions ([`.github/workflows/tests.yml`](.github/workflows/tests.yml)) runs those checks on `ubuntu-latest` and `windows-latest`, verifies tracked-file secret hygiene, runs `ruff`, and builds the Docker image.

---

Azizbek Yaxyoxonov, 4th-year Cybersecurity student at the University of Wolverhampton.

[GitHub](https://github.com/wtfazik) / [CTI Portfolio](https://github.com/wtfazik/6CS031-Cyber-Threat-Intelligence-Portfolio) / [LinkedIn](https://www.linkedin.com/in/azizbek-y-502869298/) / [Telegram](https://t.me/wtf_azik) / [MIT License](LICENSE) / [Third-Party Notices](THIRD_PARTY_NOTICES.md) / [Security Policy](SECURITY.md)
