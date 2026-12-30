"""Unified open-source lexical verification, IPA/audio, Tatoeba examples, and LanguageTool client.

All network calls are cached in SQLite, strictly time-bounded, rate-limited where needed,
and fail soft so external outages never block vocabulary cards.
"""

import asyncio
import hashlib
import logging
import re
import time
from collections import deque
from urllib.parse import quote, urlparse

import httpx

from .cefr import lookup_cefr
from .db import normalize
from .render import contains_word, select_main_card
from .schema import Card, Collection

log = logging.getLogger(__name__)

SAFE_AUDIO_HOSTS = frozenset({
    "api.dictionaryapi.dev",
    "upload.wikimedia.org",
    "commons.wikimedia.org",
})
SINGLE_EN_WORD_RE = re.compile(r"^[A-Za-z][A-Za-z'-]{0,40}$")
HAS_LATIN_RE = re.compile(r"[A-Za-z]")
LT_MAX_PER_MINUTE = 10
LT_WINDOW_SECONDS = 60.0
CACHE_TTL_DICT = 30 * 86400
CACHE_TTL_LT = 7 * 86400
CACHE_TTL_EMPTY = 3 * 86400


def is_safe_audio_url(url: str) -> bool:
    if not isinstance(url, str) or not url.startswith("https://") or len(url) > 400:
        return False
    parsed = urlparse(url)
    return parsed.scheme == "https" and parsed.hostname in SAFE_AUDIO_HOSTS


def frequency_label(freq: float | int | None) -> str:
    if freq is None:
        return ""
    try:
        val = float(freq)
    except (ValueError, TypeError):
        return ""
    if val >= 20.0:
        return "частотное"
    if val >= 3.0:
        return "обычная частота"
    if val > 0:
        return "редкое"
    return ""


def _pick_freedict_ipa(entries) -> str:
    preferred = []
    fallback = []
    if not isinstance(entries, list):
        return ""
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        lang = entry.get("language")
        if isinstance(lang, dict) and lang.get("code") not in (None, "en"):
            continue
        for pron in entry.get("pronunciations") or []:
            if not isinstance(pron, dict):
                continue
            text = (pron.get("text") or "").strip()
            if not text or pron.get("type") not in (None, "ipa"):
                continue
            tags = {str(t).casefold() for t in (pron.get("tags") or [])}
            if "general american" in tags or "received pronunciation" in tags:
                preferred.append(text)
            else:
                fallback.append(text)
    return preferred[0] if preferred else (fallback[0] if fallback else "")


def _collect_freedict_relations(entries):
    synonyms = set()
    antonyms = set()
    if not isinstance(entries, list):
        return [], []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        lang = entry.get("language")
        if isinstance(lang, dict) and lang.get("code") not in (None, "en"):
            continue
        for sense in entry.get("senses") or []:
            if not isinstance(sense, dict):
                continue
            for item in sense.get("synonyms") or []:
                val = item if isinstance(item, str) else item.get("word", "") if isinstance(item, dict) else ""
                if val.strip():
                    synonyms.add(val.strip().casefold())
            for item in sense.get("antonyms") or []:
                val = item if isinstance(item, str) else item.get("word", "") if isinstance(item, dict) else ""
                if val.strip():
                    antonyms.add(val.strip().casefold())
    return sorted(synonyms)[:30], sorted(antonyms)[:30]


def _parse_dictdev(payload):
    ipa = ""
    audio = ""
    synonyms = set()
    antonyms = set()
    if not isinstance(payload, list):
        return ipa, audio, [], []
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        if not ipa and isinstance(entry.get("phonetic"), str):
            ipa = entry["phonetic"].strip()
        for ph in entry.get("phonetics") or []:
            if not isinstance(ph, dict):
                continue
            if not ipa and isinstance(ph.get("text"), str) and ph["text"].strip():
                ipa = ph["text"].strip()
            cand_audio = (ph.get("audio") or "").strip()
            if cand_audio and is_safe_audio_url(cand_audio):
                if not audio or "-us." in cand_audio.casefold():
                    audio = cand_audio
        for meaning in entry.get("meanings") or []:
            if not isinstance(meaning, dict):
                continue
            for key, target in (("synonyms", synonyms), ("antonyms", antonyms)):
                for word in meaning.get(key) or []:
                    if isinstance(word, str) and word.strip():
                        target.add(word.strip().casefold())
            for dfn in meaning.get("definitions") or []:
                if not isinstance(dfn, dict):
                    continue
                for key, target in (("synonyms", synonyms), ("antonyms", antonyms)):
                    for word in dfn.get(key) or []:
                        if isinstance(word, str) and word.strip():
                            target.add(word.strip().casefold())
    return ipa, audio, sorted(synonyms)[:30], sorted(antonyms)[:30]


