# -*- coding: utf-8 -*-
"""Автономный движок обнаружения закономерностей — proof-of-concept (2026-07-24),
владелец явно запросил: без LLM, без оператора, система сама сканирует и находит.

**Честная граница того, что это ДЕЛАЕТ.** Реальных гос-данных (временных рядов)
пока нет — не на чем искать статистическую причинность/аномалии в смысле
[[iki-national-monitoring-roadmap]]. Этот модуль вместо этого автономно сканирует
уже имеющийся синтетический корпус кандидат-доменов (новая таксономия 50×50) и
находит пары доменов из РАЗНЫХ надгрупп, которые делят специфичную, не-шаблонную
лексику — то есть структурно/тематически близкие процессы в разных секторах,
которые не связаны явным мостом. Это НЕ причинно-следственные утверждения (нет
`sign`, нет `why`, никто не заявлял направления) — честно оформлено как
:class:`DiscoveredPattern`, «наводка для дальнейшей проверки», по той же логике
«leads, not verdicts», что уже используется в Metatron. Продвижение находки в
реальный `Mechanism`-мост (с sign/why) остаётся отдельным шагом — либо агент
подтверждает механизм (как в `gov_bridges_v2.py`), либо аналитик вручную.

**Ключевая находка при разработке, зафиксированная в docstring, а не только в
памяти:** наивное пересечение токенов (даже с IDF-взвешиванием) сначала
находило почти исключительно ШАБЛОННЫЙ шум — домены вида «Кадровое обеспечение
X» повторяются почти в каждом из 795 кластеров, потому что промпт генерации
доменов сам просил покрывать одни и те же 8 «углов» (кадры/финансы/аудит/
обучение/цифровизация/международное/кризис/данные) в каждом кластере. Разница
между «часто в целом» (учитывает IDF по доменам) и «широко РАСПРОСТРАНЕНО по
РАЗНЫМ кластерам» (см. :func:`compute_cluster_breadth`) оказалась решающей:
слово может быть довольно редким по сырому счётчику доменов, но встречаться
хотя бы раз почти в каждом кластере — именно такие слова и есть шаблонный шум,
не сигнал. Фильтрация по доле кластеров (не доле доменов), в которых слово
встречается, — это то, что реально отделило шум от content."""

from __future__ import annotations

import glob
import json
import math
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

_TOKEN_RE = re.compile(r"[a-zа-яё0-9]+", re.IGNORECASE)
_STOPWORDS = {
    "и", "в", "на", "с", "по", "для", "от", "к", "о", "об", "у", "из", "за",
    "что", "как", "это", "не", "или", "а", "но", "то", "при", "же", "их", "его",
    "число", "доля",
}

#: минимум доменов в кластере, чтобы считать его завершённым (тот же порог,
#: что и в gov_taxonomy_v2.py / весь проект генерации доменов)
_COMPLETENESS_THRESHOLD = 40
#: доля кластеров, в которых слово встречается хотя бы раз, выше которой слово
#: считается «шаблонным» (кадры/финансы/аудит и т.п.) и исключается из скоринга
_DEFAULT_GENERIC_BREADTH_MAX = 0.08
#: сырой document-frequency потолок для попадания в инвертированный индекс
#: кандидатов (иначе частые слова раздувают списки кандидатов без пользы)
_DEFAULT_RARE_DF_MAX = 60
_DEFAULT_MIN_OVERLAP = 2
#: если имена доменов сами пересекаются на столько токенов — это, вероятнее
#: всего, тот же шаблон процесса, повторённый под другой домен, а не находка
_NAME_DUP_MIN_OVERLAP = 3


def _tokens(text: str) -> Set[str]:
    return {t for t in _TOKEN_RE.findall(text.lower())
            if t not in _STOPWORDS and len(t) > 2}


def _catalog_dir() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(here, "..", "..", "data", "gov_domains_catalog")


@dataclass
class DiscoveredPattern:
    """Наводка (lead), не утверждение причинности — см. модульный docstring."""

    source_cluster: str
    source_supergroup: str
    source_domain: str
    target_cluster: str
    target_supergroup: str
    target_domain: str
    shared_tokens: List[str]
    score: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source_cluster": self.source_cluster, "source_supergroup": self.source_supergroup,
            "source_domain": self.source_domain, "target_cluster": self.target_cluster,
            "target_supergroup": self.target_supergroup, "target_domain": self.target_domain,
            "shared_tokens": list(self.shared_tokens), "score": self.score,
        }


