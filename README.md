<p align="center">
  <img src="./assets/avatar.png" width="112" height="112" alt="English Synonyms Bot logo">
</p>

<p align="center">
  <img src="./assets/hero.svg" width="100%" alt="English Synonyms Bot — animated project banner">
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
  <strong>Learn the difference between English words, one Telegram card at a time.</strong><br>
  A personal portfolio project for Russian-speaking learners, built with Python and deployed with Docker.<br>
  <a href="#what-the-bot-does">Features</a> · <a href="#a-card-at-a-glance">Example card</a> · <a href="#run-your-own-bot">Quick start</a> · <a href="docs/SETUP_RU.md">Инструкция на русском</a>
</p>

## What the bot does

Send a Russian or English word, such as <code>цель</code> or <code>hot</code>. The bot builds a study card with Russian explanations, English alternatives, examples, and the contexts where each word fits.

- **Learn in context.** Compare meanings, register, and intensity, with approximate CEFR levels and translations.
- **Choose your levels.** Select several levels, such as B1 and C1, and adjust them later.
- **Build a daily habit.** Receive three new words a day by default, with your own time, timezone, topics, and translation preferences.
- **Practise and review.** Use card quizzes, a personal vocabulary list, flashcards, and a progress page with streaks and XP.
- **Listen and speak.** With Deepgram configured, play English audio at a slower pace and practise a phrase by sending a short voice message.
- **Look things up.** Open dictionary definitions, IPA, examples, and grammar checks from the chat.

The running instance uses private access by request through <code>/start</code>. You can also deploy your own instance using the instructions below.

## A card at a glance

An illustrative, shortened card for <strong>«цель»</strong> looks like this. Actual wording and available words depend on the model and your selected levels.

> 📚 **ЦЕЛЬ**  
> A result you want to achieve
>
> ⭐ **goal** — a result you work towards  
> *My goal is to improve my English.*  
> Моя цель — улучшить английский.
>
> **aim** — an intention or something you hope to achieve  
> *Our aim is to make learning easier.*  
> Наша цель — сделать обучение проще.
>
> **target** — a specific result, often a number  
> *We met our sales target.*  
> Мы достигли планового объёма продаж.
>
> 💡 Use **goal** for a general result. Use **target** when you mean a measurable result.
>
> ⚠️ These words overlap, but their grammar and usual contexts differ.

Cards can include approximate CEFR labels, practice sentences for your selected levels, other common meanings, and buttons for review or audio. Level labels depend on the meaning.

<p align="center">
  <img src="./assets/demo.svg" width="100%" alt="Animated illustration of a vocabulary card, inline controls, and voice practice">
</p>

The animation illustrates the learning flow. The current Telegram interface can vary by client and enabled integrations.

## Why I built it

I wanted a vocabulary tool for myself and people close to me that explains why similar English words behave differently. This repository presents the implementation as a portfolio project, including the user experience, API integrations, deployment, and the limits found during evaluation.

<table>
  <tr>
    <td width="50%" valign="top">
      <h3>Handling API failures</h3>
      <p>Gemini requests use bounded retries, key/model cooldowns, and fallback models. Per-user queues keep rapid messages manageable. Keys belonging to the same Google project share its quota.</p>
    </td>
    <td width="50%" valign="top">
      <h3>Checking generated content</h3>
      <p>Pydantic validates the response structure. Local CEFR profiles and dictionary services provide additional checks. English meanings, translations, and examples can still be wrong.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>Voice practice</h3>
      <p>Deepgram Aura-2 generates audio, while Nova-3 transcribes short voice notes. The practice score compares words and phonetic similarity to estimate intelligibility.</p>
    </td>
    <td width="50%" valign="top">
      <h3>Running a private service</h3>
      <p>Access is approved by Telegram user ID. SQLite stores settings and progress. Docker provides a non-root runtime, health checks, persistent storage, and daily database snapshots.</p>
    </td>
  </tr>
</table>

## How it works

<p align="center">
  <img src="./assets/architecture.svg" width="100%" alt="Animated architecture showing Telegram, Gemini, dictionary checks, Deepgram, and SQLite">
</p>

A Telegram message reaches the aiogram dispatcher. Gemini generates structured card data, which is validated and formatted for Telegram. Dictionary integrations add lexical information where available. SQLite stores settings, vocabulary, progress, and delivery records. Deepgram powers the optional audio features.

| Part | Implementation |
|---|---|
| Telegram interface | Python 3.12+, aiogram 3.x |
| Card generation | Gemini REST API through httpx, Pydantic v2 |
| Lexical information | CEFR-J / Octanove profiles, dictionary APIs, Datamuse, Tatoeba, LanguageTool |
| Optional services | Deepgram audio and speech recognition, Merriam-Webster Dictionary / Thesaurus |
| Storage and delivery | SQLite WAL, timezone-aware daily scheduler |
| Deployment | Docker Compose, non-root user, health checks, daily SQLite backups |

Source data and service terms are documented in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Run your own bot

