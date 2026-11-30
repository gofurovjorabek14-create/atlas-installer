# -*- coding: utf-8 -*-
"""Загрузка демо-профиля в платформу и возврат исходных данных.

Ничего не удаляется. Прежние журналы приёма и подключений отодвигаются в
сторону — в тот же каталог, с отметкой времени в имени, — и возвращаются
одной командой. Это не осторожность ради осторожности: в журнале клиента
лежат его настоящие выгрузки, и потерять их из-за подготовки к показу
было бы обменом неравноценным.
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .demo_profiles import ОПИСАНИЕ, собрать
from .integrations.schema import (ConsentScope, FieldMapping,
                                  IngestRecord, IntegrationBinding)
from .integrations.store import IntegrationStore

#: Журналы, которые составляют «текущий набор данных клиента».
_ЖУРНАЛЫ = ("ingest.ndjson", "bindings.ndjson", "sync_log.ndjson")
#: Решения принадлежат набору данных, а не платформе. Решение «поднять цену
#: на пряжу» в реестре банка — не мелочь: оно занимает экран, на который
#: смотрят первым, и сообщает, что платформу показывали кому-то другому.
#: Точность тоже уезжает с ними: MAPE, посчитанный по ценам на пряжу, к
#: банку отношения не имеет, а выглядит как его собственная метрика.
_ЖУРНАЛЫ_РЕШЕНИЙ = ("UZ.decisions.ndjson", "UZ.forecasts.ndjson",
                    "UZ.outcomes.ndjson")
#: Метка настоящих данных клиента. Ставится один раз и не перезаписывается.
_МЕТКА = "отложено"
#: Метка отработавшего демо-набора. Его тоже не удаляем, но и за данные
#: клиента не выдаём.
_МЕТКА_ДЕМО = "демо-архив"


def _каталог(store: IntegrationStore) -> Path:
    return store._p("ingest.ndjson").parent


def _каталог_решений(store: IntegrationStore) -> Path:
    return _каталог(store).parent / "decisions"


def _это_демо(store: IntegrationStore) -> bool:
    """Лежит ли сейчас в платформе демо-набор, а не данные клиента."""
    try:
        привязки = store.bindings()
    except Exception:                                        # noqa: BLE001
        return False
    if not привязки:
        return False
    # Признаков несколько, и это не перестраховка. Когда признак сменился с
    # имени на адрес, наборы, заведённые по-старому, перестали опознаваться
    # — и один из них получил метку данных клиента. «Вернуть» достал бы
    # демо вместо настоящей выгрузки, и заметили бы это в лучшем случае
    # через неделю. Узнаём по ЛЮБОМУ из признаков, когда-либо использованных.
    def отраслевой(п) -> bool:
        адрес = str(п.get("endpoint", ""))
        имя = str(п.get("name", ""))
        return (адрес.startswith("reference://") or адрес.startswith("demo://")
                or имя.startswith("ДЕМО"))

    return all(отраслевой(п) for п in привязки)


def отложить(store: Optional[IntegrationStore] = None) -> List[str]:
    """Сдвинуть текущие журналы в сторону. Возвращает список файлов.

    Метка «отложено» принадлежит ТОЛЬКО настоящим данным клиента и ставится
    один раз. Иначе второе переключение профиля отодвигало бы демо-набор под
    той же меткой, «вернуть» доставал бы самое свежее — то есть демо, — и
    настоящие выгрузки уходили бы всё глубже, пока владелец не обнаружил бы
    подмену в самый неподходящий момент.
    """
    store = store or IntegrationStore()
    корень = _каталог(store)
    когда = time.strftime("%Y%m%d-%H%M%S")
    метка = _МЕТКА_ДЕМО if _это_демо(store) else _МЕТКА
    отложенные: List[str] = []
    for папка, журналы in ((корень, _ЖУРНАЛЫ),
                           (_каталог_решений(store), _ЖУРНАЛЫ_РЕШЕНИЙ)):
        for имя in журналы:
            путь = папка / имя
            if not путь.exists():
                continue
            цель = папка / f"{имя}.{метка}-{когда}"
            shutil.move(str(путь), str(цель))
            отложенные.append(цель.name)
    return отложенные if метка == _МЕТКА else []


def вернуть(store: Optional[IntegrationStore] = None) -> List[str]:
    """Вернуть самый свежий отложенный набор на место."""
    store = store or IntegrationStore()
    корень = _каталог(store)
    метки = sorted({p.name.split(f".{_МЕТКА}-")[1]
                    for p in корень.glob(f"*.{_МЕТКА}-*")
                    if f".{_МЕТКА}-" in p.name}, reverse=True)
    if not метки:
        return []
    свежая = метки[0]
    вернулись: List[str] = []
    for папка, журналы in ((корень, _ЖУРНАЛЫ),
                           (_каталог_решений(store), _ЖУРНАЛЫ_РЕШЕНИЙ)):
        for имя in журналы:
            источник = папка / f"{имя}.{_МЕТКА}-{свежая}"
            if not источник.exists():
                continue
            цель = папка / имя
            if цель.exists():
                # Отработавший набор тоже не выбрасываем.
                shutil.move(str(цель), str(папка / f"{имя}.{_МЕТКА_ДЕМО}-{свежая}"))
            shutil.move(str(источник), str(цель))
            вернулись.append(имя)
    return вернулись


def _подключение(имя: str, ключ: str, строки: List[Dict[str, Any]]
                 ) -> IntegrationBinding:
    поля = list(строки[0].keys()) if строки else []
    return IntegrationBinding(
        client_id="default",
        platform_key="custom_file",
        credentials_ref="",
        consent=ConsentScope(
            client_id="default",
            purpose="демонстрация возможностей платформы",
            lawful_basis="contract",
            granted=True,
        ),
        field_map=[FieldMapping(source_field=п, target_prop=п,
                                is_pii=False) for п in поля],
        target_object_type="metric",
        pk_field=ключ,
        endpoint=f"reference://{имя}",
        name=имя,
    )


def загрузить(профиль: str, *, отложить_текущее: bool = True) -> Dict[str, Any]:
    """Положить демо-профиль в платформу как обычные подключённые системы."""
    store = IntegrationStore()
    отложенные = отложить(store) if отложить_текущее else []
    store = IntegrationStore()          # перечитать пустые журналы

    наборы = собрать(профиль)
    сейчас = time.time()
    всего = 0
    подключений: List[str] = []
    for имя, ключ, строки in наборы:
        привязка = _подключение(имя, ключ, строки)
        store.put_binding(привязка)
        подключений.append(имя)
        for н, строка in enumerate(строки):
            store.append_ingest(IngestRecord(
                binding_id=привязка.binding_id,
                client_id="default",
                platform_key="custom_file",
                pk=f"{строка.get(ключ, н)}|{н}",
                props=dict(строка),
                pii_fields=[],
                fetched_at=сейчас,
                consent_id="демо",
            ))
            всего += 1
        store.append_sync_log(привязка.binding_id, ok=True, accepted=len(строки))

    return {
        "профиль": профиль,
        "описание": ОПИСАНИЕ.get(профиль, ""),
        "подключений": подключений,
        "записей": всего,
        "отложено": отложенные,
    }


__all__ = ["загрузить", "вернуть", "отложить"]
