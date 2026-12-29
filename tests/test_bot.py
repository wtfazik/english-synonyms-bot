import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch
from aiogram import Bot
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import SendMessage
from aiogram.types import Message, Update, Chat, User, CallbackQuery
from app.config import Config, load_config
from app.db import DB,normalize
from app.schema import parse_result,Card
from app.render import render,render_result
from app.scheduler import due,deliver
from app.llm import Gemini,ModelError
from app.bot import build_dispatcher,register_telegram
from app.lock import InstanceLock

DATA={"type":"card","source":"цель","sense":"желаемый результат","part_of_speech":"существительное",
"words":[{"en":"goal","translation":"цель","cefr":"B1","context":"желаемый результат",
"example":{"en":"My goal is to learn.","ru":"Моя цель — учиться."}}],
"tip":"Учитывайте контекст.","warning":"Уровень приблизительный."}
CFG=Config("123456:FAKE_TOKEN_FOR_TESTS",frozenset({1}),"","",False,":memory:",1,5)

class RecordingBot(Bot):
    def __init__(self):
        super().__init__(CFG.token)
        self.sent=[]
    async def __call__(self,method,request_timeout=None):
        self.sent.append(method)
        return Message(message_id=100,date=datetime.now(timezone.utc),
            chat=Chat(id=getattr(method,"chat_id",1),type="private"),text=getattr(method,"text",""))

