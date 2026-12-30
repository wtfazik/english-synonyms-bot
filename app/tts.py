"""Multi-key Deepgram Aura-2 TTS client with SQLite caching, failover, and balance checks.

API keys are never logged, printed, or returned in status/balance views.
"""

import asyncio
import hashlib
import json
import logging
import math
import os
import re
import tempfile
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger(__name__)

DEEPGRAM_BASE_URL = "https://api.deepgram.com/v1/"
MAX_TEXT_CHARS = 200
MAX_AUDIO_BYTES = 2_000_000
SLOW_SPEED = 0.80
BALANCES_TTL_SECONDS = 300.0
_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_KEY_RE = re.compile(r"^[A-Za-z0-9._~+-]{20,128}$")
_MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
_MARKUP_RE = re.compile(r"[*_`~<>]+")
_HAS_LATIN_RE = re.compile(r"[A-Za-z]")


class TTSError(RuntimeError):
    """Safe, user-facing TTS error without secrets."""


@dataclass(frozen=True)
class AudioResult:
    cache_key: str
    audio_bytes: bytes
    file_id: str
    model: str
    speed: float | None
    cached: bool
    slot: int
    text: str


def estimate_usd(model: str, chars: int) -> float:
    low = (model or "").casefold()
    if low.startswith("aura-2-"):
        rate = 0.030
    elif low.startswith("flux-"):
        rate = 0.045
    elif low.startswith("aura-"):
        rate = 0.015
    else:
        rate = 0.030
    return (max(0, chars) / 1000.0) * rate


def estimate_stt_usd(duration_s: float) -> float:
    # Deepgram Nova-3 pre-recorded PAYG rate ($0.0043/min).
    return (max(1.0, float(duration_s or 0.0)) / 60.0) * 0.0043


def clean_tts_text(text: str) -> str:
    cleaned = _MARKUP_RE.sub("", text or "")
    cleaned = " ".join(cleaned.split()).strip()
    if not cleaned or not _HAS_LATIN_RE.search(cleaned):
        return ""
    return cleaned[:MAX_TEXT_CHARS]


def audio_cache_key(text: str, model: str, speed: float | None) -> str:
    speed_tag = "default" if speed is None else f"{speed:.2f}"
    raw = f"dg|{model.casefold()}|{speed_tag}|{text.casefold()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _parse_retry_after(header_value: str | None) -> float:
    if not header_value:
        return 60.0
    try:
        return max(15.0, min(120.0, float(header_value.strip())))
    except ValueError:
        return 60.0


def _voice_label(model: str) -> str:
    parts = (model or "").split("-")
    if len(parts) >= 3 and parts[0] == "aura" and parts[1] == "2":
        return f"Aura-2 {parts[2].title()}"
    return model or "Deepgram"


VOICE_PRESETS: tuple[str, ...] = (
    "aura-2-athena-en",
    "aura-2-thalia-en",
    "aura-2-arcas-en",
    "aura-2-draco-en",
)
SPEED_PRESETS: tuple[float, ...] = (0.80, 0.90, 1.00)
DEFAULT_SPEED = 0.80


