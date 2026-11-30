# -*- coding: utf-8 -*-
"""Масштабированные (не вручную-3, а десятки) межкластерные мосты — читает
``data/gov_domains_catalog/gov_bridges_scaled_pilot_v1.json``, продукт пилота
2026-07-24: 16 агентов (по одному на каждую заполненную надгруппу) предложили
осмысленные, обоснованные межсекторные связи (см. `scope.why` каждого моста),
после чего ДЕТЕРМИНИРОВАННЫЙ код (без LLM) резолвил свободное текстовое
описание эффекта в конкретный уже существующий домен целевой надгруппы —
взвешенное по редкости слов (IDF) пересечение токенов, минимум 2 общих слова,
порог приёма ``match_score >= 0.3``.

**Почему не 100% автоматически и не наивным совпадением.** Пилот на 75 сырых
предложениях показал: наивное пересечение слов путает похожие по лексике, но
разные по смыслу вещи (например «производство ЗУР» резолвилось в
«производство баллистических ракет» — разные типы ракет, просто оба текста
содержат слова «производство»/«ракет»). IDF-взвешивание (редкие слова весят
больше частых бюрократических) плюс требование ≥2 общих слов заметно снижает
долю таких промахов, но полностью её не убирает — это честный потолок метода
без обращения к LLM (владелец явно попросил без LLM, см. память проекта
``iki-national-monitoring-roadmap`` о суверенитете реальных данных — здесь
данные синтетические, но метод выбран тем же принципом «без внешнего LLM в
горячем пути»). Порог 0.3 — эмпирический, подобран ручной проверкой выборки
по всему диапазону score (см. память ``iki-gov-domain-bridges``): ниже 0.3
попадаются явные смысловые ошибки, выше — в основном верно.

**Отношение к** :mod:`iki.brain.gov_bridges` (3 вручную отобранных примера,
другой каталог/ключи). Этот модуль — независимый источник, тот же формат
ребра (``Mechanism``, discipline=7 «системное мышление», ``confidence=CANDIDATE``),
свои рёбра берутся из РЕЗУЛЬТАТА новой таксономии (:mod:`iki.brain.gov_taxonomy_v2`,
префикс ``gov.``) — коллизий по ключам нет по той же причине, что и там
(разные пространства cluster_key)."""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List

from .schema import Mechanism, Provenance, CANDIDATE


def _bridges_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(here, "..", "..", "data", "gov_domains_catalog",
                        "gov_bridges_scaled_pilot_v1.json")


def scaled_bridges(path: str = "") -> List[Mechanism]:
    """Масштабированные (пилот, 2026-07-24) кросс-доменные мосты. Отсутствие
    файла — тихо [] (пилотные данные не входят в обязательный состав репо)."""
    fp = path or _bridges_path()
    try:
        with open(fp, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return []

    out: List[Mechanism] = []
    for b in data.get("bridges", []):
        out.append(Mechanism(
            cause_key=b["cause_key"], effect_key=b["effect_key"],
            discipline=7, mtype="systemic", sign=b["sign"], form="linear",
            magnitude=None, magnitude_sd=None,
            scope={"kind": "cross_domain_bridge_scaled",
                   "source_cluster": b["source_cluster"], "source_domain": b["source_domain"],
                   "target_cluster": b["target_cluster"], "target_domain": b["target_domain"],
                   "match_score": b["match_score"], "why": b["why"]},
            confidence=CANDIDATE,
            provenance=Provenance(
                origin="claude_domain_synthesis",
                source_ref="gov_bridges_v2.py: scaled bridge pilot v1 (IDF-resolved)",
                extractor="claude-sonnet-5@build:2026-07-24",
                verified_by="none",
                note=(f"междоменный мост, автоматически резолвлен (match_score="
                      f"{b['match_score']}), не измерен: {b['why']}").strip(),
            ),
        ))
    return out


__all__ = ["scaled_bridges"]
