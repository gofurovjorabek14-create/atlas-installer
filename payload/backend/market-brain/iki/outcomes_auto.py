# -*- coding: utf-8 -*-
"""Факт «что вышло на самом деле» снимается САМ, из данных клиента.

Зачем. Петля обучения платформы упиралась в ручной ввод: чтобы механизм из
``reference`` стал ``promoted``, нужно 20 закрытых пар «прогноз ↔ факт», а факт
попадал в леджер только через ``POST /api/outcome`` — то есть кто-то должен был
руками заносить исходы. В жизни этого не делает никто, поэтому верхняя ступень
лестницы уверенности была недостижима в принципе, а не «пока не набралось».

Здесь факт берётся оттуда же, откуда платформа берёт всё остальное — из
подключённых данных клиента (леджер приёма, ``iki.integrations.store``).

Как определяется «доля да». Прогноз предсказывает долю согласившихся. В данных
клиента этому соответствует колонка со статусом сделки: выдан/отказ,
оформлен/отменён, approved/rejected. Колонка ищется ПО СОДЕРЖИМОМУ, а не по
имени: у реального клиента она называется `status`, `sostoyanie`, `holat` или
`f_result`, и угадывать её по названию бессмысленно. Берётся та, где доля
распознанных статусов выше всего, и только если распознано большинство значений.

Границы честности:

* окно наблюдения привязано ко времени прогноза: считаются только записи,
  пришедшие ПОСЛЕ него и до конца окна. Иначе «факт» включал бы то, что было
  известно до предсказания;
* мало наблюдений — факта нет. Доля «да» по трём записям не факт, а шум
  (:data:`MIN_OBSERVATIONS`);
* колонка статуса не распознана — модуль честно ничего не пишет и говорит
  почему. Выдумывать исход, которого нет в данных, хуже, чем не учиться;
* источник записи всегда помечен ``auto:<колонка>`` — в леджере видно, что факт
  снят автоматически и по какому полю, а не введён человеком.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .decision.model import OutcomeRecord

#: сколько дней после прогноза считается окном наблюдения. Прогноз не несёт
#: собственного срока (``ForecastRecord`` его не хранит), поэтому окно общее и
#: объявленное, а не угаданное под каждый случай.
OBSERVATION_WINDOW_DAYS = 30

#: меньше этого числа записей в окне — факта не будет. Доля по горстке строк
#: колеблется случайно и обучению вредит сильнее, чем её отсутствие.
MIN_OBSERVATIONS = 20

#: какая доля значений колонки должна распознаваться, чтобы считать её статусом
MIN_RECOGNISED_SHARE = 0.7

_DAY = 86400.0

#: статусы «да» — сделка состоялась. RU/UZ/EN, потому что данные у клиента
#: бывают на всех трёх (см. недавнюю починку приёма русских/узбекских значений).
_YES = [
    r"одобрен\w*", r"выдан\w*", r"оформлен\w*", r"подписан\w*", r"принят\w*",
    r"заключ\w*", r"продан\w*", r"куплен\w*", r"оплачен\w*", r"успешн\w*",
    r"актив\w*", r"да", r"согласн\w*", r"исполнен\w*", r"завершен\w*", r"завершён\w*",
    r"tasdiqlan\w*", r"berildi", r"rasmiylashtiril\w*", r"ha", r"faol",
    r"approved?", r"issued", r"signed", r"accepted", r"won", r"closed[ _-]?won",
    r"active", r"paid", r"success\w*", r"completed", r"yes", r"true",
]
#: статусы «нет» — сделка не состоялась
_NO = [
    r"отказ\w*", r"отклонен\w*", r"отклонён\w*", r"отменен\w*", r"отменён\w*",
    r"аннулирован\w*", r"не\s*выдан\w*", r"нет", r"провален\w*", r"просрочен\w*",
    r"возврат\w*", r"неуспешн\w*",
    r"rad\s*etil\w*", r"bekor\w*", r"yo'q", r"yoq",
    r"rejected?", r"declined?", r"cancell?ed", r"lost", r"closed[ _-]?lost",
    r"failed", r"expired", r"refunded", r"no", r"false",
]

_YES_RE = re.compile(r"^\s*(?:" + "|".join(_YES) + r")\s*$", re.IGNORECASE | re.UNICODE)
_NO_RE = re.compile(r"^\s*(?:" + "|".join(_NO) + r")\s*$", re.IGNORECASE | re.UNICODE)


def classify(value: Any) -> Optional[bool]:
    """Одно значение → да / нет / не распознано.

    Булев тип берётся как есть. Числа: ровно 1 и 0 — да и нет; всё остальное
    числовое НЕ статус (сумма 1500 не означает «да»).
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if value == 1:
            return True
        if value == 0:
            return False
        return None
    if not isinstance(value, str) or not value.strip():
        return None
    if _YES_RE.match(value):
        return True
    if _NO_RE.match(value):
        return False
    return None


