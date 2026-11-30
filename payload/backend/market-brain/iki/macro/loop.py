# -*- coding: utf-8 -*-
"""Замыкание петли: предупреждение → прогноз → факт → разбор расхождения → граф.

Без этого модуля контур макро-разведки был бы генератором убедительных мнений,
которые никто никогда не проверяет. Здесь каждое выпущенное предупреждение
превращается в ПРОВЕРЯЕМОЕ утверждение с датой:

1. **Прогноз.** Из предупреждения выделяется то, что можно измерить локально:
   какая метрика (колонка клиента), в каком разрезе, в какую сторону и на
   сколько сдвинется к концу горизонта события. Записывается append-only —
   переписать задним числом нельзя.
2. **Факт.** Когда окно истекло, значение берётся из ТЕХ ЖЕ локальных данных
   тем же способом — не из новостей и не из памяти модели.
3. **Разбор расхождения.** Ошибка раскладывается по осям, которыми и была
   построена связь: предмет / география / время / величина. Это и есть ответ
   на вопрос «почему не сбылось», а не констатация «не сбылось».
4. **Возврат в граф.** Цепочка «макро-событие → канал → метрика клиента»
   уходит в причинный граф как механизм-КАНДИДАТ.

Инвариант честности не имеет здесь исключения. Механизм из макро-цепочки
входит ``candidate`` и не влияет на выдачу; до ``reference`` его поднимают
только L3-предохранители, до ``promoted`` — только реальные исходы через уже
существующий L4 (``iki.brain.apprentice``). Никакого «наш контур сам себе
подтвердил» — иначе платформа училась бы на собственных мнениях.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .. import config
from .exposure import ClientExposure
from .recommend import MacroAdvisory

_DAY = 86400.0

#: насколько наблюдаемый сдвиг должен превысить шум, чтобы считаться сдвигом
#: вообще. Ниже этого — «ничего не произошло», и это отдельный исход, не промах.
_NOISE_BAND = 0.02

#: сколько подтверждённых исходов одного направления нужно, чтобы цепочка
#: перестала быть разовым совпадением. Меньше — не свидетельство, а анекдот.
MIN_OUTCOMES_FOR_LESSON = 3


@dataclass
class MacroPrediction:
    """Прогноз, выпущенный вместе с предупреждением. Проверяемый и датированный."""

    prediction_id: str
    advisory_id: str
    event_id: str
    channel: str                      # какой канал воздействия проверяем
    metric_field: str                 # колонка клиента, по которой меряем
    metric_scope: str = ""            # разрез (регион), "" = вся метрика
    baseline_value: float = 0.0       # значение на момент выпуска
    expected_direction: int = 0       # +1 | -1 — куда ждём сдвиг
    expected_low: float = 0.0         # ожидаемый |сдвиг|, нижняя граница
    expected_high: float = 0.0
    horizon_days: int = 0
    created_at: float = 0.0
    settle_after: float = 0.0         # когда окно истекает
    #: причинное утверждение, которое проверяется этим прогнозом
    cause_key: str = ""
    effect_key: str = ""
    status: str = "open"              # open | settled

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "MacroPrediction":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class MacroOutcome:
    """Факт + разбор расхождения. Хранится рядом с прогнозом, не вместо него."""

    prediction_id: str
    actual_value: float = 0.0
    actual_delta: float = 0.0         # относительный сдвиг к baseline
    observed_direction: int = 0
    direction_hit: bool = False
    magnitude_hit: bool = False       # попал ли сдвиг в ожидаемую полосу
    verdict: str = "miss"             # hit | partial | miss | no_move | no_data
    variance: Dict[str, Any] = field(default_factory=dict)   # разбор по осям
    observed_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "MacroOutcome":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in known})


class MacroPredictionStore:
    """Append-only NDJSON: прогнозы и исходы. Тот же стиль, что остальные
    хранилища платформы (``decision/store.py``, ``api/users.py``)."""

    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root else config.macro_dir()
        self._predictions = self.root / "predictions.ndjson"
        self._outcomes = self.root / "outcomes.ndjson"

    def _append(self, path: Path, obj: Dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")

    def _read(self, path: Path) -> List[Dict[str, Any]]:
        if not path.exists():
            return []
        out = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out

    # -- прогнозы ---------------------------------------------------------
    def append_prediction(self, p: MacroPrediction) -> str:
        """Идемпотентно по ``prediction_id``: повторный выпуск того же
        предупреждения не плодит второй прогноз и не портит статистику."""
        if any(r.get("prediction_id") == p.prediction_id
               for r in self._read(self._predictions)):
            return p.prediction_id
        self._append(self._predictions, p.to_dict())
        return p.prediction_id

    def all_predictions(self) -> List[MacroPrediction]:
        # последняя запись по id побеждает (статус переписывается новой строкой)
        by_id: Dict[str, Dict[str, Any]] = {}
        for r in self._read(self._predictions):
            by_id[r.get("prediction_id", "")] = r
        return [MacroPrediction.from_dict(r) for r in by_id.values()]

    def open_predictions(self) -> List[MacroPrediction]:
        settled = {o.prediction_id for o in self.all_outcomes()}
        return [p for p in self.all_predictions()
                if p.status == "open" and p.prediction_id not in settled]

    def due_predictions(self, now: float) -> List[MacroPrediction]:
        return [p for p in self.open_predictions() if now >= p.settle_after]

    def mark_settled(self, prediction_id: str) -> None:
        for p in self.all_predictions():
            if p.prediction_id == prediction_id:
                p.status = "settled"
                self._append(self._predictions, p.to_dict())
                return

    # -- исходы -----------------------------------------------------------
    def append_outcome(self, o: MacroOutcome) -> None:
        self._append(self._outcomes, o.to_dict())

    def all_outcomes(self) -> List[MacroOutcome]:
        by_id: Dict[str, Dict[str, Any]] = {}
        for r in self._read(self._outcomes):
            by_id[r.get("prediction_id", "")] = r
        return [MacroOutcome.from_dict(r) for r in by_id.values()]

    def settled_pairs(self) -> List[tuple]:
        preds = {p.prediction_id: p for p in self.all_predictions()}
        return [(preds[o.prediction_id], o) for o in self.all_outcomes()
                if o.prediction_id in preds]

    # -- очередь исходящих обобщений --------------------------------------
    # Та же модель, что у обучающего сигнала прогноз↔факт (telemetry_store):
    # отметка о доставке лежит ОТДЕЛЬНО от самих данных, поэтому недоступный
    # приёмник ничего не теряет — запись просто повторится в следующий цикл.
    @property
    def _sent_path(self) -> Path:
        return self.root / "synced.txt"

    def synced_ids(self) -> set:
        if not self._sent_path.exists():
            return set()
        return {line.strip() for line in
                self._sent_path.read_text(encoding="utf-8").splitlines()
                if line.strip()}

    def unsynced_pairs(self) -> List[tuple]:
        done = self.synced_ids()
        return [(p, o) for p, o in self.settled_pairs()
                if p.prediction_id not in done]

    def mark_synced(self, ids: Any) -> int:
        """Идемпотентно: повторная отметка того же id дубля не создаёт."""
        already = self.synced_ids()
        fresh = [str(i) for i in ids if i and str(i) not in already]
        if not fresh:
            return 0
        self.root.mkdir(parents=True, exist_ok=True)
        with self._sent_path.open("a", encoding="utf-8") as f:
            for i in fresh:
                f.write(i + "\n")
        return len(fresh)


# ==========================================================================
# 1. Предупреждение → прогноз
# ==========================================================================
#: канал воздействия → сторона, в которую он двигает ведущую метрику клиента.
#: Издержки и трение вверх → выручка/объём под давлением вниз, и наоборот.
_CHANNEL_TO_METRIC_SIGN: Dict[str, int] = {
    "cost.energy": -1, "cost.materials": -1, "cost.finance": -1,
    "logistics.leadtime": -1, "logistics.cost": -1, "regulation.burden": -1,
    "supply.availability": +1, "demand.consumer": +1, "fx.local": +1,
}


def to_prediction(advisory: MacroAdvisory, exposure: ClientExposure, *,
                  now: Optional[float] = None) -> Optional[MacroPrediction]:
    """Превратить предупреждение в проверяемый прогноз.

    ``None``, если проверять нечем: без числовой метрики клиента «сбылось или
    нет» — вопрос вкуса, а такой петли обучения быть не должно.
    """
    if not exposure.value_field or exposure.total_value <= 0:
        return None
    if not advisory.channels:
        return None
    now = time.time() if now is None else now
    channel = max(advisory.channels, key=lambda k: abs(advisory.channels[k]))
    pressure = advisory.channels[channel]
    metric_sign = _CHANNEL_TO_METRIC_SIGN.get(channel, 0)
    if metric_sign == 0 or abs(pressure) < 1e-9:
        return None
    # знак давления × сторона канала: подорожание энергии (pressure>0, −1)
    # давит метрику вниз; удешевление (pressure<0) — вверх
    direction = 1 if (pressure * metric_sign) > 0 else -1

    scope = ""
    base = exposure.total_value
    # если событие разложилось по гео — меряем ИМЕННО задетый срез, иначе
    # реальный сдвиг утонет в остальной географии
    exposed_geos = [g for g in advisory.matched_geos if g in exposure.value_by_geo]
    if exposed_geos:
        scope = sorted(exposed_geos)[0]
        base = exposure.value_by_geo.get(scope, base)
    if base <= 0:
        return None

    horizon = max(1, int(advisory.horizon_days))
    return MacroPrediction(
        prediction_id=f"mp_{advisory.advisory_id}",
        advisory_id=advisory.advisory_id, event_id=advisory.event_id,
        channel=channel, metric_field=exposure.value_field, metric_scope=scope,
        baseline_value=base, expected_direction=direction,
        expected_low=(advisory.impact_low / base) if base else 0.0,
        expected_high=(advisory.impact_high / base) if base else 0.0,
        horizon_days=horizon, created_at=now,
        settle_after=now + horizon * _DAY,
        cause_key=f"macro.{channel}", effect_key="yes_rate")


# ==========================================================================
# 2. Факт + 3. разбор расхождения
# ==========================================================================
def observe(prediction: MacroPrediction, exposure: ClientExposure, *,
            now: Optional[float] = None) -> MacroOutcome:
    """Снять факт из ТЕХ ЖЕ локальных данных и разобрать расхождение."""
    now = time.time() if now is None else now
    out = MacroOutcome(prediction_id=prediction.prediction_id, observed_at=now)

    if exposure.value_field != prediction.metric_field or exposure.total_value <= 0:
        out.verdict = "no_data"
        out.variance = {"reason": "метрика прогноза недоступна в текущих данных",
                        "expected_field": prediction.metric_field,
                        "actual_field": exposure.value_field}
        return out

    actual = (exposure.value_by_geo.get(prediction.metric_scope, 0.0)
              if prediction.metric_scope else exposure.total_value)
    out.actual_value = actual
    if prediction.baseline_value <= 0:
        out.verdict = "no_data"
        out.variance = {"reason": "база прогноза нулевая — сравнивать не с чем"}
        return out

    delta = (actual - prediction.baseline_value) / prediction.baseline_value
    out.actual_delta = round(delta, 6)
    out.observed_direction = 0 if abs(delta) < _NOISE_BAND else (1 if delta > 0 else -1)
    out.direction_hit = out.observed_direction == prediction.expected_direction

    band_low = min(abs(prediction.expected_low), abs(prediction.expected_high))
    band_high = max(abs(prediction.expected_low), abs(prediction.expected_high))
    out.magnitude_hit = band_low <= abs(delta) <= band_high

    if out.observed_direction == 0:
        out.verdict = "no_move"
    elif out.direction_hit and out.magnitude_hit:
        out.verdict = "hit"
    elif out.direction_hit:
        out.verdict = "partial"
    else:
        out.verdict = "miss"
    out.variance = _variance_analysis(prediction, out, band_low, band_high)
    return out


def _variance_analysis(p: MacroPrediction, o: MacroOutcome,
                       band_low: float, band_high: float) -> Dict[str, Any]:
    """Почему разошлось — по тем же осям, которыми связь и строилась.

    Смысл не в ярлыке «промах», а в указании, ЧТО чинить: связь предмета,
    географию, горизонт или полосу величины.
    """
    notes: List[str] = []
    culprit = "none"
    if o.verdict == "no_move":
        culprit = "subject"
        notes.append(f"метрика не сдвинулась за пределы шума (±{_NOISE_BAND:.0%}) — "
                     f"канал «{p.channel}» до неё, похоже, не доходит")
    elif o.verdict == "miss":
        culprit = "subject"
        notes.append(f"сдвиг пошёл в противоположную сторону "
                     f"({o.actual_delta:+.2%} при ожидании "
                     f"{'роста' if p.expected_direction > 0 else 'снижения'}) — "
                     f"направление канала «{p.channel}» для этого клиента неверно")
    elif o.verdict == "partial":
        culprit = "magnitude"
        if abs(o.actual_delta) < band_low:
            notes.append(f"направление верное, но сила меньше нижней границы "
                         f"({abs(o.actual_delta):.2%} < {band_low:.2%}) — полоса завышена")
        else:
            notes.append(f"направление верное, но сила выше верхней границы "
                         f"({abs(o.actual_delta):.2%} > {band_high:.2%}) — полоса занижена")
    if p.horizon_days <= 7 and o.verdict in ("no_move", "partial"):
        notes.append("горизонт короткий: эффект мог не успеть проявиться в метрике")
        if culprit == "subject":
            culprit = "temporal"
    if p.metric_scope == "" and o.verdict in ("no_move", "miss"):
        notes.append("мерили всю метрику целиком: локальный эффект мог утонуть "
                     "в остальной географии")
        culprit = "spatial" if culprit == "subject" else culprit
    return {"culprit": culprit, "notes": notes,
            "expected_band": [round(band_low, 6), round(band_high, 6)],
            "observed": o.actual_delta}


def settle_due(store: MacroPredictionStore,
               exposure_fn: Callable[[], ClientExposure], *,
               now: Optional[float] = None) -> List[tuple]:
    """Закрыть все прогнозы, чьё окно истекло. Возвращает пары (прогноз, исход)."""
    now = time.time() if now is None else now
    due = store.due_predictions(now)
    if not due:
        return []
    exposure = exposure_fn()
    pairs = []
    for p in due:
        o = observe(p, exposure, now=now)
        store.append_outcome(o)
        store.mark_settled(p.prediction_id)
        pairs.append((p, o))
    return pairs


# ==========================================================================
# 4. Возврат в причинный граф — только кандидатом
# ==========================================================================
def lessons_from_outcomes(store: MacroPredictionStore, *,
                          min_outcomes: int = MIN_OUTCOMES_FOR_LESSON
                          ) -> List[Dict[str, Any]]:
    """Сгруппировать закрытые цепочки по каналу и отдать те, что накопили
    достаточно ОДНОНАПРАВЛЕННЫХ подтверждений.

    Разовое совпадение уроком не становится: три исхода — минимальная планка,
    ниже которой это анекдот, а не свидетельство.
    """
    by_channel: Dict[str, List[tuple]] = {}
    for p, o in store.settled_pairs():
        if o.verdict in ("no_data",):
            continue
        by_channel.setdefault(p.channel, []).append((p, o))

    out: List[Dict[str, Any]] = []
    for channel, pairs in sorted(by_channel.items()):
        if len(pairs) < min_outcomes:
            continue
        confirmed = [(p, o) for p, o in pairs if o.direction_hit]
        if len(confirmed) < min_outcomes:
            continue
        signs = {p.expected_direction for p, _ in confirmed}
        if len(signs) != 1:
            continue           # направление не устоялось — учить нечему
        sign = signs.pop()
        deltas = [abs(o.actual_delta) for _p, o in confirmed]
        mag = sum(deltas) / len(deltas)
        out.append({
            "cause_key": f"macro.{channel}",
            "effect_key": "yes_rate",
            "discipline": 9,                 # экономика
            "mtype": "economic",
            "sign": int(sign),
            "form": "linear",
            "magnitude": round(mag, 6),
            # интервал широкий намеренно: это наблюдение по горстке исходов
            "magnitude_sd": round(mag * 0.8, 6),
            "n_outcomes": len(confirmed),
            "evidence": [p.prediction_id for p, _ in confirmed][:10],
        })
    return out


def feed_causal_graph(store: MacroPredictionStore, *,
                      lesson_store: Any = None,
                      min_outcomes: int = MIN_OUTCOMES_FOR_LESSON
                      ) -> Dict[str, Any]:
    """Отдать накопленные цепочки в петлю ученичества — КАНДИДАТАМИ.

    Ничего не публикует в активный граф сам: механизм-кандидат инертен по
    инварианту, а поднять его до ``reference`` вправе только L3-предохранители
    (``apprentice.screen_and_publish``), до ``promoted`` — только реальные
    исходы леджера (``apprentice.promote_by_attribution``). Контур макро-
    разведки не имеет права подтверждать сам себя.
    """
    from ..brain.apprentice import capture, stage_mechanism

    claims = lessons_from_outcomes(store, min_outcomes=min_outcomes)
    staged: List[Any] = []
    for claim in claims:
        lesson = capture(
            call_site="macro.loop.outcome_attribution",
            scenario_hash=claim["cause_key"],
            structured_output=claim,
            input_digest=",".join(claim["evidence"]),
            store=lesson_store, extractor="macro_loop")
        m = stage_mechanism(lesson)
        if m is not None:
            staged.append(m)
    return {"claims": claims, "staged": staged,
            "note": ("механизмы записаны КАНДИДАТАМИ и на выдачу не влияют; "
                     "reference — только через предохранители, promoted — "
                     "только через реальные исходы леджера")}


__all__ = ["MacroPrediction", "MacroOutcome", "MacroPredictionStore",
           "to_prediction", "observe", "settle_due", "lessons_from_outcomes",
           "feed_causal_graph", "MIN_OUTCOMES_FOR_LESSON"]
