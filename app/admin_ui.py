"""Inline admin panel view builders (zero secrets exposed)."""

from html import escape
from aiogram.types import CopyTextButton, DisabledButton, InlineKeyboardButton, InlineKeyboardMarkup
from .llm import effective_level
from .render import short


def _key_summary_lines(model):
    key_status = getattr(model, "key_status", None)
    if not callable(key_status):
        return ["Слоты ключей: недоступно"]
    items = key_status()
    if not items:
        return ["Слоты ключей: не настроены"]
    lines = []
    for item in items:
        state = "активен" if item["active"] else "готов"
        if item["cooldown_s"] > 0:
            state = f"пауза {item['cooldown_s']}с"
        lines.append(f"• Слот #{item['slot']}: {state}")
    return lines


def admin_home_view(db, model, config):
    total_users = db.user_count()
    allowed = db.conn.execute("SELECT count(*) FROM users WHERE allowed=1").fetchone()[0]
    pending = db.pending_request_count()
    fb_total, fb_open = db.feedback_counts()
    stats = getattr(model, "stats", {}) or {}
    key_status = model.key_status() if callable(getattr(model, "key_status", None)) else []
    ready_keys = sum(1 for k in key_status if k["cooldown_s"] == 0)
    text = (
        "🛡️ <b>Админ-панель</b>\n"
        f"👥 Пользователей: <b>{total_users}</b> (разрешено {allowed})\n"
        f"📝 Заявок: <b>{pending}</b> · 🚨 Ошибок открыто: <b>{fb_open}</b> (всего {fb_total})\n"
        f"🤖 Модель: <code>{escape(config.model)}</code>\n"
        f"🔑 Ключи готовы: <b>{ready_keys}/{len(key_status) or 1}</b>\n"
        f"⚡ Запросов: {stats.get('requests', 0)} · Кэш: {stats.get('cache_hits', 0)} · "
        f"503: {stats.get('errors_503', 0)} · Резерв: {stats.get('failovers_model', 0)}"
    )
    req_style = "success" if pending > 0 else "primary"
    fb_style = "danger" if fb_open > 0 else "primary"
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📊 Статистика", callback_data="adm:stats", style="primary"),
                InlineKeyboardButton(text="🩺 Gemini", callback_data="adm:health", style="primary"),
            ],
            [
                InlineKeyboardButton(text=f"📝 Заявки ({pending})", callback_data="adm:reqs", style=req_style),
                InlineKeyboardButton(text=f"🚨 Ошибки ({fb_open})", callback_data="adm:fb", style=fb_style),
            ],
            [
                InlineKeyboardButton(text="👥 Пользователи", callback_data="adm:users:0", style="primary"),
                InlineKeyboardButton(text="🔄 Обновить", callback_data="adm:home"),
            ],
        ]
    )
    return text, markup


def admin_stats_view(db, model, config):
    users = db.users()
    studied = db.conn.execute("SELECT count(*) FROM history").fetchone()[0]
    saved = db.conn.execute("SELECT count(*) FROM vocab").fetchone()[0]
    sent = db.conn.execute("SELECT count(*) FROM deliveries WHERE status='sent'").fetchone()[0]
    cached = db.conn.execute("SELECT count(*) FROM card_cache").fetchone()[0]
    fb_total, fb_open = db.feedback_counts()
    stats = getattr(model, "stats", {}) or {}
    key_lines = "\n".join(_key_summary_lines(model))
    last_err = escape(short(stats.get("last_error", "") or "нет", 80))
    last_model = escape(short(stats.get("last_model", "") or config.model, 60))
    text = (
        "📊 <b>Статистика и диагностика</b>\n"
        f"👥 Пользователей: {len(users)} (разрешено {sum(u['allowed'] for u in users)})\n"
        f"📚 Изучено слов: {studied} · ⭐ В словарях: {saved}\n"
        f"✉️ Рассылок отправлено: {sent} · 🗃 В кэше: {cached}\n"
        f"🚨 Жалоб открыто: {fb_open} (всего {fb_total})\n\n"
        "<b>Gemini (за время запуска)</b>\n"
        f"Последняя модель: <code>{last_model}</code>\n"
        f"Запросов: {stats.get('requests', 0)} · Кэш-хитов: {stats.get('cache_hits', 0)}\n"
        f"Повторы 5xx/сеть: {stats.get('retries_5xx', 0)} · HTTP 503: {stats.get('errors_503', 0)}\n"
        f"HTTP 429: {stats.get('errors_429', 0)} · 401/403: {stats.get('errors_auth', 0)}\n"
        f"Переключений ключа: {stats.get('failovers_key', 0)} · модели: {stats.get('failovers_model', 0)}\n"
        f"Последняя ошибка: {last_err}\n\n"
        f"<blockquote expandable>{key_lines}</blockquote>"
    )
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔄 Обновить", callback_data="adm:stats", style="primary"),
                InlineKeyboardButton(text="← Панель", callback_data="adm:home"),
            ]
        ]
    )
    return text, markup


