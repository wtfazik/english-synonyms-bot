<p align="center">
  <img src="./assets/avatar-animated.gif" width="160" height="160" alt="English Synonyms Bot logo">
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
  <img src="https://img.shields.io/badge/Docker-Compose-60a5fa?style=flat-square&amp;logo=docker&amp;logoColor=white" alt="Docker Compose">
  <img src="https://img.shields.io/badge/License-MIT-94a3b8?style=flat-square" alt="MIT License">
</p>

<p align="center">
  <strong>Learn the difference between English words, one Telegram card at a time.</strong><br>
  A personal project by Azizbek Yaxyoxonov, created to make English vocabulary practice part of everyday life.<br>
  <a href="#what-the-bot-does">Features</a> · <a href="#a-card-at-a-glance">Example card</a> · <a href="#running-the-project">Setup</a> · <a href="docs/SETUP_RU.md">Инструкция на русском</a>
</p>

## What the bot does

Send a Russian or English word, such as <code>цель</code> or <code>hot</code>. The bot builds a study card with Russian explanations, English alternatives, examples, and the contexts where each word fits.

- **Learn in context.** Compare meanings, register, and intensity, with approximate CEFR levels and translations.
- **Choose your levels.** Select several levels, such as B1 and C1, and adjust them later.
- **Build a daily habit.** Receive three new words a day by default, with your own time, timezone, topics, and translation preferences.
- **Practise and review.** Use card quizzes, a personal vocabulary list, flashcards, and a progress page with streaks and XP.
- **Listen and speak.** With Deepgram configured, play English audio at a slower pace and practise a phrase by sending a short voice message.
- **Look things up.** Open dictionary definitions, IPA, examples, and grammar checks from the chat.

I use the bot with a small private group. Access to the running instance is approved through <code>/start</code>.

## A card at a glance

An illustrative, shortened card for <strong>«цель»</strong> looks like this. Actual wording and available words depend on the model and your selected levels.

> 📚 **ЦЕЛЬ**  
> Результат, которого вы хотите достичь
>
> ⭐ **goal** — результат, к которому вы стремитесь  
> *My goal is to improve my English.*  
> Моя цель — улучшить английский.
>
> **aim** — намерение, то, чего вы хотите добиться  
> *Our aim is to make learning easier.*  
> Наша цель — сделать обучение проще.
>
> **target** — конкретный результат, часто выраженный числом  
> *We met our sales target.*  
> Мы достигли планового объёма продаж.
>
> 💡 **Goal** подходит для общей цели, **target** — для измеримого результата.
>
> ⚠️ Эти слова близки по смыслу, но отличаются употреблением и грамматикой.

Cards can include approximate CEFR labels, practice sentences for your selected levels, other common meanings, and buttons for review or audio. Level labels depend on the meaning.

<p align="center">
  <img src="./assets/demo.svg" width="100%" alt="Animated illustration of a vocabulary card, inline controls, and voice practice">
</p>

The animation illustrates the learning flow. The current Telegram interface can vary by client and enabled integrations.

## Why I built it

I built this bot for myself and people close to me. Looking up a translation was easy; understanding when to use each alternative took more work. The bot brings those distinctions, examples, and short practice sessions into a conversation I can return to each day.

This repository documents the project I designed and maintain, from the Telegram experience to the generation pipeline and deployment. It also records what I tested and where the results still need improvement.

### Handling API failures

Gemini requests use bounded retries, key/model cooldowns, and fallback models. Per-user queues keep rapid messages manageable. Keys belonging to the same Google project share its quota.

### Checking generated content

Pydantic validates the response structure. Local CEFR profiles and dictionary services provide additional checks. English meanings, translations, and examples can still be wrong.

### Voice practice

Deepgram Aura-2 generates audio, while Nova-3 transcribes short voice notes. The practice score compares words and phonetic similarity to estimate intelligibility.

### Running a private service

Access is approved by Telegram user ID. SQLite stores settings and progress. Docker provides a non-root runtime, health checks, persistent storage, and daily database snapshots.

## Inside the project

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

## Running the project

The application requires Python 3.12+, a Telegram bot token, a numeric admin ID, and a Gemini API key. Audio practice uses an optional Deepgram integration.

1. Clone this repository and install the packages from <code>requirements.lock</code> in a virtual environment.
2. Copy <code>.env.example</code> to <code>.env</code> and fill in the Telegram token, admin ID, Gemini key, and model. Set <code>ALLOW_EXTERNAL_AI=true</code> to enable generation.
3. Run <code>python -m app.bot</code> using that virtual environment.
4. Open the bot in Telegram, send <code>/start</code>, select your levels, and try a word.

Step-by-step commands for local setup and Docker deployment are in the [setup guide](docs/SETUP_RU.md). All available configuration fields are listed in [.env.example](.env.example).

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

## What I tested

<p align="center">
  <img src="./assets/security-eval.svg" width="100%" alt="Animated overview of security controls and the 200-word evaluation">
</p>

- **Generated text needs judgement.** In the documented 200-word evaluation, 193 responses passed structural validation within the allowed attempts. Manual review still found incorrect synonym choices. Read the findings in [EVALUATION_RU.md](docs/EVALUATION_RU.md).
- **External services process learning content.** Queries reach Google and enabled lexical services. With voice practice enabled, voice audio is sent to Deepgram. The application handles recordings in memory instead of saving local audio files. The speech score estimates intelligibility and does not provide phoneme-level acoustic assessment.
- **Secrets and user data stay outside Git.** Environment files, runtime key stores, databases, and backups are excluded. Report security issues using [SECURITY.md](SECURITY.md).
- **Availability depends on providers.** Retries and fallback keys help with temporary failures. They cannot remove shared quotas or guarantee continuous service.

## Who uses this and why it matters

I built and run this bot for a small private group of Russian-speaking English learners (A1–C2) and opened the repository under the MIT licence on 31 December 2026 so others can self-host or study it:

- **For learners and self-hosters:** a single Docker Compose stack turns Telegram into a daily synonym trainer with context-separated alternatives, offline CEFR-J and Octanove level checks, optional dictionary lookups, `0.80×` Deepgram Aura-2 audio, RAM-only Nova-3 voice practice, `/vocab`, and `/progress` drills.
- **For Python and LLM developers:** a reusable reference for `(key, model)`-scoped Gemini rotation across 6 key slots without a global lock, partial-outage SQLite cache guards, strict Pydantic v2 contracts (`extra="forbid"`), `0600` runtime key handling, non-root Docker (`UID 10001`), and 108 offline mocked tests across Ubuntu, Windows, and Docker CI.

I am the primary maintainer (`wtfazik`). I operate a live instance with automated `main`-branch deployment, health checks, and daily backups, and I maintain the repository through CI, dependency updates, and issue triage. This is an early-stage independent project without broad external adoption yet; bug reports and pull requests are welcome via [Issues](https://github.com/wtfazik/english-synonyms-bot/issues) and [CONTRIBUTING.md](CONTRIBUTING.md).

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
