from html import escape
import re
from .schema import Card, Collection

def short(value, limit):
    value=" ".join(value.split())
    return value if len(value)<=limit else value[:limit-1].rstrip()+"…"

def render_result(result: Card | Collection, translation="full", levels=None):
    """One compact message with the main meaning first."""
    e=escape
    cards=result.cards if isinstance(result,Collection) else [result]
    selected=set(levels or ("A1","A2","B1","B2","C1","C2"))
    main=next((card for card in cards if any(word.cefr in selected for word in card.words)),cards[0])
    parts=[f"📚 <b>{e(main.source.upper())}</b>",
           f"<b>Главное значение</b> — {e(short(main.sense,100))}"]
    visible=[word for word in main.words if word.cefr in selected]
    hidden=[word.en for word in main.words if word.cefr not in selected and word.en.casefold()!=main.source.casefold()]
    def safe_note(note):
        return not any(re.search(r"(?<![A-Za-z])"+re.escape(name)+r"(?![A-Za-z])",note,re.IGNORECASE) for name in hidden)
    if not visible:
        parts.append("Для выбранных уровней точный вариант не найден. Можно изменить уровни в настройках.")
    for index,word in enumerate(visible[:4]):
        level="~"+word.cefr if word.cefr!="unknown" else "уровень зависит от значения"
        label="⭐ " if index==0 else "• "
        line=f"{label}<b>{e(word.en)}</b> · {level}"
        if translation!="none":
            line+=f" · {e(short(word.translation,45))}"
        line+=f"\n{e(short(word.context,110))}"
        if index<2 and word.en.casefold() in word.example.en.casefold():
            line+=f"\n<i>{e(short(word.example.en,120))}</i>"
            if translation=="full":
                line+=f" — {e(short(word.example.ru,120))}"
        parts.append(line)
    if safe_note(main.tip):
        parts.append("💡 "+e(short(main.tip,140)))
    other=[]
    for card in (card for card in cards if card is not main):
        choices=[w for w in card.words if w.cefr in selected]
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
            if not any(re.search(r"(?<![A-Za-z])"+re.escape(word.en)+r"(?![A-Za-z])",item.en,re.IGNORECASE) for word in visible):
                examples.append(f"<b>{item.level}</b> · Нет подходящего примера с выбранными словами.")
                continue
            line=f"<b>{item.level}</b> · {e(short(item.en,190))}"
            if translation=="full":
                line+=f" — {e(short(item.ru,190))}"
            examples.append(line)
        parts.append("<b>Практика по уровням (примерно)</b>\n"+"\n".join(examples))
    if main.warning and safe_note(main.warning):
        parts.append("⚠️ "+e(short(main.warning,140)))
    message="\n\n".join(parts)
    if len(message)>3900:
        message="\n\n".join(parts[:6])
    return [message]

def render(card: Card, translation="full"):
    return render_result(card,translation)

