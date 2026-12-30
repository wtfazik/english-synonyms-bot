import asyncio
import io
import json
import logging
import os
import re
import secrets
import time
import random
from contextlib import suppress
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    CopyTextButton,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReactionTypeEmoji,
)
from aiogram.types import BotCommand, BotCommandScopeChat, MenuButtonCommands
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramRetryAfter
from .config import load_config
from .lock import InstanceLock
from .db import DB
from .llm import Gemini, ModelError, effective_level
from .schema import Card, Collection, Clarification
from .render import render_result, pack_messages, short
from .cards import fetch_card_cached, prepare_card_interaction, update_card_markup, user_today, vocab_markup
from .lexicon import Lexicon, frequency_label, is_safe_audio_url
from .mw import MerriamWebster
from .pronunciation import render_score_bar, score_pronunciation
from .tts import DeepgramTTS, TTSError, clean_tts_text
from .ui_transport import edit_rich, send_rich
from .help_ui import (
    ACCESS_CLOSED_TEXT,
    APPROVED_WELCOME,
    BOT_DESCRIPTION,
    BOT_SHORT_DESCRIPTION,
    HELP as HELP,
    help_home_view,
    help_section_view,
)
from .admin_ui import (
    admin_cache_view,
    admin_deepgram_view,
    admin_feedback_view,
    admin_home_view,
    admin_mw_view,
    admin_requests_view,
    admin_stats_view,
    admin_user_detail_view,
    admin_users_view,
)
from .progress import badges_view, flashcard_view, progress_home_view, vocab_quiz_view
from .scheduler import run_scheduler
from .backup import run_backups

LEVELS=("A1","A2","B1","B2","C1","C2")
VOCAB_PAGE_SIZE=8
REPAIR_HINT=("Предыдущая карточка была отмечена учеником как ошибочная. Перепроверь основной смысл, "
             "часть речи, написание, уровни CEFR, контекст и исключи противоположности, несинонимы и неточные примеры.")

def _parse_tts_items(action):
    raw=action.get("tts_items_json") or ""
    if raw:
        try:
            loaded=json.loads(raw)
            if isinstance(loaded,list):
                items=[
                    {"w":str(x.get("w") or "").strip(),"ex":str(x.get("ex") or "").strip()}
                    for x in loaded if isinstance(x,dict) and str(x.get("w") or "").strip()
                ]
                if items:
                    return items[:5]
        except (ValueError,TypeError):
            pass
    candidates=[action.get("top_en") or "",action.get("example_word") or "",action.get("word") or ""]
    fallback=next((w.strip() for w in candidates if w and re.search(r"[A-Za-z]",w)),"")
    return [{"w":fallback,"ex":""}] if fallback else []

def _audio_controls_markup(token,items,idx,used_speed,*,is_example=False):
    is_slow=used_speed is not None and used_speed<=0.85
    cur_mode="slow" if is_slow else "fast"
    next_mode="fast" if is_slow else "slow"
    kind="aude" if is_example else "audw"
    top_row=[
        InlineKeyboardButton(
            text="1.0× Обычный" if is_slow else "0.8× Медленнее",
            callback_data=f"{kind}:{token}:{idx}:{next_mode}",
        )
    ]
    current=items[idx] if 0<=idx<len(items) else {"w":"","ex":""}
    if is_example:
        top_row.append(InlineKeyboardButton(text="↩ Слово",callback_data=f"audw:{token}:{idx}:{cur_mode}"))
    elif current.get("ex"):
        top_row.append(InlineKeyboardButton(text="💬 Пример",callback_data=f"aude:{token}:{idx}:{cur_mode}"))
    prac_kind="e" if is_example else "w"
    rows=[
        top_row,
        [InlineKeyboardButton(text="🎤 Произнести",callback_data=f"prac:{token}:{idx}:{prac_kind}",style="primary")],
    ]
    others=[
        InlineKeyboardButton(text=short(item["w"],16),callback_data=f"audw:{token}:{i}:{cur_mode}")
        for i,item in enumerate(items) if i!=idx and item.get("w")
    ]
    for offset in range(0,len(others),2):
        rows.append(others[offset:offset+2])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def _user_identity_html(user):
    full_name=" ".join(p for p in [getattr(user,"first_name",""),getattr(user,"last_name","")] if p).strip() or f"ID {user.id}"
    safe_name=escape(short(full_name,48))
    link=f'<a href="tg://user?id={user.id}">{safe_name}</a>'
    username=getattr(user,"username",None)
    if username:
        return f"{link} (@{escape(username)})"
    return link

def selected_levels(user):
    return tuple(level for level in LEVELS if level in (user.get("levels") or "").split(","))

def keyboard(user):
    selected=set(selected_levels(user))
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Выключить рассылку" if user["daily"] else "Включить рассылку",callback_data="toggle",
                              style="danger" if user["daily"] else "success")],
        [InlineKeyboardButton(text="Asia/Tashkent",callback_data="tz:Asia/Tashkent"),
         InlineKeyboardButton(text="Europe/Moscow",callback_data="tz:Europe/Moscow")],
        [InlineKeyboardButton(text=("✓ " if x in selected else "")+x,callback_data="lv:"+x,
                              style="success" if x in selected else "primary") for x in ("A1","A2","B1")],
        [InlineKeyboardButton(text=("✓ " if x in selected else "")+x,callback_data="lv:"+x,
                              style="success" if x in selected else "primary") for x in ("B2","C1","C2")]])

async def safe_answer(q,text=None,show_alert=False):
    with suppress(TelegramAPIError):
        await q.answer(text=text,show_alert=show_alert)

async def safe_react(message,emoji):
    with suppress(TelegramAPIError):
        await message.bot.set_message_reaction(
            message.chat.id,message.message_id,[ReactionTypeEmoji(emoji=emoji)])

async def register_telegram(call,*args,**kwargs):
    label=getattr(call,"__name__","telegram_call")
    for attempt in range(3):
        try:
            return await call(*args,**kwargs)
        except TelegramRetryAfter as error:
            wait=getattr(error,"retry_after",2**attempt)
            if attempt==2 or wait>10:
                logging.warning("Telegram setup rate-limited (%s); polling will continue",label)
                return None
            await asyncio.sleep(max(1,min(wait,10)))
        except TelegramNetworkError:
            if attempt==2:
                logging.warning("Telegram setup unavailable (%s); polling will continue",label)
                return None
            await asyncio.sleep(min(2**attempt,5))
        except TelegramAPIError as error:
            logging.warning("Telegram setup failed (%s): %s; polling will continue",label,type(error).__name__)
            return None

def _format_pronunciation_report(target_text, report, ipa=""):
    score=report["score"]
    bar=render_score_bar(score,width=10)
    icon="🔥" if score>=90 else ("👍" if score>=75 else ("🤏" if score>=55 else "🔁"))
    header=f"{icon} <b>Оценка произношения · {score}/100</b> — {escape(report['grade'])}"
    lines=[header,f"<code>{bar}</code>  {score}%"]
    target_line=f"🎯 Эталон: <b>{escape(short(target_text,160))}</b>"
    if ipa:
        target_line+=f" · <code>{escape(ipa)}</code>"
    lines.append(target_line)
    if report["transcript"]:
        lines.append(f"👂 Услышано: <i>{escape(short(report['transcript'],180))}</i>")
    word_rows=[]
    for item in report["words"][:12]:
        st=item["status"]
        if st=="ok":
            word_rows.append(f"✓ {item['target']} ({round(item['confidence']*100)}%)")
        elif st=="unclear":
            word_rows.append(f"~ {item['target']} ({round(item['confidence']*100)}%)")
        elif st in ("near","wrong"):
            word_rows.append(f"✗ {item['target']} → {item['heard']}")
        else:
            word_rows.append(f"✗ {item['target']} (пропущено)")
    if word_rows:
        lines.append("<pre>"+escape("\n".join(word_rows))+"</pre>")
    if report.get("pace_note"):
        lines.append(f"⏱ Темп: {escape(report['pace_note'])}")
    if report.get("tips"):
        lines.append("💡 <b>Советы</b>\n"+"\n".join(f"• {escape(t)}" for t in report["tips"]))
    lines.append("<i>Оценка разборчивости и совпадения по Deepgram Nova-3 (не фонематический экзамен как ELSA).</i>")
    return "\n\n".join(lines)