You need Python 3.12+, a Telegram bot token from [@BotFather](https://t.me/BotFather), a numeric Telegram admin ID, and a Google AI Studio API key with access to a text model.

### 1. Download and configure

~~~bash
git clone https://github.com/wtfazik/english-synonyms-bot.git
cd english-synonyms-bot
~~~

Copy <code>.env.example</code> to <code>.env</code> in your editor, then fill in these fields. Keep an existing configuration file if you already have one.

~~~dotenv
TELEGRAM_BOT_TOKEN=YOUR_BOTFATHER_TOKEN
ADMIN_IDS=YOUR_NUMERIC_TELEGRAM_ID
GEMINI_API_KEY_1=YOUR_GOOGLE_AI_STUDIO_KEY
GEMINI_MODEL=YOUR_AVAILABLE_TEXT_MODEL_ID
ALLOW_EXTERNAL_AI=true
~~~

<code>ALLOW_EXTERNAL_AI=true</code> enables sending learning queries to Google. Audio needs an optional <code>DEEPGRAM_API_KEY_1</code>. Merriam-Webster keys are optional too. See [.env.example](.env.example) for all options and [the Russian setup guide](docs/SETUP_RU.md) for details.

### 2. Install and start

<details open>
<summary><strong>Windows · PowerShell</strong></summary>

~~~powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.lock
.venv\Scripts\python -m app.cli models
.venv\Scripts\python -m app.bot
~~~

</details>

<details>
<summary><strong>Linux / macOS</strong></summary>

~~~bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock
.venv/bin/python -m app.cli models
.venv/bin/python -m app.bot
~~~

</details>

The <code>models</code> command lists available model IDs. It does not confirm remaining quota or price. If you need your Telegram ID, run <code>app.cli identify</code> using the same Python interpreter and send your bot <code>/start</code> while its main process is stopped.

### 3. Open Telegram

Send <code>/start</code>, choose your CEFR levels, then send a word. Use <code>/settings</code> to choose your timezone and delivery time. The administrator can approve another person's request with <code>/allow ID</code>.

Run one polling instance per Telegram token. A local terminal must remain running for local delivery.

<details>
<summary><strong>Deploy with Docker Compose</strong></summary>

Set <code>BACKUP_HOST_DIR</code> in <code>.env</code> to an absolute host directory for backups. Create it before starting and give container UID <code>10001</code> write access. For example, on a Linux host:

~~~bash
sudo install -d -m 700 -o 10001 -g 10001 /srv/english-synonyms/backups
~~~

~~~dotenv
BACKUP_HOST_DIR=/srv/english-synonyms/backups
~~~

Then run:

~~~bash
docker compose config --quiet
docker compose up -d --build
docker compose ps
docker compose logs --tail 50 bot
~~~

The bot uses long polling and needs outbound internet access. Its SQLite database lives in a persistent Docker volume. Backups are written to the selected host directory. Keep that volume when updating the container.

</details>

## Everyday commands

| Command | Use |
|---|---|
| Send a word | Get a card for a Russian or English word |
| <code>/levels</code>, <code>/settings</code> | Choose what you learn and when |
| <code>/daily on</code> / <code>/daily off</code> | Enable or pause daily words |
| <code>/define word</code> | Read dictionary information |
| <code>/say phrase</code> | Listen to a phrase, when audio is configured |
| <code>/practice phrase</code> | Practise a phrase with a voice message |
| <code>/vocab</code>, <code>/progress</code> | Review saved words and learning progress |
| <code>/check text</code> | Request a grammar and spelling check |
| <code>/help</code> | Open interactive help |
| <code>/admin</code> | Manage access, service status, and settings as an administrator |

## Reliability, privacy, and measured limits

<p align="center">
  <img src="./assets/security-eval.svg" width="100%" alt="Animated overview of security controls and the 200-word evaluation">
</p>

- **Generated text needs judgement.** In the documented 200-word evaluation, 193 responses passed structural validation within the allowed attempts. Manual review still found incorrect synonym choices. Read the findings in [EVALUATION_RU.md](docs/EVALUATION_RU.md).
- **External services process learning content.** Queries reach Google and enabled lexical services. With voice practice enabled, voice audio is sent to Deepgram. The application handles recordings in memory instead of saving local audio files. The speech score estimates intelligibility and does not provide phoneme-level acoustic assessment.
- **Secrets and user data stay outside Git.** Environment files, runtime key stores, databases, and backups are excluded. Containers run as UID 10001. Report security issues using [SECURITY.md](SECURITY.md).
- **Availability depends on providers.** Retries and fallback keys help with temporary failures. They cannot remove shared quotas or guarantee continuous service.
- **Running costs depend on your setup.** API providers set their own pricing and quotas. Server hosting is paid separately. Optional integrations can add charges.

<details>
<summary><strong>Tests and code navigation</strong></summary>

The current suite contains 108 offline tests using mocked HTTP and Telegram transports.

~~~bash
python -m unittest discover -s tests -q
python -m pip check
python -m compileall -q app scripts tests
ruff check app scripts tests
~~~

GitHub Actions runs tests on Ubuntu and Windows, checks lint and tracked-file hygiene, and builds the Docker image.

| Files | Responsibility |
|---|---|
| <code>app/bot.py</code>, <code>app/cards.py</code>, <code>app/render.py</code> | Telegram handlers and vocabulary cards |
| <code>app/llm.py</code>, <code>app/schema.py</code>, <code>app/prompts.py</code> | Generation, response validation, and prompts |
| <code>app/cefr.py</code>, <code>app/lexicon.py</code>, <code>app/mw.py</code> | Vocabulary profiles and dictionary integrations |
| <code>app/tts.py</code>, <code>app/pronunciation.py</code> | Audio generation and voice practice |
| <code>app/progress.py</code>, <code>app/admin_ui.py</code>, <code>app/help_ui.py</code> | Progress, administration, and help |
| <code>app/db.py</code>, <code>app/scheduler.py</code>, <code>app/backup.py</code>, <code>app/health.py</code> | Persistence, daily delivery, backups, and health checks |

See the [changelog](CHANGELOG.md) for project history.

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
