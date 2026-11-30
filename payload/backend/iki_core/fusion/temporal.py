"""Временнáя корреляция — слои сшиваются не только по месту, но и по времени (уровень 2).

`CrossLayerCorrelator` (correlate.py) сшивает сигналы по ИЗМЕРЕНИЮ (место: site/segment).
Но «физическая активность на site-1 когда-либо» и «цифровая на site-1 когда-либо» —
слабая связь. Настоящая кросс-связь — это СОВПАДЕНИЕ ВО ВРЕМЕНИ: активность разных
слоёв на одном измерении в ОДНОМ временнóм окне. Здесь это и делается.

Вход — обезличенные сигналы из накопителя с временными окнами (`GlobalSink(bucket_seconds=…)`
ведёт агрегат по (группа, окно), и каждое окно — самостоятельная k-анонимная ячейка).

Два вида связи:
  * синхронная — `TemporalCrossSignal` (измерение × окно): слои, сошедшиеся в одном
    окне. Это `CrossSignal`, поэтому течёт в тот же мозг (enrich.py) без изменений;
  * со сдвигом (lead/lag) — `TemporalLink`: один слой опережает другой на измерении
    (напр. физическое событие → цифровой отклик через Δt). Это инсайт, которого нет
    у синхронной картины: КТО кого ведёт во времени.

Всё обезличенно: сшивка по (измерение, окно), не по субъектам.
"""

from __future__ import annotations

from dataclasses import dataclass

from iki_core.fusion.correlate import CrossSignal
from iki_core.fusion.signals import LayerSignal


@dataclass
class TemporalCrossSignal(CrossSignal):
    """Кросс-слойный сигнал, привязанный к временнóму окну (измерение × окно).

    Наследует `CrossSignal` (dimension/by_layer/layers/is_cross_layer) — значит
    обогащается тем же мозгом, — и добавляет `time_bucket` (unix-начало окна)."""

    time_bucket: float | None = None


@dataclass(frozen=True)
class TemporalLink:
    """Опережение одного слоя другим на одном измерении (lead/lag).

    `lag_seconds` ≥ 0 — на столько `earlier_layer` опережает `later_layer`
    (0 — синхронны). Инсайт временнóй причинности, которого нет у места."""

    dimension: str
    earlier_layer: str
    later_layer: str
    lag_seconds: float


def _bucket_sort_key(bucket: float | None) -> tuple[int, float]:
    """Сортировка окон: None (без времени) — в начало, затем по возрастанию."""
    return (0, 0.0) if bucket is None else (1, bucket)


class TemporalCorrelator:
    """Сшивает сигналы слоёв по (измерение, временнóе окно) и находит lead/lag."""

    def correlate(self, signals: list[LayerSignal]) -> list[TemporalCrossSignal]:
        """Синхронные ячейки: сигналы одного измерения и одного окна — вместе."""
        cells: dict[tuple[str, float | None], TemporalCrossSignal] = {}
        for s in signals:
            k = (s.dimension, s.time_bucket)
            cell = cells.get(k)
            if cell is None:
                cell = TemporalCrossSignal(dimension=s.dimension, time_bucket=s.time_bucket)
                cells[k] = cell
            cell.by_layer[s.layer].append(s)
        return [cells[k] for k in sorted(cells, key=lambda k: (k[0], _bucket_sort_key(k[1])))]

    def cross_layer_only(self, signals: list[LayerSignal]) -> list[TemporalCrossSignal]:
        """Только окна, где на одном измерении сошлись ≥2 слоёв — настоящая
        синхронная кросс-связь (совпали и место, и время)."""
        return [c for c in self.correlate(signals) if c.is_cross_layer]

    def lagged_links(self, signals: list[LayerSignal], *,
                     max_lag_seconds: float | None = None) -> list[TemporalLink]:
        """Опережения между слоями на общем измерении (lead/lag).

        Для каждой пары слоёв одного измерения берётся МИНИМАЛЬНЫЙ по модулю сдвиг
        между их окнами — «насколько близко во времени они вообще сходятся» и кто
        раньше. Сигналы без окна (`time_bucket is None`) пропускаются — их нельзя
        упорядочить во времени. `max_lag_seconds` отсекает слишком далёкие пары."""
        # измерение -> слой -> отсортированные окна (unix-начала)
        by_dim: dict[str, dict[str, list[float]]] = {}
        for s in signals:
            if s.time_bucket is None:
                continue
            by_dim.setdefault(s.dimension, {}).setdefault(s.layer, []).append(s.time_bucket)

        links: list[TemporalLink] = []
        for dim, layers in by_dim.items():
            names = sorted(layers)
            for i in range(len(names)):
                for j in range(i + 1, len(names)):
                    a, b = names[i], names[j]
                    signed = _min_abs_gap(layers[a], layers[b])   # tb - ta с минимальным |·|
                    if signed is None:
                        continue
                    if max_lag_seconds is not None and abs(signed) > max_lag_seconds:
                        continue
                    if signed >= 0:
                        links.append(TemporalLink(dim, a, b, signed))       # a раньше b
                    else:
                        links.append(TemporalLink(dim, b, a, -signed))      # b раньше a
        return sorted(links, key=lambda ln: (ln.dimension, ln.lag_seconds,
                                             ln.earlier_layer, ln.later_layer))


def _min_abs_gap(times_a: list[float], times_b: list[float]) -> float | None:
    """Сдвиг (tb - ta) той пары окон (ta∈A, tb∈B), что минимальна по модулю.
    Сохраняет ЗНАК (кто раньше), а не только величину. None — если пусто."""
    best: float | None = None
    for ta in times_a:
        for tb in times_b:
            gap = tb - ta
            if best is None or abs(gap) < abs(best):
                best = gap
    return best


def temporal_correlate(signals: list[LayerSignal]) -> list[TemporalCrossSignal]:
    """Удобная обёртка: синхронные кросс-слойные ячейки (место × время)."""
    return TemporalCorrelator().cross_layer_only(signals)
