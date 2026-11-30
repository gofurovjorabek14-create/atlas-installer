"""Настоящий мозг Iki на месте reference-обогатителя (уровень 2).

`RuleBasedEnricher` (enrich.py) — беззависимая заглушка кросс-слойных правил. Здесь
её место занимает НАСТОЯЩИЙ аналитический движок Iki: его накопленные «механизмы»
(причинно-следственный граф дисциплин) интерпретируют кросс-слойный сигнал через
ансамбль линз, поднимая согласие/конфликт перспектив — инсайт, которого не даёт ни
одно правило.

Iki — тяжёлая опциональная зависимость (как YOLO/ruBERT/EasyOCR в локаторах):
подключается лениво, только когда реально нужен реальный движок. Без него остаётся
заглушка. Контур между iki_core и Iki — узкий Protocol `BrainBackend`, поэтому:

  * iki_core не тянет Iki в импорт (фундамент остаётся беззависимым, stdlib-only);
  * бэкенд мокается в тестах (реальная установка Iki не нужна для проверки маппинга);
  * реальный вызов — `iki.brain.lenses.run_ensemble(mechanisms, roots)` над активными
    механизмами (`iki.brain.stores.MechanismStore.load_active`) — настоящий, не выдуманный.

Приватность не меняется: на вход идёт уже обезличенный кросс-слойный сигнал
(измерение, не личность); мозг лишь интерпретирует агрегаты.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Mapping, Protocol

from iki_core.fusion.correlate import CrossSignal
from iki_core.fusion.enrich import Insight   # IkiBrainEnricher структурно реализует BrainEnricher


# ---------------------------------------------------------------------------
# Узкий контур к мозгу Iki
# ---------------------------------------------------------------------------
class BrainBackend(Protocol):
    """Ровно то, что нужно обогатителю от «мозга».

    Реализация по умолчанию (`IkiBrainBackend`) оборачивает реальный движок Iki;
    в тестах подставляется фейковый бэкенд с тем же контуром — без установки Iki."""

    def baseline(self) -> Mapping[str, float]:
        """Do-baseline (`reference_vector`): валидные канонические руты + опорные
        значения. Ключи — единственный словарь допустимых возмущений."""
        ...

    def interpret(self, roots: dict[str, float]) -> dict:
        """Прогнать возмущение сценария через ансамбль линз → сводка
        (`run_ensemble`: consensus_direction / conflict / views / signal)."""
        ...


# Карта «слой → {канонический рут: вес}»: какое операционное возмущение слоя двигает
# какой канонический драйвер мозга. Ключи-руты — РЕАЛЬНЫЕ канонические имена движка
# Iki (do-baseline `iki.causal.graph.reference_vector`, сверено с установленным Iki):
#   market.trust · media.sentiment · price_change · market.competitor_rate_rel ·
#   central_bank.policy_rate · central_bank.inflation_rate.
# Значения — стартовая эвристика для reference-модели Iki; продакшн переопределяет
# доменной картой под свой контур. Руты, которых нет в do-baseline конкретной версии
# Iki, тихо отбрасываются (мозг честно молчит по непотревоженным причинам — не выдумывает).
DEFAULT_LAYER_ROOTS: dict[str, dict[str, float]] = {
    "physical": {"media.sentiment": 0.30},                       # физактивность → спрос/сентимент
    "digital": {"market.trust": 0.30},                           # цифровая вовлечённость → доверие
    "brain": {"price_change": 0.15, "market.competitor_rate_rel": 0.15, "media.sentiment": 0.10},
    "content": {"market.trust": 0.15},                           # качество контента → доверие
    "control": {"central_bank.policy_rate": 0.15},               # управляющий слой → политика
}

_INTENSITY_SCALE = 10.0   # мягкое насыщение интенсивности слоя в [0,1)


def _layer_intensity(signals) -> float:
    """Обезличенная интенсивность слоя по измерению: субъекты + события,
    сжатая в [0,1) насыщением (крупные и малые группы соизмеримы)."""
    subj = sum((s.subject_count or 0) for s in signals)
    events = sum(s.metrics.get("count", 0.0) or s.metrics.get("event_count", 0.0)
                 for s in signals)
    raw = float(subj) + float(events)
    return raw / (raw + _INTENSITY_SCALE)   # 0 при пустом, → 1 при большом


def default_roots_of(cross: CrossSignal, baseline: Mapping[str, float],
                     layer_roots: Mapping[str, Mapping[str, float]] = DEFAULT_LAYER_ROOTS,
                     ) -> dict[str, float]:
    """Кросс-слойный сигнал → возмущение канонических рутов (вход мозга Iki).

    Возмущается только то, что настроено в `layer_roots` И существует в do-baseline;
    остальное отбрасывается — никаких выдуманных драйверов. Пусто на входе → пусто
    на выходе → мозг молчит (это честно, а не «ничего не нашлось»)."""
    roots: dict[str, float] = {}
    for layer, sigs in cross.by_layer.items():
        weights = layer_roots.get(layer)
        if not weights:
            continue
        intensity = _layer_intensity(sigs)
        if intensity <= 0.0:
            continue
        for root, weight in weights.items():
            if root not in baseline:          # нет такого рута — не выдумываем
                continue
            base = float(baseline[root])
            roots[root] = roots.get(root, base) + weight * intensity
    return roots


def _direction_word(direction: int) -> str:
    return {1: "усиление", -1: "ослабление", 0: "нейтрально"}.get(int(direction), "нейтрально")


def _is_silent(reading: dict) -> bool:
    """Ни одна линза не высказалась — мозг молчит, а НЕ соглашается.

    `run_ensemble` на пустом/незагруженном графе механизмов возвращает
    `consensus_direction=0, conflict=False` — формально «согласие», хотя на деле
    не высказался никто. Принять это за консенсус — выдать пустоту за вывод."""
    return not int(reading.get("n_active_lenses", 0) or 0) and not reading.get("conflict", False)


@dataclass
class IkiBrainEnricher:
    """Реализация `BrainEnricher` поверх настоящего мозга Iki.

    Переводит обезличенный кросс-слойный сигнал в возмущение канонических рутов,
    прогоняет его через ансамбль линз Iki и превращает сводку (согласие/конфликт
    перспектив) в `Insight`. Заглушку `RuleBasedEnricher` при этом не трогает —
    та остаётся дефолтом для беззависимого режима."""

    backend: BrainBackend
    roots_of: Callable[[CrossSignal, Mapping[str, float]], dict[str, float]] | None = None
    layer_roots: Mapping[str, Mapping[str, float]] = field(default_factory=lambda: DEFAULT_LAYER_ROOTS)

    def enrich(self, cross: CrossSignal) -> Insight:
        layers = tuple(sorted(cross.layers))
        baseline = self.backend.baseline()

        if self.roots_of is not None:
            roots = self.roots_of(cross, baseline)
        else:
            roots = default_roots_of(cross, baseline, self.layer_roots)

        if not roots:
            # ни один канонический рут не потревожен — мозг честно молчит
            return Insight(
                dimension=cross.dimension, layers=layers,
                findings=(f"мозг Iki: сценарий «{cross.dimension}» не потревожил ни один "
                          "канонический рут — перспективы молчат",),
                context={"n_layers": len(cross.by_layer), "n_roots": 0, "brain": "silent"},
            )

        reading = self.backend.interpret(roots)
        findings = self._findings(cross, reading)
        context = {
            "n_layers": len(cross.by_layer),
            "n_roots": len(roots),
            "consensus_direction": reading.get("consensus_direction", 0),
            "conflict": bool(reading.get("conflict", False)),
            "n_active_lenses": reading.get("n_active_lenses", 0),
            "signal": reading.get("signal", ""),
        }
        if _is_silent(reading):
            context["brain"] = "silent"
        return Insight(dimension=cross.dimension, layers=layers,
                       findings=tuple(findings), context=context)

    def _findings(self, cross: CrossSignal, reading: dict) -> list[str]:
        findings: list[str] = []
        direction = reading.get("consensus_direction", 0)
        n_lenses = reading.get("n_active_lenses", 0)
        conflict = bool(reading.get("conflict", False))

        if _is_silent(reading):
            # Пустой граф механизмов или все линзы нейтральны. Это НЕ согласие:
            # согласие — когда перспективы высказались и сошлись.
            findings.append(
                f"мозг Iki: по «{cross.dimension}» не высказалась ни одна дисциплина — "
                "вывода нет (граф механизмов пуст или линзы нейтральны; "
                "проверьте store_root мозга)")
            return findings

        if conflict:
            between = reading.get("conflict_between")
            if between and len(between) == 2:
                ups, downs = between
                findings.append(
                    f"мозг Iki: конфликт перспектив по «{cross.dimension}» — "
                    f"{', '.join(ups) or '—'} против {', '.join(downs) or '—'} "
                    "(вход в предохранители, требует разбора)")
            else:
                findings.append(
                    f"мозг Iki: конфликт перспектив по «{cross.dimension}» — требует разбора")
        else:
            findings.append(
                f"мозг Iki: перспективы согласованы ({_direction_word(direction)}) "
                f"по «{cross.dimension}», активных линз: {n_lenses}")

        # какие линзы (дисциплины) реально высказались — контекст инсайта
        views = reading.get("views") or []
        named = [v.get("name") for v in views if isinstance(v, dict) and v.get("name")]
        if named:
            findings.append("высказались дисциплины: " + ", ".join(named[:5]))

        if len(cross.by_layer) >= 3:
            findings.append("сошлись три слоя (физика+цифра+рынок) — мозг видит полную картину")
        return findings


# ---------------------------------------------------------------------------
# Реальный бэкенд: обёртка настоящего Iki (ленивый импорт тяжёлой зависимости)
# ---------------------------------------------------------------------------
class IkiBrainBackend:
    """`BrainBackend` поверх реального `iki.brain`. Импорт Iki — ленивый: пока не
    вызван `baseline()`/`interpret()`, пакет `iki` не трогается (фундамент остаётся
    беззависимым). Активные механизмы графа кэшируются на весь прогон."""

    def __init__(self, *, disciplines: list[int] | None = None, store_root=None) -> None:
        self._disciplines = disciplines
        self._store_root = store_root
        self._run_ensemble: Callable | None = None
        self._mechs = None
        self._baseline: dict[str, float] | None = None

    def _load(self) -> None:
        if self._run_ensemble is not None:
            return
        try:
            from iki.brain.lenses import run_ensemble
            from iki.brain.stores import MechanismStore
            from iki.causal.graph import reference_vector
        except ImportError as exc:      # Iki не установлен — честная, понятная ошибка
            raise RuntimeError(
                "Реальный мозг Iki недоступен: пакет `iki` не установлен. "
                "Установите зависимость Iki (extra `iki`) или используйте заглушку "
                "RuleBasedEnricher — build_enricher(prefer_iki=False)."
            ) from exc
        self._run_ensemble = run_ensemble
        self._mechs = MechanismStore(self._store_root).load_active()
        self._baseline = dict(reference_vector())

    def baseline(self) -> Mapping[str, float]:
        self._load()
        return dict(self._baseline or {})

    def interpret(self, roots: dict[str, float]) -> dict:
        self._load()
        return self._run_ensemble(self._mechs, roots, self._disciplines)
