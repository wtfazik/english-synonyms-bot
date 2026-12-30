# Third-Party Datasets, APIs, and Notices

This project's own source code is released under the [MIT License](LICENSE).
The bot also bundles open-source lexical datasets and calls external APIs under their respective terms and licenses:

## Bundled Datasets (`app/resources/`)

- **CEFR-J Vocabulary Profile (ver. 1.5)**
  - File: `app/resources/cefrj-vocabulary-profile-1.5.csv`
  - Compiled by Yukio Tono, Tono Laboratory at TUFS (Tokyo University of Foreign Studies), distributed via [openlanguageprofiles/olp-en-cefrj](https://github.com/openlanguageprofiles/olp-en-cefrj).
  - Reference: *The CEFR-J Wordlist Version 1.5*, retrieved from `http://www.cefr-j.org/download.html`.
  - Terms: Free for research and commercial use with proper citation; copyright belongs to Tono Laboratory at TUFS.
  - Usage: Offline verification of A1–B2 CEFR labels in [`app/cefr.py`](app/cefr.py).

- **Octanove Vocabulary Profile C1/C2 (ver. 1.0)**
  - File: `app/resources/octanove-vocabulary-profile-c1c2-1.0.csv`
  - Created by Octanove Labs, distributed via [openlanguageprofiles/olp-en-cefrj](https://github.com/openlanguageprofiles/olp-en-cefrj).
  - License: [Creative Commons Attribution-ShareAlike 4.0 International (CC BY-SA 4.0)](https://creativecommons.org/licenses/by-sa/4.0/).
  - Usage: Offline verification of C1–C2 CEFR labels in [`app/cefr.py`](app/cefr.py).

## External APIs (Runtime, Cached Locally in SQLite)

- **FreeDictionaryAPI.com** (`https://freedictionaryapi.com/api/v1/entries/en/{word}`)
  - Powered by English Wiktionary data under CC BY-SA 4.0; no API key required.
  - Usage: IPA transcriptions, synonym/antonym cross-checks in [`app/lexicon.py`](app/lexicon.py).

- **Free Dictionary API** (`https://api.dictionaryapi.dev/api/v2/entries/en/{word}`)
  - Community-run Wiktionary-based API; pronunciation MP3 files carry their own Wikimedia Commons licenses (commonly CC BY-SA 3.0/4.0).
  - Usage: Fallback IPA, relations, and pronunciation MP3 lookup (with direct-link fallback if direct bot download is blocked) in [`app/lexicon.py`](app/lexicon.py) and [`app/bot.py`](app/bot.py).

- **Datamuse API** (`https://api.datamuse.com/words`)
  - Keyless public API (up to 100,000 requests/day).
  - Usage: Synonym/antonym cross-checks to flag possible antonym mistakes and gather frequency metadata in [`app/lexicon.py`](app/lexicon.py).

- **Tatoeba API v1** (`https://api.tatoeba.org/unstable/sentences`)
  - Community-contributed sentences under CC BY 2.0 FR / CC0.
  - Usage: Lazy-loaded real-world EN–RU example pairs via the `Примеры` button with in-message attribution.

- **LanguageTool Public API** (`https://api.languagetool.org/v2/check`)
  - Public endpoint (keyless, rate-limited per IP; the bot caps outgoing calls to 10/min locally and caches results).
  - Usage: Spelling checks on new card examples and user-initiated `/check` grammar/spelling queries.

- **Google Gemini API** (`https://generativelanguage.googleapis.com/v1beta/`)
  - Requires user-supplied API key(s) and explicit `ALLOW_EXTERNAL_AI=true`; governed by Google AI Studio / Gemini API terms.
  - Usage: Structured Russian/English vocabulary card generation and daily word selection in [`app/llm.py`](app/llm.py).

- **Deepgram TTS, STT & Manage API** (`https://api.deepgram.com/v1/`)
  - Optional; requires user-supplied API key(s) (`DEEPGRAM_API_KEY_1..6` or `/dgkey`) and is governed by Deepgram terms of service.
  - Usage: English pronunciation synthesis (Aura-2, MP3 cached locally in SQLite), Nova-3 speech-to-text pronunciation checks (voice bytes processed in memory, never saved to disk), and optional balance checks for administrators in [`app/tts.py`](app/tts.py).

- **Merriam-Webster Collegiate® Dictionary & Thesaurus API v3** (`https://www.dictionaryapi.com/api/v3/references/`)
  - Optional; requires free non-commercial API key(s) (`MERRIAM_WEBSTER_DICT_KEY` / `MERRIAM_WEBSTER_THES_KEY` or `/mwkey`), up to 1,000 queries/day per key; cached locally in SQLite.
  - Usage: Verified definitions, synonyms/antonyms cross-checks, and `/define` lookups in [`app/mw.py`](app/mw.py).

## Privacy Note

Telegram user IDs, bot tokens, and API keys are never sent to the lexical APIs listed above — only queried English words, short example sentences, `/check` text, English words sent for TTS synthesis, or short `/practice` voice messages when Deepgram is enabled. Voice recordings are processed strictly in memory and never persisted to disk.
