# -*- coding: utf-8 -*-
"""Лицензия: содержимое, подпись и проверка подписи.

==========================================================================
ПОЧЕМУ ПОДПИСЬ, А НЕ ПАРОЛЬ
==========================================================================

Если бы лицензия проверялась общим секретом, этот секрет ехал бы клиенту — и
клиент мог бы выписать себе лицензию сам. Поэтому здесь асимметричная схема:
подписывает ЗАКРЫТЫЙ ключ поставщика, который не покидает машину поставщика
никогда, а в продукте лежит только ОТКРЫТЫЙ, которым можно лишь проверить.

==========================================================================
ПОЧЕМУ БЕЗ ВНЕШНИХ БИБЛИОТЕК
==========================================================================

Продукту нужна только ПРОВЕРКА, а проверка подписи RSA — это одно возведение
в степень по модулю, которое язык умеет сам (``pow`` с тремя аргументами
работает на длинных числах и делает это быстро). Значит поставка не тянет
двоичных зависимостей: меньше вес, меньше проблем со сборкой под macOS, и
нечему устаревать по безопасности.

Выпуск лицензий (подпись) живёт отдельно — см. ``issue.py``, он клиенту не
едет.

==========================================================================
ЧЕСТНО О СТОЙКОСТИ
==========================================================================

Схема здесь собрана из примитивов вручную, внешнего аудита не проходила. Это
осознанно и допустимо ИМЕННО ЗДЕСЬ: слабое место защиты от копирования — не
криптография, а то, что исходники едут читаемыми. Тому, кто способен подделать
подпись RSA-2048, куда проще стереть три строки проверки. Подпись стоит не
против криптоаналитика, а против обычного копирования и ради доказуемости
подделки.
"""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Optional, Tuple

#: показатель степени открытого ключа. 65537 — стандартный выбор: достаточно
#: велик против известных атак на малые показатели и дёшев при проверке.
PUBLIC_EXPONENT = 65537

#: префикс DigestInfo для SHA-256 по PKCS#1 v1.5. Константа из стандарта,
#: описывает алгоритм хеширования внутри подписи.
_SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


class LicenseError(Exception):
    """Лицензия не читается, подделана или выписана не тем ключом."""


@dataclass
class License:
    """Содержимое лицензии. Всё поле открыто и читаемо — секретов здесь нет.

    Скрывать содержимое незачем: клиент имеет право видеть, что именно ему
    выдано. Ценность даёт не тайна, а невозможность подделать подпись.
    """

    license_id: str
    licensee: str                    # кому выдана — попадает в водяной знак
    product: str = "Atlas"
    edition: str = "standard"
    issued_at: str = ""              # ГГГГ-ММ-ДД
    expires_at: str = ""             # ГГГГ-ММ-ДД, пусто = бессрочная
    #: признаки машины (см. fingerprint.py). Пусто = лицензия не привязана
    #: к железу — так выдаются пробные и переносимые лицензии
    machine: Dict[str, str] = field(default_factory=dict)
    #: потолки: сколько агентов, какие контуры. Превышение ограничивает
    #: конкретную операцию, а не роняет платформу
    limits: Dict[str, Any] = field(default_factory=dict)
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "License":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in known})


def canonical(payload: Dict[str, Any]) -> bytes:
    """Байты, которые подписываются.

    Порядок ключей закреплён сортировкой, пробелы убраны. Без этого одна и та
    же лицензия давала бы разные байты в зависимости от того, как её собрали, —
    и подпись переставала бы сходиться на ровном месте.
    """
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def _pkcs1_v15(digest: bytes, size: int) -> bytes:
    """Дополнение подписываемого блока по PKCS#1 v1.5.

    Дополнение не украшение: без него подпись можно подделать, подобрав число
    с нужным кубом. Проверяется потом СТРОГО, байт в байт.
    """
    tail = _SHA256_PREFIX + digest
    if size < len(tail) + 11:
        raise LicenseError("ключ слишком короткий для подписи SHA-256")
    padding = b"\xff" * (size - len(tail) - 3)
    return b"\x00\x01" + padding + b"\x00" + tail


def _int_to_bytes(value: int, size: int) -> bytes:
    return value.to_bytes(size, "big")


def sign_license(lic: License, private_key: Dict[str, int]) -> str:
    """Подписать лицензию закрытым ключом. Вызывается ТОЛЬКО у поставщика."""
    n, d = int(private_key["n"]), int(private_key["d"])
    size = (n.bit_length() + 7) // 8
    payload = lic.to_dict()
    digest = hashlib.sha256(canonical(payload)).digest()
    block = int.from_bytes(_pkcs1_v15(digest, size), "big")
    signature = pow(block, d, n)
    envelope = {
        "payload": payload,
        "sig": base64.b64encode(_int_to_bytes(signature, size)).decode("ascii"),
        "alg": "rsa-sha256",
    }
    raw = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
    return base64.b64encode(raw.encode("utf-8")).decode("ascii")


def verify_license(blob: str, public_key: Dict[str, int]) -> License:
    """Проверить подпись и вернуть содержимое. Любая неувязка — исключение.

    Возвращать «подозрительную» лицензию нельзя ни в каком виде: вызывающий код
    почти наверняка проверит только отсутствие ошибки, и полуправда превратится
    в полный доступ.
    """
    n, e = int(public_key["n"]), int(public_key.get("e", PUBLIC_EXPONENT))
    size = (n.bit_length() + 7) // 8
    try:
        envelope = json.loads(base64.b64decode(blob.encode("ascii"),
                                               validate=True).decode("utf-8"))
        payload = envelope["payload"]
        signature = base64.b64decode(envelope["sig"].encode("ascii"),
                                     validate=True)
    except Exception:
        raise LicenseError("лицензия повреждена или это не файл лицензии")

    if envelope.get("alg") != "rsa-sha256":
        raise LicenseError("неизвестный алгоритм подписи")
    if len(signature) != size:
        raise LicenseError("длина подписи не соответствует ключу")

    recovered = _int_to_bytes(pow(int.from_bytes(signature, "big"), e, n), size)
    digest = hashlib.sha256(canonical(payload)).digest()
    # сравнение целиком, включая дополнение: проверка только «хвоста» —
    # известная брешь, позволяющая подделать подпись при малом показателе
    if not _constant_eq(recovered, _pkcs1_v15(digest, size)):
        raise LicenseError("подпись не сходится: лицензия подделана "
                           "или выписана чужим ключом")
    return License.from_dict(payload)


def _constant_eq(a: bytes, b: bytes) -> bool:
    """Сравнение за постоянное время — чтобы подпись нельзя было подобрать
    побайтно, замеряя время ответа."""
    if len(a) != len(b):
        return False
    diff = 0
    for x, y in zip(a, b):
        diff |= x ^ y
    return diff == 0


__all__ = ["License", "LicenseError", "sign_license", "verify_license",
           "canonical", "PUBLIC_EXPONENT"]
