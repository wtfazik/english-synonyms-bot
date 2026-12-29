"""Small post-fix evaluation; output stays in ignored evaluation-results."""

import asyncio
import json
import time
from pathlib import Path

from app.config import load_config
from app.llm import Gemini, ModelError
from app.schema import Card, Collection
from scripts.evaluate_200 import checks

WORDS=("когда","однако","включительно","душный","знать","слушать",
       "низкий","проблема","причина","when","hot","listen","hate","loud")

async def main():
    model=Gemini(load_config())
    user={"level":"mixed","levels":"A1,A2,B1,B2,C1,C2","topics":"повседневная жизнь"}
    path=Path("evaluation-results/spot-check-after-fix.jsonl")
    path.parent.mkdir(parents=True,exist_ok=True)
    try:
        with path.open("w",encoding="utf-8") as output:
            for word in WORDS:
                started=time.monotonic()
                try:
                    result=await model.card(word,user)
                    cards=result.cards if isinstance(result,Collection) else [result] if isinstance(result,Card) else []
                    row={"source":word,"status":"ok","type":result.type,"flags":checks(result,word),
                         "main_sense":cards[0].sense if cards else "",
                         "main_words":[w.en for w in cards[0].words] if cards else [],
                         "result":result.model_dump(mode="json")}
                except ModelError as error:
                    row={"source":word,"status":"error","error":str(error)}
                row["seconds"]=round(time.monotonic()-started,2)
                output.write(json.dumps(row,ensure_ascii=False)+"\n")
                output.flush()
                print(word,row["status"],row.get("main_words",[]),row.get("error",""),flush=True)
                if row.get("error") and "лимит" in row["error"].lower():
                    break
                await asyncio.sleep(max(0,9-(time.monotonic()-started)))
    finally:
        await model.client.aclose()
    print("Saved:",path)

if __name__=="__main__":
    asyncio.run(main())
