"""Summarize structural checks from the local 200-case model run.

This does not measure linguistic accuracy. Review the generated cards manually.
"""

import json
import re
from collections import Counter
from pathlib import Path
from statistics import median
from app.db import normalize

PATH=Path("evaluation-results/live-200.jsonl")

def exact_in(word, sentence):
    return bool(re.search(r"(?<![A-Za-z])"+re.escape(word)+r"(?![A-Za-z])",sentence,re.IGNORECASE))

def main():
    if not PATH.exists():
        raise SystemExit("No evaluation results yet.")
    attempts=[json.loads(line) for line in PATH.read_text(encoding="utf-8").splitlines()]
    latest={(row["language"],row["source"]):row for row in attempts}
    rows=list(latest.values())
    counts=Counter()
    review=[]
    latencies=[]
    for row in rows:
        language=row["language"]
        counts[f"{language}_cases"]+=1
        latencies.append(row["seconds"])
        if row.get("raw_responses",0)>1:
            counts[f"{language}_json_repair_cases"]+=1
        result=row["result"]
        if not result:
            counts[f"{language}_errors"]+=1
            review.append((language,row["source"],row.get("error") or "error",""))
            continue
        if normalize(result.get("source",row["source"]))!=normalize(row["source"]):
            counts[f"{language}_source_changed"]+=1
        cards=result["cards"] if result["type"]=="collection" else [result] if result["type"]=="card" else []
        if not cards:
            counts[f"{language}_noncard"]+=1
            review.append((language,row["source"],result["type"],""))
            continue
        counts[f"{language}_parsed_cards"]+=1
        if len(cards)>1:
            counts[f"{language}_collections"]+=1
        if len(cards[0].get("practice",[]))<4:
            counts[f"{language}_missing_practice_levels"]+=1
        for card in cards:
            for word in card["words"]:
                counts[f"{language}_word_entries"]+=1
                if word["cefr"]=="unknown":
                    counts[f"{language}_unknown_cefr"]+=1
                if not exact_in(word["en"],word["example"]["en"]):
                    counts[f"{language}_examples_needing_review"]+=1
            for practice in card.get("practice",[]):
                if not any(exact_in(word["en"],practice["en"]) for word in card["words"]):
                    counts[f"{language}_practice_needing_review"]+=1
        review.append((language,row["source"],cards[0]["sense"],
            ", ".join(word["en"] for word in cards[0]["words"])))
    output=PATH.parent/"review.tsv"
    output.write_text("language\tsource\tmain_sense\tmain_words\n"+
        "\n".join("\t".join(str(field).replace("\t"," ").replace("\n"," ") for field in item) for item in review)+"\n",encoding="utf-8")
    print(json.dumps({"attempts":len(attempts),"unique_cases":len(rows),
        "counts":dict(sorted(counts.items())),"median_seconds":round(median(latencies),2) if latencies else None,
        "review_file":str(output)},ensure_ascii=False,indent=2))

if __name__=="__main__":
    main()
