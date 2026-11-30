# -*- coding: utf-8 -*-
"""Шесть функций рассуждения — на ЛОКАЛЬНОЙ языковой модели.

Раньше эти шесть точек выполнял внешний Claude, и вместе с ними наружу уходило
всё, что им передавали: решение клиента, его вводные, агрегаты выборки, вердикт.
Внешний слой удалён; работу забирает модель, лежащая рядом с движком.

Устройство одно на все шесть: **надстройка над детерминированной реализацией,
а не замена ей**. Каждая функция сперва получает офлайн-результат
(:class:`~iki.analyst.offline.OfflineAnalyst`), затем модель дополняет его
словами — и только теми полями, которые ей разрешено трогать. Числа, рычаги,
структура сценария остаются от движка.

Правила, одинаковые для всех шести:

* **модель не считает.** Доли, ставки, изменения цены она не задаёт и не
  правит: там, где ей дают число, оно приходит из агрегата и возвращается тем
  же. Ошибка в слове стоит переформулировки, ошибка в числе — решения;
* **модель не изобретает структуру.** Сценарий «а если…» собирается из
  закрытого списка смягчений, гипотеза — из готового сценария движка. Модель
  выбирает из списка и объясняет выбор;
* **её текст помечен.** В каждом результате стоит ``by`` и ``warning``;
* **отказ ничего не ломает.** Нет модели, не ответила, ответила не тем —
  возвращается ровно офлайн-результат. Поведение узла без модели прежнее
  байт-в-байт.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..models import Aggregate, Hypothesis, Scenario
from .base import Analyst
from .offline import OfflineAnalyst

#: сколько токенов давать одному ответу. Здесь везде нужны фразы, а не тексты.
MAX_TOKENS = 380

#: пометка автора — обязана ехать с каждым словом модели
BY = "локальная языковая модель"
WARNING = "это текст языковой модели; все числа посчитаны движком"

#: закрытый список смягчений для функции 4. Модель выбирает ИЗ НЕГО, а не
#: сочиняет: произвольное смягчение означало бы произвольный сценарий, который
#: движок потом честно посчитает — и получится точный ответ на выдуманный
#: вопрос.
RELIEFS = ("шариат", "рассрочка", "льготный_период", "упрощение", "цена")


class LocalAnalyst(Analyst):
    """Шесть функций на локальной модели поверх детерминированной опоры.

    Args:
        session: :class:`iki.llm.LocalSession`; ``None`` — создать свою.
            Подменяется в тестах: проверка не должна требовать поднятой модели.
        base: детерминированная опора; ``None`` — :class:`OfflineAnalyst`.

    Example:
        >>> a = LocalAnalyst(session=None)   # без модели работает как офлайн
        >>> a.name
        'local'
    """

    name = "local"

    def __init__(self, session: Any = None, base: Optional[Analyst] = None):
        self._base = base if base is not None else OfflineAnalyst()
        self._session = session
        self._probed = session is not None

    # ------------------------------------------------------------- модель
    @property
    def session(self) -> Any:
        """Сессия к локальной модели. Поднимается один раз и лениво."""
        if not self._probed:
            self._probed = True
            try:
                from .. import config
                if config.hypotheses_default():
                    from ..llm.session import Budget, LocalSession
                    self._session = LocalSession(
                        budget=Budget(max_calls=8, max_seconds=240.0),
                        temperature=0.3)
            except Exception:
                self._session = None
        return self._session

    def _ready(self) -> bool:
        s = self.session
        return s is not None and bool(getattr(s, "available", False))

    def _ask(self, stage: str, system: str, user: str,
             max_tokens: int = MAX_TOKENS) -> Dict[str, Any]:
        """Спросить модель. Любой отказ — пустой словарь, не исключение."""
        if not self._ready():
            return {}
        try:
            got = self.session.ask_json(stage, system, user,
                                        max_tokens=max_tokens, temperature=0.3)
        except Exception:
            return {}
        return got.data if (got is not None and got.ok and got.data) else {}

    @staticmethod
    def _strings(raw: Any, limit: int, size: int = 220) -> List[str]:
        if not isinstance(raw, list):
            return []
        return [str(x).strip()[:size] for x in raw[:limit] if str(x).strip()]

    # ==================================================================
    # Функция 1 — сбор недостающих вводных
    # ==================================================================
    def collect_external_contour(self, geo: str, decision_text: str,
                                 user_inputs: Dict[str, Any]) -> Dict[str, Any]:
        """Внешний контур. Модель называет ПРОБЕЛЫ, факты остаются от движка.

        Придумывать законы и ставки модели нельзя категорически: выдуманная
        норма выглядит как настоящая и попадает в отчёт как основание. Поэтому
        ей отдан ровно один вопрос — чего во вводных не хватает.
        """
        out = self._base.collect_external_contour(geo, decision_text, user_inputs)
        data = self._ask(
            "analyst:contour",
            "Ты помогаешь собрать вводные для бизнес-разбора. Ты НЕ сообщаешь "
            "фактов, норм, ставок и цифр — только называешь, каких данных не "
            "хватает, чтобы посчитать решение.\n"
            "Верни JSON: {\"gaps\":[\"чего не хватает\", ...не больше пяти]}",
            f"География: {geo}\nРешение: {decision_text}\n"
            f"Уже передано: {', '.join(sorted(k for k, v in user_inputs.items() if v)) or 'ничего'}")
        gaps = self._strings(data.get("gaps"), 5, 120)
        if gaps:
            known = list(out.get("gaps_flagged") or [])
            out["gaps_suggested"] = gaps
            out["gaps_flagged"] = known + [g for g in gaps if g not in known]
            out["by"] = BY
            out["warning"] = ("пробелы названы моделью; факты контура — от "
                              "движка, модель их не сообщает")
        return out

    # ==================================================================
    # Функция 2 — контроль реализма
    # ==================================================================
    def realism_control(self, marginals: Dict[str, Any], sample_size: int,
                        geo: str) -> Dict[str, Any]:
        """Реализм распределения. Вердикт — движка, замечание — модели.

        Вердикт модели не отдаётся принципиально: он считается сверкой с
        демографией географии, а это арифметика. Модель добавляет замечание
        словами — там, где движок уже сказал «расхождение есть».
        """
        out = self._base.realism_control(marginals, sample_size, geo)
        if out.get("ok", True) and not out.get("notes"):
            return out
        data = self._ask(
            "analyst:realism",
            "Ты комментируешь расхождение смоделированной выборки с реальной "
            "демографией. Ты НЕ меняешь вердикт и НЕ называешь чисел.\n"
            "Верни JSON: {\"note\":\"1-2 предложения, чем это грозит выводу\"}",
            f"География: {geo}; размер выборки: {sample_size}\n"
            f"Что заметил движок: {'; '.join(str(n) for n in (out.get('notes') or []))[:600]}")
        note = str(data.get("note") or "").strip()[:400]
        if note:
            out["model_note"] = note
            out["by"] = BY
            out["warning"] = WARNING
        return out

    # ==================================================================
    # Функция 3 — постановка вопроса
    # ==================================================================
    def frame_question(self, decision_text: str, product_ref: str, geo: str,
                       external: Dict[str, Any],
                       user_inputs: Dict[str, Any]) -> Scenario:
        """Решение → сценарий. Разбор делает движок, модель даёт формулировку.

        Числовые поля сценария (изменение цены, платёж, признаки) модель не
        трогает вовсе: она формулирует ОПИСАНИЕ — то, что человек прочтёт в
        отчёте как «какой вопрос проверяли».
        """
        scen = self._base.frame_question(decision_text, product_ref, geo,
                                         external, user_inputs)
        data = self._ask(
            "analyst:question",
            "Ты формулируешь ОДИН проверяемый вопрос по бизнес-решению — то, "
            "что будет написано в отчёте как «что проверяли». Ты не считаешь "
            "и не добавляешь условий.\n"
            "Верни JSON: {\"question\":\"одно предложение по-русски\"}",
            f"Решение: {decision_text}\nПродукт: {product_ref}; география: {geo}")
        q = str(data.get("question") or "").strip()[:300]
        if q:
            scen.description = q
            scen.framed_by = BY
        return scen

    # ==================================================================
    # Функция 4 — «а если…?»
    # ==================================================================
    def frame_what_if(self, base: Scenario, aggregate: Aggregate) -> Scenario:
        """Уточняющее «а если…». Модель выбирает смягчение ИЗ СПИСКА.

        Собрать сценарий она не может: движок посчитает любой, и получится
        точный ответ на выдуманный вопрос. Поэтому выбор — из закрытого
        списка, а сборка — прежней детерминированной веткой.
        """
        data = self._ask(
            "analyst:whatif",
            "Ты выбираешь ОДНО смягчение условий, которое стоит проверить "
            "следующим. Выбирай СТРОГО из списка, ничего не придумывай.\n"
            "Список: " + ", ".join(RELIEFS) + "\n"
            "Верни JSON: {\"relief\":\"одно слово из списка\","
            "\"why\":\"почему именно оно, одно предложение\"}",
            f"Что проверяли: {base.description}\n"
            f"Доля «да»: {aggregate.yes_rate:.2f}; "
            f"главные причины отказа: "
            f"{', '.join(list(aggregate.dominant_factors)[:4]) or 'не выделены'}")
        relief = str(data.get("relief") or "").strip().lower()
        if relief not in RELIEFS:
            return self._base.frame_what_if(base, aggregate)

        scen = self._base.frame_what_if(base, aggregate)
        # пересобираем ровно тем же детерминированным способом, но по выбору
        # модели: список закрыт, значит ни одного нового поля не появится
        if relief == "шариат":
            scen.sharia_alt = True
            scen.description = "а если предложить шариатскую структуру?"
        elif relief == "рассрочка":
            scen.features.pop("no_installment", None)
            scen.features["installment"] = 1.0
            scen.description = "а если добавить рассрочку?"
        elif relief == "льготный_период":
            scen.features["grace_period"] = 1.0
            scen.features["long_term"] = 1.0
            scen.description = "а если добавить льготный период и удлинить срок?"
        elif relief == "упрощение":
            scen.features["digital_onboarding"] = 1.0
            scen.description = "а если упростить оформление?"
        else:                                            # цена
            scen.price_change = round(base.price_change * 0.5, 4)
            scen.description = "а если вдвое смягчить изменение цены?"
        why = str(data.get("why") or "").strip()[:200]
        if why:
            scen.framed_by = f"{BY}: {why}"
        return scen

    # ==================================================================
    # Функция 5 — гипотезы
    # ==================================================================
    def form_hypotheses(self, base: Scenario,
                        aggregate: Aggregate) -> List[Hypothesis]:
        """Гипотезы. Сценарии — движка, формулировки — модели.

        Проверять гипотезу всё равно будет движок, поэтому её формулировка
        может быть смелой: не подтвердится — не попадёт в отчёт. А вот
        сценарий под неё модель не собирает: см. функцию 4.
        """
        hyps = self._base.form_hypotheses(base, aggregate)
        if not hyps:
            return hyps
        data = self._ask(
            "analyst:hypotheses",
            "Ты переформулируешь проверяемые гипотезы деловым языком — так, "
            "чтобы руководитель понял, что именно проверяют. Число гипотез и "
            "их порядок менять нельзя, добавлять новые нельзя.\n"
            "Верни JSON: {\"statements\":[\"формулировка\", ...ровно столько "
            "же, сколько дано]}",
            "Гипотезы движка:\n" + "\n".join(
                f"{i + 1}. {h.statement}" for i, h in enumerate(hyps)))
        # Счёт проверяется по СЫРОМУ ответу, до обрезки. Обрезать сначала —
        # значит принять ответ, где модель дала пять формулировок на три
        # гипотезы: первые три подойдут по числу, но соответствие порядку уже
        # ничем не подтверждено, и в отчёте проверенным окажется не то, что
        # написано.
        raw = data.get("statements")
        said = self._strings(raw, len(hyps), 300)
        if isinstance(raw, list) and len(raw) == len(hyps) and len(said) == len(hyps):
            for h, text in zip(hyps, said):
                h.rationale = (h.rationale + " ").strip()
                h.statement = text
                h.note = (h.note + " " if h.note else "") + f"формулировка: {BY}"
        return hyps

    # ==================================================================
    # Функция 6 — документ
    # ==================================================================
    def write_document(self, context: Dict[str, Any],
                       aggregates: List[Aggregate],
                       hypotheses: List[Hypothesis], verdict: Dict[str, Any],
                       external: Dict[str, Any]) -> Dict[str, Any]:
        """Итоговый документ. Модель добавляет прочтение, не переписывает вывод.

        Вывод и числа собраны движком и остаются на своих местах: если дать
        модели переписать документ целиком, отличить её текст от расчёта в
        отчёте станет нечем.
        """
        doc = self._base.write_document(context, aggregates, hypotheses,
                                        verdict, external)
        if not aggregates:
            return doc
        base_agg, final_agg = aggregates[0], aggregates[-1]
        data = self._ask(
            "analyst:document",
            "Ты пишешь короткое прочтение готового разбора для руководителя "
            "организации. Не выдумывай чисел, которых нет во входных данных; "
            "не обещай результата; без англицизмов.\n"
            "Верни JSON: {\"reading\":\"3-4 предложения\","
            "\"watch\":[\"за чем следить\", ...не больше трёх]}",
            f"Решение: {context.get('decision_text', '')}\n"
            f"Доля «да» в базовом сценарии: {base_agg.yes_rate:.2f}\n"
            f"Доля «да» в итоговом: {final_agg.yes_rate:.2f}\n"
            f"Вывод движка: {str(doc.get('verdict') or verdict.get('verdict', ''))[:300]}",
            max_tokens=420)
        reading = str(data.get("reading") or "").strip()[:1200]
        if reading:
            doc["model_reading"] = {
                "text": reading,
                "watch": self._strings(data.get("watch"), 3, 100),
                "by": BY,
                "warning": WARNING,
            }
        return doc


__all__ = ["LocalAnalyst", "RELIEFS", "BY", "MAX_TOKENS"]