def build_dispatcher(db,model,config,lexicon=None,tts=None,mw=None):
    dp=Dispatcher()
    request_locks={}
    pending={}
    last={}
    @dp.error()
    async def on_error(event):
        logging.warning("Unhandled bot error: %s",type(event.exception).__name__)
        update=getattr(event,"update",None)
        if update is None:
            return True
        if getattr(update,"callback_query",None) is not None:
            await safe_answer(update.callback_query,"⚠️ Временная ошибка. Попробуйте ещё раз.")
        elif getattr(update,"message",None) is not None and update.message.chat.type=="private":
            with suppress(TelegramAPIError):
                await update.message.answer("⚠️ Произошла временная ошибка. Попробуйте ещё раз.")
        return True
    def access(uid):
        return db.user(uid)["allowed"]==1
    def settings_text(u):
        levels=", ".join(selected_levels(u)) or "не выбраны"
        return (f"⚙️ <b>Настройки</b>\n"
            f"📬 Рассылка: {'включена' if u['daily'] else 'выключена'}\n"
            f"🕒 Часовой пояс: {u['timezone'] or 'укажите через /timezone или кнопкой'}\n"
            f"⏰ Время: {u['send_time']} · слов в день: {u['word_count']}\n"
            f"🎯 Уровни: {levels}\n"
            f"🏷 Темы: {u['topics']}\n"
            f"🌐 Перевод: {u['translation']}\n\n"
            "Выберите один или несколько уровней — бот покажет только их. Без часового пояса рассылка не начнётся.")
    def vocab_view(uid,offset=0):
        total=db.vocab_count(uid)
        if total==0:
            return ("📖 <b>Мой словарь</b>\nПока пусто. Нажмите «⭐ В словарь» под любой карточкой.",None)
        offset=max(0,min(offset,((total-1)//VOCAB_PAGE_SIZE)*VOCAB_PAGE_SIZE))
        items=db.list_vocab(uid,limit=VOCAB_PAGE_SIZE,offset=offset)
        lines=[f"📖 <b>Мой словарь</b> ({offset+1}–{offset+len(items)} из {total})"]
        for item in items:
            level=item["cefr"] if item["cefr"] and item["cefr"]!="unknown" else "—"
            tr=f" — {escape(short(item['translation'],50))}" if item["translation"] else ""
            sense=f" ({escape(short(item['sense'],65))})" if item["sense"] else ""
            lines.append(f"• <b>{escape(item['display_word'])}</b> · {escape(level)}{tr}{sense}")
        lines.append("\nНажмите ✕ ниже, чтобы убрать слово.")
        return ("\n".join(lines),vocab_markup(items,offset,total,VOCAB_PAGE_SIZE))
    async def send_card(message,uid,word,result,*,reported=False,prefix=None,check_examples=False):
        u=db.user(uid)
        active=selected_levels(u)
        enrichment=await lexicon.enrich_card(result,active,check_examples=check_examples) if lexicon else None
        messages=render_result(result,u["translation"],active,enrichment=enrichment)
        if prefix:
            messages=pack_messages([prefix+"\n\n"+messages[0]]+messages[1:])
        markup=prepare_card_interaction(
            db,uid,word,result,active,reported=reported,enrichment=enrichment,
            tts_enabled=bool(tts and tts.enabled()),
        )
        for index,text in enumerate(messages):
            if not access(uid):
                return False
            await message.answer(
                text,
                parse_mode="HTML",
                reply_markup=markup if index==len(messages)-1 else None,
            )
        return True
    async def settings(message,uid):
        u=db.user(uid)
        await message.answer(settings_text(u),parse_mode="HTML",reply_markup=keyboard(u))
    async def generate(message,uid,word,sense=None):
        if not access(uid):
            await message.answer("🔒 Доступ закрыт. Отправьте /start.")
            return
        if not selected_levels(db.user(uid)):
            await message.answer("🎯 Сначала выберите уровни через /levels.",reply_markup=keyboard(db.user(uid)))
            return
        if pending.get(uid,0)>=3:
            await message.answer("⏳ У вас уже три запроса в очереди. Дождитесь карточек.")
            return
        pending[uid]=pending.get(uid,0)+1
        try:
          async with request_locks.setdefault(uid,asyncio.Lock()):
            if not access(uid):
                return
            delay=config.cooldown-(time.monotonic()-last.get(uid,0))
            if delay>0:
                await asyncio.sleep(delay)
            if not access(uid):
                return
            last[uid]=time.monotonic()
            await safe_react(message,"👀")
            try:
                await message.bot.send_message_draft(message.chat.id,random.randint(1,2**31-1),
                    text="Подбираю основные значения…")
            except TelegramAPIError:
                with suppress(TelegramAPIError):
                    await message.bot.send_chat_action(message.chat.id,"typing")
            result=await fetch_card_cached(db,model,word,db.user(uid),sense)
            if not access(uid):
                return
            if isinstance(result,Clarification):
                cards=[]
                for sense_label in result.options[:5]:
                    try:
                        item=await fetch_card_cached(db,model,word,db.user(uid),sense_label)
                    except ModelError:
                        continue
                    if isinstance(item,Card):
                        cards.append(item)
                if not cards:
                    raise ModelError("Не удалось собрать значения слова. Попробуйте позже.")
                result=Collection(type="collection",source=word,cards=cards) if len(cards)>1 else cards[0]
            if isinstance(result,(Card,Collection)):
                if await send_card(message,uid,word,result,check_examples=True):
                    db.remember(uid,word)
                    db.record_activity(uid,user_today(db.user(uid)))
                    await safe_react(message,"👍")
            else:
                await message.answer(result.message)
        except ModelError as exc:
            await message.answer(str(exc))
        finally:
            pending[uid]-=1
    @dp.message(Command("id"))
    async def identity(m:Message):
        if m.chat.type=="private":
            await m.answer(f"🆔 Ваш Telegram ID — <code>{m.from_user.id}</code>",parse_mode="HTML")
    async def send_tts_audio(target_msg,text_to_speak,*,reply_markup=None,slow=False,speed=None,audio_url=""):
        try:
            result=await tts.synthesize(text_to_speak,slow=slow,speed=speed)
            safe_name=re.sub(r"[^a-zA-Z0-9_-]","_",text_to_speak)[:30] or "audio"
            speed_val=1.00 if result.speed is None else result.speed
            performer=f"{tts.voice_title()} · {speed_val:.2f}×"
            title=short(text_to_speak,60)
            caption=text_to_speak[:1000] if len(text_to_speak)>60 else None
            sent=None
            if result.file_id:
                with suppress(TelegramAPIError):
                    sent=await target_msg.answer_audio(
                        result.file_id,
                        title=title,
                        performer=performer,
                        caption=caption,
                        reply_markup=reply_markup,
                    )
            if sent is None and result.audio_bytes:
                sent=await target_msg.answer_audio(
                    BufferedInputFile(result.audio_bytes,filename=f"{safe_name}.mp3"),
                    title=title,
                    performer=performer,
                    caption=caption,
                    reply_markup=reply_markup,
                )
                if getattr(sent,"audio",None) and getattr(sent.audio,"file_id",""):
                    tts.remember_file_id(result.cache_key,sent.audio.file_id)
            return result
        except TTSError as exc:
            if is_safe_audio_url(audio_url):
                link_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="🔗 Открыть запись словаря",url=audio_url)]])
                await target_msg.answer(str(exc),reply_markup=link_markup)
            else:
                await target_msg.answer(str(exc))
            return None
        except TelegramAPIError:
            await target_msg.answer("⚠️ Не удалось отправить аудио в Telegram. Попробуйте ещё раз.")
            return None
    async def start_practice(target_msg,uid,target_text,source_token=""):
        cleaned=clean_tts_text(target_text)
        if not cleaned:
            await target_msg.answer("Нужно английское слово или фраза (до 200 символов).")
            return
        if not tts or not tts.enabled():
            hint=" Подключите Deepgram через /dgkey." if uid in config.admins else " Попробуйте позже."
            await target_msg.answer(f"🎤 Оценка произношения сейчас не настроена.{hint}")
            return
        ipa=""
        if lexicon and " " not in cleaned:
            info=await lexicon.dictionary(cleaned)
            ipa=info.get("ipa","") if isinstance(info,dict) else ""
        if not source_token:
            source_token=secrets.token_hex(4)
            db.save_card_action(
                source_token,uid,cleaned[:80],"practice",cleaned[:80],"","",cleaned[:240],
                tts_items_json=json.dumps([{"w":cleaned,"ex":""}],ensure_ascii=False),
            )
        db.set_practice_target(uid,cleaned,ipa=ipa,source_token=source_token,ttl=600)
        ipa_line=f" · <code>{escape(ipa)}</code>" if ipa else ""
        markup=InlineKeyboardMarkup(inline_keyboard=[
            [
                InlineKeyboardButton(text="🔊 Эталон 0.8×",callback_data=f"audw:{source_token}:0:slow",style="primary"),
                InlineKeyboardButton(text="✖ Отмена",callback_data="praccancel"),
            ]
        ])
        await target_msg.answer(
            "🎤 <b>Тренировка произношения</b>\n\n"
            f"Произнесите: <b>{escape(cleaned)}</b>{ipa_line}\n\n"
            "Отправьте голосовое сообщение (<b>1–20 сек</b>) — оценю разборчивость и совпадение по шкале 0–100.",
            parse_mode="HTML",
            reply_markup=markup,
        )
    @dp.message(Command("start"))
    async def start(m:Message):
        if m.chat.type!="private":
            return
        uid=m.from_user.id
        if access(uid):
            if not selected_levels(db.user(uid)):
                await m.answer(APPROVED_WELCOME,parse_mode="HTML",reply_markup=keyboard(db.user(uid)))
            else:
                await m.answer("👋 Пришлите русское или английское слово. /help покажет все возможности.")
                await settings(m,uid)
        else:
            markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="📨 Запросить доступ",callback_data="request",style="primary")],
                [InlineKeyboardButton(text="📋 Скопировать ID",copy_text=CopyTextButton(text=str(uid)))],
            ])
            await m.answer(
                ACCESS_CLOSED_TEXT.format(uid=uid),
                parse_mode="HTML",
                reply_markup=markup,
            )
    @dp.callback_query()
    async def callback(q:CallbackQuery):
        if not q.message or q.message.chat.type!="private":
            await safe_answer(q)
            return
        uid=q.from_user.id
        data=q.data or ""
        if data.startswith("adm:") or data.startswith("admfb:"):
            if uid not in config.admins:
                await safe_answer(q,"Команда доступна только администратору.",show_alert=True)
                return
            if data.startswith("admfb:"):
                parts=data.split(":")
                fid_str=parts[1] if len(parts)>=2 else ""
                from_panel=len(parts)>=3 and parts[2]=="panel"
                if fid_str.isdigit() and db.update_feedback(int(fid_str),"resolved"):
                    await safe_answer(q,"Отчёт закрыт.")
                    if from_panel:
                        rich,fb_html,markup=admin_feedback_view(db)
                        await edit_rich(q.message,rich,fb_html,reply_markup=markup)
                    else:
                        with suppress(TelegramAPIError):
                            await q.message.edit_text(f"Жалоба #{fid_str} отмечена как закрытая.")
                else:
                    await safe_answer(q,"Отчёт не найден.")
                return
            parts=data.split(":")
            action_name=parts[1] if len(parts)>=2 else "home"
            if action_name=="home":
                await safe_answer(q)
                rich,fb_html,markup=admin_home_view(db,model,config,lexicon,tts=tts,mw=mw)
                await edit_rich(q.message,rich,fb_html,reply_markup=markup)
            elif action_name=="stats":
                await safe_answer(q)
                rich,fb_html,markup=admin_stats_view(db,model,config,lexicon,tts=tts,mw=mw,today_iso=user_today(db.user(uid)))
                await edit_rich(q.message,rich,fb_html,reply_markup=markup)
            elif action_name=="mw":
                sub_op=parts[2] if len(parts)>=3 else ""
                if sub_op=="test" and mw and mw.enabled():
                    await safe_answer(q,"Проверяю ключи Merriam-Webster…")
                    probe_res=await mw.probe()
                else:
                    await safe_answer(q)
                    probe_res=None
                rich,fb_html,markup=admin_mw_view(mw,probe_result=probe_res)
                await edit_rich(q.message,rich,fb_html,reply_markup=markup)
            elif action_name=="cache":
                sub_op=parts[2] if len(parts)>=3 else ""
                notice=""
                if sub_op=="cards":
                    removed=db.clear_card_cache()
                    notice=f"🧹 Кэш карточек очищен: удалено {removed} шт."
                    await safe_answer(q,f"Удалено: {removed}")
                elif sub_op=="lex":
                    removed=db.clear_lexical_cache()
                    notice=f"🧹 Кэш словарей очищен: удалено {removed} шт."
                    await safe_answer(q,f"Удалено: {removed}")
                elif sub_op=="clean":
                    removed=db.cleanup_expired_sessions()
                    notice=f"🧹 Устаревшие записи удалены: {removed} шт."
                    await safe_answer(q,f"Очищено: {removed}")
                else:
                    await safe_answer(q)
                rich,fb_html,markup=admin_cache_view(db,notice=notice)
                await edit_rich(q.message,rich,fb_html,reply_markup=markup)
            elif action_name=="dg":
                sub_op=parts[2] if len(parts)>=3 else ""
                if not tts or not tts.enabled():
                    await safe_answer(q,"Deepgram не настроен.")
                    rich,fb_html,markup=admin_deepgram_view(tts,None)
                    await edit_rich(q.message,rich,fb_html,reply_markup=markup)
                    return
                if sub_op=="test":
                    await safe_answer(q,"Отправляю тест звука…")
                    await send_tts_audio(q.message,"Hello. Audio is working clearly.")
                    rich,fb_html,markup=admin_deepgram_view(tts,tts.cached_balances())
                    await edit_rich(q.message,rich,fb_html,reply_markup=markup)
                    return
                if sub_op=="voice":
                    tts.cycle_model()
                    await safe_answer(q,f"Голос: {tts.voice_title()}")
                    rich,fb_html,markup=admin_deepgram_view(tts,tts.cached_balances())
                    await edit_rich(q.message,rich,fb_html,reply_markup=markup)
                    return
                if sub_op=="speed":
                    new_speed=tts.cycle_speed()
                    lbl="1.00×" if new_speed is None else f"{new_speed:.2f}×"
                    await safe_answer(q,f"Темп: {lbl}")
                    rich,fb_html,markup=admin_deepgram_view(tts,tts.cached_balances())
                    await edit_rich(q.message,rich,fb_html,reply_markup=markup)
                    return
                force=sub_op=="refresh"
                await safe_answer(q,"Проверяю баланс…" if force else None)
                balances=await tts.balances(force=force)
                rich,fb_html,markup=admin_deepgram_view(tts,balances)
                await edit_rich(q.message,rich,fb_html,reply_markup=markup)
            elif action_name=="reqs":
                await safe_answer(q)
                rich,fb_html,markup=admin_requests_view(db)
                await edit_rich(q.message,rich,fb_html,reply_markup=markup)
            elif action_name=="fb":
                await safe_answer(q)
                rich,fb_html,markup=admin_feedback_view(db)
                await edit_rich(q.message,rich,fb_html,reply_markup=markup)
            elif action_name=="health":
                await safe_answer(q,"Проверяю все API…")
                lines=["🩺 <b>Проверка API и базы</b>"]
                async def _check_gemini():
                    try:
                        names=await model.models()
                        fallbacks=model.fallback_models() if callable(getattr(model,"fallback_models",None)) else ()
                        fb_str=", ".join(fallbacks) if fallbacks else "не найдены"
                        return (
                            f"✅ <b>Gemini:</b> отвечает\n"
                            f"   Основная: <code>{escape(config.model)}</code> ({'в списке' if config.model in names else 'нет в списке'})\n"
                            f"   Резерв: <code>{escape(fb_str)}</code>"
                        )
                    except ModelError as exc:
                        return f"❌ <b>Gemini:</b> {escape(str(exc))}"
                async def _check_mw():
                    if not mw or not mw.enabled():
                        return "⚪ <b>Merriam-Webster:</b> не настроен (/mwkey)"
                    res=await mw.probe()
                    return f"📚 <b>Merriam-Webster:</b> dict={escape(res.get('dict','—'))} · thes={escape(res.get('thes','—'))}"
                async def _check_dg():
                    if not tts or not tts.enabled():
                        return "⚪ <b>Deepgram:</b> не настроен (/dgkey)"
                    info=tts.summary()
                    return f"🔊 <b>Deepgram:</b> {info['keys_ready']}/{info['keys_total']} слотов готовы (TTS {info['requests']} · STT {info.get('stt_requests',0)})"
                g_line,mw_line,dg_line=await asyncio.gather(_check_gemini(),_check_mw(),_check_dg())
                lex_s=getattr(lexicon,"stats",{}) or {}
                c=db.cache_summary()
                lines.extend([
                    "",
                    g_line,
                    dg_line,
                    mw_line,
                    f"🌐 <b>Open-source API:</b> dict {lex_s.get('dict_hits',0)} · dm {lex_s.get('datamuse_hits',0)} · tat {lex_s.get('tatoeba_hits',0)} · LT {lex_s.get('lt_checks',0)} (ош. {lex_s.get('errors',0)})",
                    f"💾 <b>SQLite:</b> ok · кэш {c['card_cache']} карт. / {c['lexical_cache']} слов. / {c['audio_cache']} аудио",
                    "",
                    "<i>Примечание: проверка моделей не расходует дневную квоту Gemini.</i>",
                ])
                status_text="\n".join(lines)
                back=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="🔄 Повторить",callback_data="adm:health",style="primary"),
                    InlineKeyboardButton(text="↩ Назад",callback_data="adm:home")]])
                with suppress(TelegramAPIError):
                    await q.message.edit_text(status_text,parse_mode="HTML",reply_markup=back)
            elif action_name=="users":
                await safe_answer(q)
                offset=int(parts[2]) if len(parts)>=3 and parts[2].isdigit() else 0
                rich,fb_html,markup=admin_users_view(db,offset)
                await edit_rich(q.message,rich,fb_html,reply_markup=markup)
            elif action_name=="u" and len(parts)>=3 and parts[2].isdigit():
                await safe_answer(q)
                back_offset=int(parts[3]) if len(parts)>=4 and parts[3].isdigit() else 0
                rich,fb_html,markup=admin_user_detail_view(db,config,int(parts[2]),back_offset)
                await edit_rich(q.message,rich,fb_html,reply_markup=markup)
            elif action_name=="hist" and len(parts)>=3 and parts[2].isdigit():
                await safe_answer(q)
                target=int(parts[2])
                back_offset=int(parts[3]) if len(parts)>=4 and parts[3].isdigit() else 0
                history=", ".join(db.seen(target)[-80:]) or "Пока пусто."
                markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="👤 К пользователю",callback_data=f"adm:u:{target}:{back_offset}",style="primary"),
                    InlineKeyboardButton(text="↩ К панели",callback_data="adm:home")]])
                with suppress(TelegramAPIError):
                    await q.message.edit_text(
                        f"📜 <b>История ID {target}</b>\n<blockquote expandable>{escape(history[:3200])}</blockquote>",
                        parse_mode="HTML",reply_markup=markup)
            elif action_name=="uact" and len(parts)>=5 and parts[3].isdigit() and parts[4].isdigit():
                op,target,back_offset=parts[2],int(parts[3]),int(parts[4])
                if target in config.admins and op=="revoke":
                    await safe_answer(q,"Администратора нельзя отозвать здесь.",show_alert=True)
                    return
                if op in ("allow","revoke"):
                    db.update(target,allowed=int(op=="allow"),requested=0)
                    with suppress(TelegramAPIError):
                        if op=="allow":
                            await q.bot.send_message(target,APPROVED_WELCOME,parse_mode="HTML",reply_markup=keyboard(db.user(target)))
                        else:
                            await q.bot.send_message(target,"🔒 Доступ к боту закрыт. Если это ошибка, напишите администратору.")
                elif op in ("pause","resume"):
                    db.update(target,daily=int(op=="resume"))
                await safe_answer(q,"Готово.")
                rich,fb_html,markup=admin_user_detail_view(db,config,target,back_offset)
                await edit_rich(q.message,rich,fb_html,reply_markup=markup)
            elif len(parts)==3 and action_name in ("allow","revoke") and parts[2].isdigit():
                await safe_answer(q)
                target=int(parts[2])
                if target in config.admins and action_name=="revoke":
                    await q.message.answer("Администратора нельзя отозвать здесь.")
                    return
                is_allow=action_name=="allow"
                db.update(target,allowed=int(is_allow),requested=0)
                with suppress(TelegramAPIError):
                    verdict="доступ разрешён ✅" if is_allow else "заявка отклонена ✖"
                    await q.message.edit_text(f"📨 <b>Заявка</b> <code>{target}</code> — {verdict}.",parse_mode="HTML")
                with suppress(TelegramAPIError):
                    if is_allow:
                        await q.bot.send_message(target,APPROVED_WELCOME,parse_mode="HTML",reply_markup=keyboard(db.user(target)))
                    else:
                        await q.bot.send_message(
                            target,
                            f"❌ Заявка отклонена. Если это ошибка, напишите администратору и сообщите ваш ID: <code>{target}</code>.",
                            parse_mode="HTML",
                        )
            else:
                await safe_answer(q)
            return
        if data=="request":
            await safe_answer(q)
            if db.request(uid):
                who=_user_identity_html(q.from_user)
                stamp=datetime.now(timezone.utc).strftime("%d.%m %H:%M UTC")
                admin_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [
                        InlineKeyboardButton(text="✅ Разрешить",callback_data=f"adm:allow:{uid}",style="success"),
                        InlineKeyboardButton(text="✖ Отклонить",callback_data=f"adm:revoke:{uid}",style="danger"),
                    ],
                    [
                        InlineKeyboardButton(text="📋 Скопировать ID",copy_text=CopyTextButton(text=str(uid))),
                    ],
                ])
                admin_text=(
                    "📨 <b>Новая заявка на доступ</b>\n\n"
                    f"👤 От: {who}\n"
                    f"🆔 ID: <code>{uid}</code>\n"
                    f"🕒 Время: {stamp}"
                )
                for admin in config.admins:
                    with suppress(TelegramAPIError):
                        await q.bot.send_message(admin,admin_text,parse_mode="HTML",reply_markup=admin_markup)
                await q.message.answer(
                    "📨 <b>Заявка отправлена</b>\n\n"
                    "Администратор уже получил уведомление. Как только доступ откроют, "
                    "я пришлю сюда сообщение — ничего дополнительно нажимать не нужно.\n\n"
                    "Если ответа долго нет, отправить повторно можно через час.",
                    parse_mode="HTML",
                )
            else:
                await q.message.answer(
                    "⏳ <b>Заявка уже в обработке</b>\n\n"
                    "Администратор уже получил уведомление. Ожидайте сообщения об открытии доступа — "
                    "повторную заявку можно отправить через час.",
                    parse_mode="HTML",
                )
            return
        if not access(uid):
            await safe_answer(q,"🔒 Доступ закрыт.")
            await q.message.answer("🔒 Доступ закрыт. Отправьте /start.")
            return
        if data.startswith("help:"):
            await safe_answer(q)
            section=data.split(":",1)[1]
            is_adm=uid in config.admins
            if section=="home":
                h_text,h_markup=help_home_view(is_admin=is_adm)
            else:
                h_text,h_markup=help_section_view(section,is_admin=is_adm)
            with suppress(TelegramAPIError):
                await q.message.edit_text(h_text,parse_mode="HTML",reply_markup=h_markup)
            return
        if data.startswith("quiz:"):
            await safe_answer(q)
            token=data.split(":",1)[1]
            item=db.get_quiz(token)
            if not item or item["user_id"]!=uid or time.time()>item["expires_at"]:
                await q.message.answer("Упражнение устарело. Запросите карточку ещё раз.")
                return
            buttons=[InlineKeyboardButton(text=word,callback_data=f"answer:{token}:{index}",style="primary")
                     for index,word in enumerate(item["options"])]
            rows=[buttons[i:i+2] for i in range(0,len(buttons),2)]
            await q.message.answer(f"🎯 Вспомните слово из карточки для этого примера\n{item['question']}",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
            return
        if data.startswith("answer:"):
            parts=data.split(":")
            item=db.get_quiz(parts[1]) if len(parts)==3 else None
            if not item or item["user_id"]!=uid or time.time()>item["expires_at"]:
                await safe_answer(q,"Упражнение устарело.")
                await q.message.answer("Упражнение устарело.")
                return
            db.delete_quiz(parts[1])
            try:
                chosen=item["options"][int(parts[2])]
            except (ValueError,IndexError):
                await safe_answer(q)
                return
            correct=chosen==item["answer"]
            db.record_quiz_result(uid,item["answer"],correct)
            db.record_activity(uid,user_today(db.user(uid)))
            await safe_answer(q,"✅ Верно! +15 XP" if correct else "Не совсем · +5 XP")
            await q.message.answer(
                f"✅ Верно! (+15 XP) {item['context']}" if correct
                else f"💡 В карточке здесь было {item['answer']}. (+5 XP) {item['context']}"
            )
            return
        if data.startswith("voc:"):
            token=data.split(":",1)[1]
            action=db.get_card_action(token)
            if not action or action["user_id"]!=uid or not action["top_en"]:
                await safe_answer(q,"Кнопка устарела. Запросите карточку ещё раз.")
                return
            if db.has_vocab(uid,action["top_en"]):
                db.remove_vocab(uid,action["top_en"])
                saved=False
                await safe_answer(q,"Убрано из словаря.")
            else:
                db.add_vocab(uid,action["top_en"],action["top_tr"],action["sense"],action["cefr"])
                saved=True
                await safe_answer(q,"⭐ Добавлено в словарь!")
            updated=update_card_markup(q.message.reply_markup,voc_token=token,saved=saved)
            if updated is not None:
                with suppress(TelegramAPIError):
                    await q.message.edit_reply_markup(reply_markup=updated)
            return
        if data.startswith("vcpage:"):
            offset_str=data.split(":",1)[1]
            if not offset_str.isdigit():
                await safe_answer(q)
                return
            await safe_answer(q)
            text,markup=vocab_view(uid,int(offset_str))
            with suppress(TelegramAPIError):
                await q.message.edit_text(text,parse_mode="HTML",reply_markup=markup)
            return
        if data.startswith("vcdel:"):
            parts=data.split(":")
            if len(parts)==3 and parts[1].isdigit() and parts[2].isdigit():
                removed=db.remove_vocab_by_rowid(uid,int(parts[1]))
                await safe_answer(q,"Убрано." if removed else "Уже удалено.")
                text,markup=vocab_view(uid,int(parts[2]))
                with suppress(TelegramAPIError):
                    await q.message.edit_text(text,parse_mode="HTML",reply_markup=markup)
            else:
                await safe_answer(q)
            return
        if data.startswith("fb:"):
            token=data.split(":",1)[1]
            action=db.get_card_action(token)
            if not action or action["user_id"]!=uid:
                await safe_answer(q,"Кнопка устарела. Запросите карточку ещё раз.")
                return
            if not db.mark_feedback_reported(token):
                await safe_answer(q,"Жалоба по этой карточке уже отправлена.")
                return
            await safe_answer(q,"Принято. Перепроверяю карточку…")
            updated=update_card_markup(q.message.reply_markup,fb_token=token,fb_disabled=True)
            if updated is not None:
                with suppress(TelegramAPIError):
                    await q.message.edit_reply_markup(reply_markup=updated)
            fid=db.add_feedback(uid,action["word"],action["sense"],action["snippet"])
            repair_status="очередь переполнена"
            if pending.get(uid,0)>=3:
                db.update_feedback(fid,"repair_failed",repair_status)
                await q.message.answer(f"Жалоба #{fid} передана администратору. Сейчас в очереди уже три запроса.")
            else:
                pending[uid]=pending.get(uid,0)+1
                try:
                    async with request_locks.setdefault(uid,asyncio.Lock()):
                        if not access(uid):
                            db.update_feedback(fid,"repair_failed","доступ отозван")
                            return
                        try:
                            await q.message.bot.send_message_draft(q.message.chat.id,random.randint(1,2**31-1),
                                text="Перепроверяю карточку на ошибки…")
                        except TelegramAPIError:
                            with suppress(TelegramAPIError):
                                await q.message.bot.send_chat_action(q.message.chat.id,"typing")
                        repaired=await model.card(action["word"],db.user(uid),sense=action["sense"] or None,correction=REPAIR_HINT)
                        if isinstance(repaired,(Card,Collection)):
                            db.update_feedback(fid,"repaired","Отправлен перепроверенный вариант")
                            await send_card(
                                q.message,uid,action["word"],repaired,reported=True,
                                prefix="♻️ <b>Повторная проверка карточки</b> (уровень и нюансы стоит сверять со словарём)")
                            repair_status="отправлен перепроверенный вариант"
                        else:
                            db.update_feedback(fid,"repair_failed","Модель не смогла собрать карточку")
                            await q.message.answer(f"Жалоба #{fid} передана администратору. Автоматически перепроверить слово сейчас не удалось.")
                            repair_status="не удалось собрать карточку"
                except ModelError as exc:
                    db.update_feedback(fid,"repair_failed",str(exc))
                    await q.message.answer(f"Жалоба #{fid} передана администратору. Автоматически перепроверить сейчас не удалось: {exc}")
                    repair_status="ошибка модели / квоты"
                finally:
                    pending[uid]-=1
            notice=(f"🚨 Ошибка в карточке #{fid}\nПользователь: {uid}\n"
                    f"Слово: {action['word']}\nСмысл: {action['sense']}\n"
                    f"Было: {action['snippet'][:240]}\nАвтоперепроверка: {repair_status}\nСписок: /feedback")
            for admin in config.admins:
                with suppress(TelegramAPIError):
                    await q.bot.send_message(admin,notice)
            return
        if data.startswith(("aud:","auds:","audw:","aude:")):
            parts=data.split(":")
            kind=parts[0]
            token=parts[1] if len(parts)>=2 else ""
            action=db.get_card_action(token) if token else None
            if not action or action["user_id"]!=uid:
                await safe_answer(q,"Аудио для этой карточки недоступно.")
                return
            audio_url=action.get("audio_url") or ""
            items=_parse_tts_items(action)
            if tts and tts.enabled() and items:
                is_example=kind=="aude"
                idx=0
                req_speed=None
                slow=False
                if kind in ("audw","aude") and len(parts)>=4 and parts[2].isdigit():
                    idx=min(int(parts[2]),len(items)-1)
                    req_speed=1.00 if parts[3]=="fast" else 0.80
                elif kind=="auds":
                    slow=True
                    req_speed=0.80
                else:
                    # Default card button uses configured default pace (0.80x).
                    req_speed=1.00 if tts.speed is None else tts.speed
                chosen=items[idx]
                target_text=chosen["ex"] if (is_example and chosen.get("ex")) else chosen["w"]
                if is_example and not chosen.get("ex"):
                    is_example=False
                await safe_answer(q,"Озвучиваю пример…" if is_example else "Озвучиваю…")
                preview_speed=None if abs(req_speed-1.0)<0.001 else req_speed
                markup=_audio_controls_markup(token,items,idx,preview_speed,is_example=is_example)
                await send_tts_audio(
                    q.message,
                    target_text,
                    reply_markup=markup,
                    slow=slow,
                    speed=req_speed,
                    audio_url=audio_url,
                )
                return
            if is_safe_audio_url(audio_url):
                await safe_answer(q)
                link_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="Открыть произношение",url=audio_url)]])
                await q.message.answer(
                    "Озвучивание Deepgram пока не настроено. Можно открыть произношение по ссылке:",
                    reply_markup=link_markup,
                )
            else:
                await safe_answer(q,"Аудио для этой карточки недоступно.")
            return
        if data=="praccancel":
            db.clear_practice_target(uid)
            await safe_answer(q,"Тренировка отменена.")
            with suppress(TelegramAPIError):
                await q.message.edit_text("Тренировка произношения завершена.")
            return
        if data.startswith("prac:"):
            parts=data.split(":")
            token=parts[1] if len(parts)>=2 else ""
            action=db.get_card_action(token) if token else None
            if not action or action["user_id"]!=uid:
                await safe_answer(q,"Кнопка устарела. Запросите карточку ещё раз.")
                return
            items=_parse_tts_items(action)
            if not items:
                await safe_answer(q,"Нет английской фразы для практики.")
                return
            idx=int(parts[2]) if len(parts)>=3 and parts[2].isdigit() else 0
            idx=min(idx,len(items)-1)
            is_example=len(parts)>=4 and parts[3]=="e"
            target_text=items[idx]["ex"] if (is_example and items[idx].get("ex")) else items[idx]["w"]
            await safe_answer(q,"Готово — запишите голос!")
            # Reuse card token only for item 0 word so the reference button matches exact target.
            reuse_token=token if (idx==0 and not is_example) else ""
            await start_practice(q.message,uid,target_text,source_token=reuse_token)
            return
        if data.startswith("tat:"):
            token=data.split(":",1)[1]
            action=db.get_card_action(token)
            ex_word=(action.get("example_word") or action.get("top_en") or "") if action else ""
            if not action or action["user_id"]!=uid or not lexicon or not ex_word:
                await safe_answer(q,"Примеры недоступны.")
                return
            await safe_answer(q,"Ищу живые примеры…")
            pairs=await lexicon.tatoeba_examples(ex_word,limit=4)
            if not pairs:
                await q.message.answer(f"В Tatoeba пока не нашлось коротких EN–RU примеров для «{ex_word}».")
                return
            lines=[f"<b>Примеры · {escape(ex_word)}</b>\n"]
            for en,ru in pairs:
                lines.append(f"• {escape(en)}\n  <i>{escape(ru)}</i>")
            lines.append("\n<i>Источник: Tatoeba (CC BY 2.0 FR)</i>")
            await q.message.answer("\n".join(lines),parse_mode="HTML")
            return
        if data.startswith("prog:"):
            parts=data.split(":")
            sub=parts[1] if len(parts)>=2 else "home"
            today_iso=user_today(db.user(uid))
            if sub=="home":
                await safe_answer(q)
                rich,fb_html,markup=progress_home_view(db,uid,today_iso)
                await edit_rich(q.message,rich,fb_html,reply_markup=markup)
            elif sub=="badges":
                await safe_answer(q)
                rich,fb_html,markup=badges_view(db,uid,today_iso)
                await edit_rich(q.message,rich,fb_html,reply_markup=markup)
            elif sub=="flash":
                await safe_answer(q)
                excl=int(parts[2]) if len(parts)>=3 and parts[2].isdigit() else 0
                text,markup=flashcard_view(db,uid,excl)
                with suppress(TelegramAPIError):
                    await q.message.edit_text(text,parse_mode="HTML",reply_markup=markup)
            elif sub=="mark" and len(parts)>=4 and parts[2] in ("0","1") and parts[3].isdigit():
                correct=parts[2]=="1"
                rowid=int(parts[3])
                item=db.vocab_by_rowid(uid,rowid)
                word_label=item["display_word"] if item else "vocab"
                db.record_quiz_result(uid,word_label,correct)
                db.record_activity(uid,today_iso)
                await safe_answer(q,"+15 XP" if correct else "+5 XP")
                text,markup=flashcard_view(db,uid,rowid)
                with suppress(TelegramAPIError):
                    await q.message.edit_text(text,parse_mode="HTML",reply_markup=markup)
            elif sub=="quiz":
                await safe_answer(q)
                pending_q=db.next_quiz(uid)
                if pending_q:
                    buttons=[InlineKeyboardButton(text=w,callback_data=f"answer:{pending_q['token']}:{idx}",style="primary")
                             for idx,w in enumerate(pending_q["options"])]
                    rows=[buttons[i:i+2] for i in range(0,len(buttons),2)]
                    rows.append([InlineKeyboardButton(text="📊 Прогресс",callback_data="prog:home")])
                    with suppress(TelegramAPIError):
                        await q.message.edit_text(
                            f"⚡ <b>Блиц-квиз</b>\n\n{escape(pending_q['question'])}",
                            parse_mode="HTML",reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
                else:
                    q_text,q_markup=vocab_quiz_view(db,uid)
                    if q_text:
                        with suppress(TelegramAPIError):
                            await q.message.edit_text(q_text,parse_mode="HTML",reply_markup=q_markup)
                    else:
                        back=InlineKeyboardMarkup(inline_keyboard=[[
                            InlineKeyboardButton(text="📊 Прогресс",callback_data="prog:home")]])
                        with suppress(TelegramAPIError):
                            await q.message.edit_text(
                                "⚡ <b>Блиц-квиз</b>\n\nСохраните минимум 2 слова в словарь или запросите новую карточку.",
                                parse_mode="HTML",reply_markup=back)
            else:
                await safe_answer(q)
            return
        if data.startswith("vq:"):
            parts=data.split(":")
            if len(parts)!=3 or not parts[1].isdigit() or not parts[2].isdigit():
                await safe_answer(q)
                return
            target=db.vocab_by_rowid(uid,int(parts[1]))
            chosen=db.vocab_by_rowid(uid,int(parts[2]))
            if not target or not chosen:
                await safe_answer(q,"Слово уже удалено из словаря.")
                rich,fb_html,markup=progress_home_view(db,uid,user_today(db.user(uid)))
                await edit_rich(q.message,rich,fb_html,reply_markup=markup)
                return
            correct=target["rowid"]==chosen["rowid"]
            db.record_quiz_result(uid,target["display_word"],correct)
            db.record_activity(uid,user_today(db.user(uid)))
            await safe_answer(q,"✅ Верно · +15 XP" if correct else "+5 XP")
            verdict=(f"✅ <b>Верно</b> · +15 XP\n{escape(target['display_word'])} — {escape(target['translation'] or '')}"
                     if correct else
                     f"💡 <b>Правильный вариант:</b> {escape(target['display_word'])} — {escape(target['translation'] or '')} (+5 XP)")
            markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="➡️ Ещё вопрос",callback_data="prog:quiz",style="primary"),
                InlineKeyboardButton(text="📊 Прогресс",callback_data="prog:home")]])
            with suppress(TelegramAPIError):
                await q.message.edit_text(verdict,parse_mode="HTML",reply_markup=markup)
            return
        await safe_answer(q)
        if data=="toggle":
            db.update(uid,daily=1-db.user(uid)["daily"])
        elif data.startswith("tz:") and data[3:] in ("Asia/Tashkent","Europe/Moscow"):
            db.update(uid,timezone=data[3:])
        elif data.startswith("lv:") and data[3:] in LEVELS:
            current=set(selected_levels(db.user(uid)))
            level=data[3:]
            if level in current:
                current.remove(level)
            else:
                current.add(level)
            new_levels=",".join(x for x in LEVELS if x in current)
            db.update(uid,levels=new_levels,level=effective_level({"levels":new_levels,"level":db.user(uid)["level"]}))
        u=db.user(uid)
        with suppress(TelegramAPIError):
            await q.message.edit_text(settings_text(u),parse_mode="HTML",reply_markup=keyboard(u))
    @dp.message(F.voice)
    async def handle_voice(m:Message):
        if m.chat.type!="private":
            return
        uid=m.from_user.id
        if not access(uid):
            await m.answer("🔒 Доступ закрыт. Отправьте /start.")
            return
        if not tts or not tts.enabled():
            hint=" Подключите Deepgram через /dgkey." if uid in config.admins else " Попробуйте позже."
            await m.answer(f"🎤 Оценка произношения сейчас не настроена.{hint}")
            return
        voice=m.voice
        if not voice or (voice.duration or 0)<1:
            await m.answer("🎙 Запись слишком короткая — запишите минимум 1 секунду.")
            return
        if (voice.duration or 0)>20:
            await m.answer("Запись слишком длинная — максимум 20 секунд.")
            return
        if voice.file_size and voice.file_size>2_000_000:
            await m.answer("Аудиофайл слишком большой (лимит 2 МБ).")
            return
        await safe_react(m,"👀")
        buf=io.BytesIO()
        try:
            await m.bot.download(voice,destination=buf)
            audio_bytes=buf.getvalue()
        except TelegramAPIError:
            await m.answer("Не удалось скачать голосовое сообщение. Попробуйте ещё раз.")
            return
        try:
            stt=await tts.transcribe(
                audio_bytes,
                content_type=voice.mime_type or "audio/ogg",
                duration_s=float(voice.duration or 0),
            )
        except TTSError as exc:
            await m.answer(str(exc))
            return

        session=db.get_practice_target(uid)
        if session:
            target_text=session["target_text"]
            ipa=session.get("ipa") or ""
            source_token=session.get("source_token") or ""
            report=score_pronunciation(
                target_text,
                stt["words"],
                transcript=stt["transcript"],
                overall_conf=stt["confidence"],
                duration_s=stt["duration"],
            )
            db.record_pronunciation(uid,target_text,report["transcript"],report["score"])
            db.record_activity(uid,user_today(db.user(uid)))
            if not source_token:
                source_token=secrets.token_hex(4)
                db.save_card_action(
                    source_token,uid,target_text[:80],"practice",target_text[:80],"","",target_text[:240],
                    tts_items_json=json.dumps([{"w":target_text,"ex":""}],ensure_ascii=False),
                )
            # Keep session alive for quick retries until user cancels or starts another word.
            db.set_practice_target(uid,target_text,ipa=ipa,source_token=source_token,ttl=600)
            markup=InlineKeyboardMarkup(inline_keyboard=[
                [
                    InlineKeyboardButton(text="🔊 Эталон 0.8×",callback_data=f"audw:{source_token}:0:slow",style="primary"),
                    InlineKeyboardButton(text="Готово",callback_data="praccancel"),
                ]
            ])
            await m.answer(_format_pronunciation_report(target_text,report,ipa=ipa),parse_mode="HTML",reply_markup=markup)
            await safe_react(m,"🔥" if report["score"]>=90 else "👍")
            return

        # Free-form voice check when no practice target is active.
        heard=stt["transcript"]
        if not heard:
            await m.answer("Речь не распознана. Попробуйте записать ближе к микрофону или задайте цель через /practice <слово>.")
            return
        conf_pct=round(stt["confidence"]*100)
        cleaned=clean_tts_text(heard)
        markup=None
        if cleaned:
            tok=secrets.token_hex(4)
            db.save_card_action(
                tok,uid,cleaned[:80],"voice",cleaned[:80],"","",cleaned[:240],
                tts_items_json=json.dumps([{"w":cleaned,"ex":""}],ensure_ascii=False),
            )
            markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="🔊 Как звучит эталон",callback_data=f"audw:{tok}:0:slow",style="primary"),
                InlineKeyboardButton(text="🎤 Повторить",callback_data=f"prac:{tok}:0:w"),
            ]])
        await m.answer(
            f"<b>Распознано</b> ({conf_pct}% уверенности)\n\n"
            f"<i>{escape(short(heard,250))}</i>\n\n"
            "Чтобы получить оценку 0–100 по эталону, нажмите 🎤 Произнести под аудио карточки или отправьте <code>/practice phrase</code>.",
            parse_mode="HTML",
            reply_markup=markup,
        )
    @dp.message(F.text)
    async def text(m:Message):
        if m.chat.type!="private":
            return
        uid=m.from_user.id
        value=m.text.strip()
        cmd,_,arg=value.partition(" ")
        cmd=cmd.split("@")[0].lower()
        arg=arg.strip()
        if cmd in ("/admin","/allow","/revoke","/users","/requests","/stats","/user","/pause","/resume","/history","/health","/feedback","/dgkey","/mwkey","/broadcast"):
            if uid not in config.admins:
                await m.answer("🔒 Команда доступна только администратору.")
                return
            if cmd=="/admin":
                rich,fb_html,markup=admin_home_view(db,model,config,lexicon,tts=tts,mw=mw)
                await send_rich(m,rich,fb_html,reply_markup=markup)
            elif cmd=="/stats":
                rich,fb_html,markup=admin_stats_view(db,model,config,lexicon,tts=tts,mw=mw,today_iso=user_today(db.user(uid)))
                await send_rich(m,rich,fb_html,reply_markup=markup)
            elif cmd=="/broadcast":
                if not arg:
                    await m.answer("Пример: <code>/broadcast Добавлена тренировка произношения — попробуйте /practice key!</code>",parse_mode="HTML")
                    return
                if len(arg)>2000:
                    await m.answer("Сообщение слишком длинное (лимит 2000 символов).")
                    return
                targets=[u["id"] for u in db.users() if u["allowed"]==1 and u["id"]!=uid]
                sent_ok=0
                failed=0
                payload=f"📢 <b>Обновление бота</b>\n\n{escape(arg)}"
                for target_uid in targets:
                    try:
                        await m.bot.send_message(target_uid,payload,parse_mode="HTML")
                        sent_ok+=1
                    except TelegramAPIError:
                        failed+=1
                await m.answer(f"📢 Рассылка завершена: доставлено <b>{sent_ok}</b> из {len(targets)}" + (f" (ошибок: {failed})" if failed else "") + ".",parse_mode="HTML")
            elif cmd=="/dgkey":
                if not tts:
                    await m.answer("Модуль Deepgram сейчас недоступен.")
                    return
                parts=arg.split()
                if not parts:
                    await m.answer(
                        "🔊 Управление Deepgram (только в личке админа):\n"
                        "/dgkey 1 КЛЮЧ — сохранить слот 1–6 (сообщение удаляется)\n"
                        "/dgkey del 1 — удалить слот 1–6 из локального файла\n"
                        "/dgkey budget all 200 — задать стартовый бюджет (оценка $)\n"
                        "/dgkey budget 1 200 — бюджет для конкретного слота\n"
                        "/dgkey budget clear — сбросить локальные бюджеты\n"
                        "/dgkey model aura-2-athena-en — сменить голос\n"
                        "/dgkey speed 0.80 — темп 0.7–1.5 или default (1.0)\n"
                        "/dgkey clear — очистить локальные слоты и вернуться к .env\n"
                        f"Источник: {tts.key_source()} · слотов активно: {len(tts.keys)}"
                    )
                    return
                sub=parts[0].lower()
                if sub in ("1","2","3","4","5","6") and len(parts)==2:
                    deleted=False
                    try:
                        await m.delete()
                        deleted=True
                    except TelegramAPIError:
                        deleted=False
                    slot=int(sub)
                    try:
                        total=tts.set_runtime_slot(slot,parts[1])
                    except ValueError as exc:
                        await m.answer(str(exc))
                        return
                    bal=await tts.balances(force=True)
                    eff_slot=tts.keys.index(parts[1].strip())+1 if parts[1].strip() in tts.keys else slot
                    bal_note="баланс не проверен"
                    for item in bal.get("slots",[]):
                        if item["slot"]==eff_slot:
                            if item.get("balance_usd") is not None:
                                bal_note=f"баланс ${item['balance_usd']:.2f}"
                            elif item.get("error"):
                                bal_note=item["error"]
                            break
                    del_note="" if deleted else "\nУдалите сообщение с ключом из чата вручную."
                    await m.answer(f"✅ Слот #{slot} сохранён и активирован (всего ключей: {total}, {bal_note}).{del_note}")
                elif sub=="budget":
                    if len(parts)==2 and parts[1].lower()=="clear":
                        tts.clear_runtime_budget()
                        await m.answer("Локальные бюджеты Deepgram сброшены.")
                    elif len(parts)==3:
                        try:
                            amount=float(parts[2].replace(",","."))
                            updated=tts.set_runtime_budget(parts[1].lower(),amount)
                        except ValueError as exc:
                            await m.answer(str(exc) if "Бюджет" in str(exc) or "слот" in str(exc) or "Сначала" in str(exc) else "Укажите сумму числом, например: /dgkey budget all 200")
                            return
                        await m.answer(f"💰 Стартовый бюджет ${amount:.2f} сохранён (слотов: {updated}). Откройте /admin → Deepgram.")
                    else:
                        await m.answer("Формат: /dgkey budget all 200 | /dgkey budget 1 200 | /dgkey budget clear")
                elif sub=="del" and len(parts)==2 and parts[1] in ("1","2","3","4","5","6"):
                    removed=tts.delete_runtime_slot(int(parts[1]))
                    await m.answer(f"Локальный слот #{parts[1]} удалён (активно ключей: {len(tts.keys)})." if removed else f"Локальный слот #{parts[1]} не задан.")
                elif sub=="clear" and len(parts)==1:
                    tts.clear_runtime()
                    await m.answer(f"Локальные настройки Deepgram очищены (активно ключей из .env: {len(tts.keys)}).")
                elif sub=="model" and len(parts)==2:
                    try:
                        chosen=tts.set_runtime_model(parts[1])
                    except ValueError as exc:
                        await m.answer(str(exc))
                        return
                    await m.answer(f"🎙 Модель Deepgram обновлена: {chosen}")
                elif sub=="speed" and len(parts)==2:
                    try:
                        chosen_speed=tts.set_runtime_speed(parts[1])
                    except ValueError as exc:
                        await m.answer(str(exc))
                        return
                    label="1.00× (обычная)" if chosen_speed is None else f"{chosen_speed:.2f}×"
                    await m.answer(f"⏱ Темп Deepgram обновлён: {label}")
                else:
                    await m.answer("Формат: /dgkey 1 КЛЮЧ | /dgkey budget all 200 | /dgkey del 1 | /dgkey model ИМЯ | /dgkey speed 0.80 | /dgkey clear")
            elif cmd=="/mwkey":
                if not mw:
                    await m.answer("Модуль Merriam-Webster сейчас недоступен.")
                    return
                parts=arg.split()
                if not parts:
                    info=mw.summary()
                    await m.answer(
                        "📚 Управление Merriam-Webster (только в личке админа):\n"
                        "/mwkey dict КЛЮЧ — Collegiate Dictionary API\n"
                        "/mwkey thes КЛЮЧ — Collegiate Thesaurus API\n"
                        "/mwkey clear — очистить локальные ключи и вернуться к .env\n"
                        f"Статус: dict={'вкл' if info['dict_enabled'] else 'выкл'} · thes={'вкл' if info['thes_enabled'] else 'выкл'} · источник={info['source']}"
                    )
                    return
                sub=parts[0].lower()
                if sub in ("dict","thes") and len(parts)==2:
                    deleted=False
                    try:
                        await m.delete()
                        deleted=True
                    except TelegramAPIError:
                        deleted=False
                    try:
                        mw.set_runtime_key(sub,parts[1])
                    except ValueError as exc:
                        await m.answer(str(exc))
                        return
                    ok_live,status_note=await mw.verify_key(sub)
                    del_note="" if deleted else "\nУдалите сообщение с ключом из чата вручную."
                    label="Collegiate Dictionary" if sub=="dict" else "Collegiate Thesaurus"
                    icon="✅" if ok_live else "⚠️"
                    await m.answer(f"{icon} Ключ Merriam-Webster ({label}) сохранён (проверка: {status_note}).{del_note}")
                elif sub=="clear" and len(parts)==1:
                    mw.clear_runtime()
                    await m.answer("Локальные ключи Merriam-Webster очищены.")
                else:
                    await m.answer("Формат: /mwkey dict КЛЮЧ | /mwkey thes КЛЮЧ | /mwkey clear")
            elif cmd=="/feedback":
                parts=arg.split()
                if len(parts)==2 and parts[0]=="resolve" and parts[1].isdigit():
                    ok=db.update_feedback(int(parts[1]),"resolved")
                    await m.answer("✅ Жалоба закрыта." if ok else "Жалоба не найдена.")
                    return
                items=db.list_feedback(limit=15,only_open=False)
                if not items:
                    await m.answer("Жалоб пока нет.")
                    return
                for item in items:
                    note=f"\nАвто: {item['repair_note']}" if item["repair_note"] else ""
                    markup=None
                    if item["status"]!="resolved":
                        markup=InlineKeyboardMarkup(inline_keyboard=[[
                            InlineKeyboardButton(text="✅ Закрыть",callback_data=f"admfb:{item['id']}",style="success")]])
                    await m.answer(
                        f"#{item['id']} [{item['status']}] · ID {item['user_id']}\nСлово: {item['word']} — {item['sense']}\nБыло: {item['snippet'][:240]}{note}",
                        reply_markup=markup)
            elif cmd=="/health":
                try:
                    names=await model.models()
                    await m.answer(f"✅ Gemini API отвечает. Выбрана {config.model}. Модель в списке — {config.model in names}. Это не проверка дневной квоты.")
                except ModelError as exc:
                    await m.answer(str(exc))
            elif cmd in ("/users","/requests"):
                users=db.users()
                lines=[f"{u['id']} — {'разрешён' if u['allowed'] else 'закрыт'}" for u in users
                       if cmd=="/users" or (u["requested"] and not u["allowed"])]
                for offset in range(0,len(lines),50):
                    await m.answer("\n".join(lines[offset:offset+50]))
                if cmd=="/requests":
                    for u in users:
                        if u["requested"] and not u["allowed"]:
                            await m.answer(f"📨 Заявка {u['id']}",reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                                InlineKeyboardButton(text="✅ Разрешить",callback_data=f"adm:allow:{u['id']}",style="success"),
                                InlineKeyboardButton(text="✖ Отклонить",callback_data=f"adm:revoke:{u['id']}",style="danger")]]))
                if not lines:
                    await m.answer("Список пуст.")
            elif cmd in ("/user","/history"):
                if not arg.isdigit() or int(arg)<=0:
                    await m.answer("Укажите числовой Telegram ID.")
                    return
                u=db.user(int(arg))
                if cmd=="/history":
                    await m.answer("📜 История ID "+str(u["id"])+"\n"+(", ".join(db.seen(u["id"])[-100:])[:3400] or "Пока пусто."))
                else:
                    await m.answer(f"👤 ID {u['id']}\nДоступ — {bool(u['allowed'])}\nРассылка — {bool(u['daily'])}\nЧасовой пояс — {u['timezone']}\nВремя — {u['send_time']}\nУровень — {effective_level(u)}\nУровни — {u['levels'] or 'не выбраны'}\nТемы — {u['topics']}\nВ словаре — {db.vocab_count(u['id'])}\nИстория — {len(db.seen(u['id']))} слов")
            else:
                if not arg.isdigit() or int(arg)<=0:
                    await m.answer("Укажите числовой Telegram ID.")
                    return
                target=int(arg)
                if target in config.admins and cmd=="/revoke":
                    await m.answer("Администраторы задаются в ADMIN_IDS файла .env.")
                    return
                if cmd in ("/pause","/resume"):
                    db.update(target,daily=int(cmd=="/resume"))
                else:
                    db.update(target,allowed=int(cmd=="/allow"),requested=0)
                await m.answer("✅ Готово.")
                if cmd not in ("/pause","/resume"):
                  with suppress(TelegramAPIError):
                    if cmd=="/allow":
                        await m.bot.send_message(target,APPROVED_WELCOME,parse_mode="HTML",reply_markup=keyboard(db.user(target)))
                    else:
                        await m.bot.send_message(target,"🔒 Доступ к боту закрыт. Если это ошибка, напишите администратору.")
            return
        if not access(uid):
            await m.answer("🔒 Доступ закрыт. Отправьте /start.")
            return
        if cmd=="/help":
            h_text,h_markup=help_home_view(is_admin=uid in config.admins)
            await m.answer(h_text,parse_mode="HTML",reply_markup=h_markup)
        elif cmd=="/say":
            if not arg:
                await m.answer(
                    "🔊 Пример: <code>/say achieve</code> или <code>/say Could you repeat that slowly?</code>",
                    parse_mode="HTML",
                )
            elif not tts or not tts.enabled():
                hint=" Подключите Deepgram через /dgkey." if uid in config.admins else " Попробуйте позже."
                await m.answer(f"🔊 Озвучивание сейчас не настроено.{hint}")
            else:
                cleaned=clean_tts_text(arg)
                if not cleaned:
                    await m.answer("Пришлите английское слово или предложение (до 200 символов).")
                else:
                    token=secrets.token_hex(4)
                    items=[{"w":cleaned,"ex":""}]
                    db.save_card_action(
                        token,uid,cleaned[:80],"say",cleaned[:80],"","",cleaned[:240],
                        tts_items_json=json.dumps(items,ensure_ascii=False),
                    )
                    req_speed=1.00 if tts.speed is None else tts.speed
                    preview_speed=None if abs(req_speed-1.0)<0.001 else req_speed
                    markup=_audio_controls_markup(token,items,0,preview_speed,is_example=False)
                    await send_tts_audio(m,cleaned,reply_markup=markup,speed=req_speed)
        elif cmd=="/practice":
            if not arg:
                await m.answer(
                    "🎤 Пример: <code>/practice key</code> или <code>/practice Could you repeat that slowly?</code>",
                    parse_mode="HTML",
                )
            else:
                await start_practice(m,uid,arg)
        elif cmd=="/define":
            if not arg:
                await m.answer("📚 Пример: <code>/define achieve</code>",parse_mode="HTML")
            elif not re.fullmatch(r"[A-Za-z][A-Za-z' -]{0,48}",arg):
                await m.answer("Укажите английское слово до 48 символов.")
            else:
                tasks=[]
                labels=[]
                if mw and mw.enabled():
                    labels.append("mw")
                    tasks.append(mw.lookup(arg))
                if lexicon:
                    labels.append("dict")
                    tasks.append(lexicon.dictionary(arg))
                    if " " not in arg:
                        labels.append("dm")
                        tasks.append(lexicon.datamuse(arg))
                fetched=await asyncio.gather(*tasks,return_exceptions=True) if tasks else []
                data_map={}
                for label,res in zip(labels,fetched,strict=True):
                    data_map[label]=res if isinstance(res,dict) else {}
                mw_data=data_map.get("mw",{})
                dict_data=data_map.get("dict",{})
                dm_data=data_map.get("dm",{})
                syns=list(dict.fromkeys((mw_data.get("synonyms") or [])+(dict_data.get("synonyms") or [])+(dm_data.get("synonyms") or [])))
                ants=list(dict.fromkeys((mw_data.get("antonyms") or [])+(dict_data.get("antonyms") or [])+(dm_data.get("antonyms") or [])))
                if not mw_data.get("defs") and not syns and not ants and not dict_data.get("ipa") and not mw_data.get("pron"):
                    hint=" (ключи Merriam-Webster не заданы — /mwkey)" if (uid in config.admins and not (mw and mw.enabled())) else ""
                    await m.answer(f"🔎 Не удалось найти словарную статью для «{escape(arg)}»{escape(hint)}.",parse_mode="HTML")
                else:
                    lines=[f"📚 <b>{escape(arg)}</b>"]
                    meta_bits=[]
                    if mw_data.get("pos"):
                        meta_bits.append(mw_data["pos"])
                    if dict_data.get("ipa"):
                        meta_bits.append(dict_data["ipa"])
                    elif mw_data.get("pron"):
                        meta_bits.append(mw_data["pron"])
                    freqs=dm_data.get("freqs") or {}
                    freq_val=dm_data.get("head_freq")
                    if freq_val is None:
                        freq_val=freqs.get(arg.casefold())
                    freq_lbl=frequency_label(freq_val)
                    if freq_lbl:
                        meta_bits.append(freq_lbl)
                    if meta_bits:
                        lines.append(f"<i>{escape(' · '.join(meta_bits))}</i>")
                    if mw_data.get("defs"):
                        lines.append("<b>Определения</b>\n"+"\n".join(f"• {escape(d)}" for d in mw_data["defs"][:3]))
                    if syns:
                        lines.append("<b>Синонимы:</b> "+escape(", ".join(syns[:12])))
                    if ants:
                        lines.append("<b>Антонимы:</b> "+escape(", ".join(ants[:8])))
                    srcs=list(dict.fromkeys((mw_data.get("sources") or [])+(dict_data.get("sources") or [])+(["datamuse.com"] if dm_data.get("synonyms") or dm_data.get("antonyms") else [])))
                    if srcs:
                        lines.append("<i>Источник: "+escape(", ".join(srcs))+"</i>")
                    markup=None
                    if tts and tts.enabled():
                        tok=secrets.token_hex(4)
                        db.save_card_action(
                            tok,uid,arg[:80],"define",arg[:80],"","",arg[:240],
                            tts_items_json=json.dumps([{"w":arg,"ex":""}],ensure_ascii=False),
                        )
                        markup=InlineKeyboardMarkup(inline_keyboard=[[
                            InlineKeyboardButton(text="🔊 Озвучить",callback_data=f"audw:{tok}:0:slow",style="primary"),
                            InlineKeyboardButton(text="🎤 Произнести",callback_data=f"prac:{tok}:0:w"),
                        ]])
                    await m.answer("\n\n".join(lines),parse_mode="HTML",reply_markup=markup)
        elif cmd=="/vocab":
            content,markup=vocab_view(uid,0)
            await m.answer(content,parse_mode="HTML",reply_markup=markup)
        elif cmd=="/progress":
            rich,fb_html,markup=progress_home_view(db,uid,user_today(db.user(uid)))
            await send_rich(m,rich,fb_html,reply_markup=markup)
        elif cmd=="/check":
            if not arg:
                await m.answer("✍️ Пример: <code>/check She don't like stuffv rooms.</code>",parse_mode="HTML")
            elif not lexicon:
                await m.answer("Проверка текста сейчас недоступна.")
            else:
                if hasattr(lexicon,"check_text_detailed"):
                    issues,status=await lexicon.check_text_detailed(arg)
                else:
                    issues=await lexicon.check_text(arg)
                    status="ok"
                if status=="too_long":
                    await m.answer("⚠️ Текст слишком длинный — максимум 500 символов.")
                elif status=="no_latin":
                    await m.answer("✍️ Пришлите английское предложение на латинице.")
                elif status=="rate_limited":
                    await m.answer("⏳ Лимит проверок LanguageTool (10/мин) временно исчерпан. Повторите через минуту.")
                elif status=="error":
                    await m.answer("⚠️ Сервис проверки LanguageTool временно недоступен. Попробуйте чуть позже.")
                elif not issues:
                    await m.answer("✅ Ошибок и замечаний не найдено!")
                else:
                    lines=["✍️ <b>Проверка текста · LanguageTool</b>"]
                    for item in issues:
                        repl=f" → <code>{escape(', '.join(item['replacements']))}</code>" if item["replacements"] else ""
                        lines.append(f"• {escape(item['message'])}{repl}")
                    await m.answer("\n".join(lines),parse_mode="HTML")
        elif cmd in ("/settings","/levels"):
            await settings(m,uid)
        elif cmd=="/stats":
            await m.answer("🔒 Статистика доступна только администратору.")
        elif cmd in ("/timezone","/time","/level","/topics","/translation","/count","/daily"):
            try:
                extra={}
                if cmd=="/timezone":
                    ZoneInfo(arg)
                    field,val="timezone",arg
                elif cmd=="/time":
                    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d",arg):
                        raise ValueError()
                    field,val="send_time",arg
                elif cmd=="/level":
                    if arg.upper() not in ("A1","A2","B1","B2","C1","C2","MIXED"):
                        raise ValueError()
                    field,val="levels",",".join(LEVELS) if arg.upper()=="MIXED" else arg.upper()
                    extra["level"]=effective_level({"levels":val})
                elif cmd=="/topics":
                    if not 1<=len(arg)<=200:
                        raise ValueError()
                    field,val="topics",arg
                elif cmd=="/translation":
                    low=arg.lower()
                    if low not in ("full","short","none"):
                        raise ValueError()
                    field,val="translation",low
                elif cmd=="/count":
                    if not arg.isdigit() or not 1<=int(arg)<=5:
                        raise ValueError()
                    field,val="word_count",int(arg)
                else:
                    low=arg.lower()
                    if low not in ("on","off"):
                        raise ValueError()
                    field,val="daily",int(low=="on")
                db.update(uid,**{field:val,**extra})
                await settings(m,uid)
            except (ValueError,ZoneInfoNotFoundError):
                await m.answer("⚠️ Не удалось сохранить. Примеры формата есть в /help.")
        elif value.startswith("/"):
            await m.answer("❓ Неизвестная команда. Отправьте /help.")
        elif not 1<=len(value)<=100 or not re.search("[а-яА-ЯёЁa-zA-Z]",value):
            await m.answer("Пришлите русское или английское слово до 100 символов.")
        else:
            await generate(m,uid,value)
    return dp