@dataclass
class OutcomeField:
    """Найденная колонка статуса и то, насколько ей можно верить."""
    name: str = ""
    recognised: int = 0
    total: int = 0
    yes: int = 0
    no: int = 0

    @property
    def share_recognised(self) -> float:
        return (self.recognised / self.total) if self.total else 0.0

    @property
    def found(self) -> bool:
        return bool(self.name)

    def to_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "recognised": self.recognised,
                "total": self.total, "yes": self.yes, "no": self.no,
                "share_recognised": round(self.share_recognised, 4)}


def detect_outcome_field(rows: Sequence[Dict[str, Any]]) -> OutcomeField:
    """Найти колонку статуса ПО СОДЕРЖИМОМУ.

    Требуется и распознаваемость (:data:`MIN_RECOGNISED_SHARE`), и наличие ОБОИХ
    исходов: колонка, где всё «да», статусом не является — так выглядит,
    например, флаг «запись активна», и доля «да» по ней всегда 100%.
    """
    if not rows:
        return OutcomeField()
    names: List[str] = []
    for row in rows:
        for k in row:
            if k not in names:
                names.append(k)
    best = OutcomeField()
    for name in names:
        f = OutcomeField(name=name)
        for row in rows:
            if name not in row:
                continue
            f.total += 1
            verdict = classify(row.get(name))
            if verdict is None:
                continue
            f.recognised += 1
            if verdict:
                f.yes += 1
            else:
                f.no += 1
        if f.share_recognised < MIN_RECOGNISED_SHARE:
            continue
        if not (f.yes and f.no):
            continue
        if f.recognised > best.recognised:
            best = f
    return best


def _rows_in_window(records: Sequence[Dict[str, Any]], since: float,
                    until: float) -> List[Dict[str, Any]]:
    """Записи приёма, пришедшие в окно наблюдения. Свойства, не сырые записи."""
    out = []
    for r in records:
        if not isinstance(r, dict):
            continue
        ts = float(r.get("fetched_at", 0.0) or 0.0)
        if ts <= 0 or ts < since or ts > until:
            continue
        props = r.get("props")
        if isinstance(props, dict) and props:
            out.append(props)
    return out


@dataclass
class AutoOutcomeReport:
    """Честный итог прохода: что записано, что пропущено и ПОЧЕМУ."""
    geo: str = ""
    recorded: List[str] = field(default_factory=list)
    skipped: Dict[str, str] = field(default_factory=dict)
    field_used: Dict[str, Any] = field(default_factory=dict)
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"geo": self.geo, "recorded": list(self.recorded),
                "skipped": dict(self.skipped), "field_used": dict(self.field_used),
                "note": self.note}


def observed_yes_rate(rows: Sequence[Dict[str, Any]], field_name: str
                      ) -> Tuple[Optional[float], int]:
    """Доля «да» по колонке статуса. ``(None, n)``, если считать не по чему."""
    yes = no = 0
    for row in rows:
        verdict = classify(row.get(field_name))
        if verdict is True:
            yes += 1
        elif verdict is False:
            no += 1
    n = yes + no
    if n == 0:
        return None, 0
    return yes / n, n