def admin_requests_view(db):
    items = db.pending_requests(limit=5)
    total = db.pending_request_count()
    rows = []
    if not items:
        text = "📝 <b>Заявки на доступ</b>\nНовых заявок нет."
        rows.append([InlineKeyboardButton(text="✓ Новых заявок нет", disabled=DisabledButton())])
    else:
        lines = [f"📝 <b>Заявки на доступ</b> (показано {len(items)} из {total})"]
        for u in items:
            lines.append(f"• ID <code>{u['id']}</code>")
            rows.append(
                [
                    InlineKeyboardButton(text=f"✅ {u['id']}", callback_data=f"adm:allow:{u['id']}", style="success"),
                    InlineKeyboardButton(text=f"❌ {u['id']}", callback_data=f"adm:revoke:{u['id']}", style="danger"),
                ]
            )
        text = "\n".join(lines)
    rows.append(
        [
            InlineKeyboardButton(text="🔄 Обновить", callback_data="adm:reqs", style="primary"),
            InlineKeyboardButton(text="← Панель", callback_data="adm:home"),
        ]
    )
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def admin_users_view(db, offset=0, page_size=6):
    total = db.user_count()
    if total == 0:
        return "👥 <b>Пользователи</b>\nПока пусто.", InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="← Панель", callback_data="adm:home")]]
        )
    offset = max(0, min(offset, ((total - 1) // page_size) * page_size))
    items = db.users_page(limit=page_size, offset=offset)
    lines = [f"👥 <b>Пользователи</b> ({offset + 1}–{offset + len(items)} из {total})"]
    rows = []
    for u in items:
        seen_count = len(db.seen(u["id"]))
        badge = "✅" if u["allowed"] else "🔒"
        daily = "🔔" if u["daily"] else "🔕"
        lines.append(f"{badge} <code>{u['id']}</code> · {daily} · 📚{seen_count} · {escape(effective_level(u))}")
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{badge} {u['id']} · 📚{seen_count}",
                    callback_data=f"adm:u:{u['id']}:{offset}",
                )
            ]
        )
    nav = []
    if offset > 0:
        nav.append(InlineKeyboardButton(text="← Назад", callback_data=f"adm:users:{max(0, offset - page_size)}", style="primary"))
    if offset + page_size < total:
        nav.append(InlineKeyboardButton(text="Вперёд →", callback_data=f"adm:users:{offset + page_size}", style="primary"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="← Панель", callback_data="adm:home")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def admin_user_detail_view(db, config, target_id, back_offset=0):
    u = db.user(target_id)
    seen = db.seen(target_id)
    saved = db.vocab_count(target_id)
    answered, correct = db.quiz_stats(target_id)
    text = (
        f"👤 <b>Пользователь</b> <code>{u['id']}</code>\n"
        f"Доступ: {'✅ разрешён' if u['allowed'] else '🔒 закрыт'}\n"
        f"Рассылка: {'🔔 включена' if u['daily'] else '🔕 на паузе'}\n"
        f"Пояс: {escape(u['timezone'] or 'не задан')} · Время: {escape(u['send_time'])}\n"
        f"Уровень: {escape(effective_level(u))} ({escape(u['levels'] or 'не выбраны')})\n"
        f"Темы: {escape(short(u['topics'], 120))}\n"
        f"Изучено: {len(seen)} · В словаре: {saved} · Квизы: {correct}/{answered}"
    )
    rows = []
    if target_id in config.admins:
        rows.append([InlineKeyboardButton(text="🛡 Администратор", disabled=DisabledButton())])
    else:
        rows.append(
            [
                InlineKeyboardButton(
                    text="🔒 Отозвать" if u["allowed"] else "✅ Разрешить",
                    callback_data=f"adm:uact:{'revoke' if u['allowed'] else 'allow'}:{target_id}:{back_offset}",
                    style="danger" if u["allowed"] else "success",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="🔕 Пауза" if u["daily"] else "🔔 Возобновить",
                callback_data=f"adm:uact:{'pause' if u['daily'] else 'resume'}:{target_id}:{back_offset}",
                style="primary",
            ),
            InlineKeyboardButton(
                text="📜 История",
                callback_data=f"adm:hist:{target_id}:{back_offset}",
            ),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(text="📋 Копировать ID", copy_text=CopyTextButton(text=str(target_id))),
            InlineKeyboardButton(text="← К списку", callback_data=f"adm:users:{back_offset}"),
        ]
    )
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def admin_feedback_view(db):
    items = db.list_feedback(limit=5, only_open=True)
    _, fb_open = db.feedback_counts()
    rows = []
    if not items:
        text = "🚨 <b>Ошибки в карточках</b>\nОткрытых жалоб нет."
        rows.append([InlineKeyboardButton(text="✓ Открытых жалоб нет", disabled=DisabledButton())])
    else:
        lines = [f"🚨 <b>Открытые жалобы</b> (показано {len(items)} из {fb_open})"]
        for item in items:
            note = f" · авто: {escape(short(item['repair_note'], 60))}" if item["repair_note"] else ""
            lines.append(
                f"• <b>#{item['id']}</b> [{escape(item['status'])}] · <code>{escape(short(item['word'], 40))}</code>"
                f" — {escape(short(item['sense'], 60))}{note}\n  <i>{escape(short(item['snippet'], 120))}</i>"
            )
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"✅ Закрыть #{item['id']}",
                        callback_data=f"admfb:{item['id']}:panel",
                        style="success",
                    )
                ]
            )
        text = "\n".join(lines)
    rows.append(
        [
            InlineKeyboardButton(text="🔄 Обновить", callback_data="adm:fb", style="primary"),
            InlineKeyboardButton(text="← Панель", callback_data="adm:home"),
        ]
    )
    return text, InlineKeyboardMarkup(inline_keyboard=rows)
