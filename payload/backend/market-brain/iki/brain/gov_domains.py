# -*- coding: utf-8 -*-
"""Гос-каталог (50 кластеров × 50 доменов, см. ``data/gov_domains_catalog/``) как
кандидат-механизмы «Мозга» — третий источник рёбер графа, наряду с
:func:`iki.brain.seed.code_theory_mechanisms` и :func:`iki.brain.seed.curated_priors`.

**Честная граница.** У Метатрона (гос-контур) пока НЕТ аналога
:data:`iki.brain.bindings.SOURCE_INJECTION` — точки впрыска гос-сценария в граф.
Поэтому все рёбра здесь входят как ``CANDIDATE`` и инертны: они не активируются
никаким текущим запросом, пока впрыск для Метатрона не построен. Это база
знаний на будущее, а не работающие домены сегодня — см. заметку в памяти проекта
``iki-gov-domains-catalog``.

**Откуда содержание.** Каждый домен каталога уже несёт конкретные, не шаблонные
данные (``metric`` — эффект, ``example_roots`` — 2–5 причинных факторов, ``why``
— обоснование), сгенерированные Claude в отдельном сеансе построения каталога.
Здесь это содержание СТРУКТУРНО переносится в :class:`iki.brain.schema.Mechanism`
— это не новый синтез по каждому домену, а детерминированное связывание уже
написанного текста со схемой (ключи, происхождение, уровень уверенности).

**Что НЕ выдумывается.** У нас нет реальной количественной оценки величины
эффекта ни для одного из этих рёбер — ``magnitude``/``magnitude_sd`` оставлены
``None`` (не нулём: ноль значил бы «эффекта нет», а мы просто не измеряли).
Знак (``sign``) — это грубая эвристика по ключевым словам русского
бюрократического текста (штраф/срыв/дефицит → отрицательно на позитивно
заданную метрику; финансирование/охват/укомплектованность → положительно);
где эвристика не срабатывает — честно ``sign=0`` («неоднозначно/условно»,
легитимное значение по схеме), а не угадывание наугад.
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List

from .schema import Mechanism, Provenance, CANDIDATE

#: экономические кластеры каталога → дисциплина 9 (экономика); все прочие гос-
#: кластеры → 13 (политология/институты) — государственное администрирование как
#: таковое, за неимением более узкой дисциплины в текущей 16-дисциплинной сетке.
_ECONOMIC_CLUSTER_KEYS = {
    "fiscal_budget_tax", "monetary_financial_regulation", "foreign_trade_policy",
    "customs_administration", "industrial_policy_manufacturing",
}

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


def _catalog_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(here, "..", "..", "data", "gov_domains_catalog",
                        "gov_domains_2500.raw.json")


def _infer_sign(root_text: str) -> int:
    low = root_text.lower()
    if any(h in low for h in _NEGATIVE_HINTS):
        return -1
    if any(h in low for h in _POSITIVE_HINTS):
        return +1
    return 0


def gov_catalog_mechanisms(path: str = "") -> List[Mechanism]:
    """Кандидат-рёбра из гос-каталога 50×50. Отсутствие файла — тихо [] (каталог
    не входит в обязательный состав репозитория для всех сборок)."""
    fp = path or _catalog_path()
    try:
        with open(fp, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return []

    result: Dict[str, Any] = data["result"]
    out: List[Mechanism] = []

    for pc in result["per_cluster"]:
        cluster_label = pc["cluster"]
        cluster_key = None
        for c in result["clusters"]:
            if c["label"] == cluster_label:
                cluster_key = c["key"]
                break
        if cluster_key is None:
            continue
        discipline = 9 if cluster_key in _ECONOMIC_CLUSTER_KEYS else 13

        for d_idx, dom in enumerate(pc["domains"]):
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
                    scope={"cluster": cluster_key, "cluster_label": cluster_label,
                           "domain": name, "metric": metric, "root_text": root_text},
                    confidence=CANDIDATE,
                    provenance=Provenance(
                        origin="claude_domain_synthesis",
                        source_ref=f"gov_domains_catalog/{cluster_key}/{name}",
                        extractor="claude-sonnet-5@build:2026-07-22",
                        verified_by="none",
                        note=(f"sign эвристикой по ключевым словам, не измерен; "
                              f"why: {why}").strip(),
                    ),
                ))
    return out


__all__ = ["gov_catalog_mechanisms"]
