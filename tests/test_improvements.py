import json
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import AnswerCallbackQuery
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from app.bot import build_dispatcher
from app.cards import current_streak
from app.config import Config
from app.db import DB
from app.llm import ModelError, effective_level
from app.render import pack_messages, render_result
from app.scheduler import deliver
from app.schema import parse_result

DATA = {
    "type": "card",
    "source": "цель",
    "sense": "желаемый результат",
    "part_of_speech": "существительное",
    "words": [
        {
            "en": "goal",
            "translation": "цель",
            "cefr": "B1",
            "context": "желаемый результат",
            "example": {"en": "My goal is to learn.", "ru": "Моя цель — учиться."},
        }
    ],
    "tip": "Учитывайте контекст.",
    "warning": "Важное предупреждение.",
}
CFG = Config("123456:FAKE_TOKEN_FOR_TESTS", frozenset({1}), "", "", False, ":memory:", 0, 5)


class RecordingBot(Bot):
    def __init__(self):
        super().__init__(CFG.token)
        self.sent = []

    async def __call__(self, method, request_timeout=None):
        self.sent.append(method)
        name = type(method).__name__
        if name in ("SetMessageReaction", "AnswerCallbackQuery", "SendMessageDraft", "SendChatAction"):
            return True
        if name == "EditMessageReplyMarkup":
            return Message(
                message_id=getattr(method, "message_id", 100),
                date=datetime.now(timezone.utc),
                chat=Chat(id=getattr(method, "chat_id", 1), type="private"),
                text="card",
                reply_markup=getattr(method, "reply_markup", None),
            )
        text = getattr(method, "text", "") or ""
        rm = getattr(method, "rich_message", None)
        if not text and rm is not None:
            text = rm.model_dump_json()
        return Message(
            message_id=100 + len(self.sent),
            date=datetime.now(timezone.utc),
            chat=Chat(id=getattr(method, "chat_id", 1), type="private"),
            text=text,
        )


def make_four_word_card():
    data = json.loads(json.dumps(DATA))
    data["words"].extend([
        {
            "en": "aim",
            "translation": "намерение",
            "cefr": "B1",
            "context": "фокус на действии",
            "example": {"en": "Her aim is clear.", "ru": "Её намерение ясно."},
        },
        {
            "en": "target",
            "translation": "мишень",
            "cefr": "B2",
            "context": "конкретный ориентир",
            "example": {"en": "We hit the target.", "ru": "Мы достигли ориентира."},
        },
        {
            "en": "objective",
            "translation": "задача",
            "cefr": "C1",
            "context": "деловой контекст",
            "example": {"en": "The main objective matters.", "ru": "Главная задача важна."},
        },
        {
            "en": "aspiration",
            "translation": "стремление",
            "cefr": "C2",
            "context": "высокая мечта",
            "example": {"en": "A bold aspiration drives us.", "ru": "Смелое стремление движет нами."},
        },
    ])
    return data


class RenderAndLogicTests(unittest.TestCase):
    def test_unknown_cefr_is_visible_with_fallback_label(self):
        data = json.loads(json.dumps(DATA))
        data["words"].append({
            "en": "endgame",
            "translation": "итог",
            "cefr": "unknown",
            "context": "спорный уровень",
            "example": {"en": "That is the endgame.", "ru": "Это финал."},
        })
        output = render_result(parse_result(json.dumps(data)), "full", ("C1",))[0]
        self.assertIn("<b>endgame</b>", output)
        self.assertIn("уровень зависит от значения", output)
        self.assertNotIn("<b>goal</b>", output)

    def test_renders_all_five_words(self):
        output = render_result(parse_result(json.dumps(make_four_word_card())), "full", ("B1", "B2", "C1", "C2"))[0]
        for word in ("goal", "aim", "target", "objective", "aspiration"):
            self.assertIn(f"<b>{word}</b>", output)

    def test_example_uses_word_boundary(self):
        data = json.loads(json.dumps(DATA))
        data["words"][0]["en"] = "art"
        data["words"][0]["example"]["en"] = "The cart is here."
        output = render_result(parse_result(json.dumps(data)), "full", ("B1",))[0]
        self.assertNotIn("The cart is here.", output)

    def test_practice_uses_expandable_blockquote(self):
        data = json.loads(json.dumps(DATA))
        data["practice"] = [{"level": "B1", "en": "My goal is clear.", "ru": "Моя цель ясна."}]
        output = render_result(parse_result(json.dumps(data)), "full", ("B1",))[0]
        self.assertIn("<blockquote expandable>", output)
        self.assertIn("<b>B1</b>", output)

    def test_pack_messages_keeps_warning_without_dropping_tail(self):
        parts = ["A" * 1800, "B" * 1800, "C" * 1800, "⚠️ Важное предупреждение."]
        chunks = pack_messages(parts, limit=3900)
        self.assertEqual(len(chunks), 2)
        self.assertTrue(all(len(c) <= 3900 for c in chunks))
        self.assertIn("⚠️ Важное предупреждение.", chunks[-1])

    def test_effective_level_mapping(self):
        self.assertEqual(effective_level({"levels": "C1"}), "C1")
        self.assertEqual(effective_level({"levels": "B1,C1"}), "B1–C1")
        self.assertEqual(effective_level({"levels": "A1,A2,B1,B2,C1,C2"}), "mixed")
        self.assertEqual(effective_level({"levels": "", "level": "A2"}), "A2")

    def test_current_streak_handles_today_yesterday_and_gap(self):
        self.assertEqual(current_streak(["2026-12-29", "2026-12-28", "2026-12-27"], "2026-12-29"), 3)
        self.assertEqual(current_streak(["2026-12-28", "2026-12-27"], "2026-12-29"), 2)
        self.assertEqual(current_streak(["2026-12-26"], "2026-12-29"), 0)


class FeatureIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = DB(":memory:", [1])
        self.db.update(1, levels="A1,A2,B1,B2,C1,C2", allowed=1)
        self.bot = RecordingBot()
        self.model = AsyncMock()
        self.model.card.return_value = parse_result(json.dumps(make_four_word_card()))
        self.dp = build_dispatcher(self.db, self.model, CFG)

    async def asyncTearDown(self):
        self.db.conn.close()
        await self.bot.session.close()

    async def send(self, uid, text):
        update = Update(
            update_id=1,
            message=Message(
                message_id=1,
                date=datetime.now(timezone.utc),
                chat=Chat(id=uid, type="private"),
                from_user=User(id=uid, is_bot=False, first_name="Test"),
                text=text,
            ),
        )
        await self.dp.feed_update(self.bot, update)

    async def press(self, uid, data, reply_markup=None):
        message = Message(
            message_id=55,
            date=datetime.now(timezone.utc),
            chat=Chat(id=uid, type="private"),
            text="Card",
            reply_markup=reply_markup,
        )
        query = CallbackQuery(
            id="cb1",
            from_user=User(id=uid, is_bot=False, first_name="Test"),
            chat_instance="inst",
            message=message,
            data=data,
        )
        await self.dp.feed_update(self.bot, Update(update_id=2, callback_query=query))

    def last_card(self):
        cards = [m for m in self.bot.sent if type(m).__name__ == "SendMessage" and "Главное значение" in m.text]
        return cards[-1]

    def find_button(self, markup, substring):
        for row in markup.inline_keyboard:
            for button in row:
                if substring in button.text:
                    return button
        return None

    async def test_level_command_and_button_sync_level_field(self):
        await self.send(1, "/level C1")
        self.assertEqual(self.db.user(1)["levels"], "C1")
        self.assertEqual(self.db.user(1)["level"], "C1")
        await self.press(1, "lv:B1")
        self.assertEqual(self.db.user(1)["levels"], "B1,C1")
        self.assertEqual(self.db.user(1)["level"], "B1–C1")

    async def test_quiz_persists_across_dispatcher_restart_and_logs_stats(self):
        await self.send(1, "цель")
        quiz_btn = self.find_button(self.last_card().reply_markup, "Проверить себя")
        self.assertIsNotNone(quiz_btn)

        # Simulate container restart with a fresh Dispatcher bound to the same SQLite DB.
        self.dp = build_dispatcher(self.db, self.model, CFG)
        await self.press(1, quiz_btn.callback_data)
        questions = [m for m in self.bot.sent if type(m).__name__ == "SendMessage" and "Вспомните слово" in m.text]
        self.assertEqual(len(questions), 1)
        all_opts = [b for row in questions[0].reply_markup.inline_keyboard for b in row]
        self.assertEqual(len(all_opts), 4)

        await self.press(1, all_opts[0].callback_data)
        answered, _ = self.db.quiz_stats(1)
        self.assertEqual(answered, 1)

        await self.send(1, "/progress")
        progress_msg = [m for m in self.bot.sent if type(m).__name__ in ("SendMessage", "SendRichMessage") and "Прогресс" in (getattr(m, "text", "") or m.rich_message.model_dump_json())][-1]
        blob = getattr(progress_msg, "text", "") or progress_msg.rich_message.model_dump_json()
        self.assertIn("Квизы", blob)
        self.assertIn("1 дн.", blob)
        self.assertIn("XP", blob)

    async def test_daily_delivery_attaches_card_buttons_and_records_activity(self):
        self.db.update(1, timezone="UTC", send_time="00:00", word_count=1)
        self.model.candidates.return_value = ["цель"]
        day = datetime.now(timezone.utc).date().isoformat()
        await deliver(self.bot, self.db, self.model, self.db.user(1), day)
        card = self.last_card()
        self.assertIsNotNone(self.find_button(card.reply_markup, "Проверить себя"))
        self.assertIsNotNone(self.find_button(card.reply_markup, "В словарь"))
        self.assertIsNotNone(self.find_button(card.reply_markup, "Ошибка"))
        self.assertIn(day, self.db.activity_days(1))

    async def test_vocab_add_list_remove(self):
        await self.send(1, "цель")
        card = self.last_card()
        voc_btn = self.find_button(card.reply_markup, "В словарь")
        await self.press(1, voc_btn.callback_data, reply_markup=card.reply_markup)
        self.assertEqual(self.db.vocab_count(1), 1)
        edited = [m for m in self.bot.sent if type(m).__name__ == "EditMessageReplyMarkup"][-1]
        self.assertIsNotNone(self.find_button(edited.reply_markup, "В словаре"))

        await self.send(1, "/vocab")
        vocab_msg = [m for m in self.bot.sent if type(m).__name__ == "SendMessage" and "Мой словарь" in m.text][-1]
        self.assertIn("<b>goal</b>", vocab_msg.text)
        del_btn = self.find_button(vocab_msg.reply_markup, "✕ goal")
        await self.press(1, del_btn.callback_data, reply_markup=vocab_msg.reply_markup)
        self.assertEqual(self.db.vocab_count(1), 0)

    async def test_feedback_self_repairs_disables_button_and_notifies_admin(self):
        self.db.update(2, allowed=1, levels="B1,C1")
        await self.send(2, "цель")
        card = self.last_card()
        fb_btn = self.find_button(card.reply_markup, "Ошибка")
        self.model.card.reset_mock()
        repaired_data = json.loads(json.dumps(DATA))
        repaired_data["sense"] = "исправленный смысл"
        self.model.card.return_value = parse_result(json.dumps(repaired_data))

        await self.press(2, fb_btn.callback_data, reply_markup=card.reply_markup)
        await self.press(2, fb_btn.callback_data, reply_markup=card.reply_markup)  # Duplicate ignored

        self.model.card.assert_awaited_once()
        self.assertIn("correction", self.model.card.await_args.kwargs)
        edited = [m for m in self.bot.sent if type(m).__name__ == "EditMessageReplyMarkup"][-1]
        done_btn = self.find_button(edited.reply_markup, "Отправлено")
        self.assertIsNotNone(done_btn)
        self.assertIsNotNone(done_btn.disabled)

        repaired_msgs = [m for m in self.bot.sent if type(m).__name__ == "SendMessage" and "Повторная проверка" in m.text]
        self.assertEqual(len(repaired_msgs), 1)
        admin_alerts = [m for m in self.bot.sent if type(m).__name__ == "SendMessage" and m.chat_id == 1 and "Ошибка в карточке" in m.text]
        self.assertEqual(len(admin_alerts), 1)

        # Non-admin blocked, admin sees and resolves feedback.
        await self.send(2, "/feedback")
        self.assertTrue(any("только администратору" in getattr(m, "text", "") for m in self.bot.sent if getattr(m, "chat_id", None) == 2))
        await self.send(1, "/feedback")
        fb_msg = [m for m in self.bot.sent if type(m).__name__ == "SendMessage" and "[repaired]" in m.text][-1]
        close_btn = self.find_button(fb_msg.reply_markup, "Закрыть")
        await self.press(1, close_btn.callback_data, reply_markup=fb_msg.reply_markup)
        self.assertEqual(self.db.list_feedback()[0]["status"], "resolved")

    async def test_feedback_still_notifies_admin_when_repair_fails(self):
        self.db.update(2, allowed=1, levels="B1")
        await self.send(2, "цель")
        card = self.last_card()
        fb_btn = self.find_button(card.reply_markup, "Ошибка")
        self.model.card.side_effect = ModelError("Лимит Gemini")
        await self.press(2, fb_btn.callback_data, reply_markup=card.reply_markup)
        self.assertEqual(self.db.list_feedback()[0]["status"], "repair_failed")
        self.assertTrue(any(type(m).__name__ == "SendMessage" and m.chat_id == 1 and "Ошибка в карточке" in m.text for m in self.bot.sent))

    async def test_expired_callback_answer_error_does_not_crash(self):
        orig = self.bot.__call__

        async def flaky(method, request_timeout=None):
            if isinstance(method, AnswerCallbackQuery):
                raise TelegramBadRequest(method=method, message="query is too old")
            return await orig(method, request_timeout)

        self.bot.__call__ = flaky
        await self.press(1, "lv:B1")
        self.assertNotIn("B1", self.db.user(1)["levels"])

    async def test_card_cache_skips_second_model_call(self):
        self.model.stats = {"cache_hits": 0}
        await self.send(1, "цель")
        await self.send(1, "цель")
        self.model.card.assert_awaited_once()
        self.assertEqual(self.model.stats["cache_hits"], 1)

    async def test_admin_inline_panel_navigation_and_non_admin_guard(self):
        self.db.update(2, allowed=0, requested=100)
        self.db.add_feedback(2, "hot", "горячий", "hot | warm")
        self.model.models.return_value = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
        self.model.key_status = lambda: [{"slot": 1, "active": True, "cooldown_s": 0}]
        self.model.fallback_models = lambda: ("gemini-3.1-flash-lite",)
        self.model.stats = {"requests": 5, "cache_hits": 2, "errors_503": 1, "failovers_model": 1, "last_model": "gemini-3.1-flash-lite"}

        # Non-admin must be blocked from inline admin callbacks.
        await self.press(2, "adm:home")
        await self.press(2, "adm:uact:allow:2:0")
        self.assertFalse(self.db.user(2)["allowed"])

        # Admin opens panel and navigates tabs.
        await self.send(1, "/admin")
        panel = [m for m in self.bot.sent if type(m).__name__ in ("SendMessage", "SendRichMessage") and "Управление" in (getattr(m, "text", "") or m.rich_message.model_dump_json())][-1]
        self.assertIsNotNone(self.find_button(panel.reply_markup, "Диагностика"))
        self.assertIsNotNone(self.find_button(panel.reply_markup, "Заявки · 1"))
        self.assertIsNotNone(self.find_button(panel.reply_markup, "Ошибки · 1"))
        self.assertIsNotNone(self.find_button(panel.reply_markup, "Пользователи"))

        await self.press(1, "adm:stats")
        await self.press(1, "adm:health")
        await self.press(1, "adm:users:0")
        await self.press(1, "adm:u:2:0")
        await self.press(1, "adm:uact:pause:2:0")
        self.assertEqual(self.db.user(2)["daily"], 0)
        await self.press(1, "adm:fb")
        await self.press(1, "admfb:1:panel")
        self.assertEqual(self.db.list_feedback()[0]["status"], "resolved")
        await self.press(1, "adm:reqs")
        edits = [
            (getattr(m, "text", "") or m.rich_message.model_dump_json())
            for m in self.bot.sent
            if type(m).__name__ == "EditMessageText"
        ]
        self.assertTrue(any("Диагностика" in blob for blob in edits))
        self.assertTrue(any("gemini-3.1-flash-lite" in blob for blob in edits))

    async def test_progress_hub_badges_flashcard_and_vocab_blitz_quiz(self):
        from app.progress import best_streak, compute_xp, progress_bar, rank_info, week_strip
        self.assertEqual(progress_bar(2, 4, width=4), "━━──")
        self.assertEqual(best_streak(["2026-12-01", "2026-12-02", "2026-12-05"]), 2)
        self.assertEqual(len(week_strip(["2026-12-29"], "2026-12-29").splitlines()[0].split()), 7)
        self.assertEqual(compute_xp(studied=2, saved=2, answered=3, correct=2), 65)
        self.assertEqual(rank_info(120)[0], "Практик")

        self.db.add_vocab(1, "goal", "цель", "желаемый результат", "B1")
        self.db.add_vocab(1, "aim", "намерение", "направленность", "B1")
        await self.send(1, "/progress")
        prog = [m for m in self.bot.sent if type(m).__name__ in ("SendMessage", "SendRichMessage") and "Прогресс" in (getattr(m, "text", "") or m.rich_message.model_dump_json())][-1]
        self.assertIsNotNone(self.find_button(prog.reply_markup, "Блиц-квиз"))
        self.assertIsNotNone(self.find_button(prog.reply_markup, "Карточка"))
        self.assertIsNotNone(self.find_button(prog.reply_markup, "Достижения"))

        await self.press(1, "prog:badges")
        await self.press(1, "prog:flash:0")
        flash = [m for m in self.bot.sent if type(m).__name__ == "EditMessageText" and "<tg-spoiler>" in (getattr(m, "text", "") or "")][-1]
        remember_btn = self.find_button(flash.reply_markup, "Помню")
        await self.press(1, remember_btn.callback_data)
        self.assertEqual(self.db.quiz_stats(1), (1, 1))

        await self.press(1, "prog:quiz")
        quiz_msg = [m for m in self.bot.sent if type(m).__name__ == "EditMessageText" and "Блиц-квиз" in (getattr(m, "text", "") or "")][-1]
        opt_btn = quiz_msg.reply_markup.inline_keyboard[0][0]
        await self.press(1, opt_btn.callback_data)
        self.assertEqual(self.db.quiz_stats(1)[0], 2)
