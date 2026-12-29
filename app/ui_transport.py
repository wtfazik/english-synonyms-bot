"""Transport helper sending Bot API 10.x RichMessage with automatic HTML fallback."""

from contextlib import suppress
from aiogram.exceptions import TelegramAPIError


async def send_rich(message, rich_message, fallback_html, reply_markup=None):
    try:
        return await message.bot.send_rich_message(
            chat_id=message.chat.id,
            rich_message=rich_message,
            reply_markup=reply_markup,
        )
    except TelegramAPIError:
        return await message.answer(
            fallback_html,
            parse_mode="HTML",
            reply_markup=reply_markup,
        )


async def edit_rich(message, rich_message, fallback_html, reply_markup=None):
    try:
        return await message.bot.edit_message_text(
            chat_id=message.chat.id,
            message_id=message.message_id,
            rich_message=rich_message,
            reply_markup=reply_markup,
        )
    except TelegramAPIError as exc:
        if "message is not modified" in str(exc).casefold():
            return None
        with suppress(TelegramAPIError):
            return await message.edit_text(
                fallback_html,
                parse_mode="HTML",
                reply_markup=reply_markup,
            )
        return None
