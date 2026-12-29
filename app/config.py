import os
from dataclasses import dataclass
from dotenv import load_dotenv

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

def load_config():
    load_dotenv()
    try:
        admins = frozenset(int(x.strip()) for x in os.getenv("ADMIN_IDS","").split(",") if x.strip())
        if any(x <= 0 for x in admins):
            raise ValueError()
        active_key = int(os.getenv("GEMINI_ACTIVE_KEY_INDEX","1"))
        if not 1 <= active_key <= 6:
            raise ValueError()
        slots=[os.getenv(f"GEMINI_API_KEY_{index}","").strip() for index in range(1,7)]
        if not slots[0]:
            slots[0]=os.getenv("GEMINI_API_KEY","").strip()
        ordered=slots[active_key-1:]+slots[:active_key-1]
        keys=tuple(dict.fromkeys(value for value in ordered if value))
        key=keys[0] if keys else ""
        fallbacks=tuple(dict.fromkeys(
            x.strip().removeprefix("models/")
            for x in os.getenv("GEMINI_FALLBACK_MODELS","").split(",")
            if x.strip()
        ))
        return Config(os.getenv("TELEGRAM_BOT_TOKEN",""), admins,
            key, os.getenv("GEMINI_MODEL",""),
            os.getenv("ALLOW_EXTERNAL_AI","false").lower()=="true",
            os.getenv("DATABASE_PATH","data/bot.sqlite3"),
            max(1,int(os.getenv("REQUEST_COOLDOWN_SECONDS","15"))),
            max(5,int(os.getenv("MODEL_TIMEOUT_SECONDS","90"))), keys, fallbacks)
    except ValueError:
        raise ValueError("Проверьте числовые значения в .env.") from None
