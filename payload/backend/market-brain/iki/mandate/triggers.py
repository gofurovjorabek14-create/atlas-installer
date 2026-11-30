# -*- coding: utf-8 -*-
"""Триггеры риска: постоянное наблюдение вместо разовой проверки.

Проверка мандата (:mod:`iki.mandate.policy`) отвечает на вопрос «можно ли это
решение». Триггер отвечает на другой: «не произошло ли что-то, о чём надо
сообщить, пока никто ничего не спрашивал». Между этими вопросами лежит вся
разница между справочником и системой наблюдения.

Три вещи, которые здесь решаются:

* **Гистерезис.** Метрика, дрожащая вокруг порога, породила бы поток
  срабатываний и отмен, и через неделю их перестали бы читать. Порог входа и
  порог выхода разные — как у регулятора в ``engine.market_game.apply_regulator``.
* **Подавление повторов.** Один и тот же сработавший триггер не сообщается
  повторно, пока не остыл. Дубли — главная причина, по которой отключают алерты.
* **Обязательное закрытие.** Триггер, сработавший и не разобранный за срок,
  эскалируется. Незакрытое предупреждение хуже отсутствующего: оно создаёт
  ощущение, что за метрикой следят.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .. import config

#: уровни серьёзности по возрастанию
LEVELS = ("info", "watch", "alarm", "stop")

#: во сколько раз порог выхода мягче порога входа (гистерезис)
HYSTERESIS = 0.85

#: сколько часов триггер молчит после срабатывания
COOLDOWN_HOURS = 24.0

#: за сколько часов несработавшее закрытие поднимается выше
ESCALATE_AFTER_HOURS = 72.0


@dataclass(frozen=True)
class Trigger:
    """Правило наблюдения за одной метрикой."""

    trigger_id: str
    metric: str
    level: str
    threshold: float
    direction: str = "above"          # above | below
    window_hours: float = 24.0
    owner_role: str = "head_of_risk"
    description: str = ""

    def __post_init__(self) -> None:
        if self.level not in LEVELS:
            raise ValueError("неизвестный уровень: %s" % self.level)
        if self.direction not in ("above", "below"):
            raise ValueError("направление: above | below")

    def fires(self, value: float) -> bool:
        return (value > self.threshold if self.direction == "above"
                else value < self.threshold)

    def clears(self, value: float) -> bool:
        """Порог выхода мягче порога входа — иначе будет дребезг."""
        exit_at = (self.threshold * HYSTERESIS if self.direction == "above"
                   else self.threshold / max(HYSTERESIS, 1e-9))
        return (value <= exit_at if self.direction == "above"
                else value >= exit_at)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class TriggerEvent:
    """Факт срабатывания или снятия."""

    trigger_id: str
    metric: str
    level: str
    value: float
    threshold: float
    state: str                 # fired | cleared | escalated | suppressed
    ts: float
    owner_role: str = ""
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class TriggerStore:
    """Состояние триггеров и журнал событий."""

    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root else config.mandate_dir()

    def _state_path(self) -> Path:
        return self.root / "trigger_state.json"

    def _events_path(self) -> Path:
        return self.root / "trigger_events.ndjson"

    def state(self) -> Dict[str, Dict[str, Any]]:
        p = self._state_path()
        if not p.exists():
            return {}
        try:
            with p.open("r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError):
            return {}

    def save_state(self, st: Dict[str, Dict[str, Any]]) -> None:
        p = self._state_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())

    def log(self, ev: TriggerEvent) -> None:
        p = self._events_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(ev.to_dict(), ensure_ascii=False,
                               separators=(",", ":")) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def events(self, limit: int = 200) -> List[Dict[str, Any]]:
        p = self._events_path()
        if not p.exists():
            return []
        out = []
        with p.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        return out[-max(1, limit):]


def evaluate(triggers: Sequence[Trigger], metrics: Dict[str, float],
             *, store: Optional[TriggerStore] = None,
             now: Optional[float] = None,
             cooldown_hours: float = COOLDOWN_HOURS) -> List[TriggerEvent]:
    """Прогнать метрики через триггеры и вернуть НОВЫЕ события.

    Метрика, которой нет во входе, не считается нулём и триггер не запускает:
    отсутствие измерения и измеренный ноль — разные вещи, и путать их здесь
    означало бы поднимать тревогу каждый раз, когда сломался сбор данных.
    """
    now = time.time() if now is None else now
    st = (store.state() if store else {})
    out: List[TriggerEvent] = []

    for t in triggers:
        if t.metric not in metrics:
            continue                      # не измеряли — не судим
        v = float(metrics[t.metric])
        prev = st.get(t.trigger_id, {})
        was_fired = bool(prev.get("fired"))
        last_ts = float(prev.get("last_ts", 0.0))

        if t.fires(v):
            if was_fired:
                if (now - last_ts) / 3600.0 >= ESCALATE_AFTER_HOURS:
                    ev = TriggerEvent(t.trigger_id, t.metric, t.level, v,
                                      t.threshold, "escalated", now,
                                      t.owner_role,
                                      "сработал %0.f ч назад и не закрыт"
                                      % ((now - last_ts) / 3600.0))
                    out.append(ev)
                    st[t.trigger_id] = {"fired": True, "last_ts": now,
                                        "escalated": True}
                continue                  # уже сработал — не дублируем
            if (now - last_ts) / 3600.0 < cooldown_hours and last_ts > 0:
                out.append(TriggerEvent(t.trigger_id, t.metric, t.level, v,
                                        t.threshold, "suppressed", now,
                                        t.owner_role, "период молчания"))
                continue
            st[t.trigger_id] = {"fired": True, "last_ts": now, "escalated": False}
            out.append(TriggerEvent(t.trigger_id, t.metric, t.level, v,
                                    t.threshold, "fired", now, t.owner_role,
                                    t.description))
        elif was_fired and t.clears(v):
            st[t.trigger_id] = {"fired": False, "last_ts": now, "escalated": False}
            out.append(TriggerEvent(t.trigger_id, t.metric, t.level, v,
                                    t.threshold, "cleared", now, t.owner_role,
                                    "метрика вернулась за порог выхода"))

    if store is not None:
        store.save_state(st)
        for ev in out:
            store.log(ev)
    return out


#: Какой ТЕМОЙ меряет каждый сторож. Пусто — тема общая, бывает у всех.
#:
#: Заведено 31.08.2026 по дефекту аудита гран-037. Стартовый набор сторожей
#: был микрофинансовым — предельная долговая нагрузка, просрочка 30+,
#: покрытие ликвидности, концентрация на сообществе заёмщиков, сезонность
#: мигрантских переводов, — и `default_triggers()` про отрасль не спрашивал
#: вовсе. Учебному центру платформа ставила сторожем поток переводов из
#: России: сторож, который не сработает никогда, потому что метрики у него
#: нет, — это не безобидная лишняя строка, а обещание наблюдения, которого
#: нет. Директор видит семь сторожей и считает, что риск под присмотром.
#:
#: Темы берутся из ``industry_profile`` — единственного места, где платформа
#: знает, какая мера у какой отрасли бывает. Своего списка отраслей здесь
#: НЕТ намеренно: расхождение двух списков на этом проекте ловилось восемь
#: раз.
_ТЕМА_СТОРОЖА: Dict[str, str] = {
    "T-DSTI": "ПОРТФЕЛЬ",
    "T-DPD": "ПОРТФЕЛЬ",
    "T-CONC": "ПОРТФЕЛЬ",
    "T-LIQ": "ФОНДИРОВАНИЕ",
    "T-REM": "ФОНДИРОВАНИЕ",
    # Конкурент и регулятор есть у любого бизнеса.
    "T-RIVAL": "",
    "T-REG": "",
}


def _тема_уместна(trigger_id: str, отрасль: Optional[str]) -> bool:
    имя_темы = _ТЕМА_СТОРОЖА.get(trigger_id, "")
    if not имя_темы or not отрасль:
        return True
    try:
        from .. import industry_profile as ип
        тема = getattr(ип, имя_темы)
        return bool(ип.тема_уместна(отрасль, тема))
    except Exception:                                        # noqa: BLE001
        return True                  # спросить не вышло — ведём себя как раньше


def default_triggers(отрасль: Optional[str] = None) -> List[Trigger]:
    """Стартовый набор сторожей ДЛЯ ЭТОЙ ОТРАСЛИ. Пороги задаются при
    развёртывании.

    Отрасль не задана — берётся из профиля клиента; профиль пуст — набор
    полный, платформа не угадывает. Сторож, чья тема отрасли не свойственна,
    не выдаётся: см. :data:`_ТЕМА_СТОРОЖА`.
    """
    if отрасль is None:
        try:
            from ..отрасль_клиента import ключ as _ключ
            отрасль = _ключ() or ""
        except Exception:                                    # noqa: BLE001
            отрасль = ""
    все = [
        Trigger("T-DSTI", "portfolio_dsti_p75", "watch", 0.5,
                description="три четверти выдач подошли к пределу ПДН"),
        Trigger("T-DPD", "dpd30_rate", "alarm", 0.08,
                description="просрочка 30+ вышла за норму"),
        Trigger("T-LIQ", "liquidity_coverage", "stop", 1.1, direction="below",
                owner_role="cro", description="покрытие ликвидности ниже предела"),
        Trigger("T-CONC", "top_community_share", "alarm", 0.06,
                description="концентрация на одном сообществе заёмщиков"),
        Trigger("T-REM", "remittance_flow_yoy", "watch", -0.15, direction="below",
                description="поток переводов упал против прошлого года"),
        Trigger("T-RIVAL", "rival_distress_index", "info", 0.6,
                description="конкурент показывает признаки сжатия"),
        Trigger("T-REG", "reg_tightening_probability", "watch", 0.6,
                owner_role="cro",
                description="вероятность регуляторного ужесточения высока"),
    ]
    return [т for т in все if _тема_уместна(т.trigger_id, отрасль)]


__all__ = ["Trigger", "TriggerEvent", "TriggerStore", "evaluate",
           "default_triggers", "LEVELS", "HYSTERESIS", "COOLDOWN_HOURS",
           "ESCALATE_AFTER_HOURS"]
