# -*- coding: utf-8 -*-
"""Atlas Core — общая база знаний сети. Умнее любой отдельной установки.

Каждая копия Атласа учится сама на своих данных. Ядро складывает опыт всех
копий: сливает одинаковые выводы, разрешает противоречия, уточняет уверенность
и раздаёт обновлённое знание обратно. Отдельная установка видит свой рынок,
ядро — все сразу, и поэтому знает больше по построению, а не за счёт «более
умного алгоритма».

==========================================================================
ЧЕГО ЯДРО НЕ ПОЛУЧАЕТ НИКОГДА
==========================================================================

Сырых данных предприятий. Ни строки. Приходят только утверждения
(:class:`~iki.learning.knowledge.Knowledge`) — канал, направление, безразмерная
сила, число подтверждений, доля попаданий, отрасль, горизонт. По ним нельзя
восстановить ни оборот, ни клиентов, ни регионы, ни поставщиков. Граница
проверяется в :mod:`federation`, а не декларируется.

==========================================================================
КАК РАЗРЕШАЮТСЯ ПРОТИВОРЕЧИЯ
==========================================================================

Две установки могут получить ПРОТИВОПОЛОЖНЫЙ результат на одном утверждении.
Наивные решения здесь одинаково плохи:

* «победит более уверенная» — уверенность не аргумент, ошибочная система тоже
  уверена;
* «усредним знак» — среднее между «растёт» и «падает» есть ноль, то есть
  потеря обоих наблюдений;
* «победит большинство копий» — если у одной установки сорок подтверждений, а
  у трёх по два, большинство ошибётся.

Здесь противоречие считается САМОСТОЯТЕЛЬНЫМ РЕЗУЛЬТАТОМ. Если ни одна сторона
не подавляет другую (см. :data:`DOMINANCE`), утверждение помечается
``contested``: это значит «связь зависит от условия, которого нет в её
формулировке». Такое знание не раздаётся как руководство к действию, но
хранится и показывается — оно точно указывает, где модель слишком груба.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .. import config
from .knowledge import (CONTESTED, CORROBORATED, ConflictReport, Knowledge,
                        OBSERVED, REFUTED, merge_pair)

#: во сколько раз опора одной стороны должна превышать другую, чтобы считаться
#: разрешением спора, а не перевесом. Втрое — сознательно много: при меньшем
#: разрыве «победа» была бы шумом, а не выводом.
DOMINANCE = 3.0

#: сколько РАЗНЫХ установок должны независимо подтвердить утверждение, чтобы оно
#: перешло из наблюдения в подтверждённое знание. Две — минимум, при котором
#: совпадение перестаёт объясняться особенностью одной установки.
MIN_INSTANCES = 2

#: доля попаданий, ниже которой знание опровергается. Для двоичного направления
#: это уровень монеты — держать такое в базе нельзя.
REFUTE_BELOW = 0.5


@dataclass
class MergeReport:
    """Что произошло при слиянии — по пунктам, без «успешно»."""

    accepted: int = 0
    rejected: int = 0
    merged: int = 0
    corroborated: int = 0
    contested: int = 0
    refuted: int = 0
    conflicts: List[Dict[str, Any]] = field(default_factory=list)
    reject_reasons: Dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class AtlasCore:
    """Общая база знаний. Append-only журнал + свёрнутое состояние.

    Журнал хранит ВСЁ пришедшее, состояние — текущий свод. Разделение нужно,
    чтобы спор можно было пересмотреть: если позже выяснится, что одна из копий
    сбоила, её вклад вычитается, а не остаётся навсегда впаянным в среднее.
    """

    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root else (config.data_dir() / "core")
        self._journal = self.root / "received.ndjson"
        self._state = self.root / "knowledge.ndjson"

    # -- ввод/вывод --------------------------------------------------------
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

    def _append(self, path: Path, obj: Dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")

    def _write_state(self, items: Iterable[Knowledge]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self._state.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            for k in items:
                f.write(json.dumps(k.to_dict(), ensure_ascii=False,
                                   separators=(",", ":")) + "\n")
        tmp.replace(self._state)         # атомарная подмена состояния

    def knowledge(self) -> List[Knowledge]:
        return [Knowledge.from_dict(r) for r in self._read(self._state)]

    def received(self) -> List[Dict[str, Any]]:
        return self._read(self._journal)

    # -- приём -------------------------------------------------------------
    def ingest(self, items: Sequence[Knowledge], *, client_id: str = "") -> MergeReport:
        """Принять пачку знания от одной установки и слить с базой."""
        rep = MergeReport()
        current = {k.knowledge_id: k for k in self.knowledge()}

        for item in items:
            if not item.is_admissible:
                rep.rejected += 1
                reason = ("нет фальсификатора" if not item.falsifier
                          else "нет опоры" if item.support <= 0
                          else "неизвестный вид знания")
                rep.reject_reasons[reason] = rep.reject_reasons.get(reason, 0) + 1
                continue
            self._append(self._journal, {**item.to_dict(),
                                         "client_id": client_id,
                                         "received_at": time.time()})
            rep.accepted += 1

            prev = current.get(item.knowledge_id)
            if prev is None:
                current[item.knowledge_id] = item
                continue

            if prev.direction == item.direction:
                current[item.knowledge_id] = merge_pair(prev, item)
                rep.merged += 1
            else:
                resolved, conflict = self._resolve(prev, item)
                current[item.knowledge_id] = resolved
                rep.conflicts.append(conflict.to_dict())

        # уровни пересчитываются ПОСЛЕ всех слияний: иначе порядок прихода
        # менял бы итог, и одна и та же сеть давала бы разный свод
        final = [self._grade(k) for k in current.values()]
        rep.corroborated = sum(1 for k in final if k.level == CORROBORATED)
        rep.contested = sum(1 for k in final if k.level == CONTESTED)
        rep.refuted = sum(1 for k in final if k.level == REFUTED)
        self._write_state(final)
        return rep

    # -- разрешение противоречий ------------------------------------------
    def _resolve(self, a: Knowledge, b: Knowledge) -> Tuple[Knowledge, ConflictReport]:
        """Две установки утверждают противоположное. Решаем по ОПОРЕ, не по
        уверенности и не по количеству голосов."""
        pos, neg = (a, b) if a.direction > 0 else (b, a)
        conflict = ConflictReport(
            knowledge_id=a.knowledge_id, subject=a.subject,
            positive_support=pos.support, negative_support=neg.support,
            positive_instances=pos.instances, negative_instances=neg.instances)

        strong, weak = ((pos, neg) if pos.support >= neg.support else (neg, pos))
        if weak.support == 0 or strong.support >= weak.support * DOMINANCE:
            out = Knowledge.from_dict(strong.to_dict())
            out.instances = strong.instances + weak.instances
            # уверенность в силе ПАДАЕТ, даже когда спор разрешён: раз где-то
            # наблюдалось обратное, разброс шире, чем считала победившая сторона.
            # max берётся ПОСЛЕ округления: округлять последним значило бы
            # позволить ему срезать величину ниже собственной же гарантии.
            floor = abs(out.magnitude) * 0.9
            out.magnitude_sd = max(round(out.magnitude_sd, 6), floor)
            conflict.resolution = "corroborated"
            conflict.note = (
                f"опора {strong.support} против {weak.support} — разрыв больше "
                f"{DOMINANCE:g}×, направление принято, но интервал силы расширен")
            return out, conflict

        out = Knowledge.from_dict(strong.to_dict())
        out.level = CONTESTED
        out.instances = strong.instances + weak.instances
        out.support = strong.support + weak.support
        out.hit_rate = round(
            (strong.hit_rate * strong.support + weak.hit_rate * weak.support)
            / max(1, out.support), 6)
        conflict.resolution = "contested"
        conflict.note = (
            f"опора сопоставима ({strong.support} против {weak.support}) — "
            f"связь зависит от условия, которого нет в её формулировке; "
            f"как руководство к действию не раздаётся")
        return out, conflict

    # -- уровни ------------------------------------------------------------
    @staticmethod
    def _grade(k: Knowledge) -> Knowledge:
        """Присвоить уровень зрелости. Спорное остаётся спорным."""
        if k.level == CONTESTED:
            return k
        out = Knowledge.from_dict(k.to_dict())
        if k.support >= 3 and k.hit_rate < REFUTE_BELOW:
            out.level = REFUTED
        elif k.instances >= MIN_INSTANCES and k.support >= 3:
            out.level = CORROBORATED
        else:
            out.level = OBSERVED
        return out

    # -- раздача -----------------------------------------------------------
    def distribute(self, *, industry: str = "",
                   min_level: str = CORROBORATED) -> List[Knowledge]:
        """Что ядро отдаёт установкам обратно.

        По умолчанию только ``corroborated`` — подтверждённое независимо
        несколькими установками. Спорное и опровергнутое не раздаётся как
        руководство: первое неоднозначно, второе неверно. Оба остаются в базе и
        доступны отдельно — знать о них полезно, применять нельзя.

        Фильтр по отрасли не отсекает знание без отрасли: закономерность,
        найденная безотносительно сектора, применима ко всем.
        """
        order = {OBSERVED: 0, CORROBORATED: 1, CONTESTED: 0, REFUTED: -1}
        floor = order.get(min_level, 1)
        out = []
        for k in self.knowledge():
            if order.get(k.level, 0) < floor:
                continue
            if industry and k.industry and k.industry != industry:
                continue
            out.append(k)
        return sorted(out, key=lambda k: (-k.support, k.knowledge_id))

    def summary(self) -> Dict[str, Any]:
        """Состояние базы — честно, включая спорное и опровергнутое."""
        items = self.knowledge()
        by_level: Dict[str, int] = {}
        by_kind: Dict[str, int] = {}
        for k in items:
            by_level[k.level] = by_level.get(k.level, 0) + 1
            by_kind[k.kind] = by_kind.get(k.kind, 0) + 1
        clients = {r.get("client_id", "") for r in self.received()}
        return {
            "knowledge": len(items),
            "by_level": dict(sorted(by_level.items())),
            "by_kind": dict(sorted(by_kind.items())),
            "instances_seen": len([c for c in clients if c]),
            "total_support": sum(k.support for k in items),
            "note": ("раздаётся только подтверждённое независимо; спорное и "
                     "опровергнутое хранится, но руководством не считается"),
        }


__all__ = ["AtlasCore", "MergeReport", "DOMINANCE", "MIN_INSTANCES",
           "REFUTE_BELOW"]
