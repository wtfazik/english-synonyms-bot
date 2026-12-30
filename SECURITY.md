# Security Policy

## Supported Versions

Security fixes are applied to the latest commit on the `main` branch.

## Reporting a Vulnerability

Please **do not** open public GitHub issues for security vulnerabilities, exposed tokens, or credential leaks.

Report vulnerabilities privately via GitHub **Security Advisories** (*Security → Report a vulnerability* in this repository) or contact the repository maintainer directly.

Please include:
- A concise description of the issue and potential impact.
- Minimal reproduction steps (using **fake** tokens/keys only).
- Any suggested fix if available.

## Security & Privacy Model

- **No Secrets in Code or Containers:** `.env`, `.env.*` (except examples), `data/`, `backups/`, SQLite files, logs, and `*.heartbeat` files are excluded via `.gitignore` and `.dockerignore`.
- **Runtime API Keys (`/dgkey`, `/mwkey`):** Admin-only Telegram messages containing keys are deleted automatically where Telegram permits, stored outside Git and backups with `0600` POSIX permissions, and never logged or echoed in status views.
- **Voice Audio Privacy:** Short `/practice` voice notes (`1–20s`, max `2 MB`) are downloaded into memory (`io.BytesIO`), sent to Deepgram Nova-3 STT only when enabled, and never persisted to disk.
- **External Data Minimization:** Telegram user IDs and bot tokens are never sent to Gemini, Merriam-Webster, FreeDictionaryAPI, Datamuse, Tatoeba, LanguageTool, or Deepgram.
- **Injection & SSRF Defenses:** Model and user strings are HTML-escaped before Telegram delivery; external pronunciation URLs are restricted to an HTTPS allowlist (`SAFE_AUDIO_HOSTS`); runtime Docker containers run as non-root UID `10001`.
- **If a Key Was Exposed:** Revoke and rotate it immediately in Google AI Studio, Deepgram Console, Merriam-Webster Developer Portal, or `@BotFather`.
