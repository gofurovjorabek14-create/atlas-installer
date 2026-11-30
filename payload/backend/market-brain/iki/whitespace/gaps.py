# -*- coding: utf-8 -*-
"""Белые пятна: где потребность есть, а предложения нет. И где мы просто не знаем.

==========================================================================
ГЛАВНОЕ РАЗЛИЧЕНИЕ ВСЕГО КОНТУРА
==========================================================================

Пустое место на карте означает одно из трёх, и это совершенно разные вещи:

1. **Никто этого не делает** — возможность. То, ради чего всё затевалось.
2. **Делали и перестали** — ловушка. Ниша пуста, потому что там уже
   похоронены деньги, и отсутствие предложения — это результат чужого опыта, а
   не приглашение.
3. **Мы не знаем** — незнание. Данных о предложении нет, и «пусто» на карте
   означает пустоту в наших данных, а не на рынке.

Смешать их — значит превратить контур в генератор уверенных глупостей.
Особенно третий случай: он выглядит точно как первый и встречается намного
чаще. Поэтому у каждого найденного пятна здесь стоит ЯВНАЯ причина, и пятно
без установленной причины называется «не проверено», а не «возможность».

==========================================================================
ПОЧЕМУ «ОТСУТСТВИЕ ДАННЫХ» — ЭТО ОТДЕЛЬНЫЙ ИСХОД, А НЕ НОЛЬ
==========================================================================

Ноль предложений и отсутствие сведений о предложениях в арифметике одинаковы и
в жизни противоположны. Если считать незнание нулём, самой перспективной нишей
всегда окажется та, о которой мы знаем меньше всего, — а это ровно обратное
тому, что нужно.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .needs import Need

#: почему пятно пустое
OPPORTUNITY = "никто не делает"
TRAP = "делали и перестали"
UNKNOWN = "не проверено: данных о предложении нет"
SERVED = "предложение есть"

#: известные причины, по которым ниша пуста НЕ из-за отсутствия идеи.
#: Список закрыт: «регуляторный запрет» и «слишком мал рынок» — разные вещи,
#: и предлагать вход в первую нельзя ни при какой марже.
BLOCKERS: Dict[str, str] = {
    "запрет": "прямой запрет или лицензирование, которого нет",
    "монополия": "рынок занят одним игроком по инфраструктурной причине",
    "масштаб": "рынок физически мал: издержки входа не окупятся объёмом",
    "инфраструктура": "нет условий: сетей, дорог, платёжной среды, кадров",
}


@dataclass
class Gap:
    """Одно белое пятно с установленной причиной пустоты."""

    need: str
    domain: str = ""
    supergroup: str = ""
    #: одна из OPPORTUNITY / TRAP / UNKNOWN / SERVED
    reason: str = UNKNOWN
    #: сколько раз потребность встретилась в данных
    demand_signal: int = 0
    #: сколько известно предложений; ``None`` — сведений нет вовсе
    supply_count: Optional[int] = None
    blocker: str = ""
    note: str = ""

    @property
    def actionable(self) -> bool:
        """Стоит ли вообще считать по нему экономику."""
        return self.reason == OPPORTUNITY and not self.blocker

    def to_dict(self) -> Dict[str, Any]:
        return {"потребность": self.need, "домен": self.domain,
                "отрасль": self.supergroup, "почему пусто": self.reason,
                "сигнал спроса": self.demand_signal,
                "известно предложений": self.supply_count,
                "препятствие": self.blocker,
                "стоит считать": self.actionable, "примечание": self.note}


def find(needs: Sequence[Need],
         supply: Optional[Dict[str, int]] = None, *,
         domains: Optional[Dict[str, Tuple[str, str]]] = None,
         blockers: Optional[Dict[str, str]] = None) -> List[Gap]:
    """Сопоставить потребности с известным предложением.

    Args:
        needs: найденные потребности (:mod:`iki.whitespace.needs`).
        supply: сколько предложений известно по теме. ``None`` целиком или
            отсутствие ключа означает НЕЗНАНИЕ, а не ноль — это разные исходы,
            и путать их нельзя.
        domains: тема → (домен каталога, отрасль), если удалось привязать.
        blockers: тема → ключ препятствия из :data:`BLOCKERS`.

    Returns:
        Белые пятна по убыванию сигнала спроса. Каждое несёт причину.
    """
    out: List[Gap] = []
    dom = domains or {}
    blk = blockers or {}
    for n in needs:
        d, sg = dom.get(n.topic, ("", ""))
        gap = Gap(need=n.topic, domain=d, supergroup=sg,
                  demand_signal=n.mentions)

        if supply is None or n.topic not in supply:
            gap.reason = UNKNOWN
            gap.supply_count = None
            gap.note = ("сведений о предложении нет: пустота на карте — это "
                        "пустота в наших данных, а не на рынке")
        else:
            gap.supply_count = int(supply[n.topic])
            if gap.supply_count > 0:
                gap.reason = SERVED
                gap.note = f"предложений известно: {gap.supply_count}"
            else:
                gap.reason = OPPORTUNITY
                gap.note = ("предложений не найдено при наличии спроса — "
                            "проверьте, не пробовал ли кто-то раньше")

        key = blk.get(n.topic)
        if key:
            gap.blocker = BLOCKERS.get(key, key)
            if gap.reason == OPPORTUNITY:
                gap.reason = TRAP
                gap.note = (f"ниша пуста не из-за отсутствия идеи: "
                            f"{gap.blocker}")
        out.append(gap)
    out.sort(key=lambda g: (-int(g.actionable), -g.demand_signal))
    return out


def summary(gaps: Sequence[Gap]) -> Dict[str, Any]:
    """Сводка честная: сначала сколько не проверено, потом сколько найдено."""
    by_reason: Dict[str, int] = {}
    for g in gaps:
        by_reason[g.reason] = by_reason.get(g.reason, 0) + 1
    actionable = [g for g in gaps if g.actionable]
    return {
        "всего пятен": len(gaps),
        "не проверено": by_reason.get(UNKNOWN, 0),
        "по причинам": by_reason,
        "стоит считать": [g.to_dict() for g in actionable],
        "оговорка": ("«Не проверено» — самая частая причина пустоты и самая "
                     "опасная: она выглядит точно как возможность. Пока "
                     "сведений о предложении нет, пятно означает пробел в "
                     "данных, а не свободный рынок."),
    }


__all__ = ["Gap", "find", "summary", "OPPORTUNITY", "TRAP", "UNKNOWN",
           "SERVED", "BLOCKERS"]
