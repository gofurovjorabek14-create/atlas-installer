"""Алгоритм 5 — контроль качества документа.

Три блока проверки (ТЗ 6.3):
1. полнота вводных — гарантируется модулем 1 (Функция 1); проверяем флаги
   пробелов внешнего контура;
2. форс-мажор — признаки чёрного лебедя во внешней среде;
3. числовой порог отклонения сценария:
   * ≤ 40 %  — «вероятный», без пометок;
   * 40–70 % — «маловероятный», с пометкой;
   * > 70 %  — «чёрный лебедь», не может быть основой рекомендации.

Условие корректности (ТЗ 6.3): три блока достаточны только при гарантированной
полноте вводных — это ответственность модуля 1.
"""

from __future__ import annotations

from typing import Any, Dict, List

from ..config import DEVIATION_PROBABLE, DEVIATION_UNLIKELY
from ..models import QCVerdict, Scenario


def classify_deviation(deviation: float) -> str:
    if deviation <= DEVIATION_PROBABLE:
        return "probable"
    if deviation <= DEVIATION_UNLIKELY:
        return "unlikely"
    return "black_swan"


def quality_control(scenario: Scenario, external: Dict[str, Any],
                    realism: Dict[str, Any]) -> QCVerdict:
    """Контроль качества документа по трём блокам (Алгоритм 5)."""
    notes: List[str] = []

    # Блок 1 — полнота вводных. По ТЗ 6.3 полноту гарантирует модуль 1: Функция 1
    # восполняет пробелы внешним контуром. Поэтому полнота = внешний контур собран
    # и контроль реализма пройден; сами пробелы — информативная пометка.
    external_ok = isinstance(external, dict) and bool(external.get("categories"))
    realism_ok = realism.get("approved", True)
    completeness_ok = external_ok and realism_ok
    gaps = external.get("gaps_flagged", []) if isinstance(external, dict) else []
    if gaps:
        # ИМЕНА ПОЛЕЙ ЗДЕСЬ ПРЕВРАЩАЮТСЯ В СЛОВА, А НЕ УХОДЯТ КАК ЕСТЬ.
        #
        # В отчёте, который клиент уносит со встречи, стояло дословно:
        # «Функция 1 восполнила недостающие вводные из внешнего контура:
        # turnover, income, expenses, profit, ltv, cac, average_check,
        # margin, client_structure, debt_load». Русские имена у всех десяти
        # СУЩЕСТВУЮТ — в `intake/a2_gaps.USER_REPORT_FIELDS`, рядом с тем
        # самым списком, откуда эти пробелы и пришли, — и до текста просто
        # не доезжали. Свой словарь здесь заводить нельзя: это был бы второй
        # источник имён рядом с первым, а такое расхождение на проекте
        # ловилось уже не раз.
        try:
            from ..intake.a2_gaps import USER_REPORT_FIELDS as _ИМЕНА
        except Exception:                                    # noqa: BLE001
            _ИМЕНА = {}
        словами = [str(_ИМЕНА.get(str(g), g)) for g in gaps]
        notes.append(
            "Функция 1 восполнила недостающие вводные из внешнего контура: "
            + ", ".join(словами) + "."
        )
    if not external_ok:
        notes.append("Внешний контур не собран — полнота вводных не гарантирована.")
    if not realism_ok:
        notes.append("Контроль реализма популяции дал замечание (Функция 2).")

    # Блок 2 — форс-мажор
    force_flags = external.get("force_majeure", []) if isinstance(external, dict) else []
    force_majeure_ok = len(force_flags) == 0
    if force_flags:
        notes.append("Обнаружены признаки форс-мажора: " + ", ".join(force_flags))

    # Блок 3 — числовой порог отклонения сценария
    deviation = abs(scenario.price_change)
    dclass = classify_deviation(deviation)
    if dclass == "unlikely":
        notes.append(
            f"Сценарий маловероятный (отклонение {deviation:.0%}) — рекомендация "
            f"выдаётся с пометкой."
        )
    elif dclass == "black_swan":
        notes.append(
            f"Сценарий класса «чёрный лебедь» (отклонение {deviation:.0%}) — не "
            f"может быть основой рекомендации (ТЗ 6.3)."
        )

    passed = completeness_ok and force_majeure_ok and dclass != "black_swan"
    if not notes:
        notes.append("Документ прошёл контроль качества по трём блокам.")

    return QCVerdict(
        passed=passed,
        completeness_ok=completeness_ok,
        force_majeure_ok=force_majeure_ok,
        deviation_class=dclass,
        deviation=round(deviation, 4),
        notes=notes,
    )
