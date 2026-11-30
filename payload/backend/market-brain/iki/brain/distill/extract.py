"""Экстрактор дистилляции: книги → кандидат-механизмы (build-time).

Бэкенд ОДИН и детерминированный. Раньше здесь жила вторая ветка — экстракция
внешней моделью по чанкам корпуса, — и она приезжала клиенту вместе с
поставкой: рабочий сетевой клиент, который включался одной переменной
окружения. Ветка убрана целиком, вместе с чтением ``ANTHROPIC_API_KEY``.

Что осталось: кураторский костяк приоров (:func:`iki.brain.seed.curated_priors`)
в форме candidate-механизмов с провенансом книги. Уже дистиллированный корпус
лежит замороженным ассетом (``freeze.py``) и читается рантаймом как есть —
переэкстракция для работы платформы не нужна.

Результат — всегда ``candidate``: механизмы инертны до предохранителей (L3) и
подтверждения исходами (L4).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..schema import CANDIDATE, Mechanism, Provenance
from .. import seed as _seed


def _offline_seed_extract() -> List[Mechanism]:
    """Детерминированный костяк приоров как результат дистилляции."""
    out: List[Mechanism] = []
    for m in _seed.curated_priors():
        m.provenance.extractor = "offline-seed"
        out.append(m)
    return out


def _edge_to_mech(edge: Dict[str, Any], title: str, extractor: str) -> Mechanism:
    """Ребро из внешнего описания → механизм-кандидат.

    Оставлено как чистая функция преобразования: она не ходит в сеть и
    пригодится любому будущему экстрактору (в том числе локальному).
    """
    prov = Provenance(origin="book_distill",
                      source_ref=edge.get("source_ref") or title,
                      extractor=extractor, verified_by="none")
    return Mechanism(
        cause_key=str(edge.get("cause_key", "")),
        effect_key=str(edge.get("effect_key", "")),
        discipline=int(edge.get("discipline", 0)),
        mtype=str(edge.get("mtype", "generic")),
        sign=int(edge.get("sign", 0)),
        form=str(edge.get("form", "linear")),
        magnitude=edge.get("magnitude"), magnitude_sd=edge.get("magnitude_sd"),
        confidence=CANDIDATE, provenance=prov)


def extract(corpus=None, backend: str = "auto",
            disciplines: Optional[List[int]] = None,
            build_hash: str = "build") -> List[Mechanism]:
    """Извлечь кандидат-механизмы.

    Args:
        corpus: исторический аргумент, не используется.
        backend: исторический аргумент, не влияет: бэкенд один.
        disciplines: исторический аргумент, не используется.
        build_hash: исторический аргумент, не используется.

    Returns:
        Список ``candidate``-механизмов.
    """
    return _offline_seed_extract()


__all__ = ["extract"]
