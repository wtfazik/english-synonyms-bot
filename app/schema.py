import json
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator
Text = Annotated[str, Field(min_length=1, max_length=300)]
class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
class Example(Strict):
    en: Text
    ru: Text
class Word(Strict):
    en: Annotated[str, Field(min_length=1,max_length=90)]
    translation: Text
    cefr: Literal["A1","A2","B1","B2","C1","C2","unknown"]
    context: Text
    example: Example
class Practice(Strict):
    level: Literal["B1","B2","C1","C2"]
    en: Text
    ru: Text
class Card(Strict):
    type: Literal["card"] = "card"
    source: Annotated[str, Field(min_length=1,max_length=100)]
    sense: Text
    part_of_speech: Text
    words: Annotated[list[Word],Field(min_length=1,max_length=5)]
    tip: Text
    warning: Text
    practice: list[Practice] = Field(default_factory=list, max_length=4)
    @model_validator(mode="after")
    def unique(self):
        names = [w.en.casefold() for w in self.words]
        if len(names)!=len(set(names)):
            raise ValueError("Повтор слова")
        return self
class Collection(Strict):
    type: Literal["collection"]
    source: Annotated[str, Field(min_length=1,max_length=100)]
    cards: Annotated[list[Card],Field(min_length=2,max_length=5)]
class Clarification(Strict):
    type: Literal["clarification"]
    question: Text
    options: Annotated[list[Annotated[str,Field(min_length=1,max_length=120)]],Field(min_length=2,max_length=5)]
class Unsupported(Strict):
    type: Literal["unsupported"]
    message: Text
Result = Annotated[Card | Collection | Clarification | Unsupported,Field(discriminator="type")]
adapter = TypeAdapter(Result)
def parse_result(raw):
    if len(raw)>40000:
        raise ValueError("Слишком длинно")
    def pairs(values):
        obj={}
        for k,v in values:
            if k in obj:
                raise ValueError("Повтор ключа")
            obj[k]=v
        return obj
    value=json.loads(raw,object_pairs_hook=pairs)
    if (isinstance(value,dict) and set(value)=={"type","source","cards"}
            and value.get("type")=="collection"
            and isinstance(value.get("cards"),list) and len(value["cards"])==1
            and isinstance(value["cards"][0],dict)
            and value["cards"][0].get("type")=="card"
            and value["cards"][0].get("source")==value.get("source")):
        value=value["cards"][0]
    return adapter.validate_python(value)
