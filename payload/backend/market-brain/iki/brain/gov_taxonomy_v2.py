# -*- coding: utf-8 -*-
"""Новая гос-таксономия (50 надгрупп × 50 кластеров × 50 доменов, см.
``data/gov_domains_catalog/gov_taxonomy_50x50.json`` + сгенерированные
``gov_domains_fill_partial_*.json``) как кандидат-механизмы «Мозга» — ЧЕТВЁРТЫЙ
источник рёбер графа, наряду с :func:`iki.brain.seed.code_theory_mechanisms`,
:func:`iki.brain.seed.curated_priors`, :func:`iki.brain.gov_domains.gov_catalog_mechanisms`
и :func:`iki.brain.gov_bridges.curated_bridges`.

**Отношение к старому** :mod:`iki.brain.gov_domains`. Это НЕ замена задним
числом — старый модуль продолжает читать старый каталог (50 кластеров/8
надгрупп, ``gov_domains_2500.raw.json``) и остаётся в графе как есть. Этот
модуль — независимый источник поверх НОВОЙ таксономии (50×50), с тем же
префиксом ключей ``gov.``, что и старый (намеренно — см. ниже), но
пространства ключей физически не пересекаются: старые cluster_key — короткие
плоские строки (``fiscal_budget_tax``), новые — составные ``надгруппа.кластер``
(``fiscal_budget_and_tax_policy.medium_term_budget_planning``); проверено
явным тестом, что множества ключей старого и нового каталогов не пересекаются
(:func:`tests.test_gov_taxonomy_v2.TestGovTaxonomyV2Mechanisms.test_does_not_collide_with_old_catalog_keys`).

**Почему НЕ отдельный префикс (``gov2.``), как можно было бы ожидать.**
Первая версия этого модуля использовала ``gov2.`` для явного разделения — но
это разорвало бы уже существующий мост Метатрон↔Мозг
(:mod:`iki.metatron.gov_scenario`): ``candidates_from_mechanisms()`` там
фильтрует механизмы буквально по ``effect_key.startswith("gov.")`` (см.
[[iki-metatron-brain-bridge]]). Раз коллизий по факту нет, общий префикс ``gov.``
— строго лучший выбор: новая таксономия становится доступна через уже
существующий ``MetatronContour.ask()`` без единой правки в
``gov_scenario.py`` — ровно то, ради чего строится эта обвязка.

**Покрытие на момент написания (2026-07-24).** Таксономия целиком — 2500
кластеров/50 надгрупп, но контентом (реальными доменами) заполнена только
часть: 15 надгрупп (Оборона/безопасность ×9 + Правопорядок/миграция/ЧС ×6,
750 кластеров) — на 100%, плюс НАЧАТА новая волна «Экономика и финансы» (7
надгрупп, 350 кластеров, в процессе). Модуль читает всё, что фактически
сгенерировано на момент импорта — это НЕ статический список, а живой скан
каталога данных: досыпание новых ``gov_domains_fill_partial_N.json`` файлов
автоматически расширяет граф без изменений кода здесь.

**Честная граница (та же, что у ``gov_domains.py``).** У Метатрона по-прежнему
нет входной точки впрыска в граф аналогичной :data:`iki.brain.bindings.SOURCE_INJECTION`
для гос-контура — все рёбра здесь входят как ``CANDIDATE`` и инертны, пока
такой впрыск не построен. ``magnitude``/``magnitude_sd`` — всегда ``None``
(не измеряли, не выдумываем число); ``sign`` — та же грубая эвристика по
ключевым словам русского текста, что и в старом модуле; кластеры с < 40 из 50
сгенерированных доменов (== ещё не закончены) в граф не включаются вовсе —
не полу-построенные звенья, а либо готово, либо отсутствует.
"""

from __future__ import annotations

import glob
import json
import os
from typing import Any, Dict, List, Optional

from .schema import Mechanism, Provenance, CANDIDATE

#: минимум доменов в кластере, чтобы считать его завершённым (тот же порог,
#: что использовался весь проект при пересчёте прогресса батчей generation)
_COMPLETENESS_THRESHOLD = 40

#: надгруппы, которые по смыслу — экономика/промышленность → дисциплина 9;
#: все прочие (включая ещё не сгенерированные) → 13 (институты/госуправление).
#: Оборонно-промышленный комплекс намеренно тоже здесь: гособоронзаказ и
#: закупки по сути своей — индустриально-бюджетный процесс, не военный как
#: таковой (тот же выбор, что старый gov_domains.py делал для
#: "industrial_policy_manufacturing").
_ECONOMIC_SUPERGROUPS = {
    "defense_industry_and_procurement",
    "fiscal_budget_and_tax_policy",
    "monetary_policy_and_financial_regulation",
    "public_debt_treasury_and_state_property",
    "foreign_trade_and_customs_administration",
    "competition_and_consumer_protection",
    "industrial_policy_and_manufacturing",
    "innovation_science_technology_and_space",
}
_DEFAULT_DISCIPLINE = 13

