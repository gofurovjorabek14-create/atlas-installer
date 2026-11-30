# -*- coding: utf-8 -*-
"""Родословная числа: из каких выгрузок и скольких строк оно собрано.

Последний незакрытый принцип шкалы зрелости («Сбор, уровень 6»): число без
родословной нельзя ни оспорить, ни починить — когда директор спрашивает
«откуда это?», ответ обязан называть ЕГО файлы и счёт строк, а не контур
платформы.

Здесь — общий сборщик: по записям журнала приёма считает, сколько строк
пришло из какого подключения, и переводит это в подпись человеческим языком.
Имена берутся из реестра подключений (то, как файл называется у клиента),
технические binding_id на экран не выходят.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence


def по_записям(записи: Sequence[Dict[str, Any]],
               имена: Optional[Dict[str, str]] = None
               ) -> List[Dict[str, Any]]:
    """[{источник, строк}] по записям, отсортировано по убыванию строк."""
    имена = имена or {}
    счёт: Dict[str, int] = {}
    for з in записи:
        б = str(з.get("binding_id") or "")
        счёт[б] = счёт.get(б, 0) + 1
    из = [{"источник": имена.get(б) or "выгрузка без имени",
           "строк": n} for б, n in счёт.items()]
    из.sort(key=lambda x: -x["строк"])
    return из


def имена_подключений() -> Dict[str, str]:
    """binding_id → имя файла, как его видит клиент."""
    try:
        from .integrations.store import IntegrationStore
        return {b.get("binding_id", ""): (b.get("name")
                                          or b.get("platform_key") or "")
                for b in IntegrationStore().bindings()
                if not b.get("_deleted")}
    except Exception:                                        # noqa: BLE001
        return {}


def подпись(записи: Sequence[Dict[str, Any]],
            имена: Optional[Dict[str, str]] = None) -> str:
    """«посчитано по: Касса.xlsx — 24 строки; …» — для строки под числом."""
    строки = по_записям(записи, имена if имена is not None
                        else имена_подключений())
    if not строки:
        return ""
    части = []
    for с in строки[:4]:
        n = с["строк"]
        слово = ("строка" if n % 10 == 1 and n % 100 != 11 else
                 "строки" if n % 10 in (2, 3, 4) and n % 100 not in
                 (12, 13, 14) else "строк")
        части.append(f"{с['источник']} — {n} {слово}")
    хвост = ("" if len(строки) <= 4
             else f"; и ещё {len(строки) - 4} источников")
    return "посчитано по: " + "; ".join(части) + хвост


__all__ = ["по_записям", "имена_подключений", "подпись"]
