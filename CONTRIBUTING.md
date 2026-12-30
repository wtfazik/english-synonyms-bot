# Contributing Guide

Thank you for your interest in improving **english-synonyms-bot**!

## Development Setup

Requires **Python 3.12+**.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock
cp .env.example .env
```

On Windows (PowerShell):

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.lock
Copy-Item .env.example .env
```

> Never run two polling processes with the same `TELEGRAM_BOT_TOKEN`, and never commit `.env`, databases, backups, or API keys.

## Running Checks Before Opening a PR

All tests run offline using mocked HTTP and Telegram transports:

```bash
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m pip check
.venv/bin/python -m compileall -q app scripts tests
ruff check app scripts tests
```

## Architecture Principles

- Maintain the existing modular structure (`app/bot.py`, `app/db.py`, `app/llm.py`, `app/lexicon.py`, `app/mw.py`, `app/tts.py`, `app/pronunciation.py`, `app/cards.py`, `app/progress.py`, `app/admin_ui.py`, `app/help_ui.py`, `app/scheduler.py`).
- Preserve backwards compatibility for SQLite (`data/bot.sqlite3`) and `.env.example` / `.env.server.example`.
- Do not modify `app/schema.py` or `app/prompts.py` without testing edge cases and explaining the linguistic rationale.
- Fail soft on optional external APIs so third-party outages never block vocabulary cards.
- Keep user-facing accuracy claims honest — never report LLM accuracy percentages beyond measured results in [`docs/EVALUATION_RU.md`](docs/EVALUATION_RU.md), and label Deepgram Nova-3 STT scores accurately as intelligibility/alignment (not phoneme-level acoustic scoring).

## Pull Requests

1. Fork the repository and create a focused feature branch.
2. Add or update unit/integration tests in `tests/`.
3. Verify `unittest`, `pip check`, `compileall`, and `ruff` pass.
4. Ensure no secrets, personal paths, tokens, or `data/` files appear in your diff.
5. Open a PR using the repository PR template.
