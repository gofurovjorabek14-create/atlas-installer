# -*- coding: utf-8 -*-
"""Бизнес-таксономия «Атлас» (10 отраслей × 10 функций = 100 кластеров × 27
доменов, см. ``data/atlas_domains_catalog/atlas_domains_full.json`` +
``atlas_taxonomy_10x10.json``) как кандидат-механизмы «Мозга» — ещё один
источник рёбер графа, наряду с :func:`iki.brain.seed.code_theory_mechanisms`,
:func:`iki.brain.seed.curated_priors`, :func:`iki.brain.gov_domains.gov_catalog_mechanisms`
и :func:`iki.brain.gov_taxonomy_v2.gov_taxonomy_mechanisms`.

**Зеркало gov-таксономии, но для бизнес-контура (Атлас), а не гос- (Метатрон).**
Структурно это тот же приём, что :mod:`iki.brain.gov_taxonomy_v2`: уже
сгенерированный каталог доменов детерминированно разворачивается в рёбра
``причина→следствие`` графа механизмов, без нового вызова модели. Отличия —
намеренные и принципиальные:

* **Префикс ключей ``atlas.`` (НЕ ``gov.``).** Это не косметика. Мост
  Метатрон↔Мозг (:func:`iki.metatron.gov_scenario.candidates_from_mechanisms`)
  отбирает механизмы буквально по ``effect_key.startswith("gov.")`` — то есть
  общий с гос-каталогом префикс завёл бы бизнес-домены в ГОСУДАРСТВЕННЫЙ контур,
  чего быть не должно (Атлас и Метатрон — разные продукты, разные контуры, см.
  [[iki-product-names]] и [[iki-metatron-brain-bridge]]). Отдельный префикс
  ``atlas.`` физически изолирует пространства ключей и гарантирует, что
  бизнес-домены НЕ протекают через гос-мост. Проверено явным тестом
  (``test_atlas_does_not_flow_through_gov_bridge`` и
  ``test_does_not_collide_with_gov_keys``).

* **Дисциплина — по бизнес-функции.** У гос-таксономии дисциплина грубо делилась
  на 9 (экономика) vs 13 (институты). У Атласа функция кластера — это и есть
  аналитическая линза, поэтому дисциплина назначается по функции (см.
  :data:`_FUNCTION_DISCIPLINE`): финансы/продажи → экономика, маркетинг →
  психология спроса, удержание → поведенческая, HR → социология, риск/комплаенс
  → институты, операции/логистика/технологии → системная, стратегия → теория
  игр. Это фиксированная, документированная build-time карта владельца, а не
  измерение — форму эффекта (``form``) мы всё так же не выдумываем (``linear``).

**Впрыск в граф (ИСПРАВЛЕНО 2026-07-25 — см. [[iki-atlas-not-finance-only]]).**
Более ранняя версия этого docstring утверждала, что впрыском для Атласа служит
фиксированный словарь :data:`iki.brain.bindings.SOURCE_INJECTION` — это было
ошибкой рассуждения. ``SOURCE_INJECTION`` — карта для 6 КАНОНИЧЕСКИХ РУТОВ
СЦЕНАРИЯ (:data:`iki.intake.scenario_spec.ALLOWED_LEVERS`), их принципиально
мало и они кодируются вручную. У этого модуля — 2700 доменов, РОВНО та же по
масштабу проблема, что решал гос-каталог (2500 доменов), для которой уже
существует и проверен паттерн :mod:`iki.metatron.gov_scenario` — ДИНАМИЧЕСКОЕ
сопоставление свободного запроса с текстами уже сгенерированных механизмов.
Правильный (и теперь реализованный) впрыск для Атласа — его прямое зеркало:
:mod:`iki.atlas.scenario` (``resolve_atlas_query``/``ask_atlas_brain``),
отбирающее по префиксу ``atlas.`` вместо ``gov.``. ``magnitude``/``magnitude_sd``
— всегда ``None`` (не измеряли, не выдумываем число); ``sign`` — грубая
эвристика по ключевым словам бизнес-текста; где эвристика молчит — честно
``sign=0``.

Модуль читает всё, что фактически лежит в каталоге на момент импорта (живой
скан ``atlas_domains_full.json`` + любых ``atlas_domains_fill_partial_*.json``),
а не статический список — досыпание файлов расширяет граф без правок кода здесь.
"""