class Lexicon:
    def __init__(self, db, client=None, mw=None):
        self.db = db
        self.mw = mw
        self._owns_client = client is None
        self.client = client or httpx.AsyncClient(timeout=4.5, follow_redirects=False)
        self._lt_times: deque[float] = deque()
        self.stats = {
            "dict_hits": 0,
            "datamuse_hits": 0,
            "tatoeba_hits": 0,
            "lt_checks": 0,
            "lt_issues": 0,
            "antonym_flags": 0,
            "mw_hits": 0,
            "errors": 0,
        }

    async def aclose(self):
        if self._owns_client:
            await self.client.aclose()

    def _get_json_cache(self, key):
        try:
            return self.db.get_lexical_cache(key)
        except Exception:
            return None

    def _set_json_cache(self, key, value, ttl):
        try:
            self.db.save_lexical_cache(key, value, ttl=ttl)
        except Exception:
            pass

    async def dictionary(self, word: str) -> dict:
        clean = " ".join((word or "").strip().split())
        if not SINGLE_EN_WORD_RE.fullmatch(clean):
            return {}
        key = f"dict:{clean.casefold()}"
        cached = self._get_json_cache(key)
        if cached is not None:
            self.stats["dict_hits"] += 1
            return cached
        slug = quote(clean.casefold(), safe="")
        ipa = ""
        audio_url = ""
        synonyms = set()
        antonyms = set()
        sources = []
        fd_transient = False
        dev_transient = False
        any_ok = False

        # Fetch FreeDictionaryAPI.com (IPA/relations) and dictionaryapi.dev (MP3 audio/fallback) concurrently.
        async def fetch_fd_com():
            return await self.client.get(f"https://freedictionaryapi.com/api/v1/entries/en/{slug}")

        async def fetch_dict_dev():
            return await self.client.get(f"https://api.dictionaryapi.dev/api/v2/entries/en/{slug}")

        fd_res, dev_res = await asyncio.gather(fetch_fd_com(), fetch_dict_dev(), return_exceptions=True)

        if isinstance(fd_res, httpx.Response) and fd_res.status_code == 200:
            any_ok = True
            try:
                body = fd_res.json()
                entries = body.get("entries") if isinstance(body, dict) else []
                ipa = _pick_freedict_ipa(entries)
                syn, ant = _collect_freedict_relations(entries)
                synonyms.update(syn)
                antonyms.update(ant)
                if ipa or syn or ant:
                    sources.append("freedictionaryapi.com")
            except (ValueError, TypeError, AttributeError):
                fd_transient = True
                self.stats["errors"] += 1
        elif isinstance(fd_res, Exception):
            fd_transient = True
            self.stats["errors"] += 1
        elif isinstance(fd_res, httpx.Response) and fd_res.status_code != 404:
            fd_transient = True
            self.stats["errors"] += 1

        if isinstance(dev_res, httpx.Response) and dev_res.status_code == 200:
            any_ok = True
            try:
                d_ipa, d_audio, d_syn, d_ant = _parse_dictdev(dev_res.json())
                if not ipa and d_ipa:
                    ipa = d_ipa
                if d_audio:
                    audio_url = d_audio
                synonyms.update(d_syn)
                antonyms.update(d_ant)
                if d_ipa or d_audio or d_syn or d_ant:
                    sources.append("dictionaryapi.dev")
            except (ValueError, TypeError, AttributeError):
                dev_transient = True
                self.stats["errors"] += 1
        elif isinstance(dev_res, Exception):
            dev_transient = True
            self.stats["errors"] += 1
        elif isinstance(dev_res, httpx.Response) and dev_res.status_code != 404:
            dev_transient = True
            self.stats["errors"] += 1

        has_data = bool(ipa or audio_url or synonyms or antonyms)
        if not any_ok and (fd_transient or dev_transient):
            # Do not cache transient network/rate-limit outages as empty entries.
            return {}

        data = {
            "word": clean,
            "ipa": ipa,
            "audio_url": audio_url,
            "synonyms": sorted(synonyms)[:30],
            "antonyms": sorted(antonyms)[:30],
            "sources": sources,
        }
        # Only cache partial or empty responses long-term when neither endpoint had a transient failure.
        if has_data and not (fd_transient and dev_transient):
            ttl = CACHE_TTL_DICT if not (fd_transient or dev_transient) else 3600
            self._set_json_cache(key, data, ttl)
        elif not fd_transient and not dev_transient:
            self._set_json_cache(key, data, CACHE_TTL_EMPTY)
        return data

    async def datamuse(self, word: str) -> dict:
        clean = (word or "").strip()
        if not SINGLE_EN_WORD_RE.fullmatch(clean):
            return {}
        key = f"dm:{clean.casefold()}"
        cached = self._get_json_cache(key)
        if cached is not None:
            self.stats["datamuse_hits"] += 1
            return cached
        slug = quote(clean.casefold(), safe="")

        async def fetch_syn():
            return await self.client.get(f"https://api.datamuse.com/words?rel_syn={slug}&max=15&md=f")

        async def fetch_ant():
            return await self.client.get(f"https://api.datamuse.com/words?rel_ant={slug}&max=15")

        async def fetch_freq():
            return await self.client.get(f"https://api.datamuse.com/words?sp={slug}&max=1&md=f")

        syn_res, ant_res, freq_res = await asyncio.gather(fetch_syn(), fetch_ant(), fetch_freq(), return_exceptions=True)
        synonyms = []
        antonyms = []
        freqs = {}
        head_freq = None
        syn_ok = False
        ant_ok = False
        if isinstance(syn_res, httpx.Response) and syn_res.status_code == 200:
            try:
                payload = syn_res.json()
                if isinstance(payload, list):
                    syn_ok = True
                    for item in payload:
                        if not isinstance(item, dict):
                            continue
                        w = (item.get("word") or "").strip().casefold()
                        if w:
                            synonyms.append(w)
                            for tag in item.get("tags") or []:
                                if isinstance(tag, str) and tag.startswith("f:"):
                                    try:
                                        freqs[w] = float(tag[2:])
                                    except ValueError:
                                        pass
            except (ValueError, TypeError, AttributeError):
                self.stats["errors"] += 1
        else:
            self.stats["errors"] += 1

        if isinstance(ant_res, httpx.Response) and ant_res.status_code == 200:
            try:
                payload = ant_res.json()
                if isinstance(payload, list):
                    ant_ok = True
                    for item in payload:
                        if not isinstance(item, dict):
                            continue
                        w = (item.get("word") or "").strip().casefold()
                        if w:
                            antonyms.append(w)
            except (ValueError, TypeError, AttributeError):
                self.stats["errors"] += 1
        else:
            self.stats["errors"] += 1

        if isinstance(freq_res, httpx.Response) and freq_res.status_code == 200:
            try:
                payload = freq_res.json()
                if isinstance(payload, list) and payload and isinstance(payload[0], dict):
                    matched = (payload[0].get("word") or "").strip().casefold()
                    if matched == clean.casefold():
                        for tag in payload[0].get("tags") or []:
                            if isinstance(tag, str) and tag.startswith("f:"):
                                head_freq = float(tag[2:])
                                freqs[matched] = head_freq
                                break
            except (ValueError, TypeError, AttributeError):
                pass

        if not syn_ok and not ant_ok:
            return {}
        data = {
            "synonyms": list(dict.fromkeys(synonyms))[:20],
            "antonyms": list(dict.fromkeys(antonyms))[:20],
            "freqs": freqs,
            "head_freq": head_freq,
        }
        # Only cache for 30 days when both synonym and antonym endpoints succeeded.
        self._set_json_cache(key, data, CACHE_TTL_DICT if (syn_ok and ant_ok) else 3600)
        return data

    async def tatoeba_examples(self, word: str, limit: int = 4) -> list[tuple[str, str]]:
        clean = " ".join((word or "").strip().split())
        if not clean or len(clean) > 60 or not HAS_LATIN_RE.search(clean):
            return []
        key = f"tat:{clean.casefold()}:{limit}"
        cached = self._get_json_cache(key)
        if cached is not None:
            self.stats["tatoeba_hits"] += 1
            return [(item[0], item[1]) for item in cached]
        try:
            r = await self.client.get(
                "https://api.tatoeba.org/unstable/sentences",
                params={
                    "lang": "eng",
                    "q": clean,
                    "trans:lang": "rus",
                    "limit": 10,
                    "sort": "relevance",
                },
            )
            if r.status_code != 200:
                self.stats["errors"] += 1
                return []
            body = r.json()
            if not isinstance(body, dict):
                self.stats["errors"] += 1
                return []
        except (httpx.HTTPError, ValueError, TypeError):
            self.stats["errors"] += 1
            return []

        exact_pairs = []
        other_pairs = []
        seen_en = set()
        single = bool(SINGLE_EN_WORD_RE.fullmatch(clean))
        for row in body.get("data") or []:
            if not isinstance(row, dict):
                continue
            en = " ".join((row.get("text") or "").split())
            if not en or len(en) > 150 or len(en) < 8 or en.casefold() in seen_en:
                continue
            raw_trans = row.get("translations") or []
            flat_trans = []
            for entry in raw_trans:
                if isinstance(entry, dict):
                    flat_trans.append(entry)
                elif isinstance(entry, list):
                    flat_trans.extend(sub for sub in entry if isinstance(sub, dict))
            translations = [
                t for t in flat_trans
                if t.get("lang") == "rus" and (t.get("text") or "").strip()
            ]
            if not translations:
                continue
            translations.sort(key=lambda t: (0 if t.get("is_direct") else 1, len(t.get("text") or "")))
            ru = " ".join(str(translations[0]["text"]).split())
            if not ru or len(ru) > 180:
                continue
            seen_en.add(en.casefold())
            if not single or contains_word(en, clean):
                exact_pairs.append([en, ru])
            else:
                other_pairs.append([en, ru])
        pairs = (exact_pairs + other_pairs)[:limit]
        ttl = CACHE_TTL_DICT if pairs else CACHE_TTL_EMPTY
        self._set_json_cache(key, pairs, ttl)
        return [(p[0], p[1]) for p in pairs]

    def _lt_allow(self) -> bool:
        now = time.monotonic()
        while self._lt_times and now - self._lt_times[0] >= LT_WINDOW_SECONDS:
            self._lt_times.popleft()
        if len(self._lt_times) >= LT_MAX_PER_MINUTE:
            return False
        self._lt_times.append(now)
        return True

    async def check_text_detailed(self, text: str) -> tuple[list[dict], str]:
        """Check English text via LanguageTool and return (issues, status)."""
        clean = " ".join((text or "").split())
        if not clean:
            return [], "empty"
        if len(clean) > 500:
            return [], "too_long"
        if not HAS_LATIN_RE.search(clean):
            return [], "no_latin"
        digest = hashlib.sha256(clean.encode("utf-8")).hexdigest()[:24]
        key = f"lt:{digest}"
        cached = self._get_json_cache(key)
        if cached is not None:
            return cached, "ok"
        if not self._lt_allow():
            return [], "rate_limited"
        self.stats["lt_checks"] += 1
        try:
            r = await self.client.post(
                "https://api.languagetool.org/v2/check",
                data={"text": clean, "language": "en-US"},
            )
            if r.status_code == 429:
                self.stats["errors"] += 1
                return [], "rate_limited"
            if r.status_code != 200:
                self.stats["errors"] += 1
                return [], "error"
            body = r.json()
            if not isinstance(body, dict):
                self.stats["errors"] += 1
                return [], "error"
        except (httpx.HTTPError, ValueError, TypeError):
            self.stats["errors"] += 1
            return [], "error"

        matches = []
        for item in (body.get("matches") or [])[:6]:
            if not isinstance(item, dict):
                continue
            rule = item.get("rule") if isinstance(item.get("rule"), dict) else {}
            # Ignore pure whitespace/stylistic hints on short learning cards.
            if rule.get("issueType") in ("whitespace", "style"):
                continue
            repl = [
                str(rep.get("value", ""))
                for rep in (item.get("replacements") or [])[:3]
                if isinstance(rep, dict) and rep.get("value")
            ]
            ctx_obj = item.get("context") if isinstance(item.get("context"), dict) else {}
            ctx = str(ctx_obj.get("text") or "")
            matches.append({
                "message": str(item.get("shortMessage") or item.get("message") or "").strip(),
                "replacements": repl,
                "context": ctx.strip()[:120],
                "issue_type": str(rule.get("issueType") or ""),
            })
        if matches:
            self.stats["lt_issues"] += len(matches)
        self._set_json_cache(key, matches, CACHE_TTL_LT)
        return matches, "ok"

    async def check_text(self, text: str) -> list[dict]:
        issues, _ = await self.check_text_detailed(text)
        return issues

    async def enrich_card(self, result: Card | Collection, active_levels=None, *, check_examples: bool = False) -> dict:
        _, _, main, visible = select_main_card(result, active_levels)
        verified_cefr = {}
        for word in main.words:
            found = lookup_cefr(word.en, main.part_of_speech)
            if found:
                verified_cefr[word.en.casefold()] = found

        if not visible:
            return {"ipa": "", "audio_url": "", "audio_word": "", "verified_cefr": verified_cefr, "notes": [], "freqs": {}}

        top_word = visible[0].en
        ref_word = main.source.strip() if SINGLE_EN_WORD_RE.fullmatch(main.source.strip()) else top_word

        tasks = [self.dictionary(top_word), self.datamuse(ref_word)]
        mw_idx = None
        if self.mw and self.mw.enabled():
            mw_idx = len(tasks)
            tasks.append(self.mw.lookup(ref_word))
        lt_idx = None
        if check_examples:
            sample_text = " ".join(w.example.en for w in visible[:2] if w.example.en)
            lt_idx = len(tasks)
            tasks.append(self.check_text(sample_text))
        results = await asyncio.gather(*tasks, return_exceptions=True)

        dict_info = results[0] if isinstance(results[0], dict) else {}
        dm_info = results[1] if isinstance(results[1], dict) else {}
        mw_info = results[mw_idx] if (mw_idx is not None and isinstance(results[mw_idx], dict)) else {}
        lt_issues = results[lt_idx] if (lt_idx is not None and isinstance(results[lt_idx], list)) else []
        if mw_info.get("synonyms") or mw_info.get("antonyms"):
            self.stats["mw_hits"] += 1

        known_syns = set(dict_info.get("synonyms") or ()) | set(dm_info.get("synonyms") or ()) | set(mw_info.get("synonyms") or ())
        known_ants = set(dict_info.get("antonyms") or ()) | set(dm_info.get("antonyms") or ()) | set(mw_info.get("antonyms") or ())
        # Only warn when a word is listed as an antonym and not also as a synonym (reduces polysemy noise).
        strict_ants = known_ants - known_syns
        notes = []
        for word in visible:
            low = word.en.casefold()
            if low != ref_word.casefold() and low in strict_ants:
                self.stats["antonym_flags"] += 1
                notes.append(f"Сверьте «{word.en}»: словари отмечают его как антоним к «{ref_word}».")
        for issue in lt_issues[:1]:
            if issue.get("issue_type") == "misspelling" and issue.get("replacements"):
                hint = ", ".join(issue["replacements"][:2])
                notes.append(f"Возможная опечатка в примере (LanguageTool): варианты — {hint}.")

        # Verify cache key friendliness by keeping return purely JSON-serializable.
        return {
            "ipa": dict_info.get("ipa", ""),
            "audio_url": dict_info.get("audio_url", ""),
            "audio_word": top_word if dict_info.get("audio_url") else "",
            "verified_cefr": verified_cefr,
            "notes": notes[:2],
            "example_word": normalize(top_word) if HAS_LATIN_RE.search(top_word) else "",
            "freqs": dict(dm_info.get("freqs") or {}),
        }
