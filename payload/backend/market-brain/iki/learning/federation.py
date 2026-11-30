# -*- coding: utf-8 -*-
"""Граница клиент↔ядро: что уходит наверх, что приходит обратно.

Здесь проходит линия, на которой держится вся модель доверия: установка отдаёт
ВЫВОДЫ и не отдаёт ДАННЫЕ. Разница легко теряется в коде — достаточно кому-то
добавить «для отладки» поле с примером записи, — поэтому она закреплена тремя
механизмами, а не комментарием.

**Первое: белый список.** Состав исходящей записи перечислен явно
(:data:`ALLOWED_FIELDS`). Поле, которого в списке нет, наружу не уходит, даже
если оно появилось в :class:`~iki.learning.knowledge.Knowledge`. Обратный
подход — «убираем чувствительное из полного объекта» — ошибочен: при нём каждое
новое поле утекает по умолчанию, и утечка происходит от бездействия.

**Второе: ничего размерного.** Наружу идут доли, знаки и счётчики. Ни сумм, ни
объёмов, ни абсолютных значений показателей. По доле попаданий нельзя
восстановить оборот, по числу подтверждений — размер клиента.

**Третье: проверка на утечку.** :func:`assert_no_raw_leak` сверяет нагрузку со
списком локальных значений и падает, если хоть одно совпало. Проверка
тестируется и на ОТРИЦАТЕЛЬНОМ случае — проверка, которая ничего не ловит,
хуже отсутствующей, потому что создаёт ложное спокойствие.

Транспорт store-and-forward: узел недоступен — знание остаётся в очереди и
уйдёт в следующий раз. Ничего не теряется, даже если ядро лежало неделю.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from .. import config
from .knowledge import Knowledge

#: ЕДИНСТВЕННЫЙ разрешённый состав исходящей записи.
ALLOWED_FIELDS = (
    "knowledge_id",     # контент-адрес утверждения, не идентификатор клиента
    "kind",
    "subject",          # канонический ключ платформы
    "statement",        # формулировка на языке платформы
    "direction",        # знак
    "magnitude",        # БЕЗРАЗМЕРНАЯ доля
    "magnitude_sd",
    "support",          # число подтверждений
    "hit_rate",         # доля попаданий
    "falsifier",
    "industry",         # одна из надгрупп каталога — обобщение
    "horizon_days",
    "source",           # live | historical
    "level",
)

#: словарь самой платформы: одинаков на всех установках, о клиенте не говорит
#: ничего. Вычитается из «секретов», иначе проверка ловила бы ложные утечки на
#: собственных служебных словах (у клиента колонка `material` — а у нас канал
#: `cost.materials`), и её бы отключили.
_PLATFORM_VOCABULARY = frozenset({
    "macro", "cost", "energy", "materials", "finance", "logistics", "leadtime",
    "demand", "consumer", "supply", "availability", "regulation", "burden",
    "fx", "local", "gdp", "growth", "inflation", "rate", "policy", "industrial",
    "output", "oil", "price", "index", "causal", "pattern", "strategy",
    "mistake", "confidence", "reasoning", "observed", "corroborated",
    "contested", "refuted", "live", "historical", "direction", "magnitude",
    "support", "hit", "level", "subject", "statement", "falsifier", "industry",
    "horizon", "days", "kind", "knowledge", "id", "sd", "source",
})


def _tokens(text: str) -> set:
    """Слова, а не подстроки: подстрочное сравнение здесь непригодно — почти
    любое короткое имя колонки случайно входит в какой-нибудь служебный ключ."""
    out, cur = set(), []
    for ch in str(text).lower():
        if ch.isalnum():
            cur.append(ch)
        elif cur:
            out.add("".join(cur))
            cur = []
    if cur:
        out.add("".join(cur))
    return out


def _strings(obj: Any) -> Iterable[str]:
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            for s in _strings(v):
                yield s
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            for s in _strings(v):
                yield s


def _numbers(obj: Any) -> Iterable[float]:
    if isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        yield float(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            for n in _numbers(v):
                yield n
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            for n in _numbers(v):
                yield n


def to_payload(items: Sequence[Knowledge], *, client_id: str = "") -> Dict[str, Any]:
    """Знание → исходящая нагрузка. Белым списком, а не фильтром."""
    out = []
    for k in items:
        d = k.to_dict()
        out.append({f: d[f] for f in ALLOWED_FIELDS if f in d})
    return {"kind": "atlas_knowledge", "client_id": client_id,
            "sent_at": time.time(), "knowledge": out}


def from_payload(payload: Dict[str, Any]) -> List[Knowledge]:
    """Нагрузка → знание. Поля вне белого списка игнорируются и на приёме:
    ядро не обязано доверять тому, что прислали."""
    out = []
    for d in (payload.get("knowledge") or []):
        clean = {f: d[f] for f in ALLOWED_FIELDS if f in d}
        try:
            out.append(Knowledge.from_dict(clean))
        except Exception:
            continue
    return out


def assert_no_raw_leak(payload: Dict[str, Any],
                       local_values: Sequence[str],
                       *, totals: Optional[Sequence[float]] = None) -> None:
    """Бросить, если в нагрузку попало локальное значение или абсолютная сумма.

    ``local_values`` — всё, что является данными клиента: имена колонок,
    регионы, контрагенты, поставщики, заголовки. ``totals`` — абсолютные
    величины, которых наружу быть не должно ни в каком виде.
    """
    outgoing = set()
    for s in _strings(payload):
        outgoing |= _tokens(s)
    for secret in local_values:
        own = _tokens(secret) - _PLATFORM_VOCABULARY
        if own and own <= outgoing:
            raise AssertionError(
                f"в исходящую нагрузку попало локальное значение «{secret}» — "
                f"сырые данные предприятия не имеют права покидать машину клиента")
    for total in (totals or []):
        if not total:
            continue
        for value in _numbers(payload):
            if abs(value - float(total)) < 1e-6:
                raise AssertionError(
                    f"в исходящую нагрузку попала абсолютная величина {total}")


@dataclass
class SyncResult:
    """Итог обмена с ядром — честный, включая «дверь закрыта»."""
    sent: int = 0
    received: int = 0
    reachable: bool = True
    error: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"sent": self.sent, "received": self.received,
                "reachable": self.reachable, "error": self.error}


class FederationClient:
    """Сторона установки: копит знание, отдаёт наверх, принимает обновления.

    Очередь на диске: узел недоступен — запись ждёт следующего раза. Отметка о
    доставке лежит ОТДЕЛЬНО от самих данных, поэтому недоступное ядро ничего
    не теряет.
    """

    def __init__(self, root: Optional[Path] = None, *, client_id: str = ""):
        self.root = Path(root) if root else (config.data_dir() / "federation")
        self.client_id = client_id or _default_client_id()
        self._outbox = self.root / "outbox.ndjson"
        self._sent = self.root / "sent.txt"
        self._inbox = self.root / "inbox.ndjson"

    # -- очередь -----------------------------------------------------------
    def enqueue(self, items: Sequence[Knowledge]) -> int:
        """Поставить знание в очередь на отправку. Идемпотентно по content-id."""
        known = {k.knowledge_id for k in self.pending()} | self.delivered()
        fresh = [k for k in items if k.is_admissible and k.knowledge_id not in known]
        if not fresh:
            return 0
        self.root.mkdir(parents=True, exist_ok=True)
        with self._outbox.open("a", encoding="utf-8") as f:
            for k in fresh:
                f.write(json.dumps(k.to_dict(), ensure_ascii=False,
                                   separators=(",", ":")) + "\n")
        return len(fresh)

    def pending(self) -> List[Knowledge]:
        if not self._outbox.exists():
            return []
        done = self.delivered()
        out = []
        for line in self._outbox.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                k = Knowledge.from_dict(json.loads(line))
            except (json.JSONDecodeError, TypeError):
                continue
            if k.knowledge_id not in done:
                out.append(k)
        return out

    def delivered(self) -> set:
        if not self._sent.exists():
            return set()
        return {ln.strip() for ln in
                self._sent.read_text(encoding="utf-8").splitlines() if ln.strip()}

    def mark_delivered(self, ids: Iterable[str]) -> int:
        already = self.delivered()
        fresh = [str(i) for i in ids if i and str(i) not in already]
        if not fresh:
            return 0
        self.root.mkdir(parents=True, exist_ok=True)
        with self._sent.open("a", encoding="utf-8") as f:
            for i in fresh:
                f.write(i + "\n")
        return len(fresh)

    # -- обмен -------------------------------------------------------------
    def sync(self, post_fn: Callable, *, endpoint: str = "", token: str = "",
             local_values: Optional[Sequence[str]] = None,
             totals: Optional[Sequence[float]] = None,
             verify: bool = True) -> SyncResult:
        """Отдать накопленное и принять обновление.

        ``verify`` прогоняет проверку утечки ПЕРЕД отправкой: она стоит
        микросекунды, а цена ошибки здесь равна доверию к продукту.
        """
        res = SyncResult()
        items = self.pending()
        if not items:
            return res
        payload = to_payload(items, client_id=self.client_id)
        if verify:
            assert_no_raw_leak(payload, list(local_values or []), totals=totals)
        try:
            answer = post_fn(endpoint, payload, token) or {}
        except Exception as e:
            res.reachable = False
            res.error = f"{type(e).__name__}: {e}"
            return res

        accepted = answer.get("accepted") if isinstance(answer, dict) else None
        ids = list(accepted) if accepted else [k.knowledge_id for k in items]
        res.sent = self.mark_delivered(ids)

        incoming = from_payload(answer if isinstance(answer, dict) else {})
        if incoming:
            self.root.mkdir(parents=True, exist_ok=True)
            with self._inbox.open("a", encoding="utf-8") as f:
                for k in incoming:
                    f.write(json.dumps(k.to_dict(), ensure_ascii=False,
                                       separators=(",", ":")) + "\n")
            res.received = len(incoming)
        return res

    def inbox(self) -> List[Knowledge]:
        """Знание, полученное от ядра. Последнее по content-id побеждает."""
        if not self._inbox.exists():
            return []
        by_id: Dict[str, Knowledge] = {}
        for line in self._inbox.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                k = Knowledge.from_dict(json.loads(line))
            except (json.JSONDecodeError, TypeError):
                continue
            by_id[k.knowledge_id] = k
        return list(by_id.values())

    def adopt(self) -> List[Any]:
        """Превратить знание ядра в механизмы графа — КАНДИДАТАМИ.

        Опыт сети приходит наблюдением, а не приказом. Даже подтверждённое
        десятью установками знание входит ``candidate``: подъём до ``reference``
        делают предохранители на ЭТОЙ машине, до ``promoted`` — реальные исходы
        ЭТОГО клиента. Иначе появился бы обходной путь, по которому чужой опыт
        двигал бы числа без единой местной проверки — а рынки установок разные,
        и «подтверждено у других» не равно «верно здесь».
        """
        try:
            from ..brain.schema import CANDIDATE, Mechanism, Provenance
        except Exception:
            return []
        out: List[Any] = []
        for k in self.inbox():
            if k.kind != "causal" or not k.direction or "->" not in k.subject:
                continue
            cause, effect = k.subject.split("->", 1)
            out.append(Mechanism(
                cause_key=cause.strip(), effect_key=effect.strip(),
                discipline=9, mtype="economic", sign=int(k.direction),
                form="linear", magnitude=k.magnitude,
                magnitude_sd=max(k.magnitude_sd, abs(k.magnitude) * 0.5),
                confidence=CANDIDATE,
                provenance=Provenance(
                    origin="federation", source_ref="atlas_core",
                    extractor="atlas_core", verified_by="none",
                    note=(f"опыт сети: подтверждений {k.support}, установок "
                          f"{k.instances}, доля попаданий {k.hit_rate}, "
                          f"уровень {k.level}"))))
        return out


def _default_client_id() -> str:
    """Метка узла из конфигурации. Не PII и не имя машины: если не задана —
    пусто, и ядро проставит свою."""
    fn = getattr(config, "telemetry_client_id", None)
    try:
        return fn() if callable(fn) else ""
    except Exception:
        return ""


def serve_core(core: Any, payload: Dict[str, Any], *,
               industry: str = "", secret: str = "",
               seen: Optional[Any] = None) -> Dict[str, Any]:
    """Сторона ядра: принять нагрузку и вернуть ответ с обновлением.

    Чистая функция от нагрузки — транспорт (HTTP, файл, шина) её не касается,
    поэтому обмен целиком тестируется без сети.

    ``secret`` задан — пакет обязан прийти ЗАПЕЧАТАННЫМ, открытый отвергается.
    Иначе защита обходилась бы тривиально: пришли то же самое без печати, и
    ядро приняло бы. Ответ уходит запечатанным тем же ключом.
    """
    if secret:
        from . import crypto
        envelope = payload.get("sealed") if isinstance(payload, dict) else None
        if not envelope:
            raise crypto.SealError("ядро принимает только запечатанные пакеты")
        payload = crypto.unseal(envelope, secret, seen=seen)

    items = from_payload(payload)
    report = core.ingest(items, client_id=str(payload.get("client_id", "")))
    back = core.distribute(industry=industry)
    answer = to_payload(back, client_id="atlas_core")
    answer["accepted"] = [k.knowledge_id for k in items]
    answer["merge"] = report.to_dict()
    if secret:
        from . import crypto
        return {"sealed": crypto.seal(answer, secret, sender="atlas_core",
                                      counter=int(time.time() * 1000)
                                      ).to_dict()}
    return answer


__all__ = ["FederationClient", "SyncResult", "ALLOWED_FIELDS", "to_payload",
           "from_payload", "assert_no_raw_leak", "serve_core"]
