# -*- coding: utf-8 -*-
"""Канонические схемы МФО и распознавание полей учётных выгрузок.

Учётные системы называют одно и то же по-разному: ``contract_no``, ``№ договора``,
``shartnoma_raqami``. Разбор по форме значений (:mod:`iki.derive`) с этим
справляется для общего случая, но кредитному контуру нужны ИМЕНОВАННЫЕ поля:
без знания, где сумма, где срок и где дата выдачи, нельзя построить винтаж.

Отсюда словарь синонимов — узкий и явный. Он не угадывает смысл, а сопоставляет
известные написания; поле, которого нет, остаётся пустым, и дальше по цепочке
это видно как отсутствие, а не как ноль.

ПЕРСОНАЛЬНЫЕ ДАННЫЕ здесь не хранятся. ``pseudonymize`` превращает ПИНФЛ,
телефон и ФИО в соль+хеш на входе; исходные значения дальше схемы не проходят.
Соль обязательна и не имеет значения по умолчанию: хеш без соли для девятизначного
ПИНФЛ обращается перебором за секунды.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field, asdict
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

#: синонимы канонических полей. Порядок внутри кортежа — приоритет.
FIELD_SYNONYMS: Dict[str, Tuple[str, ...]] = {
    "loan_id": ("loan_id", "contract_no", "contract_id", "номер договора",
                "№ договора", "договор", "shartnoma", "shartnoma_raqami",
                "kredit_id", "id_кредита"),
    "client_key": ("client_key", "client_id", "borrower_id", "клиент",
                   "заемщик", "заёмщик", "пинфл", "pinfl", "mijoz", "qarz_oluvchi"),
    "issued_at": ("issued_at", "issue_date", "дата выдачи", "дата_выдачи",
                  "выдан", "berilgan_sana", "start_date", "дата начала"),
    "principal": ("principal", "amount", "сумма", "сумма кредита", "summa",
                  "kredit_summasi", "выдано"),
    "term_months": ("term_months", "term", "срок", "срок месяцев", "muddat"),
    "rate_annual": ("rate_annual", "rate", "ставка", "процент", "foiz", "апр",
                    "apr"),
    "product": ("product", "product_code", "продукт", "вид кредита", "mahsulot"),
    "channel": ("channel", "source", "канал", "источник", "kanal"),
    "branch": ("branch", "branch_code", "филиал", "отделение", "filial"),
    "officer_key": ("officer_key", "officer", "менеджер", "кредитный офицер",
                    "инспектор", "xodim"),
    "district": ("district", "region", "район", "область", "махалля", "mahalla",
                 "tuman", "viloyat"),
    "declared_income": ("declared_income", "income", "доход", "заявленный доход",
                        "daromad"),
    "employment": ("employment", "занятость", "тип занятости", "ish_turi"),
    "dsti": ("dsti", "dti", "пдн", "долговая нагрузка"),
    "collateral_value": ("collateral_value", "залог", "обеспечение", "garov"),
    "employer_key": ("employer_key", "employer", "работодатель", "место работы",
                     "ish_joyi"),
    "address_key": ("address_key", "address", "адрес", "manzil"),
    "guarantors": ("guarantors", "поручители", "поручитель", "kafil"),
    # платежи
    "paid_at": ("paid_at", "pay_datetime", "pay_date", "дата платежа",
                "дата оплаты", "tolov_sanasi"),
    "amount": ("amount", "pay_amount", "сумма платежа", "оплачено", "tolov"),
    "planned_amount": ("planned_amount", "plan_amount", "план", "плановый платёж",
                       "плановый платеж", "reja"),
    "due_date": ("due_date", "срок платежа", "дата погашения", "muddat_sanasi"),
    # исходы
    "dpd": ("dpd", "days_past_due", "просрочка", "дней просрочки", "kechikish"),
    "status": ("status", "статус", "holat"),
    "closed_at": ("closed_at", "end_date", "дата закрытия", "yopilgan_sana"),
}

#: поля, которые ОБЯЗАНЫ быть псевдонимизированы на входе
PII_FIELDS = frozenset({"client_key", "officer_key", "employer_key",
                        "address_key", "guarantors"})

#: минимальная длина соли. Короткая соль не защищает: пространство ПИНФЛ мало.
MIN_SALT_LEN = 16


class MissingSalt(ValueError):
    """Псевдонимизация без соли. Хеш без соли обращается перебором."""


def normalize_key(name: str) -> str:
    """Привести имя колонки к сопоставимому виду."""
    s = unicodedata.normalize("NFKC", str(name or "")).strip().lower()
    s = s.replace("ё", "е")
    return re.sub(r"[\s\-_.]+", " ", s).strip()


def detect_fields(columns: Iterable[str]) -> Dict[str, str]:
    """Сопоставить колонки выгрузки каноническим полям.

    Возвращает ``{канон: исходное_имя}``. Поле, которому не нашлось колонки,
    в словаре ОТСУТСТВУЕТ — вызывающая сторона обязана это заметить, а не
    получить пустую строку и работать дальше как ни в чём не бывало.
    """
    norm = {normalize_key(c): c for c in columns}
    out: Dict[str, str] = {}
    for canon, syns in FIELD_SYNONYMS.items():
        for s in syns:
            key = normalize_key(s)
            if key in norm:
                out[canon] = norm[key]
                break
        if canon in out:
            continue
        # частичное совпадение — только если оно однозначно
        hits = [orig for k, orig in norm.items()
                if any(normalize_key(s) in k for s in syns)]
        if len(hits) == 1:
            out[canon] = hits[0]
    return out


def pseudonymize(value: Any, salt: str) -> str:
    """Соль + SHA-256, первые 16 байт в hex. Пустое значение остаётся пустым."""
    if not str(salt or "").strip():
        raise MissingSalt("соль не задана — псевдонимизация не выполняется")
    if len(str(salt)) < MIN_SALT_LEN:
        raise MissingSalt("соль короче %d знаков — подбирается перебором"
                          % MIN_SALT_LEN)
    v = str(value or "").strip()
    if not v:
        return ""
    return hashlib.sha256((salt + "|" + v).encode("utf-8")).hexdigest()[:32]


def parse_date(value: Any) -> Optional[date]:
    """Разобрать дату в распространённых локальных форматах. ``None`` — не дата."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    s = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%Y/%m/%d", "%d-%m-%Y",
                "%Y-%m-%d %H:%M:%S", "%d.%m.%Y %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(s[:len(fmt) + 2].strip(), fmt).date()
        except ValueError:
            continue
    return None


