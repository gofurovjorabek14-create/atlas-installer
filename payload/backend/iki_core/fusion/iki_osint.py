"""Мост контура разведки (OSINT) в ядро-хаб — находки как события платформы.

OSINT — не отдельная выдача, а ещё один слой Iki: результат ``ReconEngine.scan``
(из market-brain ``iki.osint``) втекает в ТОТ ЖЕ единый privacy-конвейер, что и
телефоны/видео/аудио/рынок. Маршрутизация по приватности делает всё правильное
автоматически:

  * инфра-находки (домен/IP/сертификат) → ANONYMOUS_OPERATIONAL → k-анон накопитель;
  * находки о сущности с PII (e-mail/лицо/утечка) → PII в ``subject_ref`` →
    единый контур ПСЕВДОНИМИЗИРУЕТ и стирает сырой идентификатор → в накопитель
    попадает только псевдоним. Сырой идентификатор остаётся лишь в защищённом
    OSINT-аудите (доступ по правам), но НЕ в центральном хранилище.

Мандат — правовое основание СБОРА (узда ``ReconEngine.scan``: operator+mandate+
case_ref обязательны); хаб отвечает за основание ХРАНЕНИЯ (обезличивание). Мост —
тонкий и беззависимый: принимает ПРОСТОЙ dict результата скана (контракт), не
импортируя market-brain, поэтому ``iki_core`` остаётся stdlib-only фундаментом.
"""

from __future__ import annotations

from typing import Any, Mapping

from iki_core.events.adapters import from_osint_entity, from_osint_infra
from iki_core.events.envelope import CanonicalEvent
from iki_core.pipeline import UnifiedPipeline


def scan_to_events(scan: Mapping[str, Any], *, case_ref: str) -> list[CanonicalEvent]:
    """Результат ``ReconEngine.scan`` → события платформы (по одному на находку).

    ``case_ref`` передаётся отдельно (в отчёте скана его нет — он в аудите): это
    группирующий ключ накопителя (не PII). Классификация — по флагу ``pii`` находки:
    PII → entity-адаптер (псевдонимизация), иначе → infra-адаптер (операционный)."""
    seed_kind = str((scan.get("seed") or {}).get("kind", ""))
    events: list[CanonicalEvent] = []
    for f in scan.get("findings", []) or []:
        typology = str(f.get("typology", "finding"))
        subject = str(f.get("subject", ""))
        severity = float(f.get("severity", 0.0) or 0.0)
        if f.get("pii"):
            events.append(from_osint_entity(
                typology=typology, subject_pii=subject, severity=severity,
                case_ref=case_ref, seed_kind=seed_kind))
        else:
            events.append(from_osint_infra(
                typology=typology, entity=subject, severity=severity,
                case_ref=case_ref, seed_kind=seed_kind,
                evidence=len(f.get("evidence", []) or [])))
    return events


def ingest_scan(pipeline: UnifiedPipeline, scan: Mapping[str, Any], *,
                case_ref: str) -> dict[str, Any]:
    """Прогнать находки скана через единый privacy-конвейер хаба.

    Возвращает сводку приёма (сколько принято/отброшено и по каким причинам) —
    без какого-либо контента находок (как и весь контур, наружу идут только
    служебные поля). Сырой PII в накопитель не попадает по построению."""
    results = [pipeline.process(e)
               for e in scan_to_events(scan, case_ref=case_ref)]
    by_reason: dict[str, int] = {}
    ingested = 0
    for r in results:
        by_reason[r.reason] = by_reason.get(r.reason, 0) + 1
        if r.ingested:
            ingested += 1
    return {"events": len(results), "ingested": ingested,
            "dropped": len(results) - ingested, "by_reason": by_reason}


__all__ = ["scan_to_events", "ingest_scan"]