async def main():
    config=load_config()
    if not config.token or not config.admins:
        raise ValueError("Заполните TELEGRAM_BOT_TOKEN и ADMIN_IDS в .env.")
    model=Gemini(config)
    model.check()
    if not config.model:
        raise ValueError("Заполните GEMINI_MODEL в .env.")
    instance=InstanceLock(config.db+".lock")
    db=DB(config.db,config.admins)
    mw_store_path=None if config.db==":memory:" else Path(config.db).resolve().parent/"mw_keys.json"
    mw=MerriamWebster(config,db,store_path=mw_store_path)
    lexicon=Lexicon(db,mw=mw)
    store_path=None if config.db==":memory:" else Path(config.db).resolve().parent/"deepgram_keys.json"
    tts=DeepgramTTS(config,db,store_path=store_path)
    bot=Bot(config.token)
    commands=[
        BotCommand(command="start",description="Начать и выбрать уровни"),
        BotCommand(command="say",description="Озвучить слово или предложение"),
        BotCommand(command="practice",description="Тренировка произношения (0–100)"),
        BotCommand(command="define",description="Словарь и тезаурус"),
        BotCommand(command="vocab",description="Мой словарь"),
        BotCommand(command="progress",description="Прогресс, достижения и тренировки"),
        BotCommand(command="check",description="Проверить английское предложение"),
        BotCommand(command="levels",description="Выбрать уровни A1–C2"),
        BotCommand(command="level",description="Выбрать один уровень или mixed"),
        BotCommand(command="settings",description="Настройки рассылки"),
        BotCommand(command="timezone",description="Часовой пояс, например Asia/Tashkent"),
        BotCommand(command="time",description="Время рассылки, например 09:00"),
        BotCommand(command="topics",description="Темы для слов дня"),
        BotCommand(command="translation",description="Формат перевода"),
        BotCommand(command="count",description="Слов в день"),
        BotCommand(command="daily",description="Включить или выключить рассылку"),
        BotCommand(command="help",description="Интерактивная справка"),
        BotCommand(command="id",description="Узнать свой Telegram ID"),
    ]
    try:
        await register_telegram(bot.set_my_commands,commands)
        await register_telegram(bot.set_my_short_description,short_description=BOT_SHORT_DESCRIPTION)
        await register_telegram(bot.set_my_description,description=BOT_DESCRIPTION)
        await register_telegram(bot.set_chat_menu_button,menu_button=MenuButtonCommands())
        for admin in config.admins:
            with suppress(TelegramAPIError):
                await register_telegram(bot.set_my_commands,commands+[
                BotCommand(command="admin",description="Админ-панель"),
                BotCommand(command="dgkey",description="Ключи и голос Deepgram"),
                BotCommand(command="mwkey",description="Ключи Merriam-Webster"),
                BotCommand(command="broadcast",description="Объявление активным пользователям"),
                BotCommand(command="requests",description="Заявки на доступ"),
                BotCommand(command="users",description="Список пользователей"),
                BotCommand(command="stats",description="Статистика"),
                BotCommand(command="feedback",description="Жалобы на карточки"),
                BotCommand(command="user",description="Данные пользователя по ID"),
                BotCommand(command="allow",description="Разрешить доступ по ID"),
                BotCommand(command="revoke",description="Отозвать доступ по ID"),
                BotCommand(command="pause",description="Остановить рассылку по ID"),
                BotCommand(command="resume",description="Возобновить рассылку по ID"),
                BotCommand(command="history",description="История слов по ID"),
                BotCommand(command="health",description="Проверить доступность Gemini"),
                ],scope=BotCommandScopeChat(chat_id=admin))
    except BaseException:
        await bot.session.close()
        await model.client.aclose()
        await lexicon.aclose()
        await mw.aclose()
        await tts.aclose()
        db.conn.close()
        instance.close()
        raise
    task=None
    backup_task=None
    hb_task=None
    backup_dir=os.environ.get("BACKUP_DIR")
    hb_path=None if config.db==":memory:" else Path(config.db+".heartbeat")
    async def _run_heartbeat(path:Path):
        while True:
            with suppress(OSError):
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_text(str(int(time.time())),encoding="utf-8")
            await asyncio.sleep(30)
    try:
        dp=build_dispatcher(db,model,config,lexicon=lexicon,tts=tts,mw=mw)
        task=asyncio.create_task(run_scheduler(bot,db,model,lexicon=lexicon,tts=tts))
        backup_task=asyncio.create_task(run_backups(db.conn,backup_dir)) if backup_dir else None
        hb_task=asyncio.create_task(_run_heartbeat(hb_path)) if hb_path else None
        await dp.start_polling(bot,handle_as_tasks=True,tasks_shutdown_timeout=15)
    finally:
        for bg in (task,backup_task,hb_task):
            if bg:
                bg.cancel()
        for bg in (task,backup_task,hb_task):
            if bg:
                with suppress(asyncio.CancelledError):
                    await bg
        await bot.session.close()
        await model.client.aclose()
        await lexicon.aclose()
        await mw.aclose()
        await tts.aclose()
        db.conn.close()
        instance.close()

if __name__=="__main__":
    logging.basicConfig(level=logging.WARNING)
    try:
        asyncio.run(main())
    except (ValueError,ModelError) as exc:
        print(str(exc))
        raise SystemExit(1) from None
    except Exception as exc:
        print("Запуск остановлен. Тип ошибки —",type(exc).__name__)
        raise SystemExit(1) from None