class Basics(unittest.TestCase):
    def setUp(self):
        self.db=DB(":memory:",[1])
        self.db.update(1,levels="A1,A2,B1,B2,C1,C2")
    def tearDown(self):
        self.db.conn.close()
    def test_access_persistence(self):
        with tempfile.TemporaryDirectory() as temp:
            path=str(Path(temp)/"test.db")
            db=DB(path,[1])
            db.update(2,allowed=1,timezone="Asia/Tashkent")
            db.conn.close()
            db=DB(path,[1])
            self.assertEqual(db.user(2)["timezone"],"Asia/Tashkent")
            db.update(2,allowed=0)
            self.assertFalse(db.user(2)["allowed"])
            db.conn.close()
    def test_russian_instructions(self):
        from app.bot import HELP
        from app.prompts import SYSTEM
        self.assertIn("Пришлите русское или английское слово",HELP)
        self.assertIn("Ты преподаватель",SYSTEM)

    def test_new_user_closed(self):
        self.assertFalse(self.db.user(9)["allowed"])
    def test_selects_numbered_gemini_key(self):
        with patch.dict("os.environ",{"GEMINI_API_KEY_1":"first","GEMINI_API_KEY_2":"second",
                                     "GEMINI_ACTIVE_KEY_INDEX":"2"}):
            self.assertEqual(load_config().key,"second")
    def test_rejects_unknown_key_slot(self):
        with patch.dict("os.environ",{"GEMINI_ACTIVE_KEY_INDEX":"7"}):
            with self.assertRaises(ValueError):
                load_config()
    def test_normalization(self):
        self.assertEqual(normalize("  ЁЛКА  "),"елка")
    def test_daily_claim_once(self):
        self.assertTrue(self.db.claim(1,"2026-01-01",0,"Цель"))
        self.assertFalse(self.db.claim(1,"2026-01-01",0,"Работа"))
        self.assertEqual(self.db.seen(1),["цель"])
    def test_missing_timezone(self):
        self.assertIsNone(due(self.db.user(1),datetime.now(timezone.utc)))
    def test_timezone_and_dst(self):
        self.db.update(1,timezone="Europe/Berlin",send_time="02:30")
        u=self.db.user(1)
        self.assertIsNone(due(u,datetime(2026,3,29,0,45,tzinfo=timezone.utc)))
        self.assertEqual(due(u,datetime(2026,3,29,1,5,tzinfo=timezone.utc)),"2026-03-29")
        self.assertEqual(due(u,datetime(2026,10,25,0,35,tzinfo=timezone.utc)),
                         due(u,datetime(2026,10,25,1,35,tzinfo=timezone.utc)))
    def test_revoked_not_due(self):
        self.db.update(1,timezone="UTC",send_time="00:00",allowed=0)
        self.assertIsNone(due(self.db.user(1),datetime.now(timezone.utc)))
    def test_request_throttle(self):
        self.assertTrue(self.db.request(3))
        self.assertFalse(self.db.request(3))
    def test_json_duplicates_rejected(self):
        with self.assertRaises(ValueError):
            parse_result('{"type":"card","type":"unsupported","message":"x"}')
    def test_invalid_cefr_rejected(self):
        value=json.loads(json.dumps(DATA))
        value["words"][0]["cefr"]="B"
        with self.assertRaises(ValueError):
            parse_result(json.dumps(value))
    def test_single_card_collection_is_accepted_as_card(self):
        result=parse_result(json.dumps({"type":"collection","source":"цель","cards":[DATA]}))
        self.assertIsInstance(result,Card)
        self.assertEqual(result.words[0].en,"goal")
    def test_render_escapes(self):
        value=json.loads(json.dumps(DATA))
        value["source"]="<script>"
        rendered="".join(render(parse_result(json.dumps(value))))
        self.assertIn("&lt;SCRIPT&gt;",rendered)
        self.assertNotIn("<script>",rendered)
    def test_translation_modes(self):
        card=parse_result(json.dumps(DATA))
        self.assertNotIn(card.words[0].example.ru,"".join(render(card,"short")))
        self.assertIn(card.words[0].example.en,"".join(render(card,"none")))
    def test_four_practice_levels(self):
        value=json.loads(json.dumps(DATA))
        value["practice"]=[{"level":level,"en":f"A {level} example with goal.","ru":"Пример."}
                           for level in ("B1","B2","C1","C2")]
        output="".join(render(parse_result(json.dumps(value))))
        for level in ("B1","B2","C1","C2"):
            self.assertIn(f"<b>{level}</b>",output)
    def test_selected_levels_hide_unselected_words(self):
        value=json.loads(json.dumps(DATA))
        value["words"].append({"en":"advanced","translation":"продвинутый","cefr":"C1",
            "context":"Высокий уровень","example":{"en":"An advanced course starts.","ru":"Начинается сложный курс."}})
        value["practice"]=[{"level":"B1","en":"My goal is clear.","ru":"Моя цель ясна."},
                           {"level":"C1","en":"An advanced course starts.","ru":"Начинается сложный курс."}]
        output="".join(render_result(parse_result(json.dumps(value)),"full",("C1",)))
        self.assertIn("advanced",output)
        self.assertNotIn("goal</b>",output)
        self.assertNotIn("<b>B1</b>",output)
    def test_collection_uses_first_sense_with_selected_level(self):
        first=json.loads(json.dumps(DATA))
        second=json.loads(json.dumps(DATA))
        second["sense"]="мишень"
        second["words"][0].update(en="target",cefr="C1",context="мишень",
            example={"en":"The target is visible.","ru":"Мишень видна."})
        collection=parse_result(json.dumps({"type":"collection","source":"цель","cards":[first,second]}))
        output=render_result(collection,"full",("C1",))[0]
        self.assertIn("<b>target</b>",output)
        self.assertIn("<b>Главное значение</b> — мишень",output)
        self.assertNotIn("Для выбранных уровней точный вариант не найден",output)
    def test_instance_lock(self):
        with tempfile.TemporaryDirectory() as temp:
            lock=InstanceLock(str(Path(temp)/"lock"))
            with self.assertRaises(ValueError):
                InstanceLock(str(Path(temp)/"lock"))
            lock.close()

