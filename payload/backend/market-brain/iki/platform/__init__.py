"""Платформа Iki — единый SDK/фасад + каталог возможностей.

Одна точка входа во все способности (рассуждение, симуляция, приём/масштаб, домены,
объяснение, исходящие интеграции) — интеграционная готовность и явная широта. Каталог
возможностей делает Iki самоописываемой. Композиция существующего за флагами; ничего
в потоке не меняет.
"""

from __future__ import annotations

from .platform import Platform
from .capabilities import catalog, coverage, CAPABILITIES

__all__ = ["Platform", "catalog", "coverage", "CAPABILITIES"]
