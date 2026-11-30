# -*- coding: utf-8 -*-
"""Голос модели в ответе клиенту: прочтение и подтверждённые проверки.

До этого модуля был разрыв, который дважды назывался вслух: локальная модель
работала — предлагала проверки, движок их подтверждал, — а в ответ клиенту не
попадало НИЧЕГО. Ни в веб-кабинет, ни в вордовский отчёт, ни в синтез. Модель
тратила секунды и память на той машине вхолостую, и по всем журналам это
выглядело исправной работой.

Здесь два моста, оба маленькие и оба честные.

:func:`model_checks` — БЕЗ модели. Берёт из результата внутреннего разбора то,
что модель предложила и движок подтвердил расчётом, и сводит в блок для
синтеза, кабинета и отчёта. Провенанс в каждой строке: предложила модель,
подтвердил движок.

:func:`compose_reading` — С моделью, одним вызовом. Даёт модели СВОДКУ уже
готового ответа (не сырые данные — их ей видеть незачем) и просит короткое
прочтение для руководителя: что главное, за чем следить. Текст возвращается
ПОМЕЧЕННЫМ как текст модели и никогда не смешивается с числами движка. Модели
нет — блока нет, и это видно, а не спрятано.

Стандартная библиотека и :mod:`iki.llm.session`. Никакого pydantic: этот путь
исполняется в ответе клиенту и обязан работать на голом ядре.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

#: сколько подтверждённых проверок нести в ответ. Больше пяти человек не
#: прочтёт, а неподтверждённым в ответе делать нечего вовсе.
MAX_CHECKS = 5

#: потолок прочтения, токенов. Прочтение — это три-пять предложений;
#: всё длиннее уже пересказ отчёта, который и так лежит рядом.
READING_MAX_TOKENS = 320

#: сколько секунд прочтению разрешено занимать В ОТВЕТЕ КЛИЕНТУ. Жёстко и
#: снаружи: путь /api/orchestrate синхронный, а ни загрузка весов, ни сама
#: генерация внутри llama_cpp прерываться по своему таймауту не умеют — их
#: параметр просто игнорируется. Без внешнего сторожа медленная машина
#: превращала ответ на НОВЫЙ вопрос в минуты тишины, и выглядело это как
#: зависший продукт, а не как «модель думает».
READING_DEADLINE = 25.0

_SYSTEM = (
    "Ты читаешь ГОТОВЫЙ разбор бизнес-вопроса и коротко объясняешь его "
    "руководителю организации. Ты не считаешь и не добавляешь чисел, которых "
    "нет во входных данных; ты не обещаешь результата.\n"
    "Верни JSON: {\"text\":\"3-5 предложений простым языком, без англицизмов\","
    "\"watch\":[\"за каким показателем следить\", ...не больше трёх]}\n"
    "Если из данных не следует ясного вывода — так и напиши, это лучше "
    "уверенной пустоты. Только JSON, без пояснений вокруг."
)


# ==========================================================================
# Подтверждённые проверки — без модели, чистое перекладывание
# ==========================================================================
def model_checks(internal: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Собрать блок «модель предложила — движок подтвердил» из аспекта internal.

    Args:
        internal: результат внутреннего разбора (``kind == "internal"``) с
            вложенным ``hypotheses`` от :func:`iki.internal_contour._ask_model`.

    Returns:
        Пустой словарь, если показывать нечего (модели не было, либо ни одна
        её догадка не подтвердилась расчётом). Иначе::

            {"confirmed": [{"question", "finding"}...],
             "proposed": N, "confirmed_n": M,
             "note", "source"}

        Ключ ``source`` — провенанс, он обязан доехать до каждого места
        показа: строка без указания «кто предложил и кто проверил» читалась
        бы как вывод движка, а это неправда.
    """
    if not internal:
        return {}
    hyp = internal.get("hypotheses") or {}
    if not isinstance(hyp, dict):
        return {}
    confirmed_raw = hyp.get("confirmed") or []
    proposed = hyp.get("proposed") or []
    out_rows: List[Dict[str, str]] = []
    for c in confirmed_raw[:MAX_CHECKS]:
        if not isinstance(c, dict):
            continue
        finding = str(c.get("text") or c.get("finding") or "").strip()
        # Продуктовая форма строки — Checked.to_dict(): вопрос лежит ВЛОЖЕННЫМ,
        # в c["hypothesis"]["question"]. Плоские c["question"]/c["kind"] тоже
        # принимаются (старые журналы, тесты). Пока читались только плоские
        # ключи, вопрос модели в продукте был пустым ВСЕГДА — а тесты были
        # зелёными, потому что их выдумка совпадала с выдумкой кода.
        nested = c.get("hypothesis") if isinstance(c.get("hypothesis"), dict) \
            else {}
        question = str(c.get("question") or nested.get("question")
                       or nested.get("kind") or c.get("kind") or "").strip()
        if not finding:
            continue
        out_rows.append({"question": question, "finding": finding})
    if not out_rows:
        return {}
    return {
        "confirmed": out_rows,
        "proposed": len(proposed),
        "confirmed_n": len(out_rows),
        "note": str(hyp.get("note") or ""),
        "source": "проверки предложены локальной моделью, подтверждены "
                  "расчётом движка — в ответ попало только подтверждённое",
    }


