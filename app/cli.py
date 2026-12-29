"""Local setup and model evaluation. Never prints API credentials."""
import argparse
import asyncio
import json
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from aiogram import Bot
from .config import load_config
from .llm import Gemini, ModelError
from .schema import Card, Collection
from .render import render_result

WORDS=["цель","ключ","лук","мир","достичь","важный","смелый","прибыль","ключ к задаче","принимать решение"]
async def execute(args):
    config=load_config()
    if args.command=="identify":
        if not config.token:
            raise ValueError("Сначала заполните TELEGRAM_BOT_TOKEN в .env.")
        async with Bot(config.token) as bot:
            me=await bot.get_me()
            print(f"Отправьте /start своему боту @{me.username}. Ожидание 90 секунд.")
            offset=None
            deadline=time.monotonic()+90
            while time.monotonic()<deadline:
                updates=await bot.get_updates(offset=offset,timeout=10,allowed_updates=["message"])
                for update in updates:
                    offset=update.update_id+1
                    m=update.message
                    if m and m.chat.type=="private":
                        print("Telegram user ID:",m.from_user.id)
                        return
            print("Сообщение не получено. Повторите команду.")
        return
    model=Gemini(config)
    try:
        if args.command=="models":
            print("\n".join(await model.models()))
        elif args.command=="word":
            result=await model.card(args.word,{"level":"B1","levels":"B1,B2,C1,C2","topics":"повседневная жизнь"})
            if isinstance(result,(Card,Collection)):
                print("\n\n".join(render_result(result)))
            else:
                print(result.model_dump_json(indent=2))
        elif args.command=="evaluate":
            models=args.models.split(",") if args.models else [config.model]
            output=Path("evaluation-results")/datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            output.mkdir(parents=True)
            for name in models:
                client=Gemini(replace(config,model=name))
                try:
                    for word in WORDS:
                        start=time.monotonic()
                        row={"model":name,"word":word}
                        try:
                            result=await client.card(word,{"level":"B1","levels":"B1,B2,C1,C2","topics":"повседневная жизнь"})
                            row["result"]=result.model_dump()
                            row["mode_expected"]="collection" if word in ("ключ","лук","мир") else "card"
                            row["mode_matches"]=row["mode_expected"]==result.type
                        except ModelError as exc:
                            row["error"]=str(exc)
                        row["seconds"]=round(time.monotonic()-start,2)
                        with (output/"results.jsonl").open("a",encoding="utf-8") as f:
                            f.write(json.dumps(row,ensure_ascii=False)+"\n")
                        print(name,word,row["seconds"],row.get("error",row.get("mode_matches")))
                        if "error" in row:
                            break
                finally:
                    await client.client.aclose()
            print("Результаты:",output.resolve())
            print("Проверка типа ответа не оценивает правильность синонимов. Оцените карточки вручную.")
    finally:
        await model.client.aclose()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="command",required=True)
    sub.add_parser("identify")
    sub.add_parser("models")
    word=sub.add_parser("word")
    word.add_argument("word")
    ev=sub.add_parser("evaluate")
    ev.add_argument("--models",help="Model IDs separated by commas. Each model receives up to 10 cases.")
    args=parser.parse_args()
    try:
        asyncio.run(execute(args))
    except (ValueError,ModelError) as exc:
        print(str(exc))
        raise SystemExit(1) from None
    except Exception as exc:
        print("Не удалось выполнить команду. Тип ошибки —",type(exc).__name__)
        raise SystemExit(1) from None
if __name__=="__main__":
    main()

