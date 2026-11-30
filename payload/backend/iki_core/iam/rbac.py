"""Минимальный RBAC — общий язык прав для привилегированных операций iki_core.

Роль — именованный набор прав; принципал (человек или сервис) держит роли, а
право проверяется как членство в объединении прав его ролей. Ядро намеренно
маленькое: источник истины о ролях в реальном развёртывании — Identity-контур
(IdP/LDAP), здесь только общий контракт, на который опираются привилегированные
контуры (реидентификация §07.4, контентный vault), не завися от конкретной СУБД
прав. Расширяется добавлением констант-прав и ролей — код проверки не меняется.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

# Права привилегированного контура реидентификации (4-eyes, см. reident.py).
# Исполнение и одобрение разнесены НАМЕРЕННО: это два разных права, поэтому
# исполнителя и одобряющего нельзя схлопнуть в одно лицо — разделение
# обязанностей (§07.4). Один принципал может держать оба, но контроль 4-eyes
# в reident всё равно требует ДВУХ разных принципалов.
REIDENT_EXECUTE = "reident:execute"   # право запросить реидентификацию (исполнитель)
REIDENT_APPROVE = "reident:approve"   # право одобрить чужой запрос (второй глаз)

#: Известные ядру права (для справки/тестов; список расширяемый).
KNOWN_PERMISSIONS: frozenset[str] = frozenset({REIDENT_EXECUTE, REIDENT_APPROVE})


@dataclass(frozen=True)
class Role:
    """Именованная роль — неизменяемый набор прав.

    `permissions` можно передать любым iterable — нормализуется во frozenset,
    поэтому роль hashable и безопасна для переиспользования между принципалами."""

    name: str
    permissions: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        # нормализация к frozenset (frozen-датакласс → через object.__setattr__)
        object.__setattr__(self, "permissions", frozenset(self.permissions))

    def grants(self, permission: str) -> bool:
        return permission in self.permissions


@dataclass(frozen=True)
class Principal:
    """Субъект прав — человек или сервис, идентифицируемый `principal_id`.

    Идентичность (`principal_id`) — это стабильный служебный идентификатор
    оператора, НЕ идентификатор субъекта данных: в аудит реидентификации попадает
    именно он (кто выполнял операцию), а не персональные данные."""

    principal_id: str
    roles: tuple[Role, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "roles", tuple(self.roles))

    def permissions(self) -> frozenset[str]:
        """Объединение прав всех ролей принципала."""
        out: set[str] = set()
        for r in self.roles:
            out |= r.permissions
        return frozenset(out)


def has_permission(principal: Principal, permission: str) -> bool:
    """True, если у принципала есть право (в объединении прав его ролей).

    Fail-closed по построению: нет роли, дающей право, → False (доступа нет)."""
    return any(r.grants(permission) for r in principal.roles)


def role(name: str, permissions: Iterable[str] = ()) -> Role:
    """Удобный конструктор роли из имени и iterable прав."""
    return Role(name, frozenset(permissions))
