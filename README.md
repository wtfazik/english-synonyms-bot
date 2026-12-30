<p align="center">
  <img src="./assets/hero.svg" width="100%" alt="english-synonyms-bot — Animated Portfolio Banner">
</p>

<p align="center">
  <a href="https://github.com/wtfazik/english-synonyms-bot/actions/workflows/tests.yml"><img src="https://github.com/wtfazik/english-synonyms-bot/actions/workflows/tests.yml/badge.svg" alt="Tests CI"></a>
  <img src="https://img.shields.io/badge/Python-3.12%2B-38bdf8?style=flat-square&amp;logo=python&amp;logoColor=white" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/aiogram-3.x-2dd4bf?style=flat-square" alt="aiogram 3.x">
  <img src="https://img.shields.io/badge/Pydantic-v2-f59e0b?style=flat-square" alt="Pydantic v2">
  <img src="https://img.shields.io/badge/SQLite-WAL-34d399?style=flat-square" alt="SQLite WAL">
  <img src="https://img.shields.io/badge/Docker-non--root%20UID%2010001-60a5fa?style=flat-square&amp;logo=docker&amp;logoColor=white" alt="Docker non-root">
  <img src="https://img.shields.io/badge/License-MIT-94a3b8?style=flat-square" alt="MIT License">
</p>

<p align="center">
  <strong>Production-hardened Telegram bot for Russian speakers learning English synonyms with context, CEFR verification, voice pronunciation checks, and security-by-design architecture.</strong><br>
  <sub>Built as a live, self-hosted portfolio project · Russian docs: <a href="docs/SETUP_RU.md">SETUP_RU.md</a> · <a href="docs/EVALUATION_RU.md">EVALUATION_RU.md</a> · <a href="CHANGELOG.md">CHANGELOG.md</a></sub>
</p>

---

## Interactive Preview

<p align="center">
  <img src="./assets/demo.svg" width="100%" alt="Animated demo showing streaming draft, verified synonym card, inline controls, and Nova-3 pronunciation check">
</p>

---

## Engineering Highlights

<table>
  <tr>
    <td width="50%" valign="top">
      <h3>Resilient Multi-Key AI</h3>
      <ul>
        <li>Up to <strong>6 Gemini API key slots</strong> with automatic rotation on <code>429</code>, <code>401</code>, <code>403</code>, and transient <code>5xx</code>/timeouts.</li>
        <li>Cooldowns scoped to <code>(key, model)</code> so a quota limit on the primary model never disables that key on fallback models.</li>
        <li>No global generation lock — concurrent learners and the daily scheduler run in parallel.</li>
      </ul>
    </td>
    <td width="50%" valign="top">
      <h3>Lexical Verification Layer</h3>
      <ul>
        <li>Offline <strong>CEFR-J v1.5</strong> + <strong>Octanove C1/C2</strong> CSV lookup verifies approximate LLM level labels without network calls.</li>
        <li>Fail-soft cross-checks via <strong>FreeDictionaryAPI</strong>, <strong>dictionaryapi.dev</strong>, <strong>Datamuse</strong> (exact headword frequency), <strong>Tatoeba</strong>, <strong>LanguageTool</strong>, and optional <strong>Merriam-Webster v3</strong>.</li>
        <li>Partial-outage guards prevent <code>503</code>/<code>429</code> hiccups from poisoning SQLite caches.</li>
      </ul>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>Audio &amp; Voice Practice</h3>
      <ul>
        <li><strong>Deepgram Aura-2 TTS</strong> with default <code>0.80×</code> learner pace, instant <code>1.00×</code> toggle, and MP3/<code>file_id</code> SQLite caching.</li>
        <li><strong>Deepgram Nova-3 STT</strong> scores spoken voice notes <code>0–100</code> with word-by-word alignment, phonetic hints, and WPM pace feedback — deliberately <em>without</em> keyterm biasing.</li>
        <li><em>Honest limit:</em> STT measures intelligibility/alignment, not phoneme-level acoustic scoring.</li>
      </ul>
    </td>
    <td width="50%" valign="top">
      <h3>Retention &amp; Admin Console</h3>
      <ul>
        <li>In-card self-check mini-quizzes, <code>/vocab</code> personal dictionary, and <code>/progress</code> hub (XP, ranks, streaks, flashcards, blitz quiz, badges).</li>
        <li>Role-aware interactive <code>/help</code> hides admin docs and key hints from regular learners.</li>
        <li>Inline <code>/admin</code> dashboard: live API health probe, Gemini &amp; Deepgram metrics, MW probe, safe cache cleanup, <code>/dgkey</code>, <code>/mwkey</code>, and <code>/broadcast</code>.</li>
      </ul>
    </td>
  </tr>
