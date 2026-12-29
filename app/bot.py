import asyncio
import logging
import os
import re
import time
import random
from contextlib import suppress
from html import escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, ReactionTypeEmoji
from aiogram.types import BotCommand, BotCommandScopeChat, MenuButtonCommands
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramRetryAfter
from .config import load_config
from .lock import InstanceLock
from .db import DB
from .llm import Gemini, ModelError, effective_level
from .schema import Card, Collection, Clarification
from .render import render_result, pack_messages, short
from .cards import current_streak, prepare_card_interaction, update_card_markup, user_today, vocab_markup
from .scheduler import run_scheduler
from .backup import run_backups

HELP="""📚 Пришлите русское или английское слово.
Пояснения и уровни созданы моделью, возможны ошибки.
Слова и ваши учебные настройки обрабатываются Gemini от Google.

/vocab — мой словарь (сохранённые слова)
/progress — мой прогресс и статистика квизов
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

def build_dispatcher(db,model,config):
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
            level=f"~{item['cefr']}" if item["cefr"] and item["cefr"]!="unknown" else "уровень не указан"
            tr=f" — {escape(short(item['translation'],50))}" if item["translation"] else ""
            sense=f" ({escape(short(item['sense'],65))})" if item["sense"] else ""
            lines.append(f"• <b>{escape(item['display_word'])}</b> · {level}{tr}{sense}")
        lines.append("\nНажмите ✕ ниже, чтобы убрать слово.")
        return ("\n".join(lines),vocab_markup(items,offset,total,VOCAB_PAGE_SIZE))
    def progress_text(uid):
        u=db.user(uid)
        studied=db.conn.execute("SELECT count(*) FROM history WHERE user_id=?",(uid,)).fetchone()[0]
        saved=db.vocab_count(uid)
        days=db.activity_days(uid)
        streak=current_streak(days,user_today(u))
        answered,correct=db.quiz_stats(uid)
        if answered>0:
            pct=round(correct*100/answered)
            quiz_line=f"🎯 Квизы: {correct} из {answered} верно ({pct}%)"
        else:
            quiz_line="🎯 Квизы: пока нет ответов"
        streak_line=f"🔥 Серия: {streak} дн. подряд" if streak else "🔥 Серия: 0 дн. (начнётся с первой карточки)"
        return (f"📈 <b>Ваш прогресс</b>\n"
                f"📚 Изучено слов: {studied}\n"
                f"⭐ В словаре: {saved}\n"
                f"{streak_line}\n"
                f"{quiz_line}")
    async def send_card(message,uid,word,result,*,reported=False,prefix=None):
        u=db.user(uid)
        active=selected_levels(u)
        messages=render_result(result,u["translation"],active)
        if prefix:
            messages=pack_messages([prefix+"\n\n"+messages[0]]+messages[1:])
        markup=prepare_card_interaction(db,uid,word,result,active,reported=reported)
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
            result=await model.card(word,db.user(uid),sense)
            if not access(uid):
                return
            if isinstance(result,Clarification):
                cards=[]
                for sense_label in result.options[:5]:
                    try:
                        item=await model.card(word,db.user(uid),sense_label)
                    except ModelError:
                        continue
                    if isinstance(item,Card):
                        cards.append(item)
                if not cards:
                    raise ModelError("Не удалось собрать значения слова. Попробуйте позже.")
                result=Collection(type="collection",source=word,cards=cards) if len(cards)>1 else cards[0]
            if isinstance(result,(Card,Collection)):
                if await send_card(message,uid,word,result):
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
        if data.startswith("adm:") and uid in config.admins:
            await safe_answer(q)
            parts=data.split(":")
            if len(parts)==3 and parts[1] in ("allow","revoke") and parts[2].isdigit():
                target=int(parts[2])
                if target in config.admins and parts[1]=="revoke":
                    await q.message.answer("Администратора нельзя отозвать здесь.")
                    return
                db.update(target,allowed=int(parts[1]=="allow"),requested=0)
                with suppress(TelegramAPIError):
                    await q.message.edit_text(f"Заявка {target} обработана.")
                with suppress(TelegramAPIError):
                    await q.bot.send_message(target,"Доступ разрешён. Отправьте /start." if parts[1]=="allow" else "Заявка отклонена.")
            return
        if data.startswith("admfb:") and uid in config.admins:
            fid_str=data.split(":",1)[1]
            if fid_str.isdigit() and db.update_feedback(int(fid_str),"resolved"):
                await safe_answer(q,"Отчёт закрыт.")
                with suppress(TelegramAPIError):
                    await q.message.edit_text(f"Жалоба #{fid_str} отмечена как закрытая.")
            else:
                await safe_answer(q,"Отчёт не найден.")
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
        if cmd in ("/admin","/allow","/revoke","/users","/requests","/stats","/user","/pause","/resume","/history","/health","/feedback"):
            if uid not in config.admins:
                await m.answer("Команда доступна только администратору.")
                return
            if cmd=="/admin":
                await m.answer("🛡️ Админ-панель\n/requests — заявки\n/users — все пользователи\n/stats — статистика\n/feedback — жалобы на карточки\n/user ID — настройки пользователя\n/history ID — изученные слова\n/health — доступность модели\n/allow ID · /revoke ID — доступ\n/pause ID · /resume ID — рассылка")
            elif cmd=="/stats":
                users=db.users()
                studied=db.conn.execute("SELECT count(*) FROM history").fetchone()[0]
                saved=db.conn.execute("SELECT count(*) FROM vocab").fetchone()[0]
                sent=db.conn.execute("SELECT count(*) FROM deliveries WHERE status='sent'").fetchone()[0]
                fb_total,fb_open=db.feedback_counts()
                await m.answer(f"👥 Пользователей — {len(users)}\n✅ Разрешено — {sum(u['allowed'] for u in users)}\n📚 Изучено слов — {studied}\n⭐ В словарях — {saved}\n✉️ Отправлено подборок — {sent}\n🚨 Жалоб открыто — {fb_open} (всего {fb_total})")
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
            await m.answer(progress_text(uid),parse_mode="HTML")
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
    bot=Bot(config.token)
    commands=[
        BotCommand(command="start",description="Начать и выбрать уровни"),
        BotCommand(command="vocab",description="Мой словарь"),
        BotCommand(command="progress",description="Мой прогресс и серия дней"),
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
        db.conn.close()
        instance.close()
        raise
    task=None
    backup_task=None
    backup_dir=os.environ.get("BACKUP_DIR")
    try:
        dp=build_dispatcher(db,model,config)
        task=asyncio.create_task(run_scheduler(bot,db,model))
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

