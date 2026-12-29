import asyncio
import logging
import os
import re
import time
import random
from contextlib import suppress
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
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
from .lexicon import Lexicon, is_safe_audio_url
from .tts import DeepgramTTS, TTSError
from .ui_transport import edit_rich, send_rich
from .admin_ui import (
    admin_deepgram_view,
    admin_feedback_view,
    admin_home_view,
    admin_requests_view,
    admin_stats_view,
    admin_user_detail_view,
    admin_users_view,
)
from .progress import badges_view, flashcard_view, progress_home_view, vocab_quiz_view
from .scheduler import run_scheduler
from .backup import run_backups

HELP="""📚 Пришлите русское или английское слово.
Пояснения и уровни созданы моделью, возможны ошибки (часть уровней сверяется с CEFR-J).
Слова и ваши учебные настройки обрабатываются Gemini от Google.

/vocab — мой словарь (сохранённые слова)
/progress — мой прогресс, достижения и тренировки
/check фраза — проверка английского текста (LanguageTool)
/settings — настройки
/levels — выбрать уровни
/timezone Asia/Tashkent — часовой пояс
/time 09:00 — время по вашему поясу
/level B1 — A1–C2 или mixed
/topics работа, путешествия — темы
/translation full — full / short / none
/count 3 — от 1 до 5 слов в день
/daily on — включить, /daily off — выключить
/id — ваш Telegram ID
/help — помощь
/admin — команды администратора"""
LEVELS=("A1","A2","B1","B2","C1","C2")
VOCAB_PAGE_SIZE=8
REPAIR_HINT=("Предыдущая карточка была отмечена учеником как ошибочная. Перепроверь основной смысл, "
             "часть речи, написание, уровни CEFR, контекст и исключи противоположности, несинонимы и неточные примеры.")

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
    for attempt in range(3):
        try:
            return await call(*args,**kwargs)
        except (TelegramNetworkError,TelegramRetryAfter) as error:
            if attempt==2:
                logging.warning("Telegram menu setup unavailable; polling will continue")
                return
            await asyncio.sleep(min(getattr(error,"retry_after",2**attempt),30))

