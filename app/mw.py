"""Merriam-Webster Collegiate Dictionary & Thesaurus v3 client with SQLite caching.

API keys are stored only in env vars or an optional 0600 runtime file outside Git/backups,
and are never logged, printed, or returned in status views.
"""

import asyncio
import json
import logging
import os
import re
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

log = logging.getLogger(__name__)

MW_BASE_URL = "https://www.dictionaryapi.com/api/v3/references/"
CACHE_TTL_MW = 30 * 86400
CACHE_TTL_EMPTY = 3 * 86400
_KEY_RE = re.compile(r"^[A-Za-z0-9._-]{12,128}$")
_WORD_RE = re.compile(r"^[A-Za-z][A-Za-z' -]{0,48}$")


_MW_TAG_RE = re.compile(r"\{/?(?:bc|it|b|sc|sup|inf|ldquo|rdquo|gloss|parahw|phrase|qword|wi)\}")
_MW_PIPE_RE = re.compile(r"\{(?:sx|a_link|d_link|et_link|i_link|dxt)\|([^|}]+)(?:\|[^}]*)?\}")


def _clean_mw_text(value: Any) -> str:
    text = str(value or "")
    text = _MW_PIPE_RE.sub(r"\1", text)
    text = _MW_TAG_RE.sub("", text)
    return " ".join(text.split()).strip()


def _parse_mw_dict(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, list) or not payload:
        return {}
    # MW returns a list of suggestion strings when the word has no exact entry.
    entries = [row for row in payload if isinstance(row, dict)]
    if not entries:
        return {}
    entry = entries[0]
    pos = _clean_mw_text(entry.get("fl"))
    pron = ""
    hwi = entry.get("hwi") if isinstance(entry.get("hwi"), dict) else {}
    for pr in (hwi.get("prs") or []):
        if not isinstance(pr, dict):
            continue
        val = _clean_mw_text(pr.get("mw"))
        if val:
            pron = val
            break
    defs: list[str] = []
    for item in entries[:2]:
        for sdef in (item.get("shortdef") or []):
            clean = _clean_mw_text(sdef)
            if clean and clean not in defs:
                defs.append(clean[:180])
            if len(defs) >= 3:
                break
        if len(defs) >= 3:
            break
    return {"pos": pos, "pron": pron, "defs": defs}


def _parse_mw_thesaurus(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, list) or not payload:
        return {}
    entries = [row for row in payload if isinstance(row, dict)]
    if not entries:
        return {}
    syns: set[str] = set()
    ants: set[str] = set()
    defs: list[str] = []
    for entry in entries[:2]:
        meta = entry.get("meta") if isinstance(entry.get("meta"), dict) else {}
        for group in (meta.get("syns") or []):
            if isinstance(group, list):
                for word in group:
                    w = _clean_mw_text(word).casefold()
                    if w:
                        syns.add(w)
        for group in (meta.get("ants") or []):
            if isinstance(group, list):
                for word in group:
                    w = _clean_mw_text(word).casefold()
                    if w:
                        ants.add(w)
        for sdef in (entry.get("shortdef") or []):
            clean = _clean_mw_text(sdef)
            if clean and clean not in defs:
                defs.append(clean[:180])
            if len(defs) >= 2:
                break
    return {
        "synonyms": sorted(syns)[:30],
        "antonyms": sorted(ants)[:30],
        "defs": defs,
    }


