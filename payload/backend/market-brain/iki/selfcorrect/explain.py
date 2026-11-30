# -*- coding: utf-8 -*-
"""Разбор дельты локальной моделью: почему рынок повёл себя иначе.

==========================================================================
ЗАЧЕМ ЗДЕСЬ МОДЕЛЬ
==========================================================================

Движок умеет сказать, ЧТО разошлось: обещали +5,8%, вышло +12,1%, ошибка
систематическая, сдвиг такой-то. Он не умеет сказать ПОЧЕМУ — для этого нужно
связать число с событиями, а события лежат в тексте: новостях, записях
архива, отметках макро-контура.

Модель это умеет. Она читает сводку расхождения и известные события периода и
строит причинную цепочку: подорожало сырьё → подорожал прокат → мы этого не
заложили, потому что коэффициент переноса был занижен.

==========================================================================
И ПОЧЕМУ ЕЁ СЛОВО НЕ ДВИГАЕТ НИ ОДНОГО ЧИСЛА
==========================================================================

Цепочка звучит убедительно всегда — и когда верна, и когда выдумана. Позволить
ей менять коэффициенты значит выучить выдумку и закрепить её в модели
навсегда: следующий прогноз станет хуже, а причина будет записана красивыми
словами.

Поэтому разделение жёсткое и проверяется отдельным тестом:

* **величину правки считает движок** по измеренному сдвигу
  (:mod:`iki.selfcorrect.correct`);
* **текст модели** идёт в журнал РЯДОМ с правкой, как объяснение для человека.

Если объяснение верно — оно помогает понять, что чинить в следующий раз
руками. Если неверно — оно ничего не портит, потому что ни на что не влияет.

==========================================================================
МОДЕЛИ НЕ ПОКАЗЫВАЮТ ДАННЫЕ КЛИЕНТА
==========================================================================

Уходит СВОДКА расхождения: что обещали, что вышло, на сколько мимо, в какую
сторону, и список известных событий периода. Ни одной строки выгрузки. Чтобы
объяснить, почему прогноз разошёлся с фактом, содержимое таблицы не нужно.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from .verify import Calibration, Verdict

_SYSTEM = (
    "Тебе дают расхождение прогноза с фактом и список известных событий "
    "периода. Построй ПРИЧИННУЮ ЦЕПОЧКУ: почему рынок повёл себя иначе, чем "
    "ожидалось. Правила: (1) цепочка — последовательность звеньев «что "
    "произошло → к чему привело», 2-5 звеньев; (2) опирайся ТОЛЬКО на "
    "переданные события; если объяснения в них нет, так и скажи — выдуманная "
    "причина хуже отсутствия причины; (3) отдельно назови, что из этого "
    "платформа могла бы учесть заранее, а что нет; (4) числа не предлагай — "
    "величину поправки считает движок, твои числа не используются. "
    "Верни СТРОГИЙ JSON: {\"цепочка\": [\"звено\", ...], \"можно было "
    "учесть\": [\"...\"], \"нельзя было предвидеть\": [\"...\"], "
    "\"уверенность\": \"высокая|средняя|низкая\"}"
)


@dataclass
class Explanation:
    """Причинная цепочка от модели. Влияет на понимание, не на расчёт."""

    chain: List[str] = field(default_factory=list)
    foreseeable: List[str] = field(default_factory=list)
    unforeseeable: List[str] = field(default_factory=list)
    confidence: str = ""
    author: str = "движок"
    note: str = ""

    @property
    def known(self) -> bool:
        return bool(self.chain)

    def text(self) -> str:
        if not self.chain:
            return self.note or "объяснения нет"
        out = " → ".join(self.chain)
        if self.foreseeable:
            out += ". Можно было учесть: " + "; ".join(self.foreseeable)
        if self.unforeseeable:
            out += ". Предвидеть было нельзя: " + "; ".join(self.unforeseeable)
        return out

    def to_dict(self) -> Dict[str, Any]:
        return {"цепочка": list(self.chain),
                "можно было учесть": list(self.foreseeable),
                "нельзя было предвидеть": list(self.unforeseeable),
                "уверенность модели": self.confidence,
                "автор": self.author,
                "влияние на поправку": "нет: величину считает движок",
                "примечание": self.note}


def _digest(verdicts: Sequence[Verdict], cal: Calibration) -> Dict[str, Any]:
    """Сводка расхождения для модели. Без единой строки данных клиента."""
    real = [v for v in verdicts if v.outcome in ("попал", "мимо")]
    return {
        "сверок": len(real),
        "попаданий в интервал": sum(1 for v in real if v.in_interval),
        "заявленная вероятность попадания": round(cal.stated, 3),
        "фактическая доля попаданий": round(cal.observed, 3),
        "средняя ошибка, %": (round(cal.mape, 2) if cal.mape is not None else None),
        "систематический сдвиг": (round(cal.bias, 6)
                                  if cal.bias is not None else None),
        "куда промахиваемся": ("занижаем" if (cal.bias or 0) > 0
                               else "завышаем" if (cal.bias or 0) < 0
                               else "не смещены"),
        "примеры расхождений": [
            {"предмет": v.subject, "обещали": round(v.predicted, 4),
             "вышло": round(v.actual, 4)} for v in real[:5]],
    }


def explain(verdicts: Sequence[Verdict], cal: Calibration, *,
            events: Sequence[str] = (), session: Any = None) -> Explanation:
    """Спросить у модели причинную цепочку расхождения.

    Args:
        verdicts: сверки прогнозов с фактами.
        cal: сводная калибровка.
        events: известные события периода — из архива или макро-контура.
        session: сессия локальной модели.

    Returns:
        :class:`Explanation`. Пустая цепочка — законный исход: модели нет, она
        не ответила, или в событиях объяснения не нашлось.
    """
    e = Explanation()
    from .. import config
    if not config.hypotheses_default():
        e.note = "модель выключена флагом — расхождение осталось без разбора"
        return e
    real = [v for v in verdicts if v.outcome in ("попал", "мимо")]
    if not real:
        e.note = "сверок нет — разбирать нечего"
        return e

    try:
        if session is None:
            from ..llm.session import Budget, LocalSession
            session = LocalSession(budget=Budget(max_calls=2, max_seconds=120.0),
                                   temperature=0.3)
        if not getattr(session, "available", False):
            e.note = "локальной модели на машине нет — расхождение без разбора"
            return e
        usr = json.dumps({"расхождение": _digest(verdicts, cal),
                          "события периода": list(events)[:20]},
                         ensure_ascii=False)
        got = session.ask_json("selfcorrect:delta", _SYSTEM, usr,
                               max_tokens=700, temperature=0.3)
    except Exception:                                   # noqa: BLE001
        e.note = "обращение к модели не удалось — расхождение без разбора"
        return e
    if not getattr(got, "ok", False) or not getattr(got, "data", None):
        e.note = "модель не ответила"
        return e

    d = got.data

    def _lst(key: str, alt: str) -> List[str]:
        v = d.get(key) if isinstance(d.get(key), list) else d.get(alt)
        return [str(x).strip() for x in v if str(x).strip()] if isinstance(v, list) else []

    e.chain = _lst("цепочка", "chain")[:5]
    e.foreseeable = _lst("можно было учесть", "foreseeable")[:5]
    e.unforeseeable = _lst("нельзя было предвидеть", "unforeseeable")[:5]
    e.confidence = str(d.get("уверенность") or d.get("confidence") or "").strip()
    if e.chain:
        e.author = "локальная модель"
        e.note = ("объяснение для человека; величину поправки считает движок "
                  "по измеренному сдвигу")
    else:
        e.note = "модель не нашла объяснения в переданных событиях"
    return e


__all__ = ["Explanation", "explain"]