_NEGATIVE_HINTS = (
    "штраф", "срыв", "дефицит", "нехватк", "риск", "коррупц", "задержк",
    "потер", "авари", "утечк", "уклонени", "простой", "издержк", "просроч",
    "недофинанс", "дублирован", "конфликт", "напряж", "угроз", "уязвим",
)
_POSITIVE_HINTS = (
    "финансирован", "охват", "доля", "число", "обеспеченност", "укомплектован",
    "доступ", "объём", "объем", "прозрачност", "качеств", "эффективност",
    "скорост", "покрыти", "внедрен",
)


def _catalog_dir() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(here, "..", "..", "data", "gov_domains_catalog")


def _infer_sign(root_text: str) -> int:
    low = root_text.lower()
    if any(h in low for h in _NEGATIVE_HINTS):
        return -1
    if any(h in low for h in _POSITIVE_HINTS):
        return +1
    return 0


def _load_taxonomy(catalog_dir: str) -> Dict[str, Dict[str, Any]]:
    """cluster_key -> {label, supergroup_key}; отсутствие файла — тихо {}."""
    fp = os.path.join(catalog_dir, "gov_taxonomy_50x50.json")
    try:
        with open(fp, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    return {
        c["key"]: {"label": c["label"], "supergroup_key": c["supergroup_key"]}
        for c in data.get("clusters", [])
    }


def _load_generated_domains(catalog_dir: str) -> Dict[str, List[Dict[str, Any]]]:
    """cluster_key -> список доменов (лучшая/самая полная версия по всем файлам).

    Сканирует ``gov_domains_pilot_partial.json`` и все
    ``gov_domains_fill_partial_*.json`` — те же файлы, что использовались весь
    проект для пересчёта прогресса батчей. Дедуп по cluster_key, оставляя
    вариант с БОЛЬШИМ числом доменов (на случай, если кластер попадал в
    несколько батчей — например, был частично сгенерирован, затем добит)."""
    pattern_files = sorted(glob.glob(os.path.join(catalog_dir, "gov_domains_fill_partial_*.json")))
    pilot = os.path.join(catalog_dir, "gov_domains_pilot_partial.json")
    all_files = ([pilot] if os.path.exists(pilot) else []) + pattern_files

    best: Dict[str, List[Dict[str, Any]]] = {}
    for fp in all_files:
        try:
            with open(fp, encoding="utf-8") as f:
                data = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            continue
        for c in data.get("clusters", []):
            key = c.get("cluster_key")
            domains = c.get("domains", [])
            if not key or not domains:
                continue
            if key not in best or len(domains) > len(best[key]):
                best[key] = domains
    return best


def gov_taxonomy_mechanisms(catalog_dir: str = "") -> List[Mechanism]:
    """Кандидат-рёбра из новой таксономии 50×50 — только ЗАВЕРШЁННЫЕ кластеры
    (>= :data:`_COMPLETENESS_THRESHOLD` доменов). Отсутствие данных — тихо []."""
    cdir = catalog_dir or _catalog_dir()
    taxonomy = _load_taxonomy(cdir)
    generated = _load_generated_domains(cdir)
    if not taxonomy or not generated:
        return []

    out: List[Mechanism] = []
    for cluster_key, domains in generated.items():
        if len(domains) < _COMPLETENESS_THRESHOLD:
            continue
        meta = taxonomy.get(cluster_key)
        if meta is None:
            # сгенерированный ключ не найден в таксономии — не выдумываем
            # надгруппу/дисциплину для него, честно пропускаем
            continue
        supergroup_key = meta["supergroup_key"]
        cluster_label = meta["label"]
        discipline = 9 if supergroup_key in _ECONOMIC_SUPERGROUPS else _DEFAULT_DISCIPLINE

        for d_idx, dom in enumerate(domains):
            name = dom["name"]
            metric = dom["metric"]
            why = dom.get("why", "")
            effect_key = f"gov.{cluster_key}.d{d_idx:02d}.outcome"

            for r_idx, root_text in enumerate(dom.get("example_roots", [])):
                cause_key = f"gov.{cluster_key}.d{d_idx:02d}.r{r_idx}"
                out.append(Mechanism(
                    cause_key=cause_key, effect_key=effect_key,
                    discipline=discipline, mtype="political", form="linear",
                    sign=_infer_sign(root_text),
                    magnitude=None, magnitude_sd=None,
                    scope={"supergroup": supergroup_key, "cluster": cluster_key,
                           "cluster_label": cluster_label, "domain": name,
                           "metric": metric, "root_text": root_text},
                    confidence=CANDIDATE,
                    provenance=Provenance(
                        origin="claude_domain_synthesis",
                        source_ref=f"gov_taxonomy_50x50/{cluster_key}/{name}",
                        extractor="claude-sonnet-5@build:2026-07-22..2026-07-24",
                        verified_by="none",
                        note=(f"sign эвристикой по ключевым словам, не измерен; "
                              f"why: {why}").strip(),
                    ),
                ))
    return out


__all__ = ["gov_taxonomy_mechanisms"]
