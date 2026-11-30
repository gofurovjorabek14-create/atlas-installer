# -*- coding: utf-8 -*-
"""Текущее макро-состояние — то, чем контур влияет на прогноз, а не только на ленту.

Зачем отдельный модуль. Выученный макро-механизм доходил до уровня
``reference``, но его вклад в обычном сценарии Атласа был РОВНО НОЛЬ: причина
такого механизма — ключ вида ``macro.cost.materials``, а в рут-вектор сценария
попадают только шесть канонических рутов движка. Механизм существовал, был
активен по уровню и молчал всегда. Здесь берётся недостающее звено: живые
предупреждения сворачиваются в давление по каналам, и это давление входит в
рут-вектор наравне с ключевой ставкой и ценовым рычагом.

Три свойства, без которых этому нельзя было бы доверять:

* **Живые, а не все.** Учитывается только предупреждение, чей горизонт ЕЩЁ НЕ
  истёк. Событие двухмесячной давности с горизонтом 14 дней перестаёт давить
  само, без чистки хранилища.
* **Пусто значит пусто.** Нет предупреждений — состояние пустое, рут-вектор не
  меняется ни на бит, и все прежние числа платформы остаются прежними. Именно
  поэтому впрыск безопасно включён всегда: он проявляется ровно тогда, когда
  снаружи действительно что-то происходит.
* **Затухание по свежести.** Давление события падает линейно к концу его
  горизонта: новость, действующая ещё день, не может весить столько же,
  сколько вчерашняя с месячным горизонтом.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Sequence

#: сколько предупреждений максимум учитывается (самые свежие). Защита от того,
#: что новостной шквал по одной теме перевесит всё остальное.
MAX_ADVISORIES = 50


def _freshness(advisory: Any, now: float) -> float:
    """Доля горизонта, которая ЕЩЁ не истекла: 1.0 сразу, 0.0 на исходе."""
    horizon = max(1, int(getattr(advisory, "horizon_days", 0) or 0))
    created = float(getattr(advisory, "created_at", 0.0) or 0.0)
    if created <= 0:
        return 0.0
    elapsed_days = (now - created) / 86400.0
    if elapsed_days < 0:
        return 1.0
    return max(0.0, 1.0 - elapsed_days / horizon)


def state_from_advisories(advisories: Sequence[Any], *,
                          now: Optional[float] = None) -> Dict[str, float]:
    """Живые предупреждения → давление по каналам ``macro.<канал>``.

    Вклады по одному каналу СУММИРУЮТСЯ и ограничиваются ±1: два события,
    давящие в одну сторону, сильнее одного, но никакая серия новостей не
    превращается в бесконечное давление.
    """
    now = time.time() if now is None else now
    ordered = sorted(advisories,
                     key=lambda a: -float(getattr(a, "created_at", 0.0) or 0.0))
    acc: Dict[str, float] = {}
    for adv in ordered[:MAX_ADVISORIES]:
        weight = _freshness(adv, now)
        if weight <= 0:
            continue
        # уверенность корреляции — часть веса: слабо связанное с клиентом
        # событие не имеет права двигать его прогноз наравне с уверенным
        weight *= max(0.0, min(1.0, float(getattr(adv, "confidence", 0.0) or 0.0)))
        if weight <= 0:
            continue
        for channel, pressure in (getattr(adv, "channels", None) or {}).items():
            key = f"macro.{channel}"
            acc[key] = acc.get(key, 0.0) + float(pressure) * weight
    return {k: round(max(-1.0, min(1.0, v)), 6)
            for k, v in sorted(acc.items()) if abs(v) > 1e-9}


def current_state(event_store: Any = None, *,
                  now: Optional[float] = None) -> Dict[str, float]:
    """Макро-состояние из ленты событий. Ошибка чтения → пусто, не исключение.

    Прогноз не должен падать оттого, что контур макро-разведки чем-то занят
    или выключен: пустое состояние означает «ничего не добавляем», и это
    ровно прежнее поведение платформы.
    """
    from .recommend import MacroAdvisory
    try:
        if event_store is None:
            from ..events import EventStore
            event_store = EventStore()
        events = event_store.recent() if hasattr(event_store, "recent") else []
    except Exception:
        return {}
    advisories: List[Any] = []
    for ev in events:
        rec = (ev.get("recommendation") if isinstance(ev, dict)
               else getattr(ev, "recommendation", None))
        if not isinstance(rec, dict) or not rec.get("advisory_id"):
            continue
        try:
            advisories.append(MacroAdvisory.from_dict(rec))
        except Exception:
            continue
    return state_from_advisories(advisories, now=now)


def inject(roots: Dict[str, float], event_store: Any = None, *,
           now: Optional[float] = None) -> Dict[str, float]:
    """Добавить макро-состояние к рут-вектору сценария (не затирая заданное).

    Единственная точка, откуда макро попадает в прогноз. Уже проставленный
    вызывающим кодом ключ НЕ переписывается: явно заданный сценарий сильнее
    фонового состояния — иначе «что если» перестал бы быть «что если».
    """
    from .. import config
    if not config.macro_default():
        return roots
    state = current_state(event_store, now=now)
    for key, value in state.items():
        roots.setdefault(key, value)
    return roots


__all__ = ["current_state", "state_from_advisories", "inject", "MAX_ADVISORIES"]
