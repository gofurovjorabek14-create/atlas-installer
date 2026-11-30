"""Каноническая псевдонимизация — единая для всех платформ (телефоны/локаторы/Iki).

Односторонняя: identity → pseudonym = "u_" + hex(HMAC-SHA256(key, subject_id))[:N].
Ключ (key_ps) не покидает Identity-контур; обратное преобразование — только через
привилегированный Reident (4-eyes, вне этого модуля). Стабильна в пределах эпохи
ключа: один субъект → один псевдоним → можно строить ряды/графы, не раскрывая личность.

Собрана из проверенного `platform_core.security.pseudonymize` (телефоны) как
общий фундамент — при переводе платформ на iki_core все используют этот модуль.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from datetime import datetime, timezone

PSEUDONYM_PREFIX = "u_"
DEFAULT_LEN = 24  # hex-символов


class PseudonymizationUnavailable(RuntimeError):
    """key_ps недоступен → конвейер останавливается (fail-closed), PII не пишется."""


@dataclass(frozen=True)
class KeyEpoch:
    epoch_id: str
    key_ps: bytes
    valid_from: datetime
    valid_to: datetime | None = None

    def covers(self, moment: datetime) -> bool:
        if moment < self.valid_from:
            return False
        return self.valid_to is None or moment < self.valid_to


class Pseudonymizer:
    """Односторонний псевдонимизатор с ротацией эпох ключа."""

    def __init__(self, epochs: list[KeyEpoch], *, length: int = DEFAULT_LEN,
                 cache_size: int = 100_000) -> None:
        if not epochs:
            raise PseudonymizationUnavailable("no key epochs configured")
        self._epochs = sorted(epochs, key=lambda e: e.valid_from)
        self._length = length
        # Кэш субъект→псевдоним в пределах эпохи: один субъект → один HMAC, не на
        # каждое событие. Ключ учитывает epoch_id, поэтому ротация ключа не путает
        # эпохи. Ограничен по размеру (FIFO-сброс), чтобы не расти безгранично.
        self._cache_size = cache_size
        self._cache: dict[tuple[str, str], str] = {}

    def _epoch(self, moment: datetime | None = None) -> KeyEpoch:
        moment = moment or datetime.now(timezone.utc)
        for epoch in reversed(self._epochs):
            if epoch.covers(moment):
                return epoch
        raise PseudonymizationUnavailable("no active key epoch")

    def pseudonymize(self, subject_id: str, *, moment: datetime | None = None) -> str:
        epoch = self._epoch(moment)
        key = (epoch.epoch_id, subject_id)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        digest = hmac.new(epoch.key_ps, subject_id.encode("utf-8"), hashlib.sha256).hexdigest()
        pseudonym = f"{PSEUDONYM_PREFIX}{digest[: self._length]}"
        if len(self._cache) >= self._cache_size:
            # простой FIFO-сброс самого старого, чтобы кэш не рос бесконечно
            self._cache.pop(next(iter(self._cache)))
        self._cache[key] = pseudonym
        return pseudonym
