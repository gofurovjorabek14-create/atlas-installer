# -*- coding: utf-8 -*-
"""АТЛАС — бизнес-контур платформы Iki (см. CONCEPT.md в components/atlas/).

Этот пакет — та часть Атласа, что живёт внутри market-brain: мост между
свободным бизнес-запросом и графом механизмов (:mod:`iki.atlas.scenario`).
Контур регулярности/расписания (К1 ЦИКЛ) — отдельный, независимо
устанавливаемый пакет ``components/atlas`` (флаг ``IKI_ATLAS``); он НЕ
импортируется отсюда и не путать одно с другим (два разных «Атласа» в
репозитории по совпадению имени — см. память проекта iki-atlas-not-finance-only).
"""

from __future__ import annotations

from .scenario import (
    AtlasDomainCandidate,
    AtlasScenarioSpec,
    ask_atlas_brain,
    candidates_from_mechanisms,
    resolve_atlas_query,
)

__all__ = [
    "AtlasDomainCandidate", "AtlasScenarioSpec", "ask_atlas_brain",
    "candidates_from_mechanisms", "resolve_atlas_query",
]