</table>

---

## System Architecture

<p align="center">
  <img src="./assets/architecture.svg" width="100%" alt="Animated architecture pipeline showing Telegram dispatcher, Gemini failover, fail-soft dictionaries, Deepgram audio, and SQLite WAL">
</p>

---

## Security & Honest Evaluation

<p align="center">
  <img src="./assets/security-eval.svg" width="100%" alt="Security-by-design controls and honest 200-word benchmark">
</p>

I built this bot with the same security mindset I bring to my **cybersecurity and penetration testing** studies:
- **Zero-secret repository:** Full `git log` scanned (`0` keys, tokens, or private keys); `.env`, databases, backups, and `*.heartbeat` files excluded in both `.gitignore` and `.dockerignore`.
- **Least-privilege runtime:** Containers run as non-root `UID 10001`; admin runtime key messages (`/dgkey`, `/mwkey`) auto-delete and persist in `0600` files outside Git and backups.
- **No blind trust in LLMs:** Prompt-injection isolation (`app/prompts.py`), strict Pydantic v2 validation (`extra="forbid"`, duplicate JSON key rejection), HTML output escaping, and explicit accuracy caveats in [`docs/EVALUATION_RU.md`](docs/EVALUATION_RU.md).
- **Privacy by default:** Telegram IDs and tokens never leave to third-party lexical APIs; `/practice` voice recordings stay strictly in memory (`io.BytesIO`) and are never written to disk.

---

<details>
<summary><strong>Explore Module Map</strong></summary>

<br>

| Module | Responsibility |
|---|---|
| [`app/bot.py`](app/bot.py) | `aiogram` 3 dispatcher, handlers, global `@dp.error()`, per-user queue, voice flow, polling heartbeat |
| [`app/llm.py`](app/llm.py) | Async Gemini REST client with 6 key slots, `(key, model)` cooldowns, and fallback model discovery |
| [`app/schema.py`](app/schema.py) & [`app/prompts.py`](app/prompts.py) | Strict Pydantic v2 contracts and prompt-injection-isolated system prompts |
| [`app/lexicon.py`](app/lexicon.py) & [`app/cefr.py`](app/cefr.py) | FreeDictionaryAPI, `dictionaryapi.dev`, Datamuse, Tatoeba, LanguageTool, and offline CEFR-J/Octanove profiles |
| [`app/mw.py`](app/mw.py) | Optional Merriam-Webster v3 client with markup cleanup, SQLite cache, live probe, and `0600` store |
| [`app/tts.py`](app/tts.py) & [`app/pronunciation.py`](app/pronunciation.py) | Deepgram Aura-2 TTS + Nova-3 STT failover and deterministic `0–100` intelligibility scorer |
| [`app/cards.py`](app/cards.py) & [`app/render.py`](app/render.py) | Safe HTML renderer, card caching, streak calculation, and inline keyboard builders |
| [`app/progress.py`](app/progress.py), [`app/admin_ui.py`](app/admin_ui.py), [`app/help_ui.py`](app/help_ui.py) | Native RichMessage + HTML fallback views for learners, admins, and interactive `/help` |
| [`app/db.py`](app/db.py), [`app/lock.py`](app/lock.py), [`app/scheduler.py`](app/scheduler.py) | SQLite WAL storage, OS single-instance lock, and timezone-aware daily delivery |
| [`app/backup.py`](app/backup.py), [`app/health.py`](app/health.py), [`app/cli.py`](app/cli.py) | Online SQLite snapshots (`0600`, 14d retention), integrity/heartbeat healthcheck, and setup/eval CLI |

</details>

<details>
<summary><strong>Bot Command Reference</strong></summary>

<br>

| Command | Role | Description |
|---|---|---|
| `/start` | All | Submit access request (closed by default) or select CEFR levels |
| `/help` | Users | Role-aware interactive help center |
| `/say <phrase>` | Users | Synthesize English audio (`0.80×` / `1.00×`) |
| `/practice <phrase>` | Users | Voice pronunciation check (`0–100`, `1–20s`, RAM-only) |
| `/define <word>` | Users | Dictionary definitions, IPA, frequency, synonyms & antonyms |
| `/vocab` | Users | Personal saved dictionary with pagination |
| `/progress` | Users | XP, streak, badges, flashcards, blitz quiz & speech average |
| `/check <text>` | Users | Grammar/spelling check via LanguageTool (`10/min` cap) |
| `/settings`, `/levels`, `/level`, `/timezone`, `/time`, `/topics`, `/translation`, `/count`, `/daily`, `/id` | Users | Personal learning preferences & daily scheduler setup |
| `/admin`, `/stats`, `/health`, `/requests`, `/users`, `/user`, `/history`, `/allow`, `/revoke`, `/pause`, `/resume`, `/feedback`, `/dgkey`, `/mwkey`, `/broadcast` | Admins | Management console, API probes, runtime keys & announcements |

