"""Защита от разностных атак на витрины — второй слой поверх k-анонимности.

k-анонимность подавляет группы меньше k (§13.2), но актор всё ещё может вычесть
два ПЕРЕСЕКАЮЩИХСЯ запроса и выделить отдельного субъекта: оба запроса по
отдельности проходят подавление (каждая группа >= k), а их РАЗНОСТЬ раскрывает
подгруппу меньше k (§13.5). Пример: «команда eng, Q1» → 10 человек и «команда
eng, Q1, стаж > 5 лет» → 8 человек; вычитание изолирует 2 субъектов (< k).

`QuerySetGuard` ведёт по-акторный журнал уже наблюдённых результатов
(витрина / измерение-ключ / период → размер группы) и перед ответом на новый
запрос проверяет: не отличается ли он от более раннего запроса того же актора так,
что разность размеров некоторой группы попадает в интервал (0, k) — т.е. изолирует
меньше k субъектов. Если да — запрос помечается (его нельзя отдавать as-is).

Область действия — ВНУТРИПРОЦЕССНАЯ (журнал в памяти, без TTL). Реальное
развёртывание подпирает это общим хранилищем, ключ которого — актор + временнОе
окно (скользящие сутки/сессия), чтобы журнал не рос безгранично и работал между
инстансами. Здесь — эталон контракта и логики предиката.
"""

from __future__ import annotations

from typing import Hashable, Iterable, Union

from iki_core.anonymity.kanon import DEFAULT_K  # единый k с k-анонимным накопителем

# размер(ы) группы: одно число или их набор (запрос может вернуть несколько строк)
Sizes = Union[int, Iterable[int]]


def violates_query_set_restriction(size_a: int, size_b: int, k: int) -> bool:
    """True, если РАЗНОСТЬ двух пересекающихся запросов изолирует < k субъектов.

    Разностная атака (§13.5): два запроса, отличающиеся фильтром, дают размеры
    групп `size_a` и `size_b`; вычитание раскрывает подгруппу размером
    |size_a - size_b|. Нарушение — когда эта подгруппа НЕПУСТА и меньше k, т.е.
    ``0 < |size_a - size_b| < k``: ею изолируется меньше k субъектов, даже если
    каждый запрос по отдельности прошёл k-подавление. Разность 0 никого не
    выделяет; разность >= k сама k-анонимна — обе допустимы (False)."""
    delta = abs(size_a - size_b)
    return 0 < delta < k


def _as_sizes(sizes: Sizes) -> tuple[int, ...]:
    """Нормализует одно число или iterable чисел в кортеж int."""
    if isinstance(sizes, bool):  # bool — подкласс int; трактуем как ошибку типа
        raise TypeError("group size must be int, not bool")
    if isinstance(sizes, int):
        return (sizes,)
    return tuple(int(s) for s in sizes)


class QuerySetGuard:
    """По-акторный журнал размеров групп + проверка разностной атаки (§13.5).

    `key` — построенный вызывающим «ведро сравнения», в пределах которого запросы
    сопоставимы (одна и та же группа под, возможно, разными фильтрами), например
    кортеж ``(mart, dimension_key, period)``. Журнал раздельный по (actor_id, key),
    поэтому запросы разных акторов друг на друга не влияют.
    """

    def __init__(self, *, k: int = DEFAULT_K) -> None:
        if k < 1:
            raise ValueError(f"k must be >= 1, got {k}")
        self.k = k
        self._journal: dict[tuple[str, Hashable], set[int]] = {}

    def check(self, actor_id: str, key: Hashable, sizes: Sizes) -> bool:
        """True, если ответ на этот запрос дал бы разностную утечку (< k) против
        уже наблюдённого этим актором в том же `key`. Журнал НЕ меняет.

        Одиночный запрос (для `key` ещё ничего не наблюдалось) — всегда безопасен."""
        seen = self._journal.get((actor_id, key))
        if not seen:
            return False
        for s in _as_sizes(sizes):
            for prev in seen:
                if violates_query_set_restriction(s, prev, self.k):
                    return True
        return False

    def record(self, actor_id: str, key: Hashable, sizes: Sizes) -> None:
        """Зафиксировать наблюдённые размеры групп для (actor_id, key) в журнале.

        Вызывается для запросов, которые действительно отдаются актору, чтобы
        последующие разностные атаки против них были обнаружимы."""
        bucket = self._journal.setdefault((actor_id, key), set())
        for s in _as_sizes(sizes):
            bucket.add(s)

    def check_and_record(self, actor_id: str, key: Hashable, sizes: Sizes) -> bool:
        """Удобная комбинация: проверить и, ТОЛЬКО если нарушения нет, записать.

        Возвращает True при нарушении (тогда запрос НЕ записывается — его нельзя
        отдавать as-is). Fail-closed: нарушающий запрос не пополняет журнал."""
        if self.check(actor_id, key, sizes):
            return True
        self.record(actor_id, key, sizes)
        return False
