from html import escape
import re
from .schema import Card, Collection

def short(value, limit):
    value=" ".join(value.split())
    return value if len(value)<=limit else value[:limit-1].rstrip()+"…"

def contains_word(text, term):
    return bool(re.search(r"(?<![A-Za-z])"+re.escape(term)+r"(?![A-Za-z])",text,re.IGNORECASE))

def select_main_card(result: Card | Collection, levels=None):
    cards=result.cards if isinstance(result,Collection) else [result]
    selected=set(levels or ("A1","A2","B1","B2","C1","C2"))
    main=next((card for card in cards if any(word.cefr in selected or word.cefr=="unknown" for word in card.words)),cards[0])
    visible=[word for word in main.words if word.cefr in selected or word.cefr=="unknown"]
    return cards,selected,main,visible

def pack_messages(parts, limit=3900):
    chunks=[]
    current=""
    for part in parts:
        candidate=part if not current else current+"\n\n"+part
        if len(candidate)<=limit:
            current=candidate
        else:
            if current:
                chunks.append(current)
            current=part if len(part)<=limit else part[:limit-1].rstrip()+"…"
    if current:
        chunks.append(current)
    return chunks or [""]

def render_result(result: Card | Collection, translation="full", levels=None, enrichment=None):
    """Compact message(s) with the main meaning first, without silently dropping warnings."""
    e=escape
    meta=enrichment or {}
    verified=meta.get("verified_cefr") or {}
    ipa=meta.get("ipa") or ""
    extra_notes=meta.get("notes") or []
    cards,selected,main,visible=select_main_card(result,levels)
    parts=[f"📚 <b>{e(main.source.upper())}</b>",
           f"<b>Главное значение</b> — {e(short(main.sense,100))}"]
    hidden=[word.en for word in main.words if word.cefr!="unknown" and word.cefr not in selected and word.en.casefold()!=main.source.casefold()]
    def safe_note(note):
        return not any(contains_word(note,name) for name in hidden)
    if not visible:
        parts.append("Для выбранных уровней точный вариант не найден. Можно изменить уровни в настройках.")
    for index,word in enumerate(visible[:5]):
        verified_level=verified.get(word.en.casefold())
        if verified_level:
            level=verified_level
        elif word.cefr!="unknown":
            level="~"+word.cefr
        else:
            level="уровень зависит от значения"
        label="⭐ " if index==0 else "• "
        pron=f" · <code>{e(ipa)}</code>" if index==0 and ipa else ""
        line=f"{label}<b>{e(word.en)}</b>{pron} · {level}"
        if translation!="none":
            line+=f" · {e(short(word.translation,45))}"
        line+=f"\n{e(short(word.context,110))}"
        if index<2 and contains_word(word.example.en,word.en):
            line+=f"\n<i>{e(short(word.example.en,120))}</i>"
            if translation=="full":
                line+=f" — {e(short(word.example.ru,120))}"
        parts.append(line)
    if safe_note(main.tip):
        parts.append("💡 "+e(short(main.tip,140)))
    other=[]
    for card in (card for card in cards if card is not main):
        choices=[w for w in card.words if w.cefr in selected or w.cefr=="unknown"]
        if not choices:
            continue
        words=e(choices[0].en)
        other.append(f"• {e(short(card.sense,75))} — <b>{words}</b>")
    if other:
        parts.append("<b>Другие значения</b>\n"+"\n".join(other))
    practice=[item for item in main.practice if item.level in selected]
    if practice:
        examples=[]
        for item in practice:
            if not any(contains_word(item.en,word.en) for word in visible):
                examples.append(f"<b>{item.level}</b> · Нет подходящего примера с выбранными словами.")
                continue
            line=f"<b>{item.level}</b> · {e(short(item.en,190))}"
            if translation=="full":
                line+=f" — {e(short(item.ru,190))}"
            examples.append(line)
        parts.append("<b>Практика по уровням (примерно)</b>\n<blockquote expandable>"+"\n".join(examples)+"</blockquote>")
    if main.warning and safe_note(main.warning):
        parts.append("⚠️ "+e(short(main.warning,140)))
    for note in extra_notes[:2]:
        parts.append("🔎 "+e(short(note,160)))
    return pack_messages(parts)

def render(card: Card, translation="full"):
    return render_result(card,translation)