def parse_number(value: Any) -> Optional[float]:
    """Разобрать число с локальными разделителями. ``None`` — не число.

    Пустая строка даёт ``None``, а не ноль: «поле не заполнено» и «значение
    равно нулю» в кредитных данных значат совершенно разное.
    """
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = re.sub(r"[\s ]", "", str(value))
    s = s.replace(",", ".")
    s = re.sub(r"[^\d.\-]", "", s)
    if s in ("", "-", "."):
        return None
    try:
        return float(s)
    except ValueError:
        return None


@dataclass
class LoanRecord:
    """Канонический договор."""

    loan_id: str = ""
    client_key: str = ""
    issued_at: Optional[date] = None
    principal: Optional[float] = None
    term_months: Optional[int] = None
    rate_annual: Optional[float] = None
    product: str = ""
    channel: str = ""
    branch: str = ""
    officer_key: str = ""
    district: str = ""
    declared_income: Optional[float] = None
    employment: str = ""
    dsti: Optional[float] = None
    collateral_value: Optional[float] = None
    employer_key: str = ""
    address_key: str = ""
    guarantors: List[str] = field(default_factory=list)
    dpd: Optional[int] = None
    status: str = ""
    closed_at: Optional[date] = None

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        for k in ("issued_at", "closed_at"):
            d[k] = d[k].isoformat() if d[k] else None
        return d


@dataclass
class PaymentRecord:
    """Канонический платёж."""

    loan_id: str = ""
    paid_at: Optional[date] = None
    amount: Optional[float] = None
    planned_amount: Optional[float] = None
    channel: str = ""
    due_date: Optional[date] = None
    hour: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        for k in ("paid_at", "due_date"):
            d[k] = d[k].isoformat() if d[k] else None
        return d