def record_outcomes(geo: str, *, decision_store: Any = None,
                    records: Optional[Sequence[Dict[str, Any]]] = None,
                    now: Optional[float] = None,
                    window_days: int = OBSERVATION_WINDOW_DAYS,
                    min_observations: int = MIN_OBSERVATIONS
                    ) -> AutoOutcomeReport:
    """Снять факты по всем прогнозам, чьё окно наблюдения истекло.

    Идемпотентно: прогноз, у которого факт уже есть, второй раз не трогается.
    """
    now = time.time() if now is None else now
    rep = AutoOutcomeReport(geo=geo.upper())

    if decision_store is None:
        from .decision.store import DecisionStore
        decision_store = DecisionStore()
    if records is None:
        try:
            from .integrations.store import IntegrationStore
            records = IntegrationStore().ingest_log()
        except Exception as e:
            rep.note = f"леджер приёма недоступен: {type(e).__name__}: {e}"
            return rep

    forecasts = decision_store.load_forecasts(geo)
    if not forecasts:
        rep.note = "прогнозов по этому гео ещё нет"
        return rep
    done = {o.prediction_id for o in decision_store.load_outcomes(geo)}
    window = max(1, int(window_days)) * _DAY

    pending = [fc for fc in forecasts
               if fc.prediction_id not in done
               and float(fc.created_at or 0.0) > 0
               and now >= float(fc.created_at) + window]
    if not pending:
        rep.note = "нет прогнозов с истёкшим окном наблюдения"
        return rep

    # колонка статуса ищется один раз по всему массиву: она у клиента одна и та
    # же, а по узкому окну её распознавание было бы неустойчивым
    all_props = [r.get("props") for r in records
                 if isinstance(r, dict) and isinstance(r.get("props"), dict)]
    detected = detect_outcome_field([p for p in all_props if p])
    rep.field_used = detected.to_dict()
    if not detected.found:
        rep.note = ("в подключённых данных не найдена колонка со статусом сделки "
                    "(выдан/отказ, approved/rejected) — факт снять не из чего")
        return rep

    for fc in pending:
        start = float(fc.created_at)
        rows = _rows_in_window(records, start, start + window)
        rate, n = observed_yes_rate(rows, detected.name)
        if rate is None:
            rep.skipped[fc.prediction_id] = "в окне нет записей со статусом"
            continue
        if n < min_observations:
            rep.skipped[fc.prediction_id] = (
                f"мало наблюдений в окне: {n} < {min_observations}")
            continue
        decision_store.append_outcome(geo, OutcomeRecord(
            prediction_id=fc.prediction_id, actual_yes_rate=round(rate, 6),
            sample_scope=fc.sample_scope, actual_n=n,
            source=f"auto:{detected.name}", observed_at=now))
        rep.recorded.append(fc.prediction_id)
    return rep


def record_all(*, decision_store: Any = None,
               records: Optional[Sequence[Dict[str, Any]]] = None,
               now: Optional[float] = None,
               window_days: int = OBSERVATION_WINDOW_DAYS
               ) -> List[AutoOutcomeReport]:
    """Пройти по всем гео, где есть прогнозы."""
    if decision_store is None:
        from .decision.store import DecisionStore
        decision_store = DecisionStore()
    geos = sorted({p.name.split(".")[0]
                   for p in decision_store.root.glob("*.forecasts.ndjson")}) \
        if hasattr(decision_store, "root") else []
    return [record_outcomes(g, decision_store=decision_store, records=records,
                            now=now, window_days=window_days) for g in geos]


__all__ = ["classify", "detect_outcome_field", "observed_yes_rate",
           "record_outcomes", "record_all", "OutcomeField", "AutoOutcomeReport",
           "OBSERVATION_WINDOW_DAYS", "MIN_OBSERVATIONS"]
