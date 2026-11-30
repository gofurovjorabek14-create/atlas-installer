"""Оркестратор цепочки приёма — интейк-Алгоритмы 1–7 (Модуль 1 ТЗ).

Поток:

  Алгоритм 1 (разбор запроса) → Алгоритм 2 (аудит пробелов) →
  Алгоритм 3 (сведение задачи) →
  ┌─ Алгоритм 4 (поиск в официальных источниках, без забаненных)
  │  Алгоритм 5 (проверка достоверности; брак → бан источника)
  │  Алгоритм 6 (проверка достаточности)
  └─ пока данных не хватает и не исчерпан лимит раундов →
  Алгоритм 7 (нормализация в машинный вид).

Проверенные факты между раундами сохраняются; повторный поиск идёт только по
незакрытым требованиям и только по источникам вне бан-списка — ровно та
семантика, что задана в постановке: «ищется заново, но уже из других
источников, сохраняя при этом те источники, которые прошли проверку».
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set

from .. import config
from ..geo import get_geography
from .a1_parse import parse_query
from .a2_gaps import audit_gaps
from .a3_merge import merge_task
from .a4_search import (SearchProvider, default_provider, discover_materials,
                        search_missing)
from .a5_verify import verify_facts
from .a6_sufficiency import check_sufficiency
from .a7_normalize import normalize
from .library import MaterialStore, query_id
from .models import IntakeResult, SourcedFact


class IntakeChain:
    """Цепочка приёма и сбора внешнего контура (Модуль 1 ТЗ).

    Поиск данных выполняется без LLM и без офлайн-базы: под каждый запрос
    Алгоритм 4 индивидуально обходит официальные источники по сети с нуля;
    при пустой выдаче тема расширяется («на эту тему или около неё»).

    :param provider: поисковый провайдер; по умолчанию — сетевой
        (в тестах сеть подменяется инъекцией fetch_fn).
    """

    def __init__(self, provider: Optional[SearchProvider] = None):
        self.provider = provider or default_provider()

    def run(self, geo: str, decision_text: str,
            user_inputs: Optional[Dict[str, Any]] = None,
            product_ref: str = "",
            population_ready: Optional[bool] = None) -> IntakeResult:
        """Прогнать всю цепочку приёма и вернуть машинный вид данных."""
        user_inputs = user_inputs or {}
        geo_profile = get_geography(geo)  # гейт гео-ограничений (ТЗ 10.3)
        geo = geo_profile.code
        log: List[str] = []

        # -- Алгоритм 1: разбор запроса ---------------------------------
        query = parse_query(decision_text)
        log.append(f"А1: намерение «{query.intent}», объект "
                   f"«{query.object_hint or '—'}», величина "
                   f"{query.magnitude_pct:.0%}, слов {sum(map(len, query.words))}")

        # -- Алгоритм 2: аудит пробелов ----------------------------------
        gaps = audit_gaps(query, user_inputs, geo, population_ready)
        log.append(f"А2: есть {len(gaps.present)} позиций, не хватает "
                   f"{len(gaps.missing_external)} внешних, пробелов отчёта "
                   f"{len(gaps.missing_user)}")

        # -- Алгоритм 3: сведение задачи ---------------------------------
        task = merge_task(query, gaps, geo, product_ref)
        log.append(f"А3: {task.goal}")

        # -- А4-база: поиск материалов с нуля из сети под этот запрос -------
        # Собирается ДО закрытия требований: если по какому-то требованию
        # точных данных нет, оно закрывается сводкой из материалов ближней
        # тематики («на эту тему или около неё») — а не ответом «не нашлось».
        provider = self.provider
        materials = discover_materials(provider, geo, query)
        log.append(f"А4-база (с нуля из сети): {len(materials)} материалов из "
                   f"{len({m.source for m in materials})} источников, "
                   f"~{round(sum(m.size_mb for m in materials), 1)} МБ")

        # -- Цикл А4 → А5 → А6 -------------------------------------------
        verified: List[SourcedFact] = []
        rejected: List[SourcedFact] = []
        banned: Set[str] = set()
        rounds = 0
        sufficiency = check_sufficiency(task, verified)

        while rounds < config.INTAKE_MAX_SEARCH_ROUNDS:
            rounds += 1
            covered = {f.key for f in verified}
            unmet = [r for r in task.need if r.key not in covered]
            if not unmet:
                break

            found = search_missing(unmet, provider, geo, query,
                                   exclude_sources=banned,
                                   base_materials=materials)
            log.append(f"А4 (раунд {rounds}): найдено {len(found)} фактов, "
                       f"источников под баном {len(banned)}")
            if not found:
                log.append("А4: источники исчерпаны — поиск остановлен")
                break

            vr = verify_facts(found, geo)
            verified.extend(vr.verified)
            rejected.extend(vr.rejected)
            banned.update(vr.banned_sources)
            log.append(f"А5: достоверно {len(vr.verified)}, отбраковано "
                       f"{len(vr.rejected)}")

            sufficiency = check_sufficiency(task, verified)
            log.append(f"А6: {'достаточно' if sufficiency.sufficient else 'недостаточно'}"
                       f" (не закрыто: {len(sufficiency.still_missing)})")
            if sufficiency.sufficient:
                break
        else:
            log.append(f"Лимит раундов поиска ({config.INTAKE_MAX_SEARCH_ROUNDS}) "
                       f"исчерпан")

        # -- индекс базы — в хранилище «главного сервера» -------------------
        qid = query_id(geo, decision_text)
        library_path = MaterialStore().save(qid, materials, verified)
        log.append(f"А4-база → хранилище сервера: {library_path}")

        sufficiency = check_sufficiency(task, verified,
                                        materials_count=len(materials))

        # -- Алгоритм 7: нормализация -------------------------------------
        machine = normalize(task, verified, user_inputs)
        log.append(f"А7: машинный массив — {len(machine.numeric)} чисел, "
                   f"{len(machine.text)} текстов")

        return IntakeResult(
            query=query, task=task,
            facts=verified, rejected=rejected,
            banned_sources=sorted(banned),
            search_rounds=rounds,
            sufficiency=sufficiency,
            machine_input=machine,
            log=log,
            materials=materials,
            library_path=library_path,
        )


def run_intake(geo: str, decision_text: str,
               user_inputs: Optional[Dict[str, Any]] = None,
               provider: Optional[SearchProvider] = None,
               **kwargs) -> IntakeResult:
    """Удобная обёртка: прогнать цепочку приёма (поиск с нуля из сети)."""
    return IntakeChain(provider=provider).run(geo, decision_text, user_inputs,
                                              **kwargs)
