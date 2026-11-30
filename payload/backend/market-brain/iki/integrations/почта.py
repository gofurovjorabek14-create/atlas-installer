# -*- coding: utf-8 -*-
"""Приём отчётов из почты (09.10.2026, этап 5 ТЗ приёма; флаг ``IKI_MAIL_INTAKE``,
отдельный от наблюдения за папками, по умолчанию выключен).

ЗАЧЕМ. Филиал отправляет отчёт письмом на выделенный ящик — и он должен попасть
в Атлас так же, как файл, положенный в папку.

КАК. Один выделенный ящик для отчётов, IMAP, ТОЛЬКО ЧТЕНИЕ: ящик открывается
командой EXAMINE (только чтение), письма читаются ``BODY.PEEK`` — они не
помечаются прочитанными, ничего не удаляется, не переносится и не отмечается.
Берутся вложения-таблицы от РАЗРЕШЁННЫХ отправителей (адрес или домен
«@filial.uz»); пустой список — не берётся ничего, и это сказано. Вложение
ложится в папку ящика (своя подпапка на отправителя: «отчёт.xlsx» двух филиалов
не затирают друг друга, а исправленный отчёт того же филиала заменяет прежний),
и дальше идёт ТЕМ ЖЕ путём, что файл в папке (``папки.py``): повтор по хешу,
проверка структуры, «ждёт подтверждения». Наблюдение за папкой ящика заводится
по первому вложению (оно и образец привязки; согласие — настройка ящика
человеком с целью обработки).

Пароль — только в ``secrets.py``; в настройках ящика — хэндл. Отправитель
сверяется по полю «От» письма — его можно подделать; защита от этого — именно
ВЫДЕЛЕННЫЙ ящик, адрес которого знают только филиалы.
"""
from __future__ import annotations

import email
import email.policy
import hashlib
import imaplib
import os
import re
import time
from email.utils import parseaddr
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .store import IntegrationStore

#: Писем за один заход — защита от ящика, где скопились тысячи писем.
ПИСЕМ_ЗА_ЗАХОД = 200
#: Вложение крупнее — не берётся (с причиной).
ПРЕДЕЛ_ВЛОЖЕНИЯ = 50_000_000


def включено() -> bool:
    from .. import config
    return config.mail_intake_default()


def ид_ящика(сервер: str, логин: str, ящик: str) -> str:
    return "m_" + hashlib.sha1(f"{сервер.lower()}|{логин.lower()}|{ящик}".encode("utf-8")).hexdigest()[:12]


def папка_ящика(ид: str) -> Path:
    from .. import config
    return Path(config.data_dir()) / "почта" / ид


def _безопасное_имя(имя: str) -> str:
    """Имя вложения → имя файла без пути и запрещённых знаков (никаких «..\\»)."""
    имя = os.path.basename(str(имя or "").replace("\\", "/"))
    имя = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", имя).strip(" .")
    return имя[:150] or "вложение"


def разрешён(отправитель: str, список: List[str]) -> bool:
    а = (отправитель or "").strip().lower()
    if not а or "@" not in а:
        return False
    for п in список or ():
        п = п.strip().lower()
        if not п:
            continue
        if п.startswith("@") and а.endswith(п):
            return True
        if а == п:
            return True
    return False


def создать(store: Any, *, сервер: str, логин: str, пароль: str, порт: int = 993,
            ssl: bool = True, ящик: str = "INBOX", отправители: Optional[List[str]] = None,
            purpose: str = "аналитика и прогноз по отчётам филиалов",
            secrets: Any = None, сейчас: Optional[float] = None) -> Dict[str, Any]:
    from .secrets import SecretStore
    сервер, логин = (сервер or "").strip(), (логин or "").strip()
    if not сервер or not логин:
        raise ValueError("нужны сервер IMAP и логин ящика")
    ид = ид_ящика(сервер, логин, ящик)
    было = next((я for я in store.ящики() if я["id"] == ид), None)
    сейф = secrets or SecretStore()
    if было:
        сейф.delete(было.get("credentials_ref", ""))
    запись = {"id": ид, "сервер": сервер, "порт": int(порт), "ssl": bool(ssl), "логин": логин,
              "credentials_ref": сейф.put(пароль or ""), "ящик": ящик or "INBOX",
              "отправители": [о.strip().lower() for о in (отправители or []) if о.strip()],
              "цель": purpose, "папка": str(папка_ящика(ид)), "включено": True,
              "uidvalidity": (было or {}).get("uidvalidity"),
              "последний_uid": int((было or {}).get("последний_uid") or 0),
              "создано_at": (было or {}).get("создано_at") or (time.time() if сейчас is None else сейчас)}
    Path(запись["папка"]).mkdir(parents=True, exist_ok=True)
    store.записать_ящик(запись)
    return {k: v for k, v in запись.items() if k != "credentials_ref"}


