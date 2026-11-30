"""«Мозг» — рассуждающее ядро Iki (5 слоёв L0–L4), за флагом ``IKI_BRAIN``.

Строит причинно-следственные связи в фактах («ПОЧЕМУ», а не только «КАК»),
рассуждает через 16 дисциплин и НЕ попадает в ловушку самообмана (единый
состязательный гейт предохранителей). Инвариант Iki сохранён: при выключенном
флаге пакет не участвует в потоке и выдача байт-в-байт прежняя.

Слои:
* **L0** субстрат — граф механизмов (:mod:`stores`/:mod:`schema`/:mod:`seed`),
  библиотека методов (:mod:`methods`), RAG-корпус (:mod:`corpus`), дистилляция
  (:mod:`distill`, build-time);
* **L1** причинный движок — контрфактика + идентифицируемость (:mod:`scm`);
* **L2** мульти-линзовый ансамбль (:mod:`lenses`);
* **L3** эпистемические предохранители (:mod:`safeguards`);
* **L4** самообучение / петля ученичества (:mod:`apprentice`), гейт (:mod:`gate`).

Импорт фасада лёгкий: тяжёлые слои подгружаются лениво. Основная точка входа для
пайплайна — :func:`build_brain_report`.
"""

from __future__ import annotations

from typing import Any, Dict


def build_brain_report(*args: Any, **kwargs: Any) -> Dict[str, Any]:
    """Ленивый фасад к :func:`iki.brain.report.build_brain_report`."""
    from .report import build_brain_report as _impl
    return _impl(*args, **kwargs)


__all__ = ["build_brain_report"]
