"""Structured bot copy and interactive /help center with role-aware sections."""

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

BOT_SHORT_DESCRIPTION = (
    "Английские синонимы по уровням CEFR, примеры, озвучка, "
    "тренировка произношения и личный словарь."
)

BOT_DESCRIPTION = (
    "Помогаю подбирать точные английские синонимы с нюансами и живыми примерами.\n\n"
    "✨ Что внутри:\n"
    "• 📚 Карточки по выбранным уровням (A1–C2)\n"
    "• 🔊 Озвучка слов и фраз (0.8× и 1.0×)\n"
    "• 🎤 Тренировка произношения с оценкой 0–100\n"
    "• 📖 Личный словарь, квизы, прогресс и /check\n\n"
    "🔒 Доступ закрытый. Нажмите «Начать», чтобы отправить заявку."
)

APPROVED_WELCOME = (
    "🎉 <b>Доступ открыт!</b>\n\n"
    "Добро пожаловать! Выберите один или несколько уровней ниже "
    "(например, B1 и B2), а затем просто пришлите любое русское или английское слово.\n\n"
    "🚀 <b>Быстрый старт:</b>\n"
    "• 📝 <code>слово</code> — карточка синонимов с примерами\n"
    "• 🔊 <code>/say фраза</code> — озвучить слово или предложение\n"
    "• 🎤 <code>/practice фраза</code> — проверить произношение (0–100)\n"
    "• 📚 <code>/define слово</code> — словарь и тезаурус\n"
    "• 📖 <code>/vocab</code> — личный словарь\n"
    "• 📊 <code>/progress</code> — прогресс, квизы и достижения\n"
    "• ✍️ <code>/check фраза</code> — проверка английского текста\n"
    "• ❓ <code>/help</code> — интерактивная справка"
)

ACCESS_CLOSED_TEXT = (
    "🔒 <b>Закрытый доступ</b>\n\n"
    "Бот работает по заявкам. Нажмите кнопку ниже — запрос сразу уйдёт "
    "администратору, а когда доступ откроют, сюда придёт уведомление.\n\n"
    "🆔 Ваш Telegram ID: <code>{uid}</code>"
)

HELP = (
    "📚 <b>Справка</b>\n\n"
    "Пришлите русское или английское слово — бот подберёт точные синонимы, "
    "покажет контекст, примеры и уровни CEFR.\n"
    "ℹ️ Пояснения и уровни создаются моделью и частично сверяются с CEFR-J, "
    "возможны неточности. Учебные запросы обрабатываются Google Gemini.\n\n"
    "🔊 <code>/say фраза</code> — озвучить слово или предложение\n"
    "🎤 <code>/practice фраза</code> — тренировка произношения (0–100)\n"
    "📚 <code>/define слово</code> — словарь и тезаурус\n"
    "📖 <code>/vocab</code> — мой словарь\n"
    "📊 <code>/progress</code> — прогресс, достижения и тренировки\n"
    "✍️ <code>/check фраза</code> — проверка английского текста\n"
    "⚙️ <code>/settings</code> · <code>/levels</code> — настройки и уровни\n"
    "🕒 <code>/timezone Asia/Tashkent</code> · <code>/time 09:00</code>\n"
    "🎯 <code>/level B1</code> · <code>/topics работа</code> · <code>/count 3</code>\n"
    "🌐 <code>/translation full|short|none</code> · <code>/daily on|off</code>\n"
    "🆔 <code>/id</code> — ваш Telegram ID\n"
    "❓ <code>/help</code> — эта справка"
)

