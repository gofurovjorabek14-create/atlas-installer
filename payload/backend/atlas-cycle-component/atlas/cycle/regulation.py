"""Регламент — что за отчёт, из чего, как часто и кому (К1, CONCEPT §2).

Регламент несёт ДВА идентификатора, и их различие принципиально:

- ``slug`` — стабильная личность отчёта («risk-note-monthly»). Не меняется никогда,
  по нему собирается история прогонов за годы.
- ``regulation_id`` — контент-хэш содержания, то есть ВЕРСИЯ. Любая правка
  регламента (источник, правило, получатель, периодичность) даёт новый id.

Отсюда воспроизводимость (инвариант 5 концепции): прогон пинится на ``regulation_id``,
поэтому «тот же период + тот же срез данных + та же версия правил» опознаётся
машинно, а не на словах. Отчёт, выпущенный год назад по версии A, не спутается с
отчётом по версии B за тот же период — у них разные ``run_id``.

Ноль сети, ноль состояния. Время в id НЕ входит.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, Mapping, Tuple

from .._hash import content_hash
from .period import Cadence, Period


@dataclass(frozen=True)
class Regulation:
    """Запинённый регламент регулярного отчёта.

    Поля ``sources``/``rules`` в P0 — ссылки-заглушки: контуры СВОД (P3) и НОРМА
    (P2) наполнят их смыслом. Здесь они уже участвуют в версии, поэтому подключение
    нового источника корректно породит новую версию регламента, а не тихо изменит
    смысл старых прогонов.
    """

    slug: str                                   # стабильная личность отчёта
    title: str                                  # человеческое название
    cadence: Cadence                            # периодичность
    effective_from: date                        # с какой даты действует регламент
    owner: str = ""                             # ответственный за регламент
    sources: Tuple[str, ...] = ()               # ссылки на источники (P3)
    rules: Tuple[str, ...] = ()                 # ссылки на правила и лимиты (P2)
    recipients: Tuple[str, ...] = ()            # кому адресована выдача
    params: Mapping[str, Any] = field(default_factory=dict)
    regulation_id: str = ""

    def finalize(self) -> "Regulation":
        """Канонизировать и вычислить версию. Вызывать до любого использования.

        В версию входит ВСЁ содержательное, включая ``title``: изменение названия
        меняет выпускаемый документ, значит это новая редакция регламента."""
        cadence = Cadence(self.cadence)
        sources = tuple(sorted(self.sources))
        rules = tuple(sorted(self.rules))
        recipients = tuple(sorted(self.recipients))
        params = dict(self.params)
        rid = self.regulation_id or "ar_" + content_hash(
            self.slug, self.title, cadence.value, self.effective_from.isoformat(),
            self.owner, sources, rules, recipients, params)[:14]
        return Regulation(self.slug, self.title, cadence, self.effective_from,
                          self.owner, sources, rules, recipients, params, rid)

    def first_period(self) -> Period:
        """Первый период, на который распространяется регламент."""
        return Period.of(self.cadence, self.effective_from)

    def period_at(self, moment: date) -> Period:
        """Период регламента, содержащий указанную дату."""
        return Period.of(self.cadence, moment)

    def to_dict(self) -> Dict[str, Any]:
        return {"regulation_id": self.regulation_id, "slug": self.slug,
                "title": self.title, "cadence": self.cadence.value,
                "effective_from": self.effective_from.isoformat(),
                "owner": self.owner, "sources": list(self.sources),
                "rules": list(self.rules), "recipients": list(self.recipients),
                "params": dict(self.params)}


__all__ = ["Regulation"]