from __future__ import annotations

import glob
import json
import os
from typing import Any, Dict, List

from .schema import Mechanism, Provenance, CANDIDATE

#: минимум доменов в кластере, чтобы считать его завершённым. Каталог Атласа —
#: ровно 27 доменов на кластер (owner-confirmed «premium/curated» масштаб, см.
#: заметку памяти ``iki-atlas-domains-catalog``); недобитые кластеры в граф не
#: включаются вовсе — не полу-построенное звено, а либо готово, либо отсутствует.
_COMPLETENESS_THRESHOLD = 27

#: бизнес-функция кластера (вторая часть ``отрасль.функция``) → дисциплина L0.
#: Значения взяты из уже используемых в кодовой базе дисциплин (см.
#: ``iki.brain.seed.curated_priors``): 5 системная, 9 экономика, 10 психология,
#: 11 поведенческая, 12 социология, 13 политология/институты, 14 теория игр.
_FUNCTION_DISCIPLINE: Dict[str, int] = {
    "finance_and_budgeting": 9,               # экономика
    "sales_and_revenue": 9,                   # экономика
    "marketing_and_acquisition": 10,          # психология спроса/внимания
    "customer_experience_retention": 11,      # поведенческая
    "hr_and_talent": 12,                      # социология (организация/люди)
    "operational_efficiency": 5,              # системная (процессы/операции)
    "supply_chain_procurement": 5,            # системная (цепочки/потоки)
    "technology_and_digital": 5,              # системная (технологии/цифра)
    "risk_and_compliance": 13,                # институты/регулятор
    "strategy_and_competitive_position": 14,  # теория игр (конкуренция)
}
#: функция вне карты (не должно случиться при корректной таксономии) → экономика:
#: Атлас — бизнес-каталог, экономика — самый нейтральный дефолт.
_DEFAULT_DISCIPLINE = 9

#: дисциплина → mtype схемы (economic|psychological|behavioral|social|political|
#: game|systemic|...). Держим согласованным с :class:`iki.brain.schema.Mechanism`.
_DISCIPLINE_MTYPE: Dict[int, str] = {
    5: "systemic", 9: "economic", 10: "psychological", 11: "behavioral",
    12: "social", 13: "political", 14: "game",
}

#: корневой фактор ТОЛКАЕТ позитивно-заданную бизнес-метрику ВНИЗ / сам по себе
#: неблагоприятен (издержки/спад/отток/дефект/риск). Проверяются ПЕРВЫМИ.
_NEGATIVE_HINTS = (
    "издержк", "затрат", "стоимост", "рост цен", "удорожан", "сниж", "паден",
    "спад", "низк", "слаб", "недостаточн", "неэффективн", "неконкурентн",
    "отток", "дефицит", "дефект", "брак", "лом", "простой", "простои", "износ",
    "срыв", "задерж", "потер", "убыт", "штраф", "неустойк", "пени", "риск",
    "демпинг", "недофинанс", "дебитор", "просроч", "жалоб", "возврат", "рефанд",
    "рекламац", "ошибк", "авари", "утечк", "текучест", "нехватк", "перерасход",
    "превышени смет", "кассов разрыв", "разрыв", "мошенничеств", "фрод", "отказ",
    "неявк", "отмен", "конкуренц", "давлен", "ужесточ", "санкц", "перебо",
    "перегруз", "устарел", "отставан", "антиселекц", "уход", "переток",
)
#: корневой фактор ТОЛКАЕТ метрику ВВЕРХ / сам по себе благоприятен.
_POSITIVE_HINTS = (
    "рост выручк", "рост спрос", "рост продаж", "рост доли", "рост числа",
    "повышени эффектив", "повышени качеств", "оптимизац", "автоматизац",
    "внедрен", "цифровизац", "масштабир", "охват", "лояльн", "удержан",
    "доступн", "прозрачн", "апселл", "upsell", "кросс-прод", "экономи на масштаб",
)


