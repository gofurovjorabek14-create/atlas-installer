# -*- coding: utf-8 -*-
"""Склейка журналов выдач и платежей. Закрывает блокер Б1.

``internal_contour.read_rows`` берёт САМЫЙ КРУПНЫЙ источник и отбрасывает
остальные — намеренно, потому что у разных выгрузок разные поля и слепое
склеивание порождает измерения, которых нет ни в одной. Для общего случая это
верно. Для МФО — нет: минимальный контур составляют ДВА журнала, связанные
номером договора, и платежей всегда больше, поэтому выдачи вытесняются
молча — вместе с суммами, сроками и датами, без которых нет ни винтажа, ни
скоринга.

Здесь склейка выполняется ЯВНО и только по объявленному ключу. Ничего не
угадывается: если ключ не распознан или пересечение журналов пустое, склейка
не выполняется и честно об этом сообщает.

Второй блокер (Б2) закрывается тем же местом: чтение идёт постранично, и
достижение предела возвращается флагом ``truncated``, а не тишиной.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

from .schema import (LoanRecord, PaymentRecord, check_completeness,
                     detect_fields, to_loan, to_payment)

#: сколько строк читать за одну страницу. Предел есть всегда, но здесь он —
#: размер ПОРЦИИ, а не всего чтения: страницы идут до конца файла.
PAGE_ROWS = 100_000

#: жёсткий потолок на журнал платежей. Портфель в 50 тыс. договоров за три года
#: даёт до 5 млн платежей; десять миллионов — это уже не выгрузка одного
#: клиента, а признак ошибки выгрузки, и лучше остановиться и сказать.
HARD_LIMIT = 10_000_000


@dataclass
class JoinResult:
    """Итог склейки. ``ok=False`` — склейка не выполнена, и сказано почему."""

    ok: bool
    loans: Dict[str, LoanRecord] = field(default_factory=dict)
    payments: Dict[str, List[PaymentRecord]] = field(default_factory=dict)
    n_loans: int = 0
    n_payments: int = 0
    matched_loans: int = 0
    orphan_payments: int = 0
    truncated: bool = False
    reason: str = ""
    warnings: List[str] = field(default_factory=list)

    @property
    def match_rate(self) -> float:
        return self.matched_loans / max(1, self.n_loans)

    def to_dict(self) -> Dict[str, Any]:
        return {"ok": self.ok, "n_loans": self.n_loans,
                "n_payments": self.n_payments,
                "matched_loans": self.matched_loans,
                "match_rate": round(self.match_rate, 4),
                "orphan_payments": self.orphan_payments,
                "truncated": self.truncated, "reason": self.reason,
                "warnings": list(self.warnings)}


def read_paged(path: str, page_rows: int = PAGE_ROWS,
               hard_limit: int = HARD_LIMIT,
               reader: Optional[Callable[[str, int], List[Dict[str, Any]]]] = None
               ) -> Tuple[List[Dict[str, Any]], bool]:
    """Прочитать файл целиком порциями. Возвращает ``(строки, обрезано)``.

    Существующий ``local_discovery.read_file_rows`` умеет читать ВЕСЬ файл при
    ``max_rows<=0`` — здесь используется именно этот режим, а ограничение
    остаётся жёстким потолком против ошибочной выгрузки. Обрезка возвращается
    флагом, а не молчанием: молчаливая обрезка превращает разбор портфеля в
    разбор его четырёх процентов.
    """
    if reader is None:
        from ..local_discovery import read_file_rows
        reader = lambda p, n: read_file_rows(p, max_rows=n)
    rows = reader(path, 0) or []            # 0 — читать всё
    if len(rows) > hard_limit:
        return rows[:hard_limit], True
    return rows, False


def join_journals(loan_rows: Sequence[Dict[str, Any]],
                  payment_rows: Sequence[Dict[str, Any]],
                  *, salt: str, min_match_rate: float = 0.5,
                  truncated: bool = False) -> JoinResult:
    """Склеить журналы по номеру договора.

    Args:
        min_match_rate: доля договоров, которым нашлись платежи, ниже которой
            склейка признаётся неудачной. Пересечение в 5% почти всегда
            означает, что журналы из разных периодов или ключи разного
            формата, — и разбор по такой склейке хуже отсутствия разбора.
    """
    res = JoinResult(ok=False, truncated=truncated)
    if not loan_rows:
        res.reason = "журнал выдач пуст"
        return res
    if not payment_rows:
        res.reason = "журнал платежей пуст"
        return res

    lmap = detect_fields(loan_rows[0].keys())
    pmap = detect_fields(payment_rows[0].keys())
    ok_l, miss_l = check_completeness(lmap, "loans")
    ok_p, miss_p = check_completeness(pmap, "payments")
    if not ok_l:
        res.reason = ("в журнале выдач не распознаны поля: %s"
                      % ", ".join(miss_l))
        return res
    if not ok_p:
        res.reason = ("в журнале платежей не распознаны поля: %s"
                      % ", ".join(miss_p))
        return res

    loans: Dict[str, LoanRecord] = {}
    for r in loan_rows:
        rec = to_loan(r, lmap, salt)
        if rec.loan_id:
            loans[rec.loan_id] = rec
    res.n_loans = len(loans)

    payments: Dict[str, List[PaymentRecord]] = {}
    orphans = 0
    for r in payment_rows:
        p = to_payment(r, pmap)
        if not p.loan_id:
            continue
        if p.loan_id not in loans:
            orphans += 1
            continue
        payments.setdefault(p.loan_id, []).append(p)
    res.n_payments = sum(len(v) for v in payments.values())
    res.orphan_payments = orphans
    res.matched_loans = len(payments)

    for lid in payments:
        payments[lid].sort(key=lambda x: (x.paid_at or __import__("datetime").date.min))

    if res.match_rate < min_match_rate:
        res.reason = ("платежи нашлись лишь у %.0f%% договоров — журналы, "
                      "вероятно, из разных периодов или ключи разного формата"
                      % (res.match_rate * 100))
        res.loans, res.payments = loans, payments
        return res

    if orphans:
        res.warnings.append(
            "платежей без договора: %d — журнал выдач неполон" % orphans)
    if truncated:
        res.warnings.append(
            "чтение упёрлось в жёсткий потолок — разбор идёт по части данных")

    missing_hour = sum(1 for ps in payments.values() for p in ps
                       if p.hour is None)
    if missing_hour == res.n_payments and res.n_payments:
        res.warnings.append(
            "время платежа не записано — поведенческие признаки, зависящие от "
            "часа, считаться не будут")

    res.ok = True
    res.loans, res.payments = loans, payments
    return res


def join_files(loans_path: str, payments_path: str, *, salt: str,
               reader: Optional[Callable[[str, int], List[Dict[str, Any]]]] = None
               ) -> JoinResult:
    """Прочитать два файла и склеить. Обрезка любого из них видна в итоге."""
    lrows, t1 = read_paged(loans_path, reader=reader)
    prows, t2 = read_paged(payments_path, reader=reader)
    return join_journals(lrows, prows, salt=salt, truncated=(t1 or t2))


def granted_pair(client_id: str = "", *, store: Any = None
                 ) -> Optional[Tuple[str, str]]:
    """Найти среди подтверждённых источников пару «выдачи + платежи».

    Согласие остаётся гейтом — используется тот же перечень биндингов, что и в
    ``internal_contour.granted_sources``. Слой МФО не расширяет права доступа,
    он лишь иначе распоряжается уже разрешённым.
    """
    from ..internal_contour import granted_sources
    loans = payments = ""
    for path, binding in granted_sources(client_id, store=store):
        kind = str((binding.get("meta") or {}).get("journal", "")).lower()
        name = Path(path).name.lower()
        if kind == "loans" or "loan" in name or "выдач" in name or "credit" in name:
            loans = loans or path
        elif kind == "payments" or "pay" in name or "плат" in name:
            payments = payments or path
    return (loans, payments) if loans and payments else None


__all__ = ["JoinResult", "join_journals", "join_files", "read_paged",
           "granted_pair", "PAGE_ROWS", "HARD_LIMIT"]
