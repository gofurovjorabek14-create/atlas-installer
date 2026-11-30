# -*- coding: utf-8 -*-
"""Автономный движок обнаружения межсекторных связей — порт
``discovery_engine.py`` канонического iki-platform (без LLM, без оператора)
на бизнес-таксономию Атласа вместо гос-таксономии Метатрона.

Зачем. У Метатрона был ручной пилот "16 агентов по надгруппам" (см.
``gov_bridges_v2.py`` — Claude-сессии, по одной на гос-надгруппу, предлагали
межсекторные связи; в репозитории от этого остался только детерминированный
код, читающий уже готовый JSON, самого генератора-агента в коде нет). Вместо
повторения того же вручную для 10 надгрупп Атласа — тот же результат
(находки межсекторных связей) даёт УЖЕ РАБОЧИЙ алгоритм ``discovery_engine.py``
(IDF + «широта по кластерам», отделяет специфичную лексику от шаблонного шума),
который на гос-стороне гос-специфичен только входом (файлы гос-каталога), не
самим алгоритмом. Здесь — тот же алгоритм, наведённый на
``data/atlas_domains_catalog/`` через уже существующие загрузчики
:mod:`iki.brain.atlas_taxonomy` (``_load_taxonomy``/``_load_generated_domains``).

Честная граница: находки — :class:`DiscoveredPattern`, «наводка», не причинное
утверждение (нет направления, есть только общая специфичная лексика двух
доменов из разных надгрупп). :func:`bridge_mechanisms_from_discovery`
продвигает находки в реальные рёбра графа (``discipline=7``, «системное
мышление» — та же дисциплина, что гос-мосты в ``gov_bridges_v2.py``), но
**sign всегда 0** — это единственное честное значение: у co-occurrence двух
доменов нет измеренного и нет текстово обоснованного направления (в отличие
от корневых факторов доменов, где есть ``root_text``, здесь есть только общие
токены). Дальнейшая атрибуция направления — либо аналитик вручную, либо
будущий шаг с реальными данными; молчаливо гадать направление хуже честного
sign=0 (см. философию платформы: «не выдумываем то, что не измерили»)."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set, Tuple

from .atlas_taxonomy import (_catalog_dir, _function_of, _load_generated_domains,
                             _load_taxonomy)
from .schema import Mechanism, Provenance, CANDIDATE

_TOKEN_RE = re.compile(r"[a-zа-яё0-9]+", re.IGNORECASE)
_STOPWORDS = {
    "и", "в", "на", "с", "по", "для", "от", "к", "о", "об", "у", "из", "за",
    "что", "как", "это", "не", "или", "а", "но", "то", "при", "же", "их", "его",
    "число", "доля",
}

#: та же логика, что atlas_taxonomy.py: 27 доменов на кластер — комплект,
#: недобитые кластеры в поиск не включаются (либо готово, либо отсутствует)
_COMPLETENESS_THRESHOLD = 27
#: доля кластеров, где слово встречается хотя бы раз, выше которой оно
#: «шаблонное» (см. discovery_engine.py: HR/финансы/аудит повторяются в каждом
#: кластере намеренно, промпт генерации доменов сам просил эти «углы» покрыть)
_DEFAULT_GENERIC_BREADTH_MAX = 0.08
_DEFAULT_RARE_DF_MAX = 40           # ниже, чем у gov (60) -- корпус Атласа втрое меньше (2700 vs ~30000 доменов)
_DEFAULT_MIN_OVERLAP = 2
_NAME_DUP_MIN_OVERLAP = 3
#: дисциплина обнаруженных межсекторных мостов -- "системное мышление", тот же
#: выбор, что gov_bridges_v2.py делает для гос-мостов (см. DISCIPLINE_NAME в lenses.py)
_BRIDGE_DISCIPLINE = 7


def _tokens(text: str) -> Set[str]:
    return {t for t in _TOKEN_RE.findall(text.lower())
            if t not in _STOPWORDS and len(t) > 2}


@dataclass
class DiscoveredPattern:
    """Наводка (lead), не утверждение причинности — см. модульный docstring."""

    source_cluster: str
    source_supergroup: str
    source_domain: str
    source_effect_key: str
    target_cluster: str
    target_supergroup: str
    target_domain: str
    target_effect_key: str
    shared_tokens: List[str]
    score: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source_cluster": self.source_cluster, "source_supergroup": self.source_supergroup,
            "source_domain": self.source_domain, "source_effect_key": self.source_effect_key,
            "target_cluster": self.target_cluster, "target_supergroup": self.target_supergroup,
            "target_domain": self.target_domain, "target_effect_key": self.target_effect_key,
            "shared_tokens": list(self.shared_tokens), "score": self.score,
        }


def load_atlas_domain_corpus(catalog_dir: str = "") -> List[Dict[str, Any]]:
    """Плоский корпус доменов Атласа (только завершённые кластеры), с уже
    посчитанными токенами -- переиспользует загрузчики atlas_taxonomy.py, не
    дублирует их (тот же файл на диске, тот же формат)."""
    cdir = catalog_dir or _catalog_dir()
    taxonomy = _load_taxonomy(cdir)
    generated = _load_generated_domains(cdir)
    if not taxonomy or not generated:
        return []

    corpus: List[Dict[str, Any]] = []
    for cluster_key, domains in generated.items():
        if len(domains) < _COMPLETENESS_THRESHOLD:
            continue
        meta = taxonomy.get(cluster_key)
        if meta is None:
            continue
        for idx, dom in enumerate(domains):
            text = " ".join([dom["name"], dom["metric"]] + dom.get("example_roots", []))
            corpus.append({
                "cluster_key": cluster_key, "supergroup_key": meta["supergroup_key"],
                "domain_index": idx, "name": dom["name"],
                "effect_key": f"atlas.{cluster_key}.d{idx:02d}.outcome",
                "name_tokens": _tokens(dom["name"]), "tokens": _tokens(text),
            })
    return corpus


def compute_document_frequency(corpus: List[Dict[str, Any]]) -> Tuple[int, Dict[str, int]]:
    """(N доменов, {токен: в скольких доменах встречается}) -- для IDF."""
    df: Dict[str, int] = defaultdict(int)
    for d in corpus:
        for t in d["tokens"]:
            df[t] += 1
    return len(corpus), dict(df)


def compute_cluster_breadth(corpus: List[Dict[str, Any]]) -> Tuple[int, Dict[str, int]]:
    """(N кластеров, {токен: в скольких РАЗНЫХ кластерах встречается хотя бы
    раз}) -- отделяет шаблонный шум от специфичного сигнала (см. docstring)."""
    by_cluster: Dict[str, Set[str]] = defaultdict(set)
    for d in corpus:
        by_cluster[d["cluster_key"]] |= d["tokens"]
    breadth: Dict[str, int] = defaultdict(int)
    for toks in by_cluster.values():
        for t in toks:
            breadth[t] += 1
    return len(by_cluster), dict(breadth)


def discover_candidate_patterns(
    catalog_dir: str = "",
    generic_breadth_max: float = _DEFAULT_GENERIC_BREADTH_MAX,
    rare_df_max: int = _DEFAULT_RARE_DF_MAX,
    min_overlap: int = _DEFAULT_MIN_OVERLAP,
    top_k: int = 200,
) -> List[DiscoveredPattern]:
    """Автономный скан корпуса Атласа без LLM и без оператора: пары доменов из
    РАЗНЫХ надгрупп, делящих специфичную (не шаблонную) лексику. Наводки
    (leads), отсортированные по score, топ ``top_k``. Пустой корпус -- тихо []."""
    corpus = load_atlas_domain_corpus(catalog_dir)
    if not corpus:
        return []

    N, df = compute_document_frequency(corpus)
    n_clusters, breadth = compute_cluster_breadth(corpus)

    def idf(t: str) -> float:
        return math.log(N / (1 + df.get(t, 0)))

    generic = {t for t, c in breadth.items() if c / n_clusters > generic_breadth_max}

    inv: Dict[str, List[int]] = defaultdict(list)
    specific_tokens: List[Set[str]] = []
    for i, d in enumerate(corpus):
        specific = d["tokens"] - generic
        specific_tokens.append(specific)
        for t in specific:
            if df.get(t, 0) <= rare_df_max:
                inv[t].append(i)

    best_pairs: Dict[Tuple[int, int], Tuple[float, Set[str]]] = {}
    for i, d in enumerate(corpus):
        candidates: Set[int] = set()
        for t in specific_tokens[i]:
            if df.get(t, 0) <= rare_df_max:
                candidates.update(inv[t])
        for j in candidates:
            if j <= i:
                continue
            d2 = corpus[j]
            if d["supergroup_key"] == d2["supergroup_key"]:
                continue
            if len(d["name_tokens"] & d2["name_tokens"]) >= _NAME_DUP_MIN_OVERLAP:
                continue
            overlap = specific_tokens[i] & specific_tokens[j]
            if len(overlap) < min_overlap:
                continue
            num = sum(idf(t) for t in overlap)
            den = sum(idf(t) for t in specific_tokens[i]) or 1.0
            score = num / den
            key = (i, j)
            if key not in best_pairs or score > best_pairs[key][0]:
                best_pairs[key] = (score, overlap)

    ranked = sorted(best_pairs.items(), key=lambda kv: -kv[1][0])[:top_k]
    out: List[DiscoveredPattern] = []
    for (i, j), (score, overlap) in ranked:
        d, d2 = corpus[i], corpus[j]
        out.append(DiscoveredPattern(
            source_cluster=d["cluster_key"], source_supergroup=d["supergroup_key"],
            source_domain=d["name"], source_effect_key=d["effect_key"],
            target_cluster=d2["cluster_key"], target_supergroup=d2["supergroup_key"],
            target_domain=d2["name"], target_effect_key=d2["effect_key"],
            shared_tokens=sorted(overlap), score=round(score, 3),
        ))
    return out


def bridge_mechanisms_from_discovery(
    patterns: Optional[List[DiscoveredPattern]] = None,
    catalog_dir: str = "",
    min_score: float = 0.0,
) -> List[Mechanism]:
    """Находки -> рёбра графа (CANDIDATE, sign=0 -- честно, направления не
    измеряли и не вывели из текста, только общую специфичную лексику двух
    доменов). Даёт «Причинности» доступ к межсекторным связям поверх плоского
    впрыска atlas_taxonomy_mechanisms() -- ради этого и затевалось."""
    if patterns is None:
        patterns = discover_candidate_patterns(catalog_dir)
    out: List[Mechanism] = []
    for p in patterns:
        if p.score < min_score:
            continue
        out.append(Mechanism(
            cause_key=p.source_effect_key, effect_key=p.target_effect_key,
            discipline=_BRIDGE_DISCIPLINE, mtype="systemic", form="linear",
            sign=0, magnitude=None, magnitude_sd=None,
            scope={"source_supergroup": p.source_supergroup, "source_cluster": p.source_cluster,
                  "source_domain": p.source_domain, "target_supergroup": p.target_supergroup,
                  "target_cluster": p.target_cluster, "target_domain": p.target_domain,
                  "shared_tokens": p.shared_tokens, "discovery_score": p.score},
            confidence=CANDIDATE,
            provenance=Provenance(
                origin="atlas_discovery_engine",
                source_ref=f"atlas_discovery/{p.source_cluster}~{p.target_cluster}",
                extractor="idf_cluster_breadth_v1",   # НЕ модель -- детерминированный алгоритм, честно другой extractor
                verified_by="none",
                note=(f"межсекторная наводка без LLM: общие специфичные слова "
                      f"{', '.join(p.shared_tokens)} между «{p.source_domain}» и "
                      f"«{p.target_domain}» из разных надгрупп; направление НЕ "
                      f"измерено и не выведено -- sign=0 намеренно."),
            ),
        ))
    return out


__all__ = [
    "DiscoveredPattern", "load_atlas_domain_corpus", "compute_document_frequency",
    "compute_cluster_breadth", "discover_candidate_patterns",
    "bridge_mechanisms_from_discovery",
]