# ==========================================================================
# Прочтение — один вызов модели по сводке готового ответа
# ==========================================================================
def _digest_for_reading(question: str, synthesis: Dict[str, Any],
                        internal: Optional[Dict[str, Any]]) -> str:
    """Сводка ответа для модели: только то, что уже показывается клиенту.

    Сырые данные сюда не попадают по построению: на вход идут строки синтеза
    и findings, которые сами прошли через движок. Модель читает ответ, а не
    таблицу клиента.
    """
    parts: List[str] = [f"Вопрос: {question}" if question else "Вопрос не задан."]
    strategy = str(synthesis.get("strategy") or "").strip()
    if strategy:
        parts.append(f"Вывод платформы: {strategy}")
    steps = [str(s) for s in (synthesis.get("priority_steps") or [])[:4]]
    if steps:
        parts.append("Шаги: " + "; ".join(steps))
    caveats = [str(c) for c in (synthesis.get("caveats") or [])[:3]]
    if caveats:
        parts.append("Оговорки: " + "; ".join(caveats))
    if internal:
        finding = str(internal.get("finding") or "").strip()
        if finding:
            parts.append(f"Что видно в данных организации: {finding}")
    checks = model_checks(internal)
    if checks:
        parts.append("Подтверждённые проверки: " +
                     "; ".join(r["finding"] for r in checks["confirmed"]))
    return "\n".join(parts)


def _ask_with_deadline(session: Any, body: str) -> Any:
    """Спросить модель с ВНЕШНИМ сроком. Не успела — ответа нет.

    Сторож снаружи нужен потому, что изнутри остановить нечего: движок
    ``llama_cpp`` считает в C и переданный ему таймаут игнорирует. Поток
    остаётся дожёвывать генерацию в фоне (убить его нельзя, и притворяться,
    что можно, было бы хуже) — но ОТВЕТ КЛИЕНТУ уходит вовремя, а результат
    опоздавшего вызова оседает в кэше сессии и достанется следующему вопросу.

    Args:
        session: сессия локальной модели.
        body: тело запроса — сводка готового ответа.

    Returns:
        Ответ модели либо ``None``, если срок вышел.
    """
    import concurrent.futures as _cf

    def call() -> Any:
        return session.ask_json("reading:answer", _SYSTEM, body,
                                max_tokens=READING_MAX_TOKENS,
                                temperature=0.3)

    pool = _cf.ThreadPoolExecutor(max_workers=1,
                                  thread_name_prefix="iki-reading")
    try:
        future = pool.submit(call)
        try:
            return future.result(timeout=READING_DEADLINE)
        except _cf.TimeoutError:
            return None
    finally:
        # НЕ ждём опоздавший поток: он демонический по смыслу, а shutdown с
        # ожиданием вернул бы ту самую задержку, ради устранения которой всё
        # и затевалось.
        pool.shutdown(wait=False)