_SECTIONS = {
    "words": (
        "📚 <b>Слова, карточки и словари</b>\n\n"
        "• Просто напишите слово на русском или английском — например, <code>цель</code> или <code>hot</code>.\n"
        "• Для многозначных слов бот сразу покажет основные значения.\n"
        "• Под карточкой доступны:\n"
        "  🎯 <b>Проверить себя</b> — мини-квиз по примеру из карточки\n"
        "  🔊 <b>Аудио</b> и 🎤 <b>Произнести</b> — прослушать и повторить\n"
        "  📚 <b>Примеры</b> — живые EN–RU фразы из Tatoeba\n"
        "  ⭐ <b>В словарь</b> — сохранить слово в <code>/vocab</code>\n"
        "  👎 <b>Ошибка</b> — перепроверить карточку и сообщить админу\n\n"
        "• <code>/define слово</code> — определения, IPA, частотность, синонимы и антонимы.\n"
        "• <code>/vocab</code> — просмотр и удаление сохранённых слов."
    ),
    "audio": (
        "🔊 <b>Озвучка и произношение</b>\n\n"
        "• <code>/say фраза</code> — озвучивает любое английское слово или предложение.\n"
        "• По умолчанию используется спокойный темп <b>0.80×</b>, переключение на <b>1.0×</b> — одной кнопкой.\n"
        "• <code>/practice слово или фраза</code> — тренировка произношения:\n"
        "  1) прослушайте эталон;\n"
        "  2) отправьте голосовое сообщение (<b>1–20 сек</b>, до 2 МБ);\n"
        "  3) получите оценку <b>0–100</b>, разбор по словам (✓ / ~ / ✗), темп и советы.\n"
        "• Голосовое сообщение без <code>/practice</code> тоже распознаётся с кнопками эталона и повтора.\n\n"
        "<i>🔒 Аудио обрабатывается в памяти и не сохраняется на диск. "
        "Оценка основана на Deepgram Nova-3 STT (разборчивость и совпадение слов, не фонемный экзамен).</i>"
    ),
    "tools": (
        "✍️ <b>Проверка текста и прогресс</b>\n\n"
        "• <code>/check предложение</code> — проверка английской орфографии и грамматики через LanguageTool (лимит до 10 проверок/мин на весь бот).\n"
        "• <code>/progress</code> — ваш учебный центр:\n"
        "  🔥 серия дней подряд и недельная полоса;\n"
        "  ⭐ опыт (XP), ранг и достижения;\n"
        "  ⚡ <b>Блиц-квиз</b> по сохранённым словам;\n"
        "  🃏 <b>Карточка</b> со спойлером для повторения;\n"
        "  🎤 средний балл произношения (после первой попытки)."
    ),
    "settings": (
        "⚙️ <b>Настройки и ежедневная рассылка</b>\n\n"
        "• <code>/levels</code> или <code>/settings</code> — интерактивный выбор уровней A1–C2, пояса и рассылки.\n"
        "• <code>/level B1</code> — один уровень (<code>A1–C2</code>) или <code>mixed</code>.\n"
        "• <code>/timezone Asia/Tashkent</code> — ваш часовой пояс (нужен для рассылки).\n"
        "• <code>/time 09:00</code> — время ежедневных карточек (формат <code>ЧЧ:ММ</code>).\n"
        "• <code>/count 3</code> — от 1 до 5 слов в день.\n"
        "• <code>/topics работа, путешествия</code> — темы для подбора слов.\n"
        "• <code>/translation full</code> — режим перевода: <code>full</code> / <code>short</code> / <code>none</code>.\n"
        "• <code>/daily on</code> / <code>/daily off</code> — включить или поставить рассылку на паузу.\n"
        "• <code>/id</code> — показать ваш Telegram ID."
    ),
    "admin": (
        "🛠 <b>Команды администратора</b>\n\n"
        "• <code>/admin</code> — главная панель управления и диагностики.\n"
        "• <code>/stats</code> — подробная статистика и метрики API.\n"
        "• <code>/health</code> — быстрая проверка Gemini.\n"
        "• <code>/dgkey</code> — ключи, бюджеты, голос и темп Deepgram.\n"
        "• <code>/mwkey</code> — ключи Merriam-Webster (Dictionary / Thesaurus).\n"
        "• <code>/requests</code> · <code>/users</code> · <code>/user ID</code> · <code>/history ID</code>\n"
        "• <code>/allow ID</code> · <code>/revoke ID</code> · <code>/pause ID</code> · <code>/resume ID</code>\n"
        "• <code>/feedback</code> · <code>/feedback resolve ID</code>\n"
        "• <code>/broadcast текст</code> — объявление всем активным пользователям."
    ),
}


def _help_nav_markup(active: str, is_admin: bool) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=("• " if active == "words" else "") + "📚 Слова и карточки",
                callback_data="help:words",
                style="success" if active == "words" else "primary",
            ),
            InlineKeyboardButton(
                text=("• " if active == "audio" else "") + "🔊 Озвучка и речь",
                callback_data="help:audio",
                style="success" if active == "audio" else "primary",
            ),
        ],
        [
            InlineKeyboardButton(
                text=("• " if active == "tools" else "") + "✍️ Текст и прогресс",
                callback_data="help:tools",
                style="success" if active == "tools" else "primary",
            ),
            InlineKeyboardButton(
                text=("• " if active == "settings" else "") + "⚙️ Настройки",
                callback_data="help:settings",
                style="success" if active == "settings" else "primary",
            ),
        ],
    ]
    bottom = []
    if is_admin:
        bottom.append(
            InlineKeyboardButton(
                text=("• " if active == "admin" else "") + "🛠 Админ",
                callback_data="help:admin",
                style="success" if active == "admin" else "primary",
            )
        )
    if active != "home":
        bottom.append(InlineKeyboardButton(text="↩ Обзор", callback_data="help:home"))
    else:
        bottom.append(InlineKeyboardButton(text="📊 Прогресс", callback_data="prog:home"))
        bottom.append(InlineKeyboardButton(text="📖 Словарь", callback_data="vcpage:0"))
    rows.append(bottom)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def help_home_view(*, is_admin: bool = False) -> tuple[str, InlineKeyboardMarkup]:
    text = (
        "🧭 <b>Справка и возможности бота</b>\n\n"
        "Пришлите русское или английское слово — я подберу точные синонимы "
        "с пояснениями, примерами и уровнем CEFR.\n\n"
        "<b>Главное в двух словах:</b>\n"
        "• 📚 <code>слово</code> — карточка синонимов и мини-квиз\n"
        "• 🔊 <code>/say фраза</code> — озвучка (0.8× / 1.0×)\n"
        "• 🎤 <code>/practice фраза</code> — оценка произношения 0–100\n"
        "• 📖 <code>/vocab</code> · 📊 <code>/progress</code> · ✍️ <code>/check</code>\n"
        "• 📚 <code>/define слово</code> · ⚙️ <code>/settings</code> · 🆔 <code>/id</code>\n\n"
        "<i>ℹ️ Уровни частично сверяются с CEFR-J/Octanove. "
        "Учебные запросы обрабатываются Google Gemini — возможны неточности.</i>\n\n"
        "Выберите раздел ниже 👇"
    )
    return text, _help_nav_markup("home", is_admin)


def help_section_view(section: str, *, is_admin: bool = False) -> tuple[str, InlineKeyboardMarkup]:
    if section == "admin" and not is_admin:
        return help_home_view(is_admin=False)
    body = _SECTIONS.get(section)
    if not body:
        return help_home_view(is_admin=is_admin)
    return body, _help_nav_markup(section, is_admin)
