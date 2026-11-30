# -*- coding: utf-8 -*-
"""Географический перенос: что работает в других зонах и отсутствует у нас.

==========================================================================
ОТКУДА БЕРЁТСЯ ГЕОГРАФИЧЕСКАЯ КАРТА
==========================================================================

Каталог доменов построен как отрасль × функция и страны не знает. Но
географическая разметка в платформе ЕСТЬ — в историческом архиве: у каждого
события проставлены зоны (:attr:`iki.learning.archive.HistoricalEvent.geos`) и
категория. Из этого строится карта «в какой зоне какие темы вообще
происходили».

Карта грубая: она говорит о теме, а не о бизнес-модели. Но грубая настоящая
карта полезнее точной выдуманной, и главное — её видно: по каждой клетке
известно, на скольких событиях она держится.

==========================================================================
ЧЕМ ЭТО ОТЛИЧАЕТСЯ ОТ ОТРАСЛЕВОГО ПЕРЕНОСА
==========================================================================

Отраслевой перенос (:mod:`iki.whitespace.transfer`) отвечает на вопрос «что
делают в соседней отрасли». Географический — «что делают в соседней стране».
Это разные вопросы с разными препятствиями: отрасль упирается в технологию,
география — в регулирование, доходы населения и инфраструктуру.

Поэтому у географического кандидата свои условия переноса, и они жёстче: то,
что работает в зоне с другим уровнем дохода, у нас может не работать вовсе, а
не работать хуже.

==========================================================================
ЧЕСТНАЯ ГРАНИЦА
==========================================================================

Отсутствие темы в зоне означает одно из двух: там этого нет — или архив об
этом не знает. У архива 52 события, и второе намного вероятнее первого.
Поэтому каждая находка несёт число событий, на которых держится, а вывод при
малом покрытии прямо называется ненадёжным.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

#: ниже этого числа событий по зоне вывод об отсутствии темы ненадёжен:
#: молчание архива и молчание рынка выглядят одинаково
MIN_EVENTS_PER_GEO = 5


@dataclass
class GeoCandidate:
    """Тема, известная в других зонах и отсутствующая в целевой."""

    topic: str
    present_in: List[str] = field(default_factory=list)
    absent_in: str = ""
    #: на скольких событиях держится присутствие в других зонах
    evidence: int = 0
    #: сколько событий вообще известно о целевой зоне
    target_coverage: int = 0
    verdict: str = "кандидат"
    note: str = ""

    @property
    def reliable(self) -> bool:
        return self.verdict == "кандидат"

    def to_dict(self) -> Dict[str, Any]:
        return {"тема": self.topic, "есть в зонах": list(self.present_in),
                "нет в зоне": self.absent_in,
                "событий за": self.evidence,
                "известно о целевой зоне": self.target_coverage,
                "вывод": self.verdict, "примечание": self.note}


def map_from_archive(archive: Any = None
                     ) -> Tuple[Dict[str, Set[str]], Dict[str, int]]:
    """Построить карту «зона → темы» из гео-размеченных событий архива.

    Returns:
        Пара «карта, покрытие». Покрытие — сколько событий известно о каждой
        зоне; по нему видно, можно ли вообще делать вывод об отсутствии.
    """
    try:
        if archive is None:
            from ..learning.archive import HistoricalArchive
            archive = HistoricalArchive()
        events = archive.all()
    except Exception:                                   # noqa: BLE001
        return {}, {}

    by_geo: Dict[str, Set[str]] = {}
    coverage: Dict[str, int] = {}
    for e in events:
        topic = str(getattr(e, "category", "") or "").strip()
        for g in (getattr(e, "geos", None) or []):
            zone = str(g).strip().lower()
            if not zone:
                continue
            coverage[zone] = coverage.get(zone, 0) + 1
            if topic:
                by_geo.setdefault(zone, set()).add(topic)
    return by_geo, coverage


def find(target_geo: str, *, by_geo: Optional[Dict[str, Set[str]]] = None,
         coverage: Optional[Dict[str, int]] = None,
         archive: Any = None) -> List[GeoCandidate]:
    """Найти темы, известные в других зонах и отсутствующие в целевой.

    Args:
        target_geo: наша зона.
        by_geo: готовая карта; по умолчанию строится из архива.
        coverage: покрытие по зонам; по умолчанию из архива.
        archive: архив для тестов.

    Returns:
        Кандидаты по убыванию числа подтверждающих событий. Вывод при малом
        покрытии целевой зоны помечается ненадёжным, а не отбрасывается: знать
        о пробеле полезнее, чем не знать ничего.
    """
    if by_geo is None or coverage is None:
        by_geo, coverage = map_from_archive(archive)
    if not by_geo:
        return []

    zone = str(target_geo).strip().lower()
    ours = by_geo.get(zone, set())
    target_cover = coverage.get(zone, 0)

    where: Dict[str, List[str]] = {}
    weight: Dict[str, int] = {}
    for g, topics in by_geo.items():
        if g == zone:
            continue
        for t in topics:
            if t in ours:
                continue
            where.setdefault(t, []).append(g)
            weight[t] = weight.get(t, 0) + coverage.get(g, 0)

    out: List[GeoCandidate] = []
    for topic, zones in where.items():
        c = GeoCandidate(topic=topic, present_in=sorted(zones),
                         absent_in=zone, evidence=weight.get(topic, 0),
                         target_coverage=target_cover)
        if target_cover < MIN_EVENTS_PER_GEO:
            c.verdict = "ненадёжно: о целевой зоне известно слишком мало"
            c.note = (f"по зоне «{zone}» в архиве {target_cover} событий — "
                      f"её молчание неотличимо от отсутствия темы")
        else:
            c.note = (f"тема встречается в {len(zones)} зон(ах) и не "
                      f"встречается у нас при {target_cover} известных "
                      f"событиях по зоне")
        out.append(c)
    out.sort(key=lambda c: (-int(c.reliable), -c.evidence))
    return out


def report(target_geo: str, **kw: Any) -> Dict[str, Any]:
    """Отчёт: сначала покрытие, потом находки."""
    got = find(target_geo, **kw)
    reliable = [c for c in got if c.reliable]
    return {
        "целевая зона": target_geo,
        "кандидатов всего": len(got),
        "надёжных": len(reliable),
        "кандидаты": [c.to_dict() for c in got[:15]],
        "оговорка": ("Карта строится по гео-разметке исторического архива. "
                     "Отсутствие темы в зоне означает либо что её там нет, "
                     "либо что архив о ней не знает — и второе вероятнее. "
                     "Смотрите на число событий по зоне, прежде чем верить "
                     "выводу об отсутствии."),
    }


__all__ = ["GeoCandidate", "map_from_archive", "find", "report",
           "MIN_EVENTS_PER_GEO"]