class MerriamWebster:
    def __init__(self, config, db, client: httpx.AsyncClient | None = None, store_path: str | Path | None = None):
        self._env_dict_key: str = str(getattr(config, "mw_dict_key", "") or "").strip()
        self._env_thes_key: str = str(getattr(config, "mw_thes_key", "") or "").strip()
        self.store_path: Path | None = Path(store_path) if store_path else None
        self._rt_dict_key: str = ""
        self._rt_thes_key: str = ""
        self.dict_key: str = ""
        self.thes_key: str = ""
        self.db = db
        self._owns_client = client is None
        self.client = client or httpx.AsyncClient(base_url=MW_BASE_URL, timeout=6.0, follow_redirects=False)
        self.stats: dict[str, Any] = {
            "hits": 0,
            "requests": 0,
            "errors": 0,
            "last_error": "",
        }
        self._load_runtime()
        self._rebuild()

    def _load_runtime(self) -> None:
        if not self.store_path or not self.store_path.is_file():
            return
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            log.warning("Could not read runtime Merriam-Webster store; using env defaults")
            return
        if not isinstance(data, dict):
            return
        dk = str(data.get("dict_key") or "").strip()
        tk = str(data.get("thes_key") or "").strip()
        if dk and _KEY_RE.fullmatch(dk):
            self._rt_dict_key = dk
        if tk and _KEY_RE.fullmatch(tk):
            self._rt_thes_key = tk

    def _save_runtime(self) -> None:
        if not self.store_path:
            return
        if not self._rt_dict_key and not self._rt_thes_key:
            with suppress(OSError):
                if self.store_path.exists():
                    self.store_path.unlink()
            return
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, str] = {}
        if self._rt_dict_key:
            payload["dict_key"] = self._rt_dict_key
        if self._rt_thes_key:
            payload["thes_key"] = self._rt_thes_key
        fd, tmp_name = tempfile.mkstemp(prefix=".mw_", suffix=".tmp", dir=str(self.store_path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, self.store_path)
            os.chmod(self.store_path, 0o600)
        except BaseException:
            with suppress(OSError):
                os.unlink(tmp_name)
            raise

    def _rebuild(self) -> None:
        self.dict_key = self._rt_dict_key or self._env_dict_key
        self.thes_key = self._rt_thes_key or self._env_thes_key

    def set_runtime_key(self, kind: str, key: str) -> None:
        if kind not in ("dict", "thes"):
            raise ValueError("Укажите тип ключа: dict или thes.")
        cleaned = (key or "").strip()
        if not _KEY_RE.fullmatch(cleaned):
            raise ValueError("Некорректный формат ключа Merriam-Webster.")
        if kind == "dict":
            self._rt_dict_key = cleaned
        else:
            self._rt_thes_key = cleaned
        self._save_runtime()
        self._rebuild()
        self.stats["last_error"] = ""

    def clear_runtime(self) -> None:
        self._rt_dict_key = ""
        self._rt_thes_key = ""
        self._save_runtime()
        self._rebuild()
        self.stats["last_error"] = ""

    def enabled(self) -> bool:
        return bool(self.dict_key or self.thes_key)

    def key_source(self) -> str:
        has_env = bool(self._env_dict_key or self._env_thes_key)
        has_rt = bool(self._rt_dict_key or self._rt_thes_key)
        if has_env and has_rt:
            return "env+runtime"
        if has_rt:
            return "runtime"
        if has_env:
            return "env"
        return "none"

    async def aclose(self) -> None:
        if self._owns_client:
            await self.client.aclose()

    def _get_cache(self, key: str):
        try:
            return self.db.get_lexical_cache(key) if self.db else None
        except Exception:
            return None

    def _set_cache(self, key: str, value: dict, ttl: int) -> None:
        try:
            if self.db:
                self.db.save_lexical_cache(key, value, ttl=ttl)
        except Exception:
            pass

    async def _fetch_ref(self, ref: str, word: str, key: str) -> tuple[bool, Any]:
        slug = quote(word.casefold(), safe="")
        self.stats["requests"] += 1
        try:
            r = await self.client.get(f"{ref}/json/{slug}", params={"key": key}, timeout=6.0)
        except httpx.HTTPError as exc:
            self.stats["errors"] += 1
            self.stats["last_error"] = f"{ref}: {type(exc).__name__}"
            return False, None
        if r.status_code != 200:
            self.stats["errors"] += 1
            self.stats["last_error"] = f"{ref}: HTTP {r.status_code}"
            return False, None
        try:
            return True, r.json()
        except ValueError:
            # MW returns plain text ("Invalid API key...") on mismatched or invalid keys.
            self.stats["errors"] += 1
            self.stats["last_error"] = f"{ref}: неверный ключ или ответ"
            return False, None

    async def lookup(self, word: str) -> dict[str, Any]:
        clean = " ".join((word or "").strip().split())
        if not clean or not _WORD_RE.fullmatch(clean) or not self.enabled():
            return {}
        tasks = []
        kinds = []
        result: dict[str, Any] = {
            "word": clean,
            "pos": "",
            "pron": "",
            "defs": [],
            "synonyms": [],
            "antonyms": [],
            "sources": [],
        }

        if self.dict_key:
            d_key = f"mw_d:{clean.casefold()}"
            cached_d = self._get_cache(d_key)
            if cached_d is not None:
                self.stats["hits"] += 1
                result["pos"] = cached_d.get("pos", "")
                result["pron"] = cached_d.get("pron", "")
                result["defs"].extend(cached_d.get("defs") or [])
                if cached_d.get("defs") or cached_d.get("pron"):
                    result["sources"].append("Merriam-Webster Dictionary")
            else:
                tasks.append(self._fetch_ref("collegiate", clean, self.dict_key))
                kinds.append(("d", d_key))

        if self.thes_key:
            t_key = f"mw_t:{clean.casefold()}"
            cached_t = self._get_cache(t_key)
            if cached_t is not None:
                self.stats["hits"] += 1
                result["synonyms"] = list(cached_t.get("synonyms") or [])
                result["antonyms"] = list(cached_t.get("antonyms") or [])
                if not result["defs"]:
                    result["defs"].extend(cached_t.get("defs") or [])
                if result["synonyms"] or result["antonyms"] or cached_t.get("defs"):
                    result["sources"].append("Merriam-Webster Thesaurus")
            else:
                tasks.append(self._fetch_ref("thesaurus", clean, self.thes_key))
                kinds.append(("t", t_key))

        if tasks:
            fetched = await asyncio.gather(*tasks, return_exceptions=True)
            for (kind, cache_key), outcome in zip(kinds, fetched, strict=True):
                if not isinstance(outcome, tuple):
                    continue
                ok, payload = outcome
                if not ok:
                    continue
                if kind == "d":
                    parsed = _parse_mw_dict(payload)
                    self._set_cache(cache_key, parsed, CACHE_TTL_MW if parsed else CACHE_TTL_EMPTY)
                    if parsed:
                        result["pos"] = parsed.get("pos", "")
                        result["pron"] = parsed.get("pron", "")
                        result["defs"] = list(parsed.get("defs") or []) + result["defs"]
                        result["sources"].append("Merriam-Webster Dictionary")
                else:
                    parsed = _parse_mw_thesaurus(payload)
                    self._set_cache(cache_key, parsed, CACHE_TTL_MW if parsed else CACHE_TTL_EMPTY)
                    if parsed:
                        result["synonyms"] = list(parsed.get("synonyms") or [])
                        result["antonyms"] = list(parsed.get("antonyms") or [])
                        if not result["defs"]:
                            result["defs"] = list(parsed.get("defs") or [])
                        result["sources"].append("Merriam-Webster Thesaurus")

        # Deduplicate definitions cleanly while preserving order.
        result["defs"] = list(dict.fromkeys(result["defs"]))[:3]
        result["sources"] = list(dict.fromkeys(result["sources"]))
        return result

    async def verify_key(self, kind: str, probe_word: str = "test") -> tuple[bool, str]:
        """Validate a configured MW key live without caching or exposing the secret."""
        if kind not in ("dict", "thes"):
            return False, "неверный тип"
        key = self.dict_key if kind == "dict" else self.thes_key
        if not key:
            return False, "не задан"
        ref = "collegiate" if kind == "dict" else "thesaurus"
        ok, payload = await self._fetch_ref(ref, probe_word, key)
        if not ok:
            return False, self.stats["last_error"] or f"{ref}: ошибка"
        if isinstance(payload, list):
            return True, "работает"
        return False, "неожиданный ответ API"

    async def probe(self) -> dict[str, str]:
        out: dict[str, str] = {}
        tasks = []
        kinds = []
        if self.dict_key:
            kinds.append("dict")
            tasks.append(self.verify_key("dict"))
        else:
            out["dict"] = "не задан"
        if self.thes_key:
            kinds.append("thes")
            tasks.append(self.verify_key("thes"))
        else:
            out["thes"] = "не задан"
        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for kind, res in zip(kinds, results, strict=True):
                if isinstance(res, tuple):
                    _, msg = res
                    out[kind] = msg
                else:
                    out[kind] = "ошибка проверки"
        return out

    def summary(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled(),
            "dict_enabled": bool(self.dict_key),
            "thes_enabled": bool(self.thes_key),
            "source": self.key_source(),
            "hits": self.stats["hits"],
            "requests": self.stats["requests"],
            "errors": self.stats["errors"],
            "last_error": self.stats["last_error"],
        }