def load_domain_corpus(catalog_dir: str = "") -> List[Dict[str, Any]]:
    """Плоский корпус доменов новой таксономии (только завершённые кластеры),
    с уже посчитанными токенами. Та же логика best-version-по-cluster_key, что
    и в :func:`iki.brain.gov_taxonomy_v2._load_generated_domains`."""
    cdir = catalog_dir or _catalog_dir()
    tax_fp = os.path.join(cdir, "gov_taxonomy_50x50.json")
    try:
        tax = json.loads(open(tax_fp, encoding="utf-8").read())
    except FileNotFoundError:
        return []
    cluster_meta = {c["key"]: c for c in tax.get("clusters", [])}

    pattern_files = sorted(glob.glob(os.path.join(cdir, "gov_domains_fill_partial_*.json")))
    pilot = os.path.join(cdir, "gov_domains_pilot_partial.json")
    all_files = ([pilot] if os.path.exists(pilot) else []) + pattern_files

    best: Dict[str, List[Dict[str, Any]]] = {}
    for fp in all_files:
        try:
            data = json.loads(open(fp, encoding="utf-8").read())
        except (FileNotFoundError, json.JSONDecodeError):
            continue
        for c in data.get("clusters", []):
            key = c.get("cluster_key")
            domains = c.get("domains", [])
            if not key or not domains:
                continue
            if key not in best or len(domains) > len(best[key]):
                best[key] = domains

    corpus: List[Dict[str, Any]] = []
    for cluster_key, domains in best.items():
        if len(domains) < _COMPLETENESS_THRESHOLD:
            continue
        meta = cluster_meta.get(cluster_key)
        if meta is None:
            continue
        for idx, dom in enumerate(domains):
            text = " ".join([dom["name"], dom["metric"]] + dom.get("example_roots", []))
            corpus.append({
                "cluster_key": cluster_key, "supergroup_key": meta["supergroup_key"],
                "domain_index": idx, "name": dom["name"],
                "name_tokens": _tokens(dom["name"]), "tokens": _tokens(text),
            })
    return corpus


def compute_document_frequency(corpus: List[Dict[str, Any]]) -> Tuple[int, Dict[str, int]]:
    """(N доменов, {токен: в скольких доменах встречается}) — для IDF."""
    df: Dict[str, int] = defaultdict(int)
    for d in corpus:
        for t in d["tokens"]:
            df[t] += 1
    return len(corpus), dict(df)


def compute_cluster_breadth(corpus: List[Dict[str, Any]]) -> Tuple[int, Dict[str, int]]:
    """(N кластеров, {токен: в скольких РАЗНЫХ кластерах встречается хотя бы
    раз}) — сигнал «шаблонности», отдельный от document frequency (см. модульный
    docstring: широта по кластерам, а не по доменам, отделяет шаблонный шум)."""
    by_cluster: Dict[str, Set[str]] = defaultdict(set)
    for d in corpus:
        by_cluster[d["cluster_key"]] |= d["tokens"]
    breadth: Dict[str, int] = defaultdict(int)
    for toks in by_cluster.values():
        for t in toks:
            breadth[t] += 1
    return len(by_cluster), dict(breadth)


def _existing_bridge_cluster_pairs() -> Set[frozenset]:
    """Пары кластеров, уже связанные явным мостом (ручным или масштабированным)
    — исключаются из находок, чтобы не дублировать уже известное."""
    pairs: Set[frozenset] = set()
    try:
        from .gov_bridges import curated_bridges
        from .gov_bridges_v2 import scaled_bridges
        for m in curated_bridges() + scaled_bridges():
            sc = m.scope.get("source_cluster") or m.scope.get("cluster")
            tc = m.scope.get("target_cluster")
            if sc and tc:
                pairs.add(frozenset([sc, tc]))
    except Exception:
        pass
    return pairs


def discover_candidate_patterns(
    catalog_dir: str = "",
    generic_breadth_max: float = _DEFAULT_GENERIC_BREADTH_MAX,
    rare_df_max: int = _DEFAULT_RARE_DF_MAX,
    min_overlap: int = _DEFAULT_MIN_OVERLAP,
    top_k: int = 200,
    exclude_existing_bridges: bool = True,
) -> List[DiscoveredPattern]:
    """Автономный скан корпуса без LLM и без оператора: находит пары доменов из
    РАЗНЫХ надгрупп, делящих специфичную (не шаблонную) лексику. Возвращает
    наводки (leads), отсортированные по score, топ ``top_k``. Пустой корпус —
    тихо []."""
    corpus = load_domain_corpus(catalog_dir)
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

    existing_pairs = _existing_bridge_cluster_pairs() if exclude_existing_bridges else set()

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
            pair_key = frozenset([d["cluster_key"], d2["cluster_key"]])
            if pair_key in existing_pairs:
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
            source_domain=d["name"], target_cluster=d2["cluster_key"],
            target_supergroup=d2["supergroup_key"], target_domain=d2["name"],
            shared_tokens=sorted(overlap), score=round(score, 3),
        ))
    return out


__all__ = [
    "DiscoveredPattern", "load_domain_corpus", "compute_document_frequency",
    "compute_cluster_breadth", "discover_candidate_patterns",
]
