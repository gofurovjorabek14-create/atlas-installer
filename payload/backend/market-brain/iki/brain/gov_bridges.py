# -*- coding: utf-8 -*-
"""Межкластерные мостовые механизмы — связывают исход ОДНОГО gov-домена с исходом
ДРУГОГО (в другом кластере, иногда в другой надгруппе), которых
:mod:`iki.brain.gov_domains` по построению не создаёт: там у каждого домена
СВОИ, ни с кем не разделяемые ``cause_key``/``effect_key`` — граф из 2500 (а
дальше 125 000) доменов физически состоит из изолированных «звёзд», а не сети
(см. память проекта ``iki-metatron-brain-bridge`` и разбор с владельцем
2026-07-22: «связывает ли Мозг домены друг с другом» — до этого модуля нет).

**Честная граница масштаба.** Ниже — ТОЛЬКО proof-of-concept: 3 вручную
отобранных, реально обоснованных междоменных ребра, не массовая генерация.
Полный перебор пар по всем 2500 (тем более 125 000) доменам — O(n²), не
подступиться в лоб; настоящее масштабирование потребует либо ограничиться
парами кластеров-соседей внутри одной надгруппы (уже есть сигнал — в scope
кластеров есть перекрёстные ссылки «см. X»), либо отдельного прохода агентов
с шорт-листом кандидатов, а не полным перебором. Это отдельная, ещё не начатая
по-настоящему масштабная задача.

Формат ребра — тот же :class:`Mechanism`, тот же ``confidence=CANDIDATE``, тот
же ``provenance.origin="claude_domain_synthesis"``, но ``cause_key``/
``effect_key`` берутся из ИСХОДОВ ДВУХ РАЗНЫХ доменов (не причина→исход одного
домена, как в ``gov_domains.py``) — дисциплина 7 (системное мышление): это
явно межсистемная, а не внутриотраслевая причинность."""

from __future__ import annotations

from typing import List

from .schema import Mechanism, Provenance, CANDIDATE

#: (cause outcome key, effect outcome key, sign, обоснование) — вручную, не сгенерировано пачкой
_BRIDGES = [
    (
        "gov.defense_industry.d00.outcome", "gov.military_logistics.d05.outcome", +1,
        "своевременность гособоронзаказа (d00: «Формирование и исполнение "
        "гособоронзаказа») напрямую определяет пополняемость складов боеприпасов "
        "(d05: «Хранение и ротация боеприпасов на складах») — сорванный ГОЗ "
        "означает недопоставку номенклатуры на хранение",
    ),
    (
        "gov.fiscal_budget_tax.d04.outcome", "gov.defense_industry.d00.outcome", +1,
        "качество программно-целевого бюджетирования госпрограмм (d04) — это "
        "бюджетная рамка, В КОТОРУЮ входит ГПВ/ГОЗ; сорванное формирование "
        "госпрограмм на бюджетном уровне транслируется в срыв исполнения "
        "гособоронзаказа ниже по цепочке",
    ),
    (
        "gov.military_personnel.d11.outcome", "gov.military_logistics.d10.outcome", -1,
        "некомплект личного состава по воинским специальностям (d11) — это "
        "нехватка именно водителей/техников автоколонн снабжения; рост "
        "некомплекта СНИЖАЕТ исход d10 («Автомобильные воинские перевозки и "
        "колонны снабжения»), поэтому знак моста отрицательный",
    ),
]


def curated_bridges() -> List[Mechanism]:
    """Proof-of-concept междоменных мостов (см. модульный docstring про масштаб)."""
    out: List[Mechanism] = []
    for cause_key, effect_key, sign, why in _BRIDGES:
        out.append(Mechanism(
            cause_key=cause_key, effect_key=effect_key,
            discipline=7, mtype="systemic", sign=sign, form="linear",
            magnitude=None, magnitude_sd=None,
            scope={"kind": "cross_domain_bridge"},
            confidence=CANDIDATE,
            provenance=Provenance(
                origin="claude_domain_synthesis",
                source_ref="gov_bridges.py: curated cross-domain bridge (proof of concept)",
                extractor="claude-sonnet-5@build:2026-07-22",
                verified_by="none",
                note=f"междоменный мост, не измерен: {why}"),
        ))
    return out


__all__ = ["curated_bridges"]