def _uidvalidity(с: Any) -> Optional[str]:
    _тип, данные = с.response("UIDVALIDITY")
    if данные and данные[0] is not None:
        return данные[0].decode() if isinstance(данные[0], bytes) else str(данные[0])
    return None


def забрать(store: Any, ящик: Dict[str, Any], *, imap: Optional[Callable[..., Any]] = None,
            secrets: Any = None, сейчас: Optional[float] = None) -> Dict[str, Any]:
    """Один заход в ящик: новые письма → вложения разрешённых отправителей в папку.

    Ошибка (нет связи, неверный пароль) — исключение: вызывающий пишет её в
    журнал заходов, и папка ящика краснеет в плашке здоровья."""
    from .secrets import SecretStore
    сейчас = time.time() if сейчас is None else сейчас
    пароль = (secrets or SecretStore()).get(ящик.get("credentials_ref", "")) or ""
    класс = imap or (imaplib.IMAP4_SSL if ящик.get("ssl", True) else imaplib.IMAP4)
    итог: Dict[str, Any] = {"писем": 0, "вложений": 0, "пропущено": [], "сохранено": []}
    с = класс(ящик["сервер"], int(ящик.get("порт") or 993), timeout=30)
    try:
        try:
            if (ящик["логин"] + пароль).isascii():
                с.login(ящик["логин"], пароль)
            else:
                # LOGIN в imaplib пропускает только ASCII: пароль с кириллицей
                # ронял вход ошибкой кодировки. AUTHENTICATE PLAIN несёт UTF-8.
                с.authenticate("PLAIN", lambda _вызов: f"\0{ящик['логин']}\0{пароль}".encode("utf-8"))
        except imaplib.IMAP4.error as e:
            raise PermissionError(f"почтовый сервер отказал во входе в ящик «{ящик['логин']}»: "
                                  f"проверьте логин и пароль ({e})") from None
        тип, _ = с.select(ящик.get("ящик") or "INBOX", readonly=True)     # EXAMINE
        if тип != "OK":
            raise ValueError(f"папки «{ящик.get('ящик')}» в ящике нет")
        uv = _uidvalidity(с)
        последний = int(ящик.get("последний_uid") or 0)
        if ящик.get("uidvalidity") and uv and str(ящик["uidvalidity"]) != uv:
            последний = 0                    # ящик пересоздан: номера писем начались заново
        тип, найдено = с.uid("SEARCH", None, f"UID {последний + 1}:*")
        номера = sorted(int(x) for x in (найдено[0] or b"").split() if int(x) > последний)
        if not ящик.get("отправители"):
            итог["пропущено"].append("не задан список разрешённых отправителей — вложения не берутся")
        for uid in номера[:ПИСЕМ_ЗА_ЗАХОД]:
            итог["писем"] += 1
            тип, части = с.uid("FETCH", str(uid), "(BODY.PEEK[])")
            сырьё = next((ч[1] for ч in части if isinstance(ч, tuple) and len(ч) > 1), b"")
            письмо = email.message_from_bytes(сырьё, policy=email.policy.default)
            отправитель = parseaddr(str(письмо.get("From", "")))[1].lower()
            if not разрешён(отправитель, ящик.get("отправители") or []):
                итог["пропущено"].append(f"письмо {uid} от «{отправитель or 'неизвестно'}» — "
                                         f"отправитель не в списке разрешённых")
                continue
            for вложение in письмо.iter_attachments():
                итог["вложений"] += 1
                сохранено = _сохранить(ящик, отправитель, uid, вложение)
                (итог["сохранено"] if сохранено.get("путь") else итог["пропущено"]).append(
                    сохранено.get("путь") or сохранено.get("причина"))
        if номера:
            последний = max(номера[:ПИСЕМ_ЗА_ЗАХОД])
        итог["ещё_писем"] = max(0, len(номера) - ПИСЕМ_ЗА_ЗАХОД)
        # Накопительный итог: последний заход без новых писем не должен
        # затирать на экране то, что ящик уже принёс (живая проверка).
        было = ящик.get("всего") or {}
        всего = {"писем": int(было.get("писем") or 0) + итог["писем"],
                 "сохранено": int(было.get("сохранено") or 0) + len(итог["сохранено"])}
        store.записать_ящик({**ящик, "uidvalidity": uv, "последний_uid": последний,
                             "проверено_at": сейчас, "всего": всего, "ошибка": "",
                             "итог": {**итог, "пропущено": итог["пропущено"][-20:]}})
        return итог
    finally:
        try:
            с.logout()
        except Exception:                                     # noqa: BLE001
            pass