def build_dispatcher(db,model,config,lexicon=None,tts=None):
    dp=Dispatcher()
    request_locks={}
    pending={}
    last={}
    def access(uid):
        return db.user(uid)["allowed"]==1
    def settings_text(u):
        levels=", ".join(selected_levels(u)) or "не выбраны"
        return (f"⚙️ Рассылка {'включена' if u['daily'] else 'выключена'}\n"
            f"Часовой пояс — {u['timezone'] or 'укажите через /timezone или кнопкой'}\n"
            f"Время — {u['send_time']} · слов — {u['word_count']}\n"
            f"Выбранные уровни — {levels}\nТемы — {u['topics']}\nПеревод — {u['translation']}\n"
            "Нажмите несколько уровней. Бот покажет только их. Без часового пояса рассылка не начнётся.")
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
        await message.answer(settings_text(u),reply_markup=keyboard(u))
    async def generate(message,uid,word,sense=None):
        if not access(uid):
            await message.answer("Доступ закрыт. Отправьте /start.")
            return
        if not selected_levels(db.user(uid)):
            await message.answer("Сначала выберите уровни через /levels.",reply_markup=keyboard(db.user(uid)))
            return
        if pending.get(uid,0)>=3:
            await message.answer("У вас уже три запроса в очереди. Дождитесь карточек.")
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
            await m.answer(f"Ваш Telegram ID — {m.from_user.id}")
    @dp.message(Command("start"))
    async def start(m:Message):
        if m.chat.type!="private":
            return
        uid=m.from_user.id
        if access(uid):
            if not selected_levels(db.user(uid)):
                await m.answer("👋 Добро пожаловать! Выберите один или несколько уровней. Например, B1 и C1.",reply_markup=keyboard(db.user(uid)))
            else:
                await m.answer("👋 Пришлите русское или английское слово. /help покажет команды.")
                await settings(m,uid)
        else:
            await m.answer(f"🔒 Доступ по разрешению администратора. Ваш ID — {uid}.\nНажмите для заявки.",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Запросить доступ",callback_data="request",style="primary")]]))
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
                rich,fb_html,markup=admin_home_view(db,model,config,lexicon,tts=tts)
                await edit_rich(q.message,rich,fb_html,reply_markup=markup)
            elif action_name=="stats":
                await safe_answer(q)
                rich,fb_html,markup=admin_stats_view(db,model,config,lexicon,tts=tts)
                await edit_rich(q.message,rich,fb_html,reply_markup=markup)
            elif action_name=="dg":
                force=len(parts)>=3 and parts[2]=="refresh"
                await safe_answer(q,"Проверяю баланс…" if force else None)
                balances=await tts.balances(force=force) if (tts and tts.enabled()) else None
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
                await safe_answer(q,"Проверяю Gemini…")
                try:
                    names=await model.models()
                    fallbacks=model.fallback_models() if callable(getattr(model,"fallback_models",None)) else ()
                    fb_str=", ".join(fallbacks) if fallbacks else "не найдены"
                    status_text=(f"<b>Проверка API</b>\n\n"
                                 f"Gemini отвечает.\n"
                                 f"Основная: <code>{escape(config.model)}</code> ({'в списке' if config.model in names else 'нет в списке'})\n"
                                 f"Резерв: <code>{escape(fb_str)}</code>\n"
                                 "<i>Не проверяет дневную квоту.</i>")
                except ModelError as exc:
                    status_text=f"<b>Проверка API</b>\n\n{escape(str(exc))}"
                back=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="Повторить",callback_data="adm:health",style="primary"),
                    InlineKeyboardButton(text="Назад",callback_data="adm:home")]])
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
                    InlineKeyboardButton(text="К пользователю",callback_data=f"adm:u:{target}:{back_offset}",style="primary"),
                    InlineKeyboardButton(text="К панели",callback_data="adm:home")]])
                with suppress(TelegramAPIError):
                    await q.message.edit_text(
                        f"<b>История ID {target}</b>\n<blockquote expandable>{escape(history[:3200])}</blockquote>",
                        parse_mode="HTML",reply_markup=markup)
            elif action_name=="uact" and len(parts)>=5 and parts[3].isdigit() and parts[4].isdigit():
                op,target,back_offset=parts[2],int(parts[3]),int(parts[4])
                if target in config.admins and op=="revoke":
                    await safe_answer(q,"Администратора нельзя отозвать здесь.",show_alert=True)
                    return
                if op in ("allow","revoke"):
                    db.update(target,allowed=int(op=="allow"),requested=0)
                    with suppress(TelegramAPIError):
                        await q.bot.send_message(target,"Доступ разрешён. Отправьте /start." if op=="allow" else "Доступ отозван.")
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
                db.update(target,allowed=int(action_name=="allow"),requested=0)
                with suppress(TelegramAPIError):
                    await q.message.edit_text(f"Заявка {target} обработана.")
                with suppress(TelegramAPIError):
                    await q.bot.send_message(target,"Доступ разрешён. Отправьте /start." if action_name=="allow" else "Заявка отклонена.")
            else:
                await safe_answer(q)
            return
        if data=="request":
            await safe_answer(q)
            if db.request(uid):
                for admin in config.admins:
                    with suppress(TelegramAPIError):
                        await q.bot.send_message(admin,f"Запрос доступа от Telegram ID {uid}\n/allow {uid}")
                await q.message.answer("Заявка отправлена.")
            else:
                await q.message.answer("Заявка уже отправлена. Повторить можно через час.")
            return
        if not access(uid):
            await safe_answer(q,"Доступ закрыт.")
            await q.message.answer("Доступ закрыт.")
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
            await safe_answer(q,"✅ Верно!" if correct else "Не совсем.")
            await q.message.answer("✅ Верно! "+item["context"] if correct else "В карточке здесь было "+item["answer"]+". "+item["context"])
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
        if data.startswith("aud:") or data.startswith("auds:"):
            slow=data.startswith("auds:")
            token=data.split(":",1)[1]
            action=db.get_card_action(token)
            if not action or action["user_id"]!=uid:
                await safe_answer(q,"Аудио для этой карточки недоступно.")
                return
            audio_url=action.get("audio_url") or ""
            candidates=[action.get("top_en") or "",action.get("example_word") or "",action.get("word") or ""]
            target_word=next((w.strip() for w in candidates if w and re.search(r"[A-Za-z]",w)),"")
            if tts and tts.enabled() and target_word:
                await safe_answer(q,"Озвучиваю медленнее…" if slow else "Озвучиваю…")
                try:
                    result=await tts.synthesize(target_word,slow=slow)
                    safe_name=re.sub(r"[^a-zA-Z0-9_-]","_",target_word)[:30] or "word"
                    speed_tag=f" · {result.speed:.2f}×" if result.speed is not None else ""
                    performer=f"{tts.voice_title()}{speed_tag}"
                    slow_markup=InlineKeyboardMarkup(inline_keyboard=[[
                        InlineKeyboardButton(text="0.8× Медленнее",callback_data=f"auds:{token}")]]) if not slow else None
                    sent=None
                    if result.file_id:
                        with suppress(TelegramAPIError):
                            sent=await q.message.answer_audio(
                                result.file_id,
                                title=target_word,
                                performer=performer,
                                reply_markup=slow_markup,
                            )
                    if sent is None and result.audio_bytes:
                        sent=await q.message.answer_audio(
                            BufferedInputFile(result.audio_bytes,filename=f"{safe_name}.mp3"),
                            title=target_word,
                            performer=performer,
                            reply_markup=slow_markup,
                        )
                        if getattr(sent,"audio",None) and getattr(sent.audio,"file_id",""):
                            tts.remember_file_id(result.cache_key,sent.audio.file_id)
                except TTSError as exc:
                    if is_safe_audio_url(audio_url):
                        link_markup=InlineKeyboardMarkup(inline_keyboard=[[
                            InlineKeyboardButton(text="Открыть запись словаря",url=audio_url)]])
                        await q.message.answer(str(exc),reply_markup=link_markup)
                    else:
                        await q.message.answer(str(exc))
                except TelegramAPIError:
                    await q.message.answer("Не удалось отправить аудио в Telegram. Попробуйте ещё раз.")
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
                    rows.append([InlineKeyboardButton(text="Прогресс",callback_data="prog:home")])
                    with suppress(TelegramAPIError):
                        await q.message.edit_text(
                            f"<b>Блиц-квиз</b>\n\n{escape(pending_q['question'])}",
                            parse_mode="HTML",reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
                else:
                    q_text,q_markup=vocab_quiz_view(db,uid)
                    if q_text:
                        with suppress(TelegramAPIError):
                            await q.message.edit_text(q_text,parse_mode="HTML",reply_markup=q_markup)
                    else:
                        back=InlineKeyboardMarkup(inline_keyboard=[[
                            InlineKeyboardButton(text="Прогресс",callback_data="prog:home")]])
                        with suppress(TelegramAPIError):
                            await q.message.edit_text(
                                "<b>Блиц-квиз</b>\n\nСохраните минимум 2 слова в словарь или запросите новую карточку.",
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
            await safe_answer(q,"Верно · +15 XP" if correct else "+5 XP")
            verdict=(f"<b>Верно</b> · +15 XP\n{escape(target['display_word'])} — {escape(target['translation'] or '')}"
                     if correct else
                     f"<b>Правильный вариант:</b> {escape(target['display_word'])} — {escape(target['translation'] or '')} (+5 XP)")
            markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="Ещё вопрос",callback_data="prog:quiz",style="primary"),
                InlineKeyboardButton(text="Прогресс",callback_data="prog:home")]])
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
            await q.message.edit_text(settings_text(u),reply_markup=keyboard(u))
    @dp.message(F.text)
    async def text(m:Message):
        if m.chat.type!="private":
            return
        uid=m.from_user.id
        value=m.text.strip()
        cmd,_,arg=value.partition(" ")
        cmd=cmd.split("@")[0].lower()
        arg=arg.strip()
        if cmd in ("/admin","/allow","/revoke","/users","/requests","/stats","/user","/pause","/resume","/history","/health","/feedback","/dgkey"):
            if uid not in config.admins:
                await m.answer("Команда доступна только администратору.")
                return
            if cmd=="/admin":
                rich,fb_html,markup=admin_home_view(db,model,config,lexicon,tts=tts)
                await send_rich(m,rich,fb_html,reply_markup=markup)
            elif cmd=="/stats":
                rich,fb_html,markup=admin_stats_view(db,model,config,lexicon,tts=tts)
                await send_rich(m,rich,fb_html,reply_markup=markup)
            elif cmd=="/dgkey":
                if not tts:
                    await m.answer("Модуль Deepgram сейчас недоступен.")
                    return
                parts=arg.split()
                if not parts:
                    await m.answer(
                        "Управление Deepgram (только в личке админа):\n"
                        "/dgkey 1 КЛЮЧ — сохранить слот 1–6 (сообщение удаляется)\n"
                        "/dgkey del 1 — удалить слот 1–6 из локального файла\n"
                        "/dgkey model aura-2-athena-en — сменить голос\n"
                        "/dgkey speed 0.95 — темп 0.7–1.5 или default\n"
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
                    await m.answer(f"Слот #{slot} сохранён и активирован (всего ключей: {total}, {bal_note}).{del_note}")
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
                    await m.answer(f"Модель Deepgram обновлена: {chosen}")
                elif sub=="speed" and len(parts)==2:
                    try:
                        chosen_speed=tts.set_runtime_speed(parts[1])
                    except ValueError as exc:
                        await m.answer(str(exc))
                        return
                    label="1.0 (обычная)" if chosen_speed is None else f"{chosen_speed:.2f}"
                    await m.answer(f"Темп Deepgram обновлён: {label}")
                else:
                    await m.answer("Формат: /dgkey 1 КЛЮЧ | /dgkey del 1 | /dgkey model ИМЯ | /dgkey speed 0.95 | /dgkey clear")
            elif cmd=="/feedback":
                parts=arg.split()
                if len(parts)==2 and parts[0]=="resolve" and parts[1].isdigit():
                    ok=db.update_feedback(int(parts[1]),"resolved")
                    await m.answer("Жалоба закрыта." if ok else "Жалоба не найдена.")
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
                            await m.answer(f"Заявка {u['id']}",reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                                InlineKeyboardButton(text="Разрешить",callback_data=f"adm:allow:{u['id']}",style="success"),
                                InlineKeyboardButton(text="Отклонить",callback_data=f"adm:revoke:{u['id']}",style="danger")]]))
                if not lines:
                    await m.answer("Список пуст.")
            elif cmd in ("/user","/history"):
                if not arg.isdigit() or int(arg)<=0:
                    await m.answer("Укажите числовой Telegram ID.")
                    return
                u=db.user(int(arg))
                if cmd=="/history":
                    await m.answer("История ID "+str(u["id"])+"\n"+(", ".join(db.seen(u["id"])[-100:])[:3400] or "Пока пусто."))
                else:
                    await m.answer(f"ID {u['id']}\nДоступ — {bool(u['allowed'])}\nРассылка — {bool(u['daily'])}\nЧасовой пояс — {u['timezone']}\nВремя — {u['send_time']}\nУровень — {effective_level(u)}\nУровни — {u['levels'] or 'не выбраны'}\nТемы — {u['topics']}\nВ словаре — {db.vocab_count(u['id'])}\nИстория — {len(db.seen(u['id']))} слов")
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
                await m.answer("Доступ обновлён.")
                if cmd not in ("/pause","/resume"):
                  with suppress(TelegramAPIError):
                    await m.bot.send_message(target,"Доступ разрешён. Отправьте /start." if cmd=="/allow" else "Доступ отозван.")
            return
        if not access(uid):
            await m.answer("Доступ закрыт. Отправьте /start.")
            return
        if cmd=="/help":
            await m.answer(HELP)
        elif cmd=="/vocab":
            content,markup=vocab_view(uid,0)
            await m.answer(content,parse_mode="HTML",reply_markup=markup)
        elif cmd=="/progress":
            rich,fb_html,markup=progress_home_view(db,uid,user_today(db.user(uid)))
            await send_rich(m,rich,fb_html,reply_markup=markup)
        elif cmd=="/check":
            if not arg:
                await m.answer("Пример: <code>/check She don't like stuffv rooms.</code>",parse_mode="HTML")
            elif not lexicon:
                await m.answer("Проверка текста сейчас недоступна.")
            else:
                issues=await lexicon.check_text(arg)
                if not issues:
                    await m.answer("Замечаний не найдено (или лимит проверки временно занят).")
                else:
                    lines=["<b>Проверка текста · LanguageTool</b>"]
                    for item in issues:
                        repl=f" → <code>{escape(', '.join(item['replacements']))}</code>" if item["replacements"] else ""
                        lines.append(f"• {escape(item['message'])}{repl}")
                    await m.answer("\n".join(lines),parse_mode="HTML")
        elif cmd in ("/settings","/levels"):
            await settings(m,uid)
        elif cmd=="/stats":
            await m.answer("Статистика доступна только администратору.")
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
                    if arg not in ("full","short","none"):
                        raise ValueError()
                    field,val="translation",arg
                elif cmd=="/count":
                    if not arg.isdigit() or not 1<=int(arg)<=5:
                        raise ValueError()
                    field,val="word_count",int(arg)
                else:
                    if arg not in ("on","off"):
                        raise ValueError()
                    field,val="daily",int(arg=="on")
                db.update(uid,**{field:val,**extra})
                await settings(m,uid)
            except (ValueError,ZoneInfoNotFoundError):
                await m.answer("Не удалось сохранить. Примеры формата есть в /help.")
        elif value.startswith("/"):
            await m.answer("Неизвестная команда. Отправьте /help.")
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
    lexicon=Lexicon(db)
    store_path=None if config.db==":memory:" else Path(config.db).resolve().parent/"deepgram_keys.json"
    tts=DeepgramTTS(config,db,store_path=store_path)
    bot=Bot(config.token)
    commands=[
        BotCommand(command="start",description="Начать и выбрать уровни"),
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
        BotCommand(command="help",description="Все возможности бота"),
        BotCommand(command="id",description="Узнать свой Telegram ID"),
    ]
    try:
        await register_telegram(bot.set_my_commands,commands)
        await register_telegram(bot.set_chat_menu_button,menu_button=MenuButtonCommands())
        for admin in config.admins:
            with suppress(TelegramAPIError):
                await register_telegram(bot.set_my_commands,commands+[
                BotCommand(command="admin",description="Админ-панель"),
                BotCommand(command="dgkey",description="Ключи и голос Deepgram"),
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
        await tts.aclose()
        db.conn.close()
        instance.close()
        raise
    task=None
    backup_task=None
    backup_dir=os.environ.get("BACKUP_DIR")
    try:
        dp=build_dispatcher(db,model,config,lexicon=lexicon,tts=tts)
        task=asyncio.create_task(run_scheduler(bot,db,model,lexicon=lexicon,tts=tts))
        backup_task=asyncio.create_task(run_backups(db.conn,backup_dir)) if backup_dir else None
        await dp.start_polling(bot,handle_as_tasks=True,tasks_shutdown_timeout=15)
    finally:
        if task:
            task.cancel()
        if backup_task:
            backup_task.cancel()
        if task:
            with suppress(asyncio.CancelledError):
                await task
        if backup_task:
            with suppress(asyncio.CancelledError):
                await backup_task
        await bot.session.close()
        await model.client.aclose()
        await lexicon.aclose()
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