class Integration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db=DB(":memory:",[1])
        self.db.update(1,levels="A1,A2,B1,B2,C1,C2")
        self.bot=RecordingBot()
        self.model=AsyncMock()
        self.model.card.return_value=parse_result(json.dumps(DATA))
        self.dp=build_dispatcher(self.db,self.model,CFG)
    async def asyncTearDown(self):
        self.db.conn.close()
        await self.bot.session.close()
    async def send(self,uid,text):
        update=Update(update_id=1,message=Message(message_id=1,date=datetime.now(timezone.utc),
            chat=Chat(id=uid,type="private"),from_user=User(id=uid,is_bot=False,first_name="Test"),text=text))
        await self.dp.feed_update(self.bot,update)
    async def press(self,uid,data):
        message=Message(message_id=55,date=datetime.now(timezone.utc),
            chat=Chat(id=uid,type="private"),text="Выберите уровни")
        query=CallbackQuery(id="test",from_user=User(id=uid,is_bot=False,first_name="Test"),
            chat_instance="test",message=message,data=data)
        await self.dp.feed_update(self.bot,Update(update_id=2,callback_query=query))
    async def test_multi_level_selection(self):
        self.db.update(1,levels="")
        await self.send(1,"/start")
        self.assertEqual(self.db.user(1)["levels"],"")
        await self.press(1,"lv:B1")
        await self.press(1,"lv:C1")
        self.assertEqual(self.db.user(1)["levels"],"B1,C1")
        await self.press(1,"lv:B1")
        self.assertEqual(self.db.user(1)["levels"],"C1")
    async def test_access_approve_request_revoke_journey(self):
        await self.send(2,"цель")
        self.model.card.assert_not_called()
        await self.send(2,"/allow 2")
        self.assertFalse(self.db.user(2)["allowed"])
        await self.send(1,"/allow 2")
        self.assertTrue(self.db.user(2)["allowed"])
        self.db.update(2,levels="B1,C1")
        await self.send(2,"цель")
        self.model.card.assert_awaited_once()
        self.assertIn("цель",self.db.seen(2))
        await self.send(1,"/revoke 2")
        await self.send(2,"работа")
        self.model.card.assert_awaited_once()
    async def test_access_request_buttons_and_admin_guard(self):
        await self.press(2,"request")
        self.assertGreater(self.db.user(2)["requested"],0)
        await self.press(2,"adm:allow:3")
        self.assertFalse(self.db.user(3)["allowed"])
        await self.press(1,"adm:allow:2")
        self.assertTrue(self.db.user(2)["allowed"])
        await self.press(1,"adm:revoke:2")
        self.assertFalse(self.db.user(2)["allowed"])
    async def test_english_input_accepted(self):
        await self.send(1,"hot")
        self.model.card.assert_awaited_once()
    async def test_quick_requests_are_queued(self):
        await asyncio.gather(self.send(1,"when"),self.send(1,"however"))
        self.assertEqual(self.model.card.await_count,2)
        cards=[m for m in self.bot.sent if type(m).__name__=="SendMessage" and "Главное значение" in m.text]
        self.assertEqual(len(cards),2)
    async def test_draft_failure_does_not_block_card(self):
        failure=TelegramNetworkError(method=SendMessage(chat_id=1,text="x"),message="timeout")
        self.bot.send_message_draft=AsyncMock(side_effect=failure)
        self.bot.send_chat_action=AsyncMock(side_effect=failure)
        await self.send(1,"цель")
        self.model.card.assert_awaited_once()
        self.assertTrue(any(type(m).__name__=="SendMessage" and "Главное значение" in m.text for m in self.bot.sent))
    async def test_telegram_menu_network_error_is_retried(self):
        failure=TelegramNetworkError(method=SendMessage(chat_id=1,text="x"),message="timeout")
        call=AsyncMock(side_effect=[failure,None])
        with patch("app.bot.asyncio.sleep",new_callable=AsyncMock) as pause:
            await register_telegram(call)
        self.assertEqual(call.await_count,2)
        pause.assert_awaited_once()
    async def test_quiz_uses_existing_card(self):
        value=json.loads(json.dumps(DATA))
        value["words"].append({"en":"aim","translation":"цель","cefr":"B1",
            "context":"намерение","example":{"en":"Her aim is clear.","ru":"Её цель ясна."}})
        self.model.card.return_value=parse_result(json.dumps(value))
        await self.send(1,"цель")
        sent=[m for m in self.bot.sent if type(m).__name__=="SendMessage" and "Главное значение" in m.text]
        self.assertEqual(len(sent),1)
        self.assertIn("\n\n",sent[0].text)
        self.assertEqual(sent[0].parse_mode,"HTML")
        button=sent[0].reply_markup.inline_keyboard[0][0]
        self.assertEqual(button.text,"🎯 Проверить себя")
        await self.press(1,button.callback_data)
        question=[m for m in self.bot.sent if "Вспомните слово" in str(getattr(m,"text",""))]
        self.assertEqual(len(question),1)
        answer=question[0].reply_markup.inline_keyboard[0][0].callback_data
        await self.press(1,answer)
        self.model.card.assert_awaited_once()
    async def test_quiz_does_not_blank_inside_another_word(self):
        value=json.loads(json.dumps(DATA))
        value["words"][0]["example"]["en"]="The goalie is here."
        value["words"].append({"en":"art","translation":"искусство","cefr":"B1",
            "context":"искусство","example":{"en":"The cart is here.","ru":"Тележка здесь."}})
        self.model.card.return_value=parse_result(json.dumps(value))
        await self.send(1,"цель")
        cards=[m for m in self.bot.sent if type(m).__name__=="SendMessage" and "Главное значение" in m.text]
        buttons=[b for row in cards[0].reply_markup.inline_keyboard for b in row]
        self.assertFalse(any("Проверить себя" in b.text for b in buttons))
        self.assertTrue(any(b.copy_text and b.copy_text.text=="goal" for b in buttons))
        self.assertTrue(any("В словарь" in b.text for b in buttons))
        self.assertTrue(any("Ошибка" in b.text for b in buttons))
    async def test_settings_validation(self):
        await self.send(1,"/time 25:99")
        self.assertEqual(self.db.user(1)["send_time"],"09:00")
        await self.send(1,"/timezone Asia/Tashkent")
        await self.send(1,"/time 12:30")
        self.assertEqual(self.db.user(1)["send_time"],"12:30")
    async def test_ambiguous_word_sends_all_senses_without_question(self):
        a=json.loads(json.dumps(DATA))
        b=json.loads(json.dumps(DATA))
        b["sense"]="мишень для стрельбы"
        b["words"][0]["en"]="target"
        b["words"][0]["example"]["en"]="Our target is clear."
        self.model.card.return_value=parse_result(json.dumps({
            "type":"collection","source":"цель","cards":[a,b]}))
        await self.send(1,"цель")
        sent="\n".join(str(getattr(m,"text","") or getattr(getattr(m,"rich_message",None),"html","")) for m in self.bot.sent)
        self.assertIn("желаемый результат",sent)
        self.assertIn("мишень для стрельбы",sent)
        self.assertNotIn("Какой смысл",sent)
        self.assertNotIn("Подбираю слова",sent)
        self.assertEqual(sum("Главное значение" in str(getattr(m,"text","")) for m in self.bot.sent),1)
        self.assertTrue(any(type(m).__name__=="SendMessageDraft" for m in self.bot.sent))
    async def test_colored_settings_buttons(self):
        from app.bot import keyboard
        markup=keyboard(self.db.user(1))
        self.assertEqual(markup.inline_keyboard[0][0].style,"danger")
        self.db.update(1,daily=0)
        self.assertEqual(keyboard(self.db.user(1)).inline_keyboard[0][0].style,"success")
    async def test_daily_no_duplicate(self):
        self.db.update(1,timezone="UTC",send_time="00:00",word_count=1)
        self.model.candidates.return_value=["цель"]
        day=datetime.now(timezone.utc).date().isoformat()
        await deliver(self.bot,self.db,self.model,self.db.user(1),day)
        count=len(self.bot.sent)
        await deliver(self.bot,self.db,self.model,self.db.user(1),day)
        self.assertEqual(len(self.bot.sent),count)
        self.assertGreater(count,0)
    async def test_concurrent_daily_delivery_claims_once(self):
        self.db.update(1,timezone="UTC",send_time="00:00",word_count=1)
        self.model.candidates.return_value=["цель"]
        day=datetime.now(timezone.utc).date().isoformat()
        await asyncio.gather(
            deliver(self.bot,self.db,self.model,self.db.user(1),day),
            deliver(self.bot,self.db,self.model,self.db.user(1),day))
        cards=[m for m in self.bot.sent if type(m).__name__=="SendMessage" and "Главное значение" in m.text]
        self.assertEqual(len(cards),1)
    async def test_revoked_during_generation(self):
        self.db.update(1,timezone="UTC",send_time="00:00",word_count=1)
        self.model.candidates.return_value=["цель"]
        async def revoke(*args):
            self.db.update(1,allowed=0)
            return parse_result(json.dumps(DATA))
        self.model.card.side_effect=revoke
        await deliver(self.bot,self.db,self.model,self.db.user(1),datetime.now(timezone.utc).date().isoformat())
        self.assertEqual(self.bot.sent,[])
    async def test_model_json_repair(self):
        model=Gemini(CFG)
        model.raw=AsyncMock(side_effect=["invalid",json.dumps(DATA)])
        result=await model.card("цель",{"level":"B1","topics":""})
        self.assertIsInstance(result,Card)
        self.assertEqual(model.raw.await_count,2)
        await model.client.aclose()
    async def test_external_opt_in(self):
        model=Gemini(CFG)
        with self.assertRaises(ModelError):
            await model.models()
        await model.client.aclose()

if __name__=="__main__":
    unittest.main()

