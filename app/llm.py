import asyncio
import json
import logging
import random
import re
import time
import httpx
from .schema import parse_result
from .prompts import SYSTEM, DAILY
log=logging.getLogger(__name__)
LEVELS=("A1","A2","B1","B2","C1","C2")
UNSAFE_FALLBACK_TOKENS=("tts","image","audio","embedding","live","video","veo","imagen","robotics","computer-use","learnlm","pro","ultra","deep","thinking","customtools","native-audio","gemma","aqa","lyria")

def effective_level(user):
    chosen=[lv for lv in LEVELS if lv in (user.get("levels") or "").split(",")]
    if len(chosen)==len(LEVELS):
        return "mixed"
    if len(chosen)==1:
        return chosen[0]
    if chosen:
        return f"{chosen[0]}–{chosen[-1]}"
    return user.get("level") or "B1"

def pick_fallback_models(available, primary, configured=()):
    primary=primary.removeprefix("models/")
    ordered=[]
    for name in configured:
        clean=name.removeprefix("models/").strip()
        if clean and clean!=primary and clean not in ordered:
            ordered.append(clean)
    discovered=[]
    for raw_name in available:
        name=raw_name.removeprefix("models/").strip()
        low=name.casefold()
        if not name or name==primary or name in ordered:
            continue
        if not low.startswith("gemini-") or "flash" not in low:
            continue
        if any(tok in low for tok in UNSAFE_FALLBACK_TOKENS):
            continue
        # Prefer stable flash-lite over flash, avoid preview/exp when stable exists.
        is_lite=0 if "flash-lite" in low else 1
        is_preview=1 if any(tag in low for tag in ("preview","exp")) else 0
        # Prefer newer numeric series first (e.g. 3.5, 3.1, 2.5).
        m=re.search(r"gemini-(\d+(?:\.\d+)?)",low)
        ver=float(m.group(1)) if m else 0.0
        discovered.append((is_preview,is_lite,-ver,name))
    discovered.sort()
    ordered.extend(item[3] for item in discovered[:3])
    return tuple(ordered)

class ModelError(Exception):
    pass
