import asyncio
import logging
import os
import re
import time
import random
import secrets
from contextlib import suppress
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.types import BotCommand, BotCommandScopeChat, MenuButtonCommands
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramRetryAfter
from .config import load_config
from .lock import InstanceLock
from .db import DB
from .llm import Gemini, ModelError
from .schema import Card, Collection, Clarification
from .render import render_result
from .scheduler import run_scheduler
from .backup import run_backups

HELP="""📚 Пришлите русское или английское слово.
Пояснения и уровни созданы моделью, возможны ошибки.
Слова и ваши учебные настройки обрабатываются Gemini от Google.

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
    quizzes={}
    def access(uid):
        return db.user(uid)["allowed"]==1
    def settings_text(u):
        levels=", ".join(selected_levels(u)) or "не выбраны"
        return (f"⚙️ Рассылка {'включена' if u['daily'] else 'выключена'}\n"
            f"Часовой пояс — {u['timezone'] or 'укажите через /timezone или кнопкой'}\n"
            f"Время — {u['send_time']} · слов — {u['word_count']}\n"
            f"Выбранные уровни — {levels}\nТемы — {u['topics']}\nПеревод — {u['translation']}\n"
            "Нажмите несколько уровней. Бот покажет только их. Без часового пояса рассылка не начнётся.")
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
                active=selected_levels(db.user(uid))
                quiz_markup=None
                card=result.cards[0] if isinstance(result,Collection) else result
                choices=[w for w in card.words if w.cefr in active]
                if len(choices)>=2:
                    answer=choices[1]
                    answer_pattern=r"(?<![A-Za-z])"+re.escape(answer.en)+r"(?![A-Za-z])"
                    if re.search(answer_pattern,answer.example.en,flags=re.IGNORECASE):
                        token=secrets.token_hex(4)
                        for expired,stored in list(quizzes.items()):
                            if time.monotonic()>stored[3]:
                                quizzes.pop(expired,None)
                        options=[choices[0].en,choices[1].en]
                        random.shuffle(options)
                        question=re.sub(answer_pattern,"_____",answer.example.en,count=1,flags=re.IGNORECASE)
                        quizzes[token]=(uid,choices[1].en,answer.context,time.monotonic()+1800,options,question)
                        quiz_markup=InlineKeyboardMarkup(inline_keyboard=[[
                            InlineKeyboardButton(text="🎯 Проверить себя",callback_data=f"quiz:{token}",style="primary")]])
                for text in render_result(result,db.user(uid)["translation"],active):
                    if not access(uid):
                        return
                    await message.answer(text,parse_mode="HTML",reply_markup=quiz_markup)
                db.remember(uid,word)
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
        await q.answer()
        if not q.message or q.message.chat.type!="private":
            return
        uid=q.from_user.id
        data=q.data or ""
        if data.startswith("adm:") and uid in config.admins:
            parts=data.split(":")
            if len(parts)==3 and parts[1] in ("allow","revoke") and parts[2].isdigit():
                target=int(parts[2])
                if target in config.admins and parts[1]=="revoke":
                    await q.message.answer("Администратора нельзя отозвать здесь.")
                    return
                db.update(target,allowed=int(parts[1]=="allow"),requested=0)
                await q.message.edit_text(f"Заявка {target} обработана.")
                with suppress(TelegramAPIError):
                    await q.bot.send_message(target,"Доступ разрешён. Отправьте /start." if parts[1]=="allow" else "Заявка отклонена.")
            return
        if data=="request":
            if db.request(uid):
                for admin in config.admins:
                    with suppress(TelegramAPIError):
                        await q.bot.send_message(admin,f"Запрос доступа от Telegram ID {uid}\n/allow {uid}")
                await q.message.answer("Заявка отправлена.")
            else:
                await q.message.answer("Заявка уже отправлена. Повторить можно через час.")
            return
        if not access(uid):
            await q.message.answer("Доступ закрыт.")
            return
        if data.startswith("quiz:"):
            token=data.split(":")[1]
            item=quizzes.get(token)
            if not item or item[0]!=uid or time.monotonic()>item[3]:
                await q.message.answer("Упражнение устарело. Запросите карточку ещё раз.")
                return
            await q.message.answer(f"🎯 Вспомните слово из карточки для этого примера\n{item[5]}",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text=word,callback_data=f"answer:{token}:{index}",style="primary")
                    for index,word in enumerate(item[4])]]))
            return
        if data.startswith("answer:"):
            parts=data.split(":")
            item=quizzes.get(parts[1]) if len(parts)==3 else None
            if not item or item[0]!=uid or time.monotonic()>item[3]:
                await q.message.answer("Упражнение устарело.")
                return
            quizzes.pop(parts[1],None)
            try:
                chosen=item[4][int(parts[2])]
            except (ValueError,IndexError):
                return
            await q.message.answer("✅ Верно! "+item[2] if chosen==item[1] else "В карточке здесь было "+item[1]+". "+item[2])
            return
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
            db.update(uid,levels=",".join(x for x in LEVELS if x in current))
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
        if cmd in ("/admin","/allow","/revoke","/users","/requests","/stats","/user","/pause","/resume","/history","/health"):
            if uid not in config.admins:
                await m.answer("Команда доступна только администратору.")
                return
            if cmd=="/admin":
                await m.answer("🛡️ Админ-панель\n/requests — заявки\n/users — все пользователи\n/stats — статистика\n/user ID — настройки пользователя\n/history ID — изученные слова\n/health — доступность модели\n/allow ID · /revoke ID — доступ\n/pause ID · /resume ID — рассылка")
            elif cmd=="/stats":
                users=db.users()
                studied=db.conn.execute("SELECT count(*) FROM history").fetchone()[0]
                sent=db.conn.execute("SELECT count(*) FROM deliveries WHERE status='sent'").fetchone()[0]
                await m.answer(f"👥 Пользователей — {len(users)}\n✅ Разрешено — {sum(u['allowed'] for u in users)}\n📚 Изучено слов — {studied}\n✉️ Отправлено подборок — {sent}")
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
                    await m.answer(f"ID {u['id']}\nДоступ — {bool(u['allowed'])}\nРассылка — {bool(u['daily'])}\nЧасовой пояс — {u['timezone']}\nВремя — {u['send_time']}\nУровни — {u['levels'] or 'не выбраны'}\nТемы — {u['topics']}\nИстория — {len(db.seen(u['id']))} слов")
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
        elif cmd in ("/settings","/levels"):
            await settings(m,uid)
        elif cmd=="/stats":
            await m.answer("Статистика доступна только администратору.")
        elif cmd in ("/timezone","/time","/level","/topics","/translation","/count","/daily"):
            try:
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
                db.update(uid,**{field:val})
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
        await dp.start_polling(bot,handle_as_tasks=True)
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

