# -*- coding: utf-8 -*-
"""Скрытые потребности: из запросов клиентов и сбоев бизнес-процессов.

==========================================================================
ГДЕ ЛЕЖИТ СКРЫТАЯ ПОТРЕБНОСТЬ
==========================================================================

Не в опросах. Опрос отвечает на заданный вопрос, а скрытая потребность на то и
скрытая, что её не формулируют. Она проявляется двумя следами в уже
накопленных данных:

* **запрос, оставшийся без ответа.** Спросили — не нашли, отказали, не было в
  наличии, ушли. Каждая такая запись — это оплаченный клиентом эксперимент,
  показавший, чего не хватает;
* **сбой в процессе.** То, что приходится делать вручную, переделывать,
  объяснять по второму разу. Обходной путь, который завёлся и живёт, — это
  форма потребности, о которой никто не просил вслух.

Оба следа уже лежат в данных организации. Их не нужно добывать — нужно
перестать выбрасывать.

==========================================================================
ПОЧЕМУ СЛОВАРЬ ЗАКРЫТ, А НЕ «УМНЫЙ РАЗБОР ТЕКСТА»
==========================================================================

Соблазн отдать это языковой модели велик: она вычитает смысл из свободного
текста лучше любого словаря. И назовёт потребность там, где её нет, с той же
уверенностью, с какой назовёт настоящую.

Здесь потребность — это НАБЛЮДЕНИЕ, а не толкование: столько-то записей с
признаком отказа по такой-то теме. Модель может потом объяснить найденное, но
находит закрытый словарь, и число всегда можно пересчитать вручную.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

#: следы ЗАПРОСА, оставшегося без ответа. Закрытый список: свободные ярлыки
#: расползаются, и через месяц «нет в наличии» и «отсутствует» окажутся двумя
#: разными потребностями.
_UNMET_WORDS = (
    "нет в наличии", "отсутству", "не найден", "не нашли", "закончил",
    "под заказ", "недоступ", "отказ", "отклонен", "отклонён", "не подошл",
    "не устроил", "ушёл", "ушел", "передумал", "дорого", "слишком дорог",
    "нет такого", "не оказыва", "не предоставля", "не работаем с",
    "out of stock", "unavailable", "not found", "declined", "rejected",
)

#: следы СБОЯ ПРОЦЕССА: обходные пути, ручная работа, переделки
_FRICTION_WORDS = (
    "вручную", "переделал", "переделк", "повторно", "по второму разу",
    "обходн", "костыл", "временное решение", "исключение", "в порядке "
    "исключения", "согласовыва", "ждали", "задерж", "простой", "ошибка "
    "оператора", "не сработал", "пришлось", "manual", "rework", "workaround",
)

#: ниже этого числа упоминаний тема не считается потребностью: три записи —
#: это три случая, а не спрос
MIN_MENTIONS = 3


@dataclass
class Need:
    """Одна найденная потребность: чего не хватало и сколько раз."""

    topic: str
    kind: str                     # ``неудовлетворённый спрос`` | ``сбой процесса``
    mentions: int
    #: доля записей, где это встретилось
    share: float = 0.0
    #: примеры формулировок как есть, без пересказа
    samples: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"тема": self.topic, "вид": self.kind,
                "упоминаний": self.mentions, "доля записей": round(self.share, 4),
                "примеры": list(self.samples[:3])}


def _hit(text: str, words: Sequence[str]) -> Optional[str]:
    low = str(text or "").lower()
    for w in words:
        if w in low:
            return w
    return None


def _texts(row: Dict[str, Any], fields: Sequence[str]) -> str:
    if fields:
        return " ".join(str(row.get(f) or "") for f in fields)
    return " ".join(str(v) for v in row.values() if isinstance(v, str))


def extract(rows: Sequence[Dict[str, Any]], *,
            text_fields: Sequence[str] = (),
            min_mentions: int = MIN_MENTIONS) -> List[Need]:
    """Найти потребности в записях организации.

    Args:
        rows: записи клиента — обращения, заказы, тикеты, журнал процессов.
        text_fields: где искать; по умолчанию во всех строковых значениях.
        min_mentions: ниже этого тема не считается потребностью.

    Returns:
        Потребности по убыванию числа упоминаний. Пусто — законный ответ:
        значит следов не нашлось, а не значит, что потребностей нет.
    """
    unmet: Dict[str, List[str]] = {}
    friction: Dict[str, List[str]] = {}
    total = len(rows) or 1

    for r in rows:
        blob = _texts(r, text_fields)
        if not blob.strip():
            continue
        w = _hit(blob, _UNMET_WORDS)
        if w:
            unmet.setdefault(w, []).append(blob[:160])
        w2 = _hit(blob, _FRICTION_WORDS)
        if w2:
            friction.setdefault(w2, []).append(blob[:160])

    out: List[Need] = []
    for topic, samples in unmet.items():
        if len(samples) >= min_mentions:
            out.append(Need(topic=topic, kind="неудовлетворённый спрос",
                            mentions=len(samples),
                            share=len(samples) / total, samples=samples))
    for topic, samples in friction.items():
        if len(samples) >= min_mentions:
            out.append(Need(topic=topic, kind="сбой процесса",
                            mentions=len(samples),
                            share=len(samples) / total, samples=samples))
    out.sort(key=lambda n: -n.mentions)
    return out


__all__ = ["Need", "extract", "MIN_MENTIONS"]
