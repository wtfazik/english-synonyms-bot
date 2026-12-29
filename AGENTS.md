# Project Guidelines (`english-synonyms-bot`)

- **Language & Stack:** Python 3.12+, `aiogram` 3.x, `httpx`, `pydantic` v2, SQLite (WAL), Docker Compose.
- **Core Rule:** Continue and maintain the existing architecture; do not rewrite the bot from scratch or alter `app/schema.py` / `app/prompts.py` without testing edge cases.
- **Testing & Checks:** Always run `python -m unittest discover -s tests -q` and `python -m pip check` after any code change (and `ruff check app scripts tests --select E4,E7,E9,F` where available).
- **Live Auto-Deploy (`main`):** Every push to `main` automatically deploys to the live Telegram bot container within ~30–60 seconds: the server fetches `origin/main`, runs `unittest` first (aborting deploy if tests fail), builds a clean release with existing server `.env`, checks container health (`app.health`), and rolls back automatically on failure. When the user asks to apply an improvement/fix to the live bot, verify tests pass and **commit + push to `main`**.
- **Security & Secrets:**
  - Never commit `.env`, `.env.*` (except examples), `data/`, `evaluation-results/`, databases, logs, tokens, or private keys.
  - Never print secret values in output or logs.
  - Never run a second polling process with the same `TELEGRAM_BOT_TOKEN`.
- **Docker Safety:** Preserve the persistent database volume; never run `docker compose down -v` or destructive pruning on live deployments. Validate `compose.yaml` with `docker compose config --quiet` so `.env` secrets are not printed.
- **Evaluation Discipline:** Treat LLM synonym quality claims conservatively; never claim accuracy percentages beyond measured results in `docs/EVALUATION_RU.md`.