def compose_reading(question: str, synthesis: Dict[str, Any],
                    internal: Optional[Dict[str, Any]] = None, *,
                    session: Any = None) -> Dict[str, Any]:
    """Попросить модель прочитать готовый ответ. Один вызов, один повтор.

    Args:
        question: вопрос клиента, как он был задан.
        synthesis: собранный синтез ответа (строки, которые видит клиент).
        internal: результат внутреннего разбора, если был.
        session: :class:`iki.llm.LocalSession`; ``None`` — создать свою.
            Подменяется в тестах: проверка не должна требовать поднятой модели.

    Returns:
        Пустой словарь, когда прочтения нет (модель отсутствует, не ответила,
        бюджет исчерпан). Иначе::

            {"text": ..., "watch": [...],
             "by": "локальная языковая модель",
             "warning": "это текст языковой модели; все числа в ответе "
                        "посчитаны движком"}

        Ключи ``by``/``warning`` — не украшение: без них текст модели в
        кабинете было бы не отличить от вывода движка.
    """
    from .session import Budget, LocalSession

    own_session = session is None
    if own_session:
        from .. import config
        if not config.hypotheses_default():
            return {}
        # ХОЛОДНУЮ модель в ответе клиента не поднимаем. Чтение гигабайтов с
        # диска идёт внутри HTTP-запроса и ничем не прерывается; ответ на
        # новый вопрос превращался бы в минуты тишины. Модель греется фоном
        # при старте сервера (runtime.warm_up_async) — не успела, значит в
        # этом ответе прочтения не будет, и это честнее ожидания.
        try:
            from ..hypotheses import runtime
            if not runtime.is_loaded():
                return {}
        except Exception:
            return {}
        session = LocalSession(budget=Budget(max_calls=2, max_seconds=75.0),
                               temperature=0.3)
    if not getattr(session, "available", False):
        return {}

    body = _digest_for_reading(question, synthesis or {}, internal)
    try:
        if own_session:
            got = _ask_with_deadline(session, body)
        else:
            got = session.ask_json("reading:answer", _SYSTEM, body,
                                   max_tokens=READING_MAX_TOKENS,
                                   temperature=0.3)
    except Exception:
        # Прочтение — надстройка над готовым ответом. Его срыв не имеет права
        # тронуть сам ответ: без прочтения ответ просто короче.
        return {}
    if got is None or not got.ok or not got.data:
        return {}
    text = str(got.data.get("text") or "").strip()[:1200]
    if not text:
        return {}
    watch = [str(w).strip()[:80] for w in (got.data.get("watch") or [])[:3]
             if str(w).strip()]
    return {
        "text": text,
        "watch": watch,
        "by": "локальная языковая модель",
        "warning": "это текст языковой модели; все числа в ответе посчитаны "
                   "движком",
    }


def enrich_synthesis(result: Dict[str, Any], *, session: Any = None,
                     with_reading: bool = True) -> Dict[str, Any]:
    """Дописать в результат оркестровки блоки модели. Точка входа для сервера.

    Мутирует ``result["synthesis"]``: добавляет ``model_checks`` (если есть
    подтверждённое) и ``reading`` (если модель доступна). Ничего не удаляет и
    не переписывает: числа и выводы движка остаются как были.

    Args:
        result: полный результат ``/api/orchestrate`` с ``results`` и
            ``synthesis``.
        session: подменяемая сессия модели (тесты).
        with_reading: ``False`` — только перекладывание подтверждённых
            проверок, без вызова модели. Нужно фоновым путям, где секунды
            вызова неуместны.

    Returns:
        Тот же ``result`` — для сцепления вызовов.
    """
    if not isinstance(result, dict):
        return result
    synthesis = result.get("synthesis")
    if not isinstance(synthesis, dict):
        return result
    internal = None
    for r in (result.get("results") or []):
        if isinstance(r, dict) and r.get("kind") == "internal":
            internal = r
            break

    checks = model_checks(internal)
    if checks:
        synthesis["model_checks"] = checks

    if with_reading:
        reading = compose_reading(str(result.get("question") or ""),
                                  synthesis, internal, session=session)
        if reading:
            synthesis["reading"] = reading
    return result


__all__ = ["model_checks", "compose_reading", "enrich_synthesis",
           "MAX_CHECKS", "READING_MAX_TOKENS"]
