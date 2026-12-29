import json
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import httpx
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Chat, Message, Update, User

from app.bot import build_dispatcher
from app.cefr import lookup_cefr
from app.config import Config
from app.db import DB
from app.lexicon import Lexicon, is_safe_audio_url
from app.render import render_result
from app.schema import parse_result
from app.ui_transport import edit_rich, send_rich

CFG = Config("123456:FAKE_TOKEN_FOR_TESTS", frozenset({1}), "", "", False, ":memory:", 0, 5)
DATA = {
    "type": "card",
    "source": "hot",
    "sense": "высокая температура",
    "part_of_speech": "прилагательное",
    "words": [
        {
            "en": "hot",
            "translation": "горячий",
            "cefr": "unknown",
            "context": "высокая температура",
            "example": {"en": "The room is stuffv.", "ru": "В комнате душно."},
        },
        {
            "en": "cold",
            "translation": "холодный",
            "cefr": "B1",
            "context": "ошибочный вариант",
            "example": {"en": "The tea is cold.", "ru": "Чай холодный."},
        },
    ],
    "tip": "Смотрите на температуру.",
    "warning": "Уровень приблизительный.",
}


class MediaRecordingBot(Bot):
    def __init__(self, fail_rich=False):
        super().__init__(CFG.token)
        self.sent = []
        self.fail_rich = fail_rich

    async def __call__(self, method, request_timeout=None):
        self.sent.append(method)
        name = type(method).__name__
        if name == "SendRichMessage" and self.fail_rich:
            raise TelegramBadRequest(method=method, message="rich message unsupported")
        if name == "EditMessageText" and getattr(method, "rich_message", None) is not None and self.fail_rich:
            raise TelegramBadRequest(method=method, message="rich message unsupported")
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
        return Message(
            message_id=100 + len(self.sent),
            date=datetime.now(timezone.utc),
            chat=Chat(id=getattr(method, "chat_id", 1), type="private"),
            text=getattr(method, "text", "") or "rich",
        )


def make_mock_client(calls):
    def handler(request: httpx.Request):
        calls.append(f"{request.method} {request.url.host}{request.url.path}")
        host = request.url.host
        if host == "freedictionaryapi.com":
            return httpx.Response(200, json={
                "entries": [{
                    "language": {"code": "en"},
                    "pronunciations": [
                        {"type": "ipa", "text": "/hɒt/", "tags": ["Received Pronunciation"]},
                    ],
                    "senses": [{"synonyms": ["warm"], "antonyms": []}],
                }]
            })
        if host == "api.dictionaryapi.dev":
            if request.url.path.endswith(".mp3"):
                return httpx.Response(200, content=b"ID3FAKEAUDIO", headers={"content-type": "audio/mpeg"})
            return httpx.Response(200, json=[{
                "word": "hot",
                "phonetics": [
                    {"text": "/hɑːt/", "audio": "https://api.dictionaryapi.dev/media/pronunciations/en/hot-us.mp3"},
                ],
                "meanings": [],
            }])
        if host == "api.datamuse.com":
            if "rel_ant=" in str(request.url):
                return httpx.Response(200, json=[{"word": "cold", "score": 1000}])
            return httpx.Response(200, json=[{"word": "warm", "score": 900, "tags": ["f:50.1"]}])
        if host == "api.tatoeba.org":
            return httpx.Response(200, json={
                "data": [
                    {
                        "text": "Partial match here.",
                        "translations": [{"lang": "rus", "text": "Частичное совпадение.", "is_direct": True}],
                    },
                    {
                        "text": "The coffee is very hot.",
                        "translations": [{"lang": "rus", "text": "Кофе очень горячий.", "is_direct": True}],
                    },
                ]
            })
        if host == "api.languagetool.org":
            return httpx.Response(200, json={
                "matches": [{
                    "shortMessage": "Spelling mistake",
                    "replacements": [{"value": "stuffy"}],
                    "context": {"text": "The room is stuffv."},
                    "rule": {"issueType": "misspelling"},
                }]
            })
        return httpx.Response(404)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


class CefrDatasetTests(unittest.TestCase):
    def test_offline_cefrj_and_octanove_lookup(self):
        self.assertEqual(lookup_cefr("abandon", "глагол"), "B1")
        self.assertEqual(lookup_cefr("exterior", "noun"), "C1")
        self.assertEqual(lookup_cefr("am", "наречие"), "A1")
        self.assertIsNone(lookup_cefr("nonexistentwordxyz"))

    def test_audio_url_allowlist(self):
        self.assertTrue(is_safe_audio_url("https://api.dictionaryapi.dev/media/pronunciations/en/goal-us.mp3"))
        self.assertFalse(is_safe_audio_url("http://api.dictionaryapi.dev/media/a.mp3"))
        self.assertFalse(is_safe_audio_url("https://evil.example/a.mp3"))
        self.assertFalse(is_safe_audio_url("https://127.0.0.1/a.mp3"))


class LexiconIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.db = DB(":memory:", [1])
        self.db.update(1, levels="A1,A2,B1,B2,C1,C2", allowed=1)
        self.client = make_mock_client(self.calls)
        self.lexicon = Lexicon(self.db, client=self.client)

    async def asyncTearDown(self):
        await self.client.aclose()
        self.db.conn.close()

    async def test_enrich_card_combines_sources_caches_and_flags_antonym_and_typo(self):
        card = parse_result(json.dumps(DATA))
        info = await self.lexicon.enrich_card(card, ("A1", "A2", "B1", "B2", "C1", "C2"), check_examples=True)
        self.assertEqual(info["ipa"], "/hɒt/")
        self.assertTrue(info["audio_url"].endswith("hot-us.mp3"))
        self.assertTrue(any("антоним" in n and "cold" in n for n in info["notes"]))
        self.assertTrue(any("stuffy" in n for n in info["notes"]))

        rendered = render_result(card, "full", ("A1", "A2", "B1", "B2", "C1", "C2"), enrichment=info)[0]
        self.assertIn("<code>/hɒt/</code>", rendered)
        self.assertIn("антоним", rendered)
        self.assertIn("stuffy", rendered)

        # Second call hits SQLite lexical_cache without extra network requests.
        before = len(self.calls)
        await self.lexicon.enrich_card(card, ("A1", "A2", "B1", "B2", "C1", "C2"), check_examples=True)
        self.assertEqual(len(self.calls), before)
        self.assertGreaterEqual(self.lexicon.stats["dict_hits"], 1)
        self.assertGreaterEqual(self.lexicon.stats["datamuse_hits"], 1)

    async def test_tatoeba_prioritizes_exact_word_and_caches(self):
        pairs = await self.lexicon.tatoeba_examples("hot", limit=2)
        self.assertEqual(pairs[0][0], "The coffee is very hot.")
        self.assertEqual(pairs[0][1], "Кофе очень горячий.")
        before = len(self.calls)
        await self.lexicon.tatoeba_examples("hot", limit=2)
        self.assertEqual(len(self.calls), before)

    async def test_languagetool_rate_limit_guard(self):
        from app.lexicon import LT_MAX_PER_MINUTE
        for i in range(LT_MAX_PER_MINUTE + 3):
            await self.lexicon.check_text(f"unique sentence number {i} stuffv")
        lt_calls = [c for c in self.calls if "api.languagetool.org" in c]
        self.assertEqual(len(lt_calls), LT_MAX_PER_MINUTE)

    async def test_bot_audio_tatoeba_and_check_command(self):
        bot = MediaRecordingBot()
        model = AsyncMock()
        model.card.return_value = parse_result(json.dumps(DATA))
        dp = build_dispatcher(self.db, model, CFG, lexicon=self.lexicon)

        async def send(text):
            await dp.feed_update(bot, Update(
                update_id=1,
                message=Message(
                    message_id=1,
                    date=datetime.now(timezone.utc),
                    chat=Chat(id=1, type="private"),
                    from_user=User(id=1, is_bot=False, first_name="Test"),
                    text=text,
                ),
            ))

        async def press(data):
            from aiogram.types import CallbackQuery
            await dp.feed_update(bot, Update(
                update_id=2,
                callback_query=CallbackQuery(
                    id="cb",
                    from_user=User(id=1, is_bot=False, first_name="Test"),
                    chat_instance="ci",
                    message=Message(message_id=5, date=datetime.now(timezone.utc), chat=Chat(id=1, type="private"), text="x"),
                    data=data,
                ),
            ))

        try:
            await send("hot")
            card = [m for m in bot.sent if type(m).__name__ == "SendMessage" and "Главное значение" in m.text][-1]
            buttons = [b for row in card.reply_markup.inline_keyboard for b in row]
            aud_btn = next(b for b in buttons if "Аудио" in b.text)
            tat_btn = next(b for b in buttons if "Примеры" in b.text)
            await press(aud_btn.callback_data)
            await press(tat_btn.callback_data)
            self.assertTrue(any(type(m).__name__ == "SendAudio" for m in bot.sent))
            self.assertTrue(any("Tatoeba" in getattr(m, "text", "") for m in bot.sent))

            await send("/check The room is stuffv.")
            self.assertTrue(any("stuffy" in getattr(m, "text", "") for m in bot.sent))
        finally:
            await bot.session.close()

    async def test_rich_transport_falls_back_to_html_on_api_error(self):
        from aiogram.types import InputRichBlockParagraph, InputRichMessage
        bot = MediaRecordingBot(fail_rich=True)
        msg = Message(message_id=10, date=datetime.now(timezone.utc), chat=Chat(id=1, type="private"), text="x").as_(bot)
        rm = InputRichMessage(blocks=[InputRichBlockParagraph(text="Rich")])
        try:
            await send_rich(msg, rm, "<b>Fallback</b>")
            await edit_rich(msg, rm, "<b>Fallback Edit</b>")
            self.assertTrue(any(type(m).__name__ == "SendMessage" and m.text == "<b>Fallback</b>" for m in bot.sent))
            self.assertTrue(any(type(m).__name__ == "EditMessageText" and m.text == "<b>Fallback Edit</b>" for m in bot.sent))
        finally:
            await bot.session.close()

    async def test_unknown_cefr_upgraded_by_cefrj_in_render(self):
        card = parse_result(json.dumps(DATA))
        card.words[0].en = "abandon"
        card.words[0].cefr = "unknown"
        info = {"verified_cefr": {"abandon": "B1"}, "ipa": "", "notes": []}
        out = render_result(card, "full", ("B1",), enrichment=info)[0]
        self.assertIn("<b>abandon</b> · B1", out)
        self.assertNotIn("<b>abandon</b> · ~B1", out)
        self.assertIn("<b>cold</b> · ~B1", out)