</details>

<details>
<summary><strong>Quick Start (Local &amp; Docker Compose)</strong></summary>

<br>

**Local (Python 3.12+)**

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock
cp .env.example .env
python -m app.cli identify   # discover your Telegram ID (stop main bot first)
python -m app.cli models     # list Gemini models available to your key
python -m app.bot
```

On Windows (PowerShell), use `.venv\Scripts\python` and `Copy-Item .env.example .env`. Never run two polling instances with the same `TELEGRAM_BOT_TOKEN`.

**Docker Compose**

```bash
# Set BACKUP_HOST_DIR=./backups in .env (or your preferred host path)
docker compose config --quiet
docker compose up -d --build
docker inspect --format '{{.State.Status}}:{{.State.Health.Status}}' $(docker compose ps -q bot)
```

</details>

<details>
<summary><strong>Environment Variables</strong></summary>

<br>

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `TELEGRAM_BOT_TOKEN` | Yes | — | Bot token from `@BotFather` |
| `ADMIN_IDS` | Yes | — | Comma-separated numeric Telegram IDs |
| `GEMINI_API_KEY_1..6` | Yes* | — | Google AI Studio key slot(s) (*or legacy `GEMINI_API_KEY`) |
| `GEMINI_ACTIVE_KEY_INDEX` | No | `1` | Starting key slot (`1`–`6`) |
| `GEMINI_MODEL` | Yes | — | Primary model ID (without `models/`) |
| `GEMINI_FALLBACK_MODELS` | No | — | Optional comma-separated fallback models |
| `ALLOW_EXTERNAL_AI` | Yes | `false` | Must be `true` to send queries to Gemini |
| `DATABASE_PATH` | No | `data/bot.sqlite3` | SQLite WAL file path |
| `REQUEST_COOLDOWN_SECONDS` | No | `15` | Per-user request spacing |
| `MODEL_TIMEOUT_SECONDS` | No | `90` | Gemini request timeout |
| `DEEPGRAM_API_KEY_1..6` | No | — | Optional Aura-2 TTS / Nova-3 STT keys (also via `/dgkey`) |
| `DEEPGRAM_MODEL` / `DEEPGRAM_SPEED` | No | `aura-2-athena-en` / `0.80` | Voice preset and learner pace (`0.7`–`1.5` or `default`) |
| `MERRIAM_WEBSTER_DICT_KEY` / `MERRIAM_WEBSTER_THES_KEY` | No | — | Optional MW v3 non-commercial keys (also via `/mwkey`) |
| `BACKUP_HOST_DIR` | No | `/data/english-synonyms/backups` | Docker host directory mounted to `/app/backups` |
| `HEARTBEAT_REQUIRED` | No | `false` | Require `<db>.heartbeat` freshness in `app.health` |

</details>

<details>
<summary><strong>Testing &amp; CI Pipeline</strong></summary>

<br>

All **108** tests run offline with mocked HTTP and Telegram transports — zero API keys required:

```bash
python -m unittest discover -s tests -q
python -m pip check
python -m compileall -q app scripts tests
ruff check app scripts tests
```

GitHub Actions ([`.github/workflows/tests.yml`](.github/workflows/tests.yml)) validates every push across `ubuntu-latest` and `windows-latest`: dependency integrity, bytecode compilation, 108 unit & role-based E2E tests, tracked-file secret hygiene, `ruff`, and clean Docker image build.

</details>

---

<p align="center">
  <strong>Azizbek Yaxyoxonov</strong> · 4th-year Cybersecurity Student, University of Wolverhampton<br>
  <a href="https://github.com/wtfazik">GitHub</a> ·
  <a href="https://github.com/wtfazik/6CS031-Cyber-Threat-Intelligence-Portfolio">CTI Portfolio</a> ·
  <a href="https://www.linkedin.com/in/azizbek-y-502869298/">LinkedIn</a> ·
  <a href="https://t.me/wtf_azik">Telegram</a>
</p>

<p align="center">
  <sub><a href="LICENSE">MIT License</a> · <a href="THIRD_PARTY_NOTICES.md">Third-Party Attributions</a> · <a href="SECURITY.md">Security Policy</a></sub>
</p>