def _catalog_dir() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(here, "..", "..", "data", "atlas_domains_catalog")


def _infer_sign(root_text: str) -> int:
    low = root_text.lower()
    if any(h in low for h in _NEGATIVE_HINTS):   # негатив проверяем первым
        return -1
    if any(h in low for h in _POSITIVE_HINTS):
        return +1
    return 0


def _function_of(cluster_key: str) -> str:
    """`отрасль.функция` → `функция` (часть после первой точки)."""
    return cluster_key.split(".", 1)[1] if "." in cluster_key else cluster_key


def _load_taxonomy(catalog_dir: str) -> Dict[str, Dict[str, Any]]:
    """cluster_key -> {label, supergroup_key}; отсутствие файла — тихо {}."""
    fp = os.path.join(catalog_dir, "atlas_taxonomy_10x10.json")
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
    """cluster_key -> список доменов (самая полная версия по всем файлам).

    Сканирует финальный ``atlas_domains_full.json`` И любые
    ``atlas_domains_fill_partial_*.json`` — какой бы из них ни присутствовал.
    Дедуп по cluster_key, оставляя вариант с БОЛЬШИМ числом доменов (полный
    каталог 27/27 выигрывает у частичных заготовок)."""
    full = os.path.join(catalog_dir, "atlas_domains_full.json")
    partials = sorted(glob.glob(os.path.join(catalog_dir, "atlas_domains_fill_partial_*.json")))
    all_files = ([full] if os.path.exists(full) else []) + partials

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


def atlas_taxonomy_mechanisms(catalog_dir: str = "") -> List[Mechanism]:
    """Кандидат-рёбра из бизнес-таксономии Атласа 10×10 — только ЗАВЕРШЁННЫЕ
    кластеры (>= :data:`_COMPLETENESS_THRESHOLD` доменов). Отсутствие данных —
    тихо ``[]`` (каталог не входит в обязательный состав всех сборок)."""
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
            # отрасль/дисциплину для него, честно пропускаем
            continue
        supergroup_key = meta["supergroup_key"]
        cluster_label = meta["label"]
        function_key = _function_of(cluster_key)
        discipline = _FUNCTION_DISCIPLINE.get(function_key, _DEFAULT_DISCIPLINE)
        mtype = _DISCIPLINE_MTYPE.get(discipline, "economic")

        for d_idx, dom in enumerate(domains):
            name = dom["name"]
            metric = dom["metric"]
            why = dom.get("why", "")
            effect_key = f"atlas.{cluster_key}.d{d_idx:02d}.outcome"

            for r_idx, root_text in enumerate(dom.get("example_roots", [])):
                cause_key = f"atlas.{cluster_key}.d{d_idx:02d}.r{r_idx}"
                out.append(Mechanism(
                    cause_key=cause_key, effect_key=effect_key,
                    discipline=discipline, mtype=mtype, form="linear",
                    sign=_infer_sign(root_text),
                    magnitude=None, magnitude_sd=None,
                    scope={"supergroup": supergroup_key, "cluster": cluster_key,
                           "cluster_label": cluster_label, "function": function_key,
                           "domain": name, "metric": metric, "root_text": root_text},
                    confidence=CANDIDATE,
                    provenance=Provenance(
                        origin="claude_domain_synthesis",
                        source_ref=f"atlas_10x10/{cluster_key}/{name}",
                        extractor="claude-opus-4-8@build:2026-07-25",
                        verified_by="none",
                        note=(f"sign эвристикой по ключевым словам, не измерен; "
                              f"why: {why}").strip(),
                    ),
                ))
    return out


__all__ = ["atlas_taxonomy_mechanisms"]
