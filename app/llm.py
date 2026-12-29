import asyncio
import json
import re
import time
import httpx
from .schema import parse_result
from .prompts import SYSTEM, DAILY
LEVELS=("A1","A2","B1","B2","C1","C2")

def effective_level(user):
    chosen=[lv for lv in LEVELS if lv in (user.get("levels") or "").split(",")]
    if len(chosen)==len(LEVELS):
        return "mixed"
    if len(chosen)==1:
        return chosen[0]
    if chosen:
        return f"{chosen[0]}–{chosen[-1]}"
    return user.get("level") or "B1"

class ModelError(Exception):
    pass
class Gemini:
    def __init__(self, config):
        self.config=config
        self.lock=asyncio.Lock()
        self.keys=config.keys or ((config.key,) if config.key else ())
        self.key_until=[0.0]*len(self.keys)
        self.active_key=0
        self.client=httpx.AsyncClient(base_url="https://generativelanguage.googleapis.com/v1beta/",
            timeout=config.timeout, follow_redirects=False)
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
                        self.key_until[index]=time.monotonic()+self.quota_cooldown(r)
                        if len(self.keys)==1:
                            self.status(r)
                        failed_key=True
                        break
                    if r.status_code in (401,403):
                        self.key_until[index]=time.monotonic()+3600
                        failed_key=True
                        break
                    self.status(r)
                    body=r.json()
                    names.extend(m["name"].removeprefix("models/") for m in body.get("models",[])
                                 if "generateContent" in m.get("supportedGenerationMethods",[]))
                    page=body.get("nextPageToken")
                    if not page:
                        self.active_key=index
                        return names
                if failed_key:
                    continue
            raise ModelError("Все настроенные ключи Gemini временно недоступны или достигли лимита. Ключи одного проекта делят квоту.")
        except (httpx.HTTPError,ValueError,KeyError):
            raise ModelError("Не удалось получить список моделей.") from None
    async def raw(self,system,payload):
        self.check()
        model=self.config.model.removeprefix("models/")
        if not model or not all(c.isalnum() or c in "-._" for c in model):
            raise ModelError("Укажите корректный GEMINI_MODEL в .env.")
        body={
                "systemInstruction":{"parts":[{"text":system}]},
                "contents":[{"role":"user","parts":[{"text":json.dumps(payload,ensure_ascii=False)}]}],
                "generationConfig":{"temperature":0.2,"maxOutputTokens":6000,"responseMimeType":"application/json"}}
        for offset in range(len(self.keys)):
          index=(self.active_key+offset)%len(self.keys)
          if time.monotonic()<self.key_until[index]:
            continue
          for attempt in range(3):
            try:
                r=await self.client.post(f"models/{model}:generateContent",json=body,
                    headers={"x-goog-api-key":self.keys[index]})
            except (httpx.TimeoutException,httpx.ConnectError):
                if attempt<2:
                    await asyncio.sleep(1+attempt)
                    continue
                raise ModelError("Gemini не ответил после повторных попыток. Попробуйте позже.") from None
            except httpx.HTTPError:
                raise ModelError("Не удалось соединиться с Gemini. Попробуйте позже.") from None
            if r.status_code in (500,502,503,504) and attempt<2:
                await asyncio.sleep(1+attempt)
                continue
            break
          if r.status_code==429:
              self.key_until[index]=time.monotonic()+self.quota_cooldown(r)
              if len(self.keys)==1:
                  self.status(r)
              continue
          if r.status_code in (401,403):
              self.key_until[index]=time.monotonic()+3600
              continue
          self.active_key=index
          break
        else:
            raise ModelError("Все настроенные ключи Gemini временно недоступны или достигли лимита. Ключи одного проекта делят квоту.")
        try:
            self.status(r)
            c=r.json().get("candidates",[])[0]
            if c.get("finishReason")!="STOP":
                raise ModelError("Модель не завершила ответ. Попробуйте уточнить слово.")
            return "".join(p.get("text","") for p in c["content"]["parts"] if not p.get("thought"))
        except (httpx.HTTPError,ValueError,KeyError,IndexError):
            raise ModelError("Не удалось получить ответ Gemini. Попробуйте позже.") from None
    async def card(self,word,user,sense=None,correction=None):
        extra=f"\n{correction}" if correction else ""
        async with self.lock:
            for attempt in range(2):
                raw=await self.raw(SYSTEM+extra+("\nСтрого соблюдай поля JSON." if attempt else ""),
                    {"word":word,"sense":sense,"level":effective_level(user),"levels":user.get("levels",""),"topics":user["topics"]})
                try:
                    return parse_result(raw)
                except ValueError:
                    pass
        raise ModelError("Модель дважды вернула некорректную карточку. Попробуйте уточнить слово.")
    async def candidates(self,user,exclude):
        async with self.lock:
            raw=await self.raw(DAILY,{"level":effective_level(user),"levels":user.get("levels",""),"topics":user["topics"],"exclude":exclude[-200:]})
        try:
            words=json.loads(raw)["words"]
            if not isinstance(words,list) or not all(isinstance(w,str) and 0<len(w.strip())<=100 for w in words):
                raise ValueError()
            return list(dict.fromkeys(w.strip() for w in words))[:20]
        except (ValueError,KeyError,TypeError):
            raise ModelError("Модель не смогла выбрать слова дня.") from None