def _сохранить(ящик: Dict[str, Any], отправитель: str, uid: int, вложение: Any) -> Dict[str, Any]:
    from ..приём_любого import РАСШИРЕНИЯ_ТАБЛИЦ
    имя = _безопасное_имя(вложение.get_filename() or "")
    if not имя.lower().endswith(РАСШИРЕНИЯ_ТАБЛИЦ):
        return {"причина": f"вложение «{имя}» письма {uid} — не таблица, не берётся"}
    данные = вложение.get_payload(decode=True) or b""
    if len(данные) > ПРЕДЕЛ_ВЛОЖЕНИЯ:
        return {"причина": f"вложение «{имя}» больше {ПРЕДЕЛ_ВЛОЖЕНИЯ // 1_000_000} МБ — не берётся"}
    куда = Path(ящик["папка"]) / _безопасное_имя(отправитель)
    куда.mkdir(parents=True, exist_ok=True)
    цель = куда / имя
    # Пишется во временный файл и переименовывается: наблюдатель никогда не
    # увидит половину вложения (имя «.part» он пропускает).
    врем = цель.with_name(цель.name + ".part")
    врем.write_bytes(данные)
    os.replace(врем, цель)
    return {"путь": str(цель)}


def пройти(store: Any = None, *, imap: Optional[Callable[..., Any]] = None,
           secrets: Any = None, сейчас: Optional[float] = None) -> List[Dict[str, Any]]:
    """Все ящики: забрать письма; папка ящика встаёт под наблюдение по первому
    вложению. Ошибка ящика — в журнал заходов его папки (краснеет в плашке)."""
    from . import папки
    store = store or IntegrationStore()
    сейчас = time.time() if сейчас is None else сейчас
    итоги = []
    for я in store.ящики():
        if not я.get("включено", True):
            continue
        н = next((x for x in store.наблюдения() if x.get("папка") == я["папка"]), None)
        try:
            итог = забрать(store, я, imap=imap, secrets=secrets, сейчас=сейчас)
            if н is None and итог["сохранено"]:
                н = папки.создать(store, я["папка"], подпапки=True, purpose=я.get("цель") or "",
                                  источник=f"почта {я['логин']}", сейчас=сейчас)["наблюдение"]
            итоги.append({"ящик": я["id"], "ok": True, **итог})
        except Exception as e:                                # noqa: BLE001
            текст = f"почтовый ящик «{я['логин']}»: {e}"
            if н is not None:
                store.append_sync_log(н["binding_id"], ok=False, error=текст, at=сейчас)
            store.записать_ящик({**я, "проверено_at": сейчас, "ошибка": текст})
            итоги.append({"ящик": я["id"], "ok": False, "ошибка": текст})
    return итоги


def сводка(store: Any = None) -> List[Dict[str, Any]]:
    """Для экрана — без хэндла пароля."""
    store = store or IntegrationStore()
    return [{k: v for k, v in я.items() if k != "credentials_ref"} for я in store.ящики()]


def убрать(store: Any, ид: str, *, secrets: Any = None) -> None:
    from .secrets import SecretStore
    я = next((x for x in store.ящики() if x["id"] == ид), None)
    if я is None:
        raise ValueError("ящик не найден")
    (secrets or SecretStore()).delete(я.get("credentials_ref", ""))
    store.записать_ящик({**я, "удалено": True, "включено": False, "credentials_ref": ""})


__all__ = ["включено", "ид_ящика", "папка_ящика", "разрешён", "создать", "забрать", "пройти",
           "сводка", "убрать", "ПИСЕМ_ЗА_ЗАХОД", "ПРЕДЕЛ_ВЛОЖЕНИЯ"]
