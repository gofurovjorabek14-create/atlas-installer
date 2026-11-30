# -*- coding: utf-8 -*-
"""Что делать, когда лицензии нет, она истекла или машина чужая.

==========================================================================
ГЛАВНОЕ РЕШЕНИЕ: ОТКАЗ СТУПЕНЧАТЫЙ, А НЕ ДВОИЧНЫЙ
==========================================================================

Клиент — банк или министерство. Платформа, вставшая посреди рабочего дня
из-за просроченной на сутки лицензии, замены диска или сбоя опроса железа,
обходится дороже любого пиратства: это инцидент, разбор и, скорее всего,
потерянный контракт. Ущерб от такого отказа несёт ПОСТАВЩИК, а не нарушитель.

Поэтому ни в одном состоянии платформа не останавливается. Она понижает
режим и громко объясняет, что произошло:

* **действует** — полный режим;
* **льготный период** — срок вышел, но 30 дней всё работает с предупреждением
  в кабинете. Этого хватает, чтобы бухгалтерия провела продление;
* **истекла** — демонстрационный режим: расчёты идут, но с потолком выборки
  и водяным знаком в выгрузках;
* **чужая машина** — демонстрационный режим и КОД ЭТОЙ МАШИНЫ на экране,
  чтобы клиент мог запросить лицензию, а не звонить в поддержку вслепую.
  Это же и есть защита от копирования: скопировали папку — полный режим не
  включился;
* **нет лицензии** — демонстрационный режим. Так же ведёт себя свежая
  установка до оплаты, и это удобно: продукт можно показать до договора.

Демонстрационный режим намеренно ПОЛЕЗЕН, но непригоден для работы: считает
честно, но на малой выборке и с водяным знаком лицензиата на каждом документе.
Урезать до неработоспособности бессмысленно — тогда его не покажешь клиенту.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from . import fingerprint as fp
from .token import License, LicenseError, verify_license

VALID = "valid"
TRIAL = "trial"
GRACE = "grace"
EXPIRED = "expired"
FOREIGN = "foreign"
DEMO = "demo"

#: сколько дней после истечения всё работает как прежде. Месяц — это цикл
#: согласования счёта у корпоративного клиента; меньше означало бы наказывать
#: за скорость его бухгалтерии.
GRACE_DAYS = 30

#: потолок выборки в демонстрационном режиме. Достаточно, чтобы увидеть, как
#: платформа работает; мало, чтобы принимать на этом решения.
DEMO_AGENT_CAP = 20_000

#: сколько дней работает бесплатная лицензия после ввода кода.
TRIAL_DAYS = 7

#: код бесплатной лицензии. Встроен в продукт — это решение владельца.
#:
#: ЧТО ЭТО НА САМОМ ДЕЛЕ. Не секрет и не защита: платформа едет читаемым
#: исходником, и всякий, кто откроет этот файл, увидит код. Его назначение
#: другое — дать возможность начать тому, КОМУ КОД ВРУЧИЛИ, не заводя ни
#: учётной записи, ни переписки, ни сервера активации. Одна строка из шести
#: знаков, работает без интернета, ничего о клиенте не собирает.
#:
#: Ограничивает доступ не он, а подписанная лицензия с привязкой к машине:
#: по коду дают семь дней, дальше нужна настоящая.
TRIAL_CODE = "SAA437"


def code_matches(entered: Any) -> bool:
    """Совпал ли введённый код. Регистр и пробелы не важны.

    Код диктуют по телефону, присылают в сообщении и переписывают с экрана —
    отказ из-за лишнего пробела или строчной буквы был бы отказом на ровном
    месте, и звонили бы по нему в поддержку.
    """
    return "".join(str(entered or "").split()).upper() == TRIAL_CODE


@dataclass
class LicenseState:
    """Состояние лицензии. Наружу отдаётся целиком — прятать тут нечего."""

    state: str = DEMO
    licensee: str = ""
    license_id: str = ""
    edition: str = "demo"
    expires_at: str = ""
    days_left: Optional[int] = None
    machine_code: str = ""
    reason: str = ""
    limits: Dict[str, Any] = field(default_factory=dict)

    @property
    def full(self) -> bool:
        """Полный ли режим. Единственная точка, по которой продукт решает."""
        return self.state in (VALID, TRIAL, GRACE)

    @property
    def watermark(self) -> str:
        """Подпись в выгрузках. Пиратская копия печатает документы с именем
        того, кому лицензия была выдана, — утечка становится отслеживаемой."""
        if self.state == TRIAL:
            return f"Бесплатная лицензия · осталось дней: {self.days_left}"
        if self.full and self.licensee:
            return f"{self.licensee} · лицензия {self.license_id}"
        return "ДЕМОНСТРАЦИОННЫЙ РЕЖИМ · не для принятия решений"

    def to_dict(self) -> Dict[str, Any]:
        return {"state": self.state, "licensee": self.licensee,
                "license_id": self.license_id, "edition": self.edition,
                "expires_at": self.expires_at, "days_left": self.days_left,
                "machine_code": self.machine_code, "reason": self.reason,
                "limits": dict(self.limits), "full": self.full,
                "watermark": self.watermark}


def _days_until(date_str: str, now: float) -> Optional[int]:
    if not date_str:
        return None
    try:
        end = datetime.strptime(date_str, "%Y-%m-%d").replace(
            tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None
    return int((end - now) // 86400)


def evaluate(blob: Optional[str], public_key: Dict[str, int], *,
             parts: Optional[Dict[str, str]] = None,
             trial_started_at: Optional[float] = None,
             clock=time.time) -> LicenseState:
    """Решить, в каком режиме работать. Единственный вход для всего продукта.

    Опрос железа делается ОДИН раз и передаётся дальше: он занимает секунды на
    Windows, и дёргать его на каждый запрос значило бы посадить кабинет.
    """
    parts = parts if parts is not None else fp.fingerprint_parts()
    code = fp.machine_fingerprint(parts)

    if not blob or not str(blob).strip():
        # Бесплатная лицензия включается ВВОДОМ КОДА, а не сама собой.
        # ``trial_started_at`` проставляется в момент активации; пока код не
        # введён, он None — и это демонстрационный режим, а не отказ.
        left = None
        remaining = None
        if trial_started_at is not None:
            used = (clock() - float(trial_started_at)) / 86400.0
            remaining = TRIAL_DAYS - used
            # округление ВВЕРХ: сразу после активации осталось семь дней, а не
            # шесть. Усечение дробной части съедало бы у клиента первый день,
            # и «дал семь» на деле означало бы шесть с хвостиком.
            left = max(0, int(math.ceil(remaining)))
        if remaining is not None and remaining > 0:
            return LicenseState(
                state=TRIAL, machine_code=code, days_left=left,
                edition="trial",
                reason=f"бесплатная лицензия, осталось дней: {left}",
                limits={})
        return LicenseState(state=DEMO, machine_code=code,
                            reason=("бесплатная лицензия закончилась"
                                    if remaining is not None
                                    else "введите код бесплатной лицензии "
                                         "или установите купленную"),
                            limits={"max_agents": DEMO_AGENT_CAP})

    try:
        lic: License = verify_license(str(blob).strip(), public_key)
    except LicenseError as e:
        return LicenseState(state=DEMO, machine_code=code, reason=str(e),
                            limits={"max_agents": DEMO_AGENT_CAP})

    # привязка к машине. Пустая привязка = переносимая лицензия, так выдаются
    # пробные и лицензии для отказоустойчивых кластеров
    if lic.machine and not fp.matches(lic.machine, parts):
        return LicenseState(
            state=FOREIGN, licensee=lic.licensee, license_id=lic.license_id,
            edition=lic.edition, expires_at=lic.expires_at, machine_code=code,
            reason=("лицензия выдана другой машине — сообщите код этой машины "
                    "поставщику, и вам выпустят новую"),
            limits={"max_agents": DEMO_AGENT_CAP})

    left = _days_until(lic.expires_at, clock())
    common = dict(licensee=lic.licensee, license_id=lic.license_id,
                  edition=lic.edition, expires_at=lic.expires_at,
                  days_left=left, machine_code=code, limits=dict(lic.limits))

    if left is None:                       # бессрочная
        return LicenseState(state=VALID, reason="", **common)
    if left >= 0:
        return LicenseState(state=VALID, reason="", **common)
    if left >= -GRACE_DAYS:
        return LicenseState(
            state=GRACE,
            reason=(f"срок лицензии истёк {abs(left)} дн. назад; "
                    f"платформа работает ещё {GRACE_DAYS + left} дн."),
            **common)
    common["limits"] = {"max_agents": DEMO_AGENT_CAP}
    return LicenseState(state=EXPIRED,
                        reason="срок лицензии истёк, льготный период закончился",
                        **common)


__all__ = ["LicenseState", "evaluate", "VALID", "TRIAL", "GRACE", "EXPIRED",
           "FOREIGN", "DEMO", "GRACE_DAYS", "DEMO_AGENT_CAP", "TRIAL_DAYS",
           "TRIAL_CODE", "code_matches"]
