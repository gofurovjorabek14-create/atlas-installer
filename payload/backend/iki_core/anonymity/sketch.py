"""Сливаемый счётчик уникальных субъектов — фундамент k-анонимности на любом масштабе.

Точный на малых кардинальностях (порог k=5..1000 обязан различать «<5» и «>=5»),
HyperLogLog на больших (фиксированная память, ассоциативное слияние). Хранит
хэши/регистры, не сами идентификаторы субъектов.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field

_HLL_P = 14
_HLL_M = 1 << _HLL_P
_HLL_ALPHA = 0.7213 / (1 + 1.079 / _HLL_M)
_DEFAULT_EXACT_THRESHOLD = 4096
_MASK64 = (1 << 64) - 1


def _hash64(item: str) -> int:
    return int.from_bytes(hashlib.blake2b(item.encode("utf-8"), digest_size=8).digest(), "big")


def _hll_index_and_rank(h: int) -> tuple[int, int]:
    idx = h >> (64 - _HLL_P)
    rest = (h << _HLL_P) & _MASK64
    if rest == 0:
        return idx, (64 - _HLL_P) + 1
    return idx, 64 - rest.bit_length() + 1


@dataclass
class DistinctSketch:
    exact_threshold: int = _DEFAULT_EXACT_THRESHOLD
    _exact: set[int] | None = field(default_factory=set)
    _registers: bytearray | None = None
    _count_cache: int | None = None      # кэш HLL-оценки
    _dirty: bool = False                  # True => регистры менялись, кэш устарел

    def add(self, subject: str) -> None:
        self._add_hash(_hash64(subject))

    def _add_hash(self, h: int) -> None:
        if self._exact is not None:
            self._exact.add(h)
            if len(self._exact) > self.exact_threshold:
                self._promote()
        else:
            self._add_hll(h)

    def _promote(self) -> None:
        assert self._exact is not None
        self._registers = bytearray(_HLL_M)
        for h in self._exact:
            self._add_hll(h)
        self._exact = None

    def _add_hll(self, h: int) -> None:
        assert self._registers is not None
        idx, rank = _hll_index_and_rank(h)
        if rank > self._registers[idx]:
            self._registers[idx] = rank
            self._dirty = True         # регистр изменился → кэш count устарел

    @property
    def is_exact(self) -> bool:
        return self._exact is not None

    def count(self) -> int:
        if self._exact is not None:
            return len(self._exact)      # точный режим — дёшево
        assert self._registers is not None
        # HLL: полный проход по регистрам дорог — кэшируем, инвалидируем при add/merge
        if not self._dirty and self._count_cache is not None:
            return self._count_cache
        inv_sum = 0.0
        zeros = 0
        for r in self._registers:
            inv_sum += 2.0 ** (-r)
            if r == 0:
                zeros += 1
        est = _HLL_ALPHA * _HLL_M * _HLL_M / inv_sum
        if est <= 2.5 * _HLL_M and zeros > 0:
            est = _HLL_M * math.log(_HLL_M / zeros)
        self._count_cache = int(round(est))
        self._dirty = False
        return self._count_cache

    def at_least(self, k: int) -> bool:
        return self.count() >= k

    def merge(self, other: "DistinctSketch") -> "DistinctSketch":
        out = DistinctSketch(exact_threshold=min(self.exact_threshold, other.exact_threshold))
        if self._exact is not None and other._exact is not None:
            union = self._exact | other._exact
            if len(union) <= out.exact_threshold:
                out._exact = union
                return out
            out._exact = None
            out._registers = bytearray(_HLL_M)
            for h in union:
                out._add_hll(h)
            return out
        out._exact = None
        out._registers = bytearray(_HLL_M)
        for src in (self, other):
            if src._exact is not None:
                for h in src._exact:
                    out._add_hll(h)
            elif src._registers is not None:
                for i in range(_HLL_M):
                    if src._registers[i] > out._registers[i]:
                        out._registers[i] = src._registers[i]
        return out
