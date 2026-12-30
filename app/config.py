import math
import os
import re
from dataclasses import dataclass
from dotenv import load_dotenv

DEFAULT_DEEPGRAM_MODEL = "aura-2-athena-en"
DEFAULT_DEEPGRAM_SPEED = 0.80
_MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")

@dataclass(frozen=True)
class Config:
    token: str
    admins: frozenset[int]
    key: str
    model: str
    external: bool
    db: str
    cooldown: int
    timeout: int
    keys: tuple[str,...] = ()
    fallback_models: tuple[str,...] = ()
    deepgram_keys: tuple[str,...] = ()
    deepgram_model: str = DEFAULT_DEEPGRAM_MODEL
    deepgram_speed: float | None = DEFAULT_DEEPGRAM_SPEED
    mw_dict_key: str = ""
    mw_thes_key: str = ""

def _load_key_slots(prefix: str, legacy_var: str, active_var: str) -> tuple[str,...]:
    active_key = int(os.getenv(active_var,"1"))
    if not 1 <= active_key <= 6:
        raise ValueError()
    slots=[os.getenv(f"{prefix}_{index}","").strip() for index in range(1,7)]
    if not slots[0]:
        slots[0]=os.getenv(legacy_var,"").strip()
    ordered=slots[active_key-1:]+slots[:active_key-1]
    return tuple(dict.fromkeys(value for value in ordered if value))

def load_config():
    load_dotenv()
    try:
        admins = frozenset(int(x.strip()) for x in os.getenv("ADMIN_IDS","").split(",") if x.strip())
        if any(x <= 0 for x in admins):
            raise ValueError()
        keys=_load_key_slots("GEMINI_API_KEY","GEMINI_API_KEY","GEMINI_ACTIVE_KEY_INDEX")
        key=keys[0] if keys else ""
        fallbacks=tuple(dict.fromkeys(
            x.strip().removeprefix("models/")
            for x in os.getenv("GEMINI_FALLBACK_MODELS","").split(",")
            if x.strip()
        ))
        deepgram_keys=_load_key_slots("DEEPGRAM_API_KEY","DEEPGRAM_API_KEY","DEEPGRAM_ACTIVE_KEY_INDEX")
        deepgram_model=(os.getenv("DEEPGRAM_MODEL","").strip().lower() or DEFAULT_DEEPGRAM_MODEL)
        if not _MODEL_RE.fullmatch(deepgram_model):
            raise ValueError()
        raw_speed=os.getenv("DEEPGRAM_SPEED","").strip().lower()
        if not raw_speed:
            deepgram_speed=DEFAULT_DEEPGRAM_SPEED
        elif raw_speed in ("default","normal","auto","1","1.0","1.00"):
            deepgram_speed=None
        else:
            parsed_speed=float(raw_speed)
            if not math.isfinite(parsed_speed) or not 0.7 <= parsed_speed <= 1.5:
                raise ValueError()
            deepgram_speed=round(round(parsed_speed*20)/20,2)
        return Config(os.getenv("TELEGRAM_BOT_TOKEN",""), admins,
            key, os.getenv("GEMINI_MODEL",""),
            os.getenv("ALLOW_EXTERNAL_AI","false").lower()=="true",
            os.getenv("DATABASE_PATH","data/bot.sqlite3"),
            max(1,int(os.getenv("REQUEST_COOLDOWN_SECONDS","15"))),
            max(5,int(os.getenv("MODEL_TIMEOUT_SECONDS","90"))),
            keys, fallbacks, deepgram_keys, deepgram_model, deepgram_speed,
            os.getenv("MERRIAM_WEBSTER_DICT_KEY","").strip(),
            os.getenv("MERRIAM_WEBSTER_THES_KEY","").strip())
    except ValueError:
        raise ValueError("Проверьте числовые значения в .env.") from None