def _hour_of(value: Any) -> Optional[int]:
    """Час платежа, если он вообще записан. Иначе ``None``, а не полночь.

    Ноль вместо отсутствующего часа создал бы у всех клиентов признак
    «платит ночью» — и поведенческая модель выучила бы его как настоящий.
    """
    if isinstance(value, datetime):
        return value.hour
    s = str(value or "")
    m = re.search(r"[T ](\d{1,2}):(\d{2})", s)
    return int(m.group(1)) if m else None


def to_loan(row: Dict[str, Any], mapping: Dict[str, str], salt: str
            ) -> LoanRecord:
    """Собрать договор из строки выгрузки с псевдонимизацией ПДн."""
    def raw(canon: str) -> Any:
        col = mapping.get(canon)
        return row.get(col) if col else None

    def pid(canon: str) -> str:
        v = raw(canon)
        return pseudonymize(v, salt) if v else ""

    gr = raw("guarantors")
    guarantors: List[str] = []
    if gr:
        parts = re.split(r"[;,|]", str(gr))
        guarantors = [pseudonymize(p, salt) for p in parts if str(p).strip()]

    term = parse_number(raw("term_months"))
    dpd = parse_number(raw("dpd"))
    return LoanRecord(
        loan_id=str(raw("loan_id") or "").strip(),
        client_key=pid("client_key"),
        issued_at=parse_date(raw("issued_at")),
        principal=parse_number(raw("principal")),
        term_months=int(term) if term is not None else None,
        rate_annual=parse_number(raw("rate_annual")),
        product=str(raw("product") or "").strip(),
        channel=str(raw("channel") or "").strip(),
        branch=str(raw("branch") or "").strip(),
        officer_key=pid("officer_key"),
        district=str(raw("district") or "").strip(),
        declared_income=parse_number(raw("declared_income")),
        employment=str(raw("employment") or "").strip(),
        dsti=parse_number(raw("dsti")),
        collateral_value=parse_number(raw("collateral_value")),
        employer_key=pid("employer_key"),
        address_key=pid("address_key"),
        guarantors=guarantors,
        dpd=int(dpd) if dpd is not None else None,
        status=str(raw("status") or "").strip(),
        closed_at=parse_date(raw("closed_at")))


def to_payment(row: Dict[str, Any], mapping: Dict[str, str]) -> PaymentRecord:
    """Собрать платёж из строки выгрузки. ПДн в платежах нет."""
    def raw(canon: str) -> Any:
        col = mapping.get(canon)
        return row.get(col) if col else None

    paid_raw = raw("paid_at")
    return PaymentRecord(
        loan_id=str(raw("loan_id") or "").strip(),
        paid_at=parse_date(paid_raw),
        amount=parse_number(raw("amount")),
        planned_amount=parse_number(raw("planned_amount")),
        channel=str(raw("channel") or "").strip(),
        due_date=parse_date(raw("due_date")),
        hour=_hour_of(paid_raw))


#: поля, без которых журнал выдач бесполезен для винтажного анализа
REQUIRED_LOAN = ("loan_id", "issued_at", "principal")

#: поля, без которых журнал платежей бесполезен
REQUIRED_PAYMENT = ("loan_id", "paid_at", "amount")


def check_completeness(mapping: Dict[str, str], kind: str
                       ) -> Tuple[bool, List[str]]:
    """Хватает ли распознанных полей. Возвращает ``(ок, чего не хватает)``."""
    required = REQUIRED_LOAN if kind == "loans" else REQUIRED_PAYMENT
    missing = [f for f in required if f not in mapping]
    return (not missing), missing


__all__ = ["FIELD_SYNONYMS", "PII_FIELDS", "LoanRecord", "PaymentRecord",
           "detect_fields", "pseudonymize", "parse_date", "parse_number",
           "to_loan", "to_payment", "check_completeness", "normalize_key",
           "MissingSalt", "REQUIRED_LOAN", "REQUIRED_PAYMENT", "MIN_SALT_LEN"]
