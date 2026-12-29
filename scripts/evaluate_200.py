"""Run a resumable, quota-aware 100 RU + 100 EN card evaluation.

Only curated test words and model responses are stored locally. Never store keys.
"""

import argparse
import asyncio
import json
import re
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from app.config import load_config
from app.llm import Gemini, ModelError
from app.schema import Card, Collection
from app.schema import parse_result
from app.render import render_result
from app.db import normalize

RU = """цель ключ время скучный погоди включительно горячий тёплый душный холодный быстрый медленный большой маленький красивый хороший плохой важный сложный простой интересный умный смелый осторожный тихий громкий счастливый грустный злой усталый свежий старый новый чистый грязный богатый бедный сильный слабый высокий низкий широкий узкий глубокий мелкий мягкий твёрдый лёгкий тяжёлый близкий далёкий начало конец причина следствие проблема решение возможность шанс выбор мнение мысль идея план задача работа профессия доход прибыль цена стоимость скидка долг подарок встреча разговор спор обещание ошибка успех провал помощь поддержка забота доверие страх надежда желание мечта привычка правило закон право свобода ответственность путь дорога поездка путешествие дом квартира комната дверь окно замок свет тень банк коса мир язык речь письмо знак""".split()
EN = """hot warm stifling cold cool fast quick rapid slow big large huge tiny beautiful pretty attractive good great excellent bad awful poor important essential vital difficult hard challenging easy simple straightforward interesting fascinating boring dull tedious smart clever intelligent brave bold cautious quiet silent loud noisy happy glad joyful sad upset angry furious tired exhausted fresh old ancient new recent clean spotless dirty rich wealthy poor strong powerful weak tall high wide broad narrow deep shallow soft gentle hard heavy light near close distant far goal aim target purpose objective key lock time moment period era chance opportunity choice option opinion view thought idea plan task job work career income revenue profit price cost discount debt gift present meeting conversation argument promise mistake error success failure help support care trust fear hope wish dream habit rule law right freedom responsibility path road trip journey house home flat room door window light shadow bank peace world language speech letter sign""".split()
RU = list(dict.fromkeys("когда однако банк коса мир язык речь письмо знак".split() + RU))[:100]
EN = list(dict.fromkeys("when however bank present light right hard close".split() + EN))[:100]
RU = list(dict.fromkeys(RU[:26] + "делать идти видеть знать думать говорить слушать смотреть учить учиться искать находить брать давать держать оставлять помнить забывать любить ненавидеть внезапно почти возможно уже снова".split() + RU[26:]))[:100]
EN = list(dict.fromkeys(EN[:10] + "do make go walk see watch know think say tell speak listen learn teach find search take give keep leave remember forget love hate suddenly almost perhaps already again".split() + EN[10:]))[:100]

def checks(result, source):
    cards = result.cards if isinstance(result, Collection) else [result] if isinstance(result, Card) else []
    flags=[]
    if not cards:
        flags.append("no_card")
        return flags
    if normalize(result.source)!=normalize(source):
        flags.append("source_changed")
    def exact_in(word,sentence):
        return bool(re.search(r"(?<![A-Za-z])"+re.escape(word)+r"(?![A-Za-z])",sentence,re.IGNORECASE))
    for card in cards:
        if not card.words:
            flags.append("no_words")
        for word in card.words:
            if not exact_in(word.en,word.example.en):
                flags.append("example_missing_word")
        for practice in card.practice:
            if not any(exact_in(word.en,practice.en) for word in card.words):
                flags.append("practice_missing_word")
    try:
        rendered=render_result(result,"full",("A1","A2","B1","B2","C1","C2"))
        if not rendered or any(len(text)>4096 for text in rendered):
            flags.append("render_length")
    except Exception:
        flags.append("render_failure")
    return sorted(set(flags))

async def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--limit",type=int,default=200)
    parser.add_argument("--delay",type=float,default=4.0)
    parser.add_argument("--output",default="evaluation-results/live-200.jsonl")
    args=parser.parse_args()
    if len(RU)!=100 or len(EN)!=100 or len(set(RU))!=100 or len(set(EN))!=100:
        raise SystemExit(f"Corpus error: RU={len(RU)} EN={len(EN)}")
    config=load_config()
    model=Gemini(config)
    model.check()
    raw_history=[]
    original_raw=model.raw
    async def recorded_raw(system,payload):
        response=await original_raw(system,payload)
        raw_history.append(response)
        return response
    model.raw=recorded_raw
    path=Path(args.output)
    path.parent.mkdir(parents=True,exist_ok=True)
    seen=set()
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                item=json.loads(line)
                key=(item["language"],item["source"])
                transient=item.get("error") and any(term in item["error"].lower()
                    for term in ("лимит","временно недоступен","не ответил","соединиться"))
                if transient:
                    seen.discard(key)
                else:
                    seen.add(key)
            except (ValueError,KeyError):
                pass
    user={"level":"mixed","levels":"A1,A2,B1,B2,C1,C2","topics":"повседневная жизнь"}
    tasks=[("ru",word) for word in RU]+[("en",word) for word in EN]
    started=time.monotonic()
    done=0
    try:
        with path.open("a",encoding="utf-8") as file:
            for language,word in tasks:
                if (language,word) in seen:
                    continue
                if done>=args.limit:
                    break
                tick=time.monotonic()
                raw_history.clear()
                try:
                    result=await model.card(word,user)
                    flags=checks(result,word)
                    status="ok" if not flags else "flagged"
                    data=result.model_dump(mode="json")
                    error=None
                    validation=[]
                except ModelError as exc:
                    status="error"
                    flags=[]
                    data=None
                    error=str(exc)
                    validation=[]
                    if "некорректную карточку" in error:
                        for raw in raw_history:
                            try:
                                parse_result(raw)
                            except ValueError as issue:
                                if hasattr(issue,"errors"):
                                    validation.append([{"location":"/".join(map(str,item["loc"])),
                                        "type":item["type"]} for item in issue.errors()[:8]])
                                else:
                                    validation.append([{"type":type(issue).__name__}])
                record={"time":datetime.now(timezone.utc).isoformat(),"model":config.model,
                    "language":language,"source":word,"status":status,"flags":flags,
                    "seconds":round(time.monotonic()-tick,2),"result":data,"error":error,
                    "validation_issues":validation,"raw_responses":len(raw_history)}
                file.write(json.dumps(record,ensure_ascii=False)+"\n")
                file.flush()
                done+=1
                print(f"{len(seen)+done:03d}/200 {language} {word}: {status} {','.join(flags) or error or ''}",flush=True)
                if error and ("лимит" in error.lower() or "доступ" in error.lower() or "HTTP 400" in error):
                    print("Stopped on quota/configuration error.",flush=True)
                    break
                await asyncio.sleep(max(0,args.delay-(time.monotonic()-tick)))
    finally:
        await model.client.aclose()
    attempts=[json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    latest={(r["language"],r["source"]):r for r in attempts}
    records=list(latest.values())
    print(json.dumps({"attempts":len(attempts),"unique_cases":len(records),"statuses":dict(Counter(r["status"] for r in records)),
        "flags":dict(Counter(flag for r in records for flag in r["flags"])),
        "elapsed_seconds":round(time.monotonic()-started,1),"output":str(path)},ensure_ascii=False),flush=True)

if __name__=="__main__":
    asyncio.run(main())
