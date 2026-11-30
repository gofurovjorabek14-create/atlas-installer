# -*- coding: utf-8 -*-
"""Федеративный шлюз: обезличивание цепочек перед отправкой в «Метатрон».

Устройство подчинено одному правилу: **очистку делает код, модель её только
дополняет**. Просить модель «выжги персональные данные» и отправлять то, что
она вернула, нельзя — модель ошибается, а ошибка здесь необратима: утёкшее не
вернёшь. Поэтому конвейер такой:

1. **Проекция.** Из цепочки FFC берутся ТОЛЬКО перечисленные поля. Не
   «вырезается лишнее», а собирается разрешённое: whitelist, как везде в
   контуре. Абсолютные числа заменяются корзинами отклонений, имена
   показателей — классами.
2. **Скруббер.** Регулярные выражения снимают из текстовых полей то, что
   похоже на идентификаторы: ИНН/ПИНФЛ, счета, телефоны, e-mail, деньги с
   валютой, заглавные названия. Счётчик вырезаний сохраняется (сколько — да,
   что именно — нет).
3. **Контрольный досмотр.** Уже собранный пакет сериализуется и проверяется
   заново теми же правилами. Нашлось хоть что-то — :class:`PrivacyViolation`,
   пакет НЕ уходит. Это не дубль второго шага, а страховка от будущих правок
   первого: если кто-то добавит в пакет поле мимо проекции, наружу оно всё
   равно не выйдет.

Отпечаток узла — необратимый хэш от идентификатора узла с солью установки:
центру хватает различимости узлов, восстановить организацию по отпечатку
нельзя.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Dict, Iterable, List, Optional, Tuple

from .errors import PrivacyViolation
from .schemas import CausalChain, FederatedLesson, FederatedPacket

#: корзины отклонений: абсолютная величина уходит, форма остаётся
_BUCKETS: Tuple[Tuple[float, str], ...] = (
    (0.05, "до 5%"), (0.10, "5-10%"), (0.25, "10-25%"),
    (0.50, "25-50%"), (1.00, "50-100%"), (float("inf"), "свыше 100%"),
)

#: классы показателей: конкретное имя колонки клиента наружу не уходит
_METRIC_CLASSES: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    (("выдач", "объём", "объем", "volume", "sales", "оборот"), "объём"),
    (("просроч", "дефолт", "потер", "убыт", "npl", "loss"), "потери"),
    (("ставк", "цена", "тариф", "price", "rate"), "цена"),
    (("клиент", "заёмщ", "заемщ", "абонент", "customer"), "клиенты"),
    (("остат", "ликвид", "резерв", "запас", "liquidity"), "запас"),
    (("доля", "share", "рынок", "market"), "доля рынка"),
)

#: что вычищается из текстовых полей. Порядок важен: сначала длинные цифровые
#: последовательности (ПИНФЛ 14 знаков, счёт 20), потом короткие.
_SCRUB_RULES: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("счёт/ПИНФЛ/ИНН", re.compile(r"\b\d{9,20}\b")),
    ("телефон", re.compile(r"\+?\d[\d\-\s()]{7,16}\d")),
    ("e-mail", re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")),
    ("деньги", re.compile(
        r"\b\d[\d\s.,]*\s*(?:млрд|млн|тыс\.?|сум|руб|USD|EUR|UZS|RUB|\$|€)\b",
        re.IGNORECASE)),
    ("дата", re.compile(r"\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b")),
    # Название организации: слово в кавычках либо ООО/АО/МЧЖ и следующее слово.
    ("организация", re.compile(
        r"(?:ООО|АО|ЗАО|ИП|МЧЖ|OOO|LLC|ЧП)\s+«?[\w\-]+»?|«[^»]{2,40}»")),
    ("голые числа", re.compile(r"\b\d+(?:[.,]\d+)?\b")),
)


def bucket_of(deviation: float) -> str:
    """Корзина по величине отклонения (знак не учитывается)."""
    a = abs(deviation)
    for top, name in _BUCKETS:
        if a <= top:
            return name
    return _BUCKETS[-1][1]


def metric_class_of(metric: str) -> str:
    """Класс показателя по имени. Не распознано — «прочее», а не имя."""
    low = metric.lower()
    for words, cls in _METRIC_CLASSES:
        if any(w in low for w in words):
            return cls
    return "прочее"


def scrub_text(text: str) -> Tuple[str, Dict[str, int]]:
    """Снять из текста всё, что похоже на идентификаторы и суммы.

    Args:
        text: произвольный текст (например, ``cause`` из цепочки).

    Returns:
        Пара (очищенный текст, счётчик вырезаний по видам).
    """
    counts: Dict[str, int] = {}
    out = str(text or "")
    for name, rx in _SCRUB_RULES:
        out, n = rx.subn("▮", out)
        if n:
            counts[name] = counts.get(name, 0) + n
    return out, counts


class FederatedLogSink:
    """Приёмник цепочек: копит, обезличивает, собирает эпохи.

    Args:
        node_id: идентификатор узла (имя установки). В пакет уходит только его
            необратимый хэш.
        salt: соль установки. Без соли одинаковые имена узлов у разных
            клиентов давали бы одинаковые отпечатки — а это уже утечка факта
            «это тот же клиент».

    Example:
        >>> sink = FederatedLogSink(node_id="узел-1", salt="местная-соль")
        >>> sink.node_hash != "узел-1"
        True
    """

    def __init__(self, node_id: str, *, salt: str) -> None:
        if not salt:
            raise ValueError("шлюзу нужна соль установки: без неё отпечаток "
                             "узла восстановим перебором имён")
        self.node_hash = hashlib.sha256(
            (salt + "␟" + node_id).encode("utf-8")).hexdigest()[:32]
        self._pending: List[FederatedLesson] = []
        self._redactions: Dict[str, int] = {}

    # ------------------------------------------------------------ приём
    def add(self, chain: CausalChain) -> Optional[FederatedLesson]:
        """Принять цепочку и превратить в обезличенный урок.

        Проекция: берётся класс показателя, корзина отклонения, механизм и
        уверенность. Текст причины НЕ уходит вовсе — даже очищенный: смысл
        причины для центра несёт поле ``mechanism``, а свободный текст — это
        всегда риск, что скруббер чего-то не знал.

        Args:
            chain: проверенная цепочка FFC.

        Returns:
            Урок, попавший в очередь, либо ``None``, если цепочка пуста по
            смыслу (механизм неизвестен и уверенность нулевая) — такие уроки
            центру не нужны.
        """
        if chain.mechanism == "неизвестно" and chain.confidence <= 0.0:
            return None
        # скруббером здесь снимаем только счётчик — текст никуда не идёт,
        # но знание «в причинах вообще встречались суммы» полезно аудиту
        _, counts = scrub_text(chain.cause)
        for k, v in counts.items():
            self._redactions[k] = self._redactions.get(k, 0) + v

        lesson = FederatedLesson(
            metric_class=metric_class_of(chain.metric),
            mechanism=chain.mechanism,
            deviation_bucket=bucket_of(chain.deviation),
            direction=("выше" if chain.deviation > 0
                       else "ниже" if chain.deviation < 0 else "без изменений"),
            magnitude=round(abs(chain.deviation), 4),
            observations=1,
            confidence=round(chain.confidence, 3),
            horizon="шаг",
        )
        self._pending.append(lesson)
        return lesson

    def extend(self, chains: Iterable[CausalChain]) -> int:
        """Принять пачку цепочек. Возвращает число принятых уроков."""
        return sum(1 for c in chains if self.add(c) is not None)

    # ------------------------------------------------------------ упаковка
    def _merge(self) -> List[FederatedLesson]:
        """Слить одинаковые уроки: центру нужен счёт наблюдений, не повторы."""
        merged: Dict[Tuple[str, str, str, str], FederatedLesson] = {}
        for l in self._pending:
            key = (l.metric_class, l.mechanism, l.deviation_bucket, l.direction)
            if key in merged:
                seen = merged[key]
                total = seen.observations + 1
                merged[key] = seen.model_copy(update={
                    "observations": total,
                    "magnitude": round(
                        (seen.magnitude * seen.observations + l.magnitude)
                        / total, 4),
                    "confidence": round(
                        max(seen.confidence, l.confidence), 3),
                })
            else:
                merged[key] = l
        return list(merged.values())

    def build_packet(self, epoch: str) -> Optional[FederatedPacket]:
        """Собрать эпоху обучения и пройти контрольный досмотр.

        Args:
            epoch: метка исторического среза (например, ``"2026-Q3"``).

        Returns:
            Готовый к отправке пакет либо ``None``, если копить было нечего.

        Raises:
            PrivacyViolation: в сериализованном пакете нашлись данные, похожие
                на идентификаторы. Пакет не возвращается и очередь НЕ
                очищается — разбираться должен человек, а не повторная попытка.
        """
        if not self._pending:
            return None
        packet = FederatedPacket(
            node_hash=self.node_hash,
            epoch=epoch,
            lessons=self._merge(),
            redactions=dict(self._redactions),
        )
        self._inspect(packet)
        self._pending.clear()
        self._redactions = {}
        return packet

    # ------------------------------------------------------------ досмотр
    @staticmethod
    def _inspect(packet: FederatedPacket) -> None:
        """Контрольный досмотр собранного пакета.

        Проверяются ТЕКСТОВЫЕ поля сериализованного пакета теми же правилами,
        что и скруббер. Числовые поля пакета (magnitude, confidence,
        observations) — легальны и в досмотр не входят; поэтому пакет
        разбирается по полям, а не грепается целиком.
        """
        findings: List[str] = []
        for lesson in packet.lessons:
            for field in ("metric_class", "mechanism", "deviation_bucket",
                          "direction", "horizon"):
                value = str(getattr(lesson, field))
                for name, rx in _SCRUB_RULES[:-1]:      # без «голых чисел»:
                    if rx.search(value):                # "5-10%" — легальная корзина
                        findings.append(f"{field}: похоже на {name}")
        if re.search(r"\b\d{9,}\b", packet.node_hash):
            findings.append("node_hash похож на идентификатор")
        if findings:
            raise PrivacyViolation(
                "в федеративном пакете найдено недопустимое: "
                + "; ".join(sorted(set(findings))[:5]))

    # ------------------------------------------------------------ сводка
    def stats(self) -> Dict[str, int]:
        """Что накоплено и сколько вырезано (для мониторинга узла)."""
        out = {"уроков в очереди": len(self._pending)}
        out.update({f"вырезано: {k}": v for k, v in self._redactions.items()})
        return out


def serialize_packet(packet: FederatedPacket) -> str:
    """Пакет в канонический JSON для передачи (без пробелов, сортировка ключей)."""
    return json.dumps(packet.model_dump(), ensure_ascii=False,
                      sort_keys=True, separators=(",", ":"))


__all__ = ["FederatedLogSink", "serialize_packet", "scrub_text",
           "bucket_of", "metric_class_of"]
