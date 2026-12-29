import asyncio
import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from .db import normalize
from .schema import Card, Collection
from .render import render_result
from .cards import fetch_card_cached, prepare_card_interaction, user_today
from .llm import ModelError
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError
log=logging.getLogger(__name__)

def due(user,now):
    if not user["allowed"] or not user["daily"] or not user["timezone"] or not user.get("levels"):
        return None
    local=now.astimezone(ZoneInfo(user["timezone"]))
    return local.date().isoformat() if local.strftime("%H:%M")>=user["send_time"] else None

async def deliver(bot,db,model,user,day,lexicon=None,tts=None):
    uid=user["id"]
    if all(db.claimed(uid,day,i) for i in range(user["word_count"])):
        return
    seen=set(db.seen(uid))
    words=await model.candidates(user,sorted(seen))
    for slot in range(user["word_count"]):
        if db.claimed(uid,day,slot):
            continue
        for word in words:
            key=normalize(word)
            if key in seen:
                continue
            seen.add(key)
            card=await fetch_card_cached(db,model,word,user)
            if not isinstance(card,(Card,Collection)):
                continue
            # Recheck revocation/settings after generation.
            fresh=db.user(uid)
            if not fresh["allowed"] or not fresh["daily"] or due(fresh,datetime.now(timezone.utc))!=day:
                return
            if key in db.seen(uid):
                continue
            if not db.claim(uid,day,slot,word):
                break
            try:
                active=fresh["levels"].split(",")
                enrichment=await lexicon.enrich_card(card,active) if lexicon else None
                messages=render_result(card,fresh["translation"],active,enrichment=enrichment)
                markup=prepare_card_interaction(
                    db,uid,word,card,active,enrichment=enrichment,
                    tts_enabled=bool(tts and tts.enabled()),
                )
                for index,text in enumerate(messages):
                    await bot.send_message(
                        uid,
                        text,
                        parse_mode="HTML",
                        reply_markup=markup if index==len(messages)-1 else None,
                    )
                db.record_activity(uid,user_today(fresh))
                db.delivered(uid,day,slot,"sent")
            except TelegramForbiddenError:
                db.update(uid,daily=0)
                db.delivered(uid,day,slot,"blocked")
                return
            except TelegramAPIError:
                db.delivered(uid,day,slot,"uncertain")
                return
            break

async def run_scheduler(bot,db,model,lexicon=None,tts=None):
    next_try={}
    while True:
        now=datetime.now(timezone.utc)
        for user in db.users():
            day=due(user,now)
            if day and now.timestamp()>=next_try.get(user["id"],0):
                try:
                    await deliver(bot,db,model,user,day,lexicon=lexicon,tts=tts)
                    next_try[user["id"]]=now.timestamp()+1800
                except (ModelError,TelegramAPIError):
                    log.warning("Daily delivery unavailable for user %s",user["id"])
                    next_try[user["id"]]=now.timestamp()+1800
                except Exception as exc:
                    log.error("Scheduler error type %s",type(exc).__name__)
                    next_try[user["id"]]=now.timestamp()+1800
        await asyncio.sleep(30)