class DeepgramTTS:
    def __init__(self, config, db, client: httpx.AsyncClient | None = None, store_path: str | Path | None = None):
        self._env_keys: tuple[str, ...] = tuple(k for k in (getattr(config, "deepgram_keys", ()) or ()) if k)
        self._env_model: str = getattr(config, "deepgram_model", "aura-2-athena-en") or "aura-2-athena-en"
        self._env_speed: float | None = getattr(config, "deepgram_speed", DEFAULT_SPEED)
        self.store_path: Path | None = Path(store_path) if store_path else None
        self._runtime_slots: dict[str, str] = {}
        self._runtime_budgets: dict[str, float] = {}
        self._runtime_model: str | None = None
        self._runtime_speed_set: bool = False
        self._runtime_speed: float | None = None
        self.keys: tuple[str, ...] = ()
        self.model: str = self._env_model
        self.speed: float | None = self._env_speed
        self.db = db
        self._owns_client = client is None
        self.client = client or httpx.AsyncClient(
            base_url=DEEPGRAM_BASE_URL,
            timeout=15.0,
            follow_redirects=False,
        )
        self.active_key = 0
        self.key_until: dict[int, float] = {}
        self.stats: dict[str, Any] = {
            "failovers": 0,
            "speed_fallbacks": 0,
            "last_error": "",
        }
        self._balances_cache: dict[str, Any] | None = None
        self._balances_at: float | None = None
        self._load_runtime()
        self._rebuild_effective()

    def _load_runtime(self) -> None:
        if not self.store_path or not self.store_path.is_file():
            return
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            log.warning("Could not read runtime Deepgram config store; using env defaults")
            return
        if not isinstance(data, dict):
            return
        raw_slots = data.get("slots")
        if isinstance(raw_slots, dict):
            self._runtime_slots = {
                str(slot): val.strip()
                for slot, val in raw_slots.items()
                if str(slot) in {"1", "2", "3", "4", "5", "6"} and isinstance(val, str) and _KEY_RE.fullmatch(val.strip())
            }
        raw_budgets = data.get("budgets")
        if isinstance(raw_budgets, dict):
            cleaned_budgets: dict[str, float] = {}
            for slot, val in raw_budgets.items():
                if str(slot) not in {"1", "2", "3", "4", "5", "6"}:
                    continue
                if isinstance(val, (int, float)) and math.isfinite(val) and 0.0 <= float(val) <= 1_000_000.0:
                    cleaned_budgets[str(slot)] = round(float(val), 2)
            self._runtime_budgets = cleaned_budgets
        raw_model = data.get("model")
        if isinstance(raw_model, str) and _MODEL_RE.fullmatch(raw_model.strip().lower()):
            self._runtime_model = raw_model.strip().lower()
        if "speed" in data:
            val = data.get("speed")
            if val is None:
                self._runtime_speed_set = True
                self._runtime_speed = None
            elif isinstance(val, (int, float)) and math.isfinite(val) and 0.7 <= float(val) <= 1.5:
                self._runtime_speed_set = True
                self._runtime_speed = round(round(float(val) * 20) / 20, 2)

    def _save_runtime(self) -> None:
        if not self.store_path:
            return
        if not self._runtime_slots and not self._runtime_budgets and self._runtime_model is None and not self._runtime_speed_set:
            with suppress(OSError):
                if self.store_path.exists():
                    self.store_path.unlink()
            return
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {"slots": self._runtime_slots}
        if self._runtime_budgets:
            payload["budgets"] = self._runtime_budgets
        if self._runtime_model is not None:
            payload["model"] = self._runtime_model
        if self._runtime_speed_set:
            payload["speed"] = self._runtime_speed
        fd, tmp_name = tempfile.mkstemp(prefix=".dg_", suffix=".tmp", dir=str(self.store_path.parent))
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

    def _rebuild_effective(self) -> None:
        merged: list[str] = []
        for idx in range(1, 7):
            slot_key = str(idx)
            if slot_key in self._runtime_slots:
                merged.append(self._runtime_slots[slot_key])
            elif idx - 1 < len(self._env_keys):
                merged.append(self._env_keys[idx - 1])
        self.keys = tuple(dict.fromkeys(k for k in merged if k))
        self.model = self._runtime_model or self._env_model
        self.speed = self._runtime_speed if self._runtime_speed_set else self._env_speed
        if self.active_key >= len(self.keys):
            self.active_key = 0
        self.key_until.clear()
        self._balances_cache = None
        self._balances_at = None

    def key_source(self) -> str:
        has_env = bool(self._env_keys)
        has_rt = bool(self._runtime_slots)
        if has_env and has_rt:
            return "env+runtime"
        if has_rt:
            return "runtime"
        if has_env:
            return "env"
        return "none"

    def set_runtime_slot(self, slot: int, key: str) -> int:
        if not 1 <= slot <= 6:
            raise ValueError("Номер слота должен быть от 1 до 6.")
        cleaned = (key or "").strip()
        if not _KEY_RE.fullmatch(cleaned):
            raise ValueError("Некорректный формат ключа (нужно 20–128 печатных символов без пробелов).")
        self._runtime_slots[str(slot)] = cleaned
        self._save_runtime()
        self._rebuild_effective()
        self.stats["last_error"] = ""
        return len(self.keys)

    def delete_runtime_slot(self, slot: int) -> bool:
        if not 1 <= slot <= 6:
            raise ValueError("Номер слота должен быть от 1 до 6.")
        removed = self._runtime_slots.pop(str(slot), None) is not None
        if removed:
            self._save_runtime()
            self._rebuild_effective()
        return removed

    def set_runtime_budget(self, target: str, amount: float) -> int:
        if not math.isfinite(amount) or not 0.0 <= amount <= 1_000_000.0:
            raise ValueError("Бюджет должен быть числом от 0 до 1 000 000 USD.")
        rounded = round(float(amount), 2)
        if target == "all":
            count = len(self.keys)
            if count == 0:
                raise ValueError("Сначала добавьте хотя бы один ключ Deepgram.")
            for idx in range(1, count + 1):
                self._runtime_budgets[str(idx)] = rounded
            self._save_runtime()
            return count
        if target not in {"1", "2", "3", "4", "5", "6"}:
            raise ValueError("Укажите слот 1–6 или all.")
        self._runtime_budgets[target] = rounded
        self._save_runtime()
        return 1

    def clear_runtime_budget(self) -> None:
        self._runtime_budgets.clear()
        self._save_runtime()

    def clear_runtime(self) -> None:
        self._runtime_slots.clear()
        self._runtime_budgets.clear()
        self._runtime_model = None
        self._runtime_speed_set = False
        self._runtime_speed = None
        self._save_runtime()
        self._rebuild_effective()
        self.stats["last_error"] = ""

    def set_runtime_model(self, model: str) -> str:
        cleaned = (model or "").strip().lower()
        if not _MODEL_RE.fullmatch(cleaned):
            raise ValueError("Некорректное имя модели Deepgram.")
        self._runtime_model = cleaned
        self._save_runtime()
        self._rebuild_effective()
        return self.model

    def set_runtime_speed(self, raw_speed: str) -> float | None:
        cleaned = (raw_speed or "").strip().lower()
        if cleaned in ("default", "normal", "auto", "1", "1.0", "1.00"):
            self._runtime_speed_set = True
            self._runtime_speed = None
        else:
            try:
                parsed = float(cleaned)
            except ValueError:
                raise ValueError("Темп должен быть числом от 0.7 до 1.5 или default.") from None
            if not math.isfinite(parsed) or not 0.7 <= parsed <= 1.5:
                raise ValueError("Темп должен быть от 0.7 до 1.5 или default.")
            self._runtime_speed_set = True
            self._runtime_speed = round(round(parsed * 20) / 20, 2)
        self._save_runtime()
        self._rebuild_effective()
        return self.speed

    def cycle_model(self) -> str:
        try:
            idx = VOICE_PRESETS.index(self.model)
            nxt = VOICE_PRESETS[(idx + 1) % len(VOICE_PRESETS)]
        except ValueError:
            nxt = VOICE_PRESETS[0]
        return self.set_runtime_model(nxt)

    def cycle_speed(self) -> float | None:
        cur = 1.00 if self.speed is None else self.speed
        closest = min(range(len(SPEED_PRESETS)), key=lambda i: abs(SPEED_PRESETS[i] - cur))
        nxt = SPEED_PRESETS[(closest + 1) % len(SPEED_PRESETS)]
        return self.set_runtime_speed("1.0" if nxt == 1.00 else f"{nxt:.2f}")

    def enabled(self) -> bool:
        return bool(self.keys)

    def voice_title(self) -> str:
        return _voice_label(self.model)

    async def aclose(self) -> None:
        if self._owns_client:
            await self.client.aclose()

    def _ordered_indices(self) -> list[int]:
        if not self.keys:
            return []
        now = time.monotonic()
        total = len(self.keys)
        cycle = [(self.active_key + offset) % total for offset in range(total)]
        ready = [idx for idx in cycle if self.key_until.get(idx, 0.0) <= now]
        if ready:
            return ready
        # All keys are cooling down: retry the one expiring soonest.
        return sorted(cycle, key=lambda idx: self.key_until.get(idx, 0.0))[:1]

    def _record_usage(
        self,
        slot: int,
        *,
        requests=0,
        chars=0,
        cache_hits=0,
        errors=0,
        est_usd=0.0,
        stt_requests=0,
        stt_seconds=0.0,
    ) -> None:
        if not self.db:
            return
        try:
            self.db.record_deepgram_usage(
                slot,
                requests=requests,
                chars=chars,
                cache_hits=cache_hits,
                errors=errors,
                est_usd=est_usd,
                stt_requests=stt_requests,
                stt_seconds=stt_seconds,
            )
        except Exception:
            pass

    async def synthesize(self, text: str, *, slow: bool = False, speed: float | None = None) -> AudioResult:
        if not self.keys:
            raise TTSError("Deepgram не настроен.")
        cleaned = clean_tts_text(text)
        if not cleaned:
            raise TTSError("Нет английского текста для озвучивания.")
        if speed is not None:
            target_speed = None if abs(float(speed) - 1.0) < 0.001 else round(round(float(speed) * 20) / 20, 2)
        elif slow:
            target_speed = SLOW_SPEED
        else:
            target_speed = self.speed
        cache_key = audio_cache_key(cleaned, self.model, target_speed)

        cached = self.db.get_audio_cache(cache_key) if self.db else None
        if cached and (cached.get("telegram_file_id") or cached.get("audio_bytes")):
            self._record_usage(0, cache_hits=1)
            return AudioResult(
                cache_key=cache_key,
                audio_bytes=bytes(cached.get("audio_bytes") or b""),
                file_id=cached.get("telegram_file_id") or "",
                model=cached.get("model") or self.model,
                speed=target_speed,
                cached=True,
                slot=0,
                text=cleaned,
            )

        indices = self._ordered_indices()
        last_reason = "ошибка сети"
        for attempt_pos, idx in enumerate(indices):
            key = self.keys[idx]
            slot = idx + 1
            used_speed = target_speed
            try:
                response = await self._post_speak(key, cleaned, used_speed)
                # Retry without speed if Deepgram rejects the parameter for this model/language.
                if response.status_code == 400 and used_speed is not None:
                    err_body = response.text.upper()
                    if "SPEED_NOT_SUPPORTED" in err_body or "SPEED" in err_body:
                        self.stats["speed_fallbacks"] += 1
                        used_speed = None
                        response = await self._post_speak(key, cleaned, None)
            except httpx.HTTPError as exc:
                self.key_until[idx] = time.monotonic() + 20.0
                self._record_usage(slot, errors=1)
                last_reason = f"сетевая ошибка ({type(exc).__name__})"
                self.stats["last_error"] = f"слот #{slot}: {last_reason}"
                if attempt_pos + 1 < len(indices):
                    self.stats["failovers"] += 1
                continue

            status = response.status_code
            ctype = response.headers.get("content-type", "").casefold()
            if status == 200 and "json" not in ctype and "html" not in ctype and 0 < len(response.content) <= MAX_AUDIO_BYTES:
                audio_bytes = response.content
                cost = estimate_usd(self.model, len(cleaned))
                self.active_key = idx
                self.key_until.pop(idx, None)
                self._record_usage(slot, requests=1, chars=len(cleaned), est_usd=cost)
                final_key = audio_cache_key(cleaned, self.model, used_speed)
                if self.db:
                    self.db.save_audio_cache(final_key, self.model, audio_bytes)
                    if final_key != cache_key:
                        self.db.save_audio_cache(cache_key, self.model, audio_bytes)
                return AudioResult(
                    cache_key=cache_key,
                    audio_bytes=audio_bytes,
                    file_id="",
                    model=self.model,
                    speed=used_speed,
                    cached=False,
                    slot=slot,
                    text=cleaned,
                )

            if status == 402:
                self.key_until[idx] = time.monotonic() + 86400.0
                last_reason = "недостаточно баланса (HTTP 402)"
            elif status == 429:
                wait_s = _parse_retry_after(response.headers.get("retry-after"))
                self.key_until[idx] = time.monotonic() + wait_s
                last_reason = "лимит запросов (HTTP 429)"
            elif status in (401, 403):
                self.key_until[idx] = time.monotonic() + 3600.0
                last_reason = f"ключ отклонён (HTTP {status})"
            elif status >= 500:
                self.key_until[idx] = time.monotonic() + 20.0
                last_reason = f"сервер недоступен (HTTP {status})"
            else:
                self._record_usage(slot, errors=1)
                self.stats["last_error"] = f"слот #{slot}: HTTP {status}"
                raise TTSError(f"Не удалось синтезировать произношение (HTTP {status}).")

            self._record_usage(slot, errors=1)
            self.stats["last_error"] = f"слот #{slot}: {last_reason}"
            if attempt_pos + 1 < len(indices):
                self.stats["failovers"] += 1

        log.warning("Deepgram synthesis failed across %d key slot(s): %s", len(indices), last_reason)
        raise TTSError(f"Озвучивание временно недоступно ({last_reason}).")

    async def _post_speak(self, key: str, text: str, speed: float | None) -> httpx.Response:
        params: dict[str, Any] = {"model": self.model, "encoding": "mp3"}
        if speed is not None:
            params["speed"] = f"{speed:.2f}"
        return await self.client.post(
            "speak",
            params=params,
            headers={"Authorization": f"Token {key}"},
            json={"text": text},
            timeout=15.0,
        )

    def remember_file_id(self, cache_key: str, file_id: str) -> None:
        if self.db and cache_key and file_id:
            try:
                self.db.set_audio_file_id(cache_key, file_id)
            except Exception:
                pass

    async def transcribe(self, audio_bytes: bytes, *, content_type: str = "audio/ogg", duration_s: float = 0.0) -> dict[str, Any]:
        """Transcribe short English voice audio via Deepgram Nova-3 with key failover.

        Never sends keyterm/keyword bias so pronunciation errors are not masked.
        """
        if not self.keys:
            raise TTSError("Deepgram не настроен.")
        if not audio_bytes or len(audio_bytes) > MAX_AUDIO_BYTES:
            raise TTSError("Пустой или слишком большой аудиофайл (лимит 2 МБ).")
        safe_ctype = (content_type or "audio/ogg").split(";", 1)[0].strip().lower()
        if not safe_ctype.startswith("audio/") and safe_ctype != "application/octet-stream":
            safe_ctype = "audio/ogg"

        indices = self._ordered_indices()
        last_reason = "ошибка сети"
        for attempt_pos, idx in enumerate(indices):
            key = self.keys[idx]
            slot = idx + 1
            try:
                response = await self.client.post(
                    "listen",
                    params={"model": "nova-3", "language": "en", "punctuate": "true"},
                    headers={"Authorization": f"Token {key}", "Content-Type": safe_ctype},
                    content=audio_bytes,
                    timeout=20.0,
                )
            except httpx.HTTPError as exc:
                self.key_until[idx] = time.monotonic() + 20.0
                self._record_usage(slot, errors=1)
                last_reason = f"сетевая ошибка ({type(exc).__name__})"
                self.stats["last_error"] = f"STT слот #{slot}: {last_reason}"
                if attempt_pos + 1 < len(indices):
                    self.stats["failovers"] += 1
                continue

            status = response.status_code
            if status == 200:
                try:
                    body = response.json()
                    alt = body["results"]["channels"][0]["alternatives"][0]
                    transcript = str(alt.get("transcript") or "").strip()
                    confidence = float(alt.get("confidence") or 0.0)
                    words = list(alt.get("words") or [])
                    used_dur = float((body.get("metadata") or {}).get("duration") or duration_s or 1.0)
                except (ValueError, KeyError, IndexError, TypeError):
                    self._record_usage(slot, errors=1)
                    self.stats["last_error"] = f"STT слот #{slot}: неверный JSON"
                    raise TTSError("Deepgram вернул неожиданный ответ. Попробуйте ещё раз.") from None
                self.active_key = idx
                self.key_until.pop(idx, None)
                self._record_usage(
                    slot,
                    est_usd=estimate_stt_usd(used_dur),
                    stt_requests=1,
                    stt_seconds=max(0.0, used_dur),
                )
                return {
                    "transcript": transcript,
                    "confidence": max(0.0, min(1.0, confidence)),
                    "words": words,
                    "duration": max(0.0, used_dur),
                    "slot": slot,
                }

            if status == 402:
                self.key_until[idx] = time.monotonic() + 86400.0
                last_reason = "недостаточно баланса (HTTP 402)"
            elif status == 429:
                wait_s = _parse_retry_after(response.headers.get("retry-after"))
                self.key_until[idx] = time.monotonic() + wait_s
                last_reason = "лимит запросов (HTTP 429)"
            elif status in (401, 403):
                self.key_until[idx] = time.monotonic() + 3600.0
                last_reason = f"ключ отклонён (HTTP {status})"
            elif status >= 500:
                self.key_until[idx] = time.monotonic() + 20.0
                last_reason = f"сервер недоступен (HTTP {status})"
            else:
                self._record_usage(slot, errors=1)
                self.stats["last_error"] = f"STT слот #{slot}: HTTP {status}"
                raise TTSError(f"Не удалось распознать речь (HTTP {status}).")

            self._record_usage(slot, errors=1)
            self.stats["last_error"] = f"STT слот #{slot}: {last_reason}"
            if attempt_pos + 1 < len(indices):
                self.stats["failovers"] += 1

        log.warning("Deepgram STT failed across %d key slot(s): %s", len(indices), last_reason)
        raise TTSError(f"Распознавание речи временно недоступно ({last_reason}).")

    async def _fetch_slot_balance(self, slot: int, key: str) -> dict[str, Any]:
        headers = {"Authorization": f"Token {key}"}
        try:
            proj_resp = await self.client.get("projects", headers=headers, timeout=6.0)
        except httpx.HTTPError as exc:
            return {"slot": slot, "balance_usd": None, "project_name": "", "project_balances": [], "error": f"сеть ({type(exc).__name__})"}

        if proj_resp.status_code in (401, 403):
            return {"slot": slot, "balance_usd": None, "project_name": "", "project_balances": [], "error": "нет прав на чтение проектов"}
        if proj_resp.status_code != 200:
            return {"slot": slot, "balance_usd": None, "project_name": "", "project_balances": [], "error": f"HTTP {proj_resp.status_code}"}

        try:
            projects = (proj_resp.json().get("projects") or [])[:5]
        except (ValueError, TypeError, AttributeError):
            return {"slot": slot, "balance_usd": None, "project_name": "", "project_balances": [], "error": "неверный ответ projects"}

        if not projects:
            return {"slot": slot, "balance_usd": None, "project_name": "", "project_balances": [], "error": "проекты не найдены"}

        slot_usd = 0.0
        saw_usd = False
        saw_non_usd = False
        project_balances: list[tuple[str, str, float]] = []
        last_err = ""
        project_name = str(projects[0].get("name") or "")[:24]

        for proj in projects:
            pid = str(proj.get("project_id") or "")
            if not _PROJECT_ID_RE.fullmatch(pid):
                continue
            try:
                bal_resp = await self.client.get(f"projects/{pid}/balances", headers=headers, timeout=6.0)
            except httpx.HTTPError as exc:
                last_err = f"сеть ({type(exc).__name__})"
                continue
            if bal_resp.status_code in (401, 403):
                last_err = "нет прав billing:read"
                continue
            if bal_resp.status_code != 200:
                last_err = f"HTTP {bal_resp.status_code}"
                continue
            try:
                balances = bal_resp.json().get("balances") or []
            except (ValueError, TypeError, AttributeError):
                last_err = "неверный ответ balances"
                continue
            seen_ids: set[str] = set()
            for entry in balances:
                bid = str(entry.get("balance_id") or "")
                if bid and bid in seen_ids:
                    continue
                if bid:
                    seen_ids.add(bid)
                units = str(entry.get("units") or "USD").upper()
                try:
                    amount = float(entry.get("amount") or 0.0)
                except (ValueError, TypeError):
                    continue
                if units == "USD":
                    saw_usd = True
                    slot_usd += amount
                    project_balances.append((pid, bid or f"row-{len(project_balances)}", amount))
                else:
                    saw_non_usd = True

        if not saw_usd:
            err = "не-USD валюта" if saw_non_usd else (last_err or "баланс недоступен")
            return {"slot": slot, "balance_usd": None, "project_name": project_name, "project_balances": [], "error": err}
        return {
            "slot": slot,
            "balance_usd": round(slot_usd, 4),
            "project_name": project_name,
            "project_balances": project_balances,
            "error": "",
        }

    async def balances(self, *, force: bool = False) -> dict[str, Any]:
        if not self.keys:
            return {"updated_at": None, "slots": [], "total_usd": None, "unique_projects": 0, "known_slots": 0}
        now = time.monotonic()
        if not force and self._balances_cache is not None and self._balances_at is not None and now - self._balances_at < BALANCES_TTL_SECONDS:
            return self._balances_cache

        raw_slots = await asyncio.gather(
            *(self._fetch_slot_balance(idx + 1, key) for idx, key in enumerate(self.keys)),
            return_exceptions=False,
        )
        # Deduplicate balances across keys that may belong to the same Deepgram project.
        unique_entries: dict[tuple[str, str], float] = {}
        unique_projects: set[str] = set()
        safe_slots: list[dict[str, Any]] = []
        known_slots = 0
        for item in raw_slots:
            if item["balance_usd"] is not None:
                known_slots += 1
            for pid, bid, amount in item["project_balances"]:
                unique_projects.add(pid)
                unique_entries[(pid, bid)] = amount
            safe_slots.append({
                "slot": item["slot"],
                "balance_usd": item["balance_usd"],
                "project_name": item["project_name"],
                "error": item["error"],
            })

        result = {
            "updated_at": time.time(),
            "slots": safe_slots,
            "total_usd": round(sum(unique_entries.values()), 4) if unique_entries else None,
            "unique_projects": len(unique_projects),
            "known_slots": known_slots,
        }
        self._balances_cache = result
        self._balances_at = now
        return result

    def cached_balances(self) -> dict[str, Any] | None:
        return self._balances_cache

    def key_status(self) -> list[dict[str, Any]]:
        now = time.monotonic()
        usage_rows = self.db.deepgram_usage_rows() if self.db else []
        by_slot = {int(r["slot"]): r for r in usage_rows}
        items = []
        for idx in range(len(self.keys)):
            slot = idx + 1
            row = by_slot.get(slot, {})
            rem = max(0, int(round(self.key_until.get(idx, 0.0) - now)))
            est_spent = float(row.get("est_usd") or 0.0)
            budget = self._runtime_budgets.get(str(slot))
            est_rem = round(max(0.0, budget - est_spent), 4) if budget is not None else None
            items.append({
                "slot": slot,
                "active": idx == self.active_key,
                "cooldown_s": rem,
                "requests": int(row.get("requests") or 0),
                "chars": int(row.get("chars") or 0),
                "errors": int(row.get("errors") or 0),
                "est_usd": est_spent,
                "budget_usd": budget,
                "est_remaining_usd": est_rem,
            })
        return items

    def summary(self) -> dict[str, Any]:
        slots = self.key_status()
        usage_rows = self.db.deepgram_usage_rows() if self.db else []
        cache_count, cache_bytes = self.db.audio_cache_stats() if self.db else (0, 0)
        budget_slots = [s for s in slots if s["budget_usd"] is not None]
        budget_total = round(sum(s["budget_usd"] for s in budget_slots), 2) if budget_slots else None
        budget_rem = round(sum(s["est_remaining_usd"] for s in budget_slots), 4) if budget_slots else None
        return {
            "enabled": self.enabled(),
            "source": self.key_source(),
            "keys_total": len(self.keys),
            "keys_ready": sum(1 for item in slots if item["cooldown_s"] == 0),
            "model": self.model,
            "speed": self.speed,
            "cache_count": cache_count,
            "cache_bytes": cache_bytes,
            "requests": sum(int(r.get("requests") or 0) for r in usage_rows),
            "chars": sum(int(r.get("chars") or 0) for r in usage_rows),
            "stt_requests": sum(int(r.get("stt_requests") or 0) for r in usage_rows),
            "stt_seconds": round(sum(float(r.get("stt_seconds") or 0.0) for r in usage_rows), 1),
            "cache_hits": sum(int(r.get("cache_hits") or 0) for r in usage_rows),
            "errors": sum(int(r.get("errors") or 0) for r in usage_rows),
            "est_usd": round(sum(float(r.get("est_usd") or 0.0) for r in usage_rows), 6),
            "budget_total_usd": budget_total,
            "budget_remaining_usd": budget_rem,
            "failovers": self.stats["failovers"],
            "speed_fallbacks": self.stats["speed_fallbacks"],
            "last_error": self.stats["last_error"],
            "slots": slots,
        }