class Gemini:
    def __init__(self, config):
        self.config=config
        self._discover_lock=asyncio.Lock()
        self.keys=config.keys or ((config.key,) if config.key else ())
        self.key_until=[0.0]*len(self.keys)
        self.key_model_until={}
        self.active_key=0
        self.model_until={}
        self._discovered_fallbacks=()
        self._discovered_at=None
        self.stats={
            "requests":0,
            "retries_5xx":0,
            "errors_503":0,
            "errors_429":0,
            "errors_auth":0,
            "failovers_key":0,
            "failovers_model":0,
            "cache_hits":0,
            "last_model":config.model.removeprefix("models/"),
            "last_error":"",
        }
        self.client=httpx.AsyncClient(base_url="https://generativelanguage.googleapis.com/v1beta/",
            timeout=config.timeout, follow_redirects=False)
    def _key_cooldown_for(self,index,model=None,now=None):
        ts=time.monotonic() if now is None else now
        auth_rem=self.key_until[index]-ts
        model_rem=(self.key_model_until.get((index,model),0.0)-ts) if model else 0.0
        return max(0.0,auth_rem,model_rem)
    def key_status(self):
        now=time.monotonic()
        items=[]
        for idx in range(len(self.keys)):
            auth_rem=max(0.0,self.key_until[idx]-now)
            model_cd={
                m:round(until-now)
                for (k_idx,m),until in self.key_model_until.items()
                if k_idx==idx and until>now
            }
            max_model_rem=max(model_cd.values(),default=0)
            items.append({
                "slot":idx+1,
                "active":idx==self.active_key,
                "cooldown_s":max(round(auth_rem),max_model_rem),
                "model_cooldowns":model_cd,
            })
        return items
    def fallback_models(self):
        primary=self.config.model.removeprefix("models/")
        configured=getattr(self.config,"fallback_models",()) or ()
        return pick_fallback_models(self._discovered_fallbacks,primary,configured)
    def check(self):
        if not self.config.external:
            raise ModelError("Передача в Gemini выключена. В .env нужен ALLOW_EXTERNAL_AI=true.")
        if not self.keys:
            raise ModelError("В .env отсутствует ключ Gemini.")
    def quota_cooldown(self,r):
        try:
            details=r.json().get("error",{}).get("details",[])
            violations=[v for item in details for v in item.get("violations",[])]
            daily=any("PerDay" in v.get("quotaId","") for v in violations)
            retry=next((item.get("retryDelay") for item in details if item.get("retryDelay")),None)
            seconds=float(retry[:-1]) if isinstance(retry,str) and re.fullmatch(r"\d+(?:\.\d+)?s",retry) else None
            return max(1,seconds) if seconds is not None else (86400 if daily else 60)
        except (ValueError,TypeError,AttributeError,KeyError):
            return 60
    def status(self,r):
        if r.status_code==429:
            try:
                details=r.json().get("error",{}).get("details",[])
                violations=[v for item in details for v in item.get("violations",[])]
                daily=any("PerDay" in v.get("quotaId","") for v in violations)
                minute=any("PerMinute" in v.get("quotaId","") for v in violations)
                retry=next((item.get("retryDelay") for item in details if item.get("retryDelay")),None)
                seconds=float(retry[:-1]) if isinstance(retry,str) and re.fullmatch(r"\d+(?:\.\d+)?s",retry) else None
                if daily:
                    suffix=f" Повторите примерно через {round(seconds/3600,1)} ч." if seconds is not None else ""
                    raise ModelError("Дневной лимит Gemini для этой модели и проекта исчерпан."+suffix)
                if minute:
                    suffix=f" Подождите примерно {max(1,round(seconds))} сек." if seconds is not None else " Подождите минуту."
                    raise ModelError("Минутный лимит Gemini для этой модели и проекта достигнут."+suffix)
            except (ValueError,TypeError,AttributeError):
                pass
            raise ModelError("Достигнут лимит Gemini. Попробуйте позже.")
        if r.status_code in (401,403):
            raise ModelError("Gemini отклонил доступ. Проверьте ключ и права проекта.")
        if r.status_code==404:
            raise ModelError("Модель не найдена. Проверьте GEMINI_MODEL.")
        if r.status_code==400:
            raise ModelError("Gemini отклонил формат запроса (HTTP 400). Проверьте выбранную модель.")
        if r.status_code>=500:
            raise ModelError(f"Gemini временно недоступен (HTTP {r.status_code}) после повторных попыток. Попробуйте позже.")
        if r.status_code>=400:
            raise ModelError(f"Gemini отклонил запрос (HTTP {r.status_code}). Попробуйте позже.")
    async def models(self):
        self.check()
        try:
            for offset in range(len(self.keys)):
                index=(self.active_key+offset)%len(self.keys)
                if time.monotonic()<self.key_until[index]:
                    continue
                names=[]
                page=None
                failed_key=False
                while True:
                    r=await self.client.get("models",params={"pageSize":100,**({"pageToken":page} if page else {})},
                        headers={"x-goog-api-key":self.keys[index]})
                    if r.status_code==429:
                        # Listing models shares a lightweight quota; avoid poisoning per-model generation slots.
                        self.stats["errors_429"]+=1
                        if len(self.keys)==1:
                            self.status(r)
                        failed_key=True
                        break
                    if r.status_code in (401,403):
                        self.key_until[index]=time.monotonic()+3600
                        self.stats["errors_auth"]+=1
                        failed_key=True
                        break
                    self.status(r)
                    body=r.json()
                    names.extend(m["name"].removeprefix("models/") for m in body.get("models",[])
                                 if "generateContent" in m.get("supportedGenerationMethods",[]))
                    page=body.get("nextPageToken")
                    if not page:
                        self.active_key=index
                        self._discovered_fallbacks=tuple(names)
                        self._discovered_at=time.monotonic()
                        return names
                if failed_key:
                    continue
            raise ModelError("Все настроенные ключи Gemini временно недоступны или достигли лимита. Ключи одного проекта делят квоту.")
        except (httpx.HTTPError,ValueError,KeyError):
            raise ModelError("Не удалось получить список моделей.") from None
    async def _discover_fallbacks(self,primary):
        configured=getattr(self.config,"fallback_models",()) or ()
        async with self._discover_lock:
            if self._discovered_at is None or time.monotonic()-self._discovered_at>3600:
                try:
                    await self.models()
                except ModelError:
                    pass
        return pick_fallback_models(self._discovered_fallbacks,primary,configured)
    async def _call_model(self,model,body):
        last_response=None
        saw_transient=False
        saw_network=False
        tried_keys=0
        attempts_budget=3 if len(self.keys)==1 else 2
        for offset in range(len(self.keys)):
            index=(self.active_key+offset)%len(self.keys)
            if self._key_cooldown_for(index,model)>0:
                continue
            if tried_keys>0:
                self.stats["failovers_key"]+=1
            tried_keys+=1
            max_attempts=attempts_budget if tried_keys==1 else 1
            r=None
            network_failed=False
            for attempt in range(max_attempts):
                try:
                    self.stats["requests"]+=1
                    r=await self.client.post(f"models/{model}:generateContent",json=body,
                        headers={"x-goog-api-key":self.keys[index]})
                except (httpx.TimeoutException,httpx.ConnectError):
                    saw_network=True
                    network_failed=True
                    self.stats["retries_5xx"]+=1
                    self.stats["last_error"]="timeout/connect"
                    if attempt<max_attempts-1:
                        await asyncio.sleep(0.7*(attempt+1)+random.uniform(0,0.25))
                        continue
                    break
                except httpx.HTTPError:
                    self.stats["last_error"]="http_error"
                    raise ModelError("Не удалось соединиться с Gemini. Попробуйте позже.") from None
                if r.status_code in (500,502,503,504):
                    saw_transient=True
                    last_response=r
                    self.stats["retries_5xx"]+=1
                    if r.status_code==503:
                        self.stats["errors_503"]+=1
                    self.stats["last_error"]=f"HTTP {r.status_code} ({model})"
                    if attempt<max_attempts-1:
                        await asyncio.sleep(0.7*(attempt+1)+random.uniform(0,0.25))
                        continue
                    break
                break
            if network_failed:
                if len(self.keys)>1 and offset<len(self.keys)-1:
                    await asyncio.sleep(0.35+random.uniform(0,0.2))
                    continue
                break
            if r is None:
                continue
            if r.status_code in (500,502,503,504):
                if len(self.keys)>1 and offset<len(self.keys)-1:
                    await asyncio.sleep(0.35+random.uniform(0,0.2))
                    continue
                break
            if r.status_code==429:
                self.stats["errors_429"]+=1
                self.stats["last_error"]=f"HTTP 429 ({model})"
                self.key_model_until[(index,model)]=time.monotonic()+self.quota_cooldown(r)
                if len(self.keys)==1:
                    self.status(r)
                continue
            if r.status_code in (401,403):
                self.stats["errors_auth"]+=1
                self.stats["last_error"]=f"HTTP {r.status_code}"
                self.key_until[index]=time.monotonic()+3600
                continue
            self.active_key=index
            self.key_model_until.pop((index,model),None)
            self.stats["last_model"]=model
            self.stats["last_error"]=""
            return r,False,False
        if tried_keys==0:
            return None,False,False
        return last_response,saw_transient,saw_network
    async def raw(self,system,payload):
        self.check()
        primary=self.config.model.removeprefix("models/")
        if not primary or not all(c.isalnum() or c in "-._" for c in primary):
            raise ModelError("Укажите корректный GEMINI_MODEL в .env.")
        body={
            "systemInstruction":{"parts":[{"text":system}]},
            "contents":[{"role":"user","parts":[{"text":json.dumps(payload,ensure_ascii=False)}]}],
            "generationConfig":{"temperature":0.2,"maxOutputTokens":6000,"responseMimeType":"application/json"},
        }
        now=time.monotonic()
        configured=getattr(self.config,"fallback_models",()) or ()
        ordered_models=[primary]+[m for m in configured if m!=primary]
        # Include previously discovered healthy fallbacks so cooled-down primary is skipped quickly.
        for fb in pick_fallback_models(self._discovered_fallbacks,primary,configured):
            if fb not in ordered_models:
                ordered_models.append(fb)
        # Try healthy (non-cooled) models first; keep cooled models as a last resort.
        ready=[m for m in ordered_models if now>=self.model_until.get(m,0.0)]
        cooled=[m for m in ordered_models if now<self.model_until.get(m,0.0)]
        candidates=ready+cooled if ready else ordered_models

        discovered_once=False
        last_response=None
        saw_transient=False
        saw_network=False
        index=0
        while index<len(candidates):
            model=candidates[index]
            index+=1
            if not model or not all(c.isalnum() or c in "-._" for c in model):
                continue
            if model!=primary:
                self.stats["failovers_model"]+=1
                log.warning("Gemini failover to fallback model %s",model)
            r,transient,network=await self._call_model(model,body)
            if r is not None and r.status_code not in (500,502,503,504):
                if model!=primary and r.status_code in (400,404):
                    self.model_until[model]=time.monotonic()+3600
                    continue
                try:
                    self.status(r)
                    c=r.json().get("candidates",[])[0]
                    if c.get("finishReason")!="STOP":
                        raise ModelError("Модель не завершила ответ. Попробуйте уточнить слово.")
                    return "".join(p.get("text","") for p in c["content"]["parts"] if not p.get("thought"))
                except (httpx.HTTPError,ValueError,KeyError,IndexError):
                    raise ModelError("Не удалось получить ответ Gemini. Попробуйте позже.") from None
            if transient or network:
                saw_transient=saw_transient or transient
                saw_network=saw_network or network
                last_response=r if r is not None else last_response
                self.model_until[model]=time.monotonic()+60
                if not discovered_once:
                    discovered_once=True
                    for extra_model in await self._discover_fallbacks(primary):
                        if extra_model not in candidates:
                            candidates.append(extra_model)
                continue
            # All keys were 429/401/403 (no transient 5xx): stop immediately without extra calls.
            break
        if saw_transient and last_response is not None:
            self.status(last_response)
        if saw_network:
            raise ModelError("Gemini не ответил после повторных попыток. Попробуйте позже.")
        raise ModelError("Все настроенные ключи Gemini временно недоступны или достигли лимита. Ключи одного проекта делят квоту.")
    async def card(self,word,user,sense=None,correction=None):
        extra=f"\n{correction}" if correction else ""
        for attempt in range(2):
            raw=await self.raw(SYSTEM+extra+("\nСтрого соблюдай поля JSON." if attempt else ""),
                {"word":word,"sense":sense,"level":effective_level(user),"levels":user.get("levels",""),"topics":user["topics"]})
            try:
                return parse_result(raw)
            except ValueError:
                pass
        raise ModelError("Модель дважды вернула некорректную карточку. Попробуйте уточнить слово.")
    async def candidates(self,user,exclude):
        raw=await self.raw(DAILY,{"level":effective_level(user),"levels":user.get("levels",""),"topics":user["topics"],"exclude":exclude[-200:]})
        try:
            words=json.loads(raw)["words"]
            if not isinstance(words,list) or not all(isinstance(w,str) and 0<len(w.strip())<=100 for w in words):
                raise ValueError()
            return list(dict.fromkeys(w.strip() for w in words))[:20]
        except (ValueError,KeyError,TypeError):
            raise ModelError("Модель не смогла выбрать слова дня.") from None
