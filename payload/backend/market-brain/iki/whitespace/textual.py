# -*- coding: utf-8 -*-
"""Текстовый анализ запросов локальной моделью. Она называет — движок считает.

==========================================================================
ЧТО ДЕЛАЕТ МОДЕЛЬ, А ЧТО ДВИЖОК
==========================================================================

Закрытый словарь (:mod:`iki.whitespace.needs`) ловит только то, что в него
внесли: «нет в наличии», «отказ», «вручную». Потребность, сформулированную
иначе — «просили доставку в выходные», «спрашивали рассрочку», — он не увидит
никогда, потому что этих слов в нём нет и быть не может: их нельзя предвидеть.

Модель читает свободный текст и называет ТЕМЫ. Это её сильная сторона, и здесь
она используется по назначению.

Дальше работает движок:

* каждая названная тема превращается в набор корней для поиска;
* корни ищутся по ВСЕЙ выгрузке, а не по показанной модели выборке;
* тема ниже порога упоминаний отбрасывается — три записи это три случая.

Итог: **число всегда считает движок**, и его можно пересчитать вручную. Модель
влияет на то, ЧТО искать, и не влияет на то, СКОЛЬКО нашлось.

==========================================================================
ПОЧЕМУ МОДЕЛИ ПОКАЗЫВАЕТСЯ ВЫБОРКА, А НЕ ВСЁ
==========================================================================

Не ради экономии. Выгрузка целиком — это данные организации, и чем меньше их
проходит через любой обобщающий слой, тем лучше; модель локальная, но правило
одно для всех. Для того чтобы назвать темы, хватает нескольких десятков
записей: темы повторяются, иначе они не темы.

==========================================================================
БЕЗ МОДЕЛИ КОНТУР РАБОТАЕТ
==========================================================================

Нет модели — остаётся словарь. Это не запасной путь, а мера: если темы,
названные моделью, не добавляют ничего сверх словаря, значит на этих данных
она не нужна, и отчёт это показывает числом новых тем.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .needs import MIN_MENTIONS, Need, _texts

#: сколько записей показать модели: темы повторяются, иначе они не темы
SAMPLE = 40

#: сколько тем просить: больше — модель начинает добирать правдоподобным
ASK_FOR = 10

_SYSTEM = (
    "Ты читаешь обращения и записи бизнес-процесса и называешь ТЕМЫ "
    "неудовлетворённых потребностей: чего людям не хватило, о чём просили и "
    "не получили, что приходится делать в обход. Правила: "
    "(1) называй тему коротко, 2-4 слова, обычными словами; "
    "(2) для каждой темы дай 2-5 КОРНЕЙ слов, по которым её можно найти в "
    "тексте (корень — начало слова без окончания, например «рассроч», "
    "«достав»); "
    "(3) не придумывай тем, которых в показанных записях нет; "
    "(4) не считай количество — считать будет движок по всей выгрузке. "
    "Верни СТРОГИЙ JSON: {\"темы\": [{\"тема\": \"...\", \"корни\": "
    "[\"...\"]}]}"
)


@dataclass
class Topic:
    """Тема, названная моделью, и корни для её поиска движком."""

    name: str
    roots: List[str] = field(default_factory=list)

    def matches(self, text: str) -> bool:
        low = str(text or "").lower()
        return any(r and r in low for r in self.roots)


def _clean_root(s: str) -> str:
    """Корень: строчными, без пробелов по краям, минимум четыре буквы.

    Короткий корень находится внутри чужих слов — «дос» встретится в
    «доскональный» и в «досье», и тема наберёт упоминаний из ничего.
    """
    r = re.sub(r"[^\w\-]", "", str(s or "").strip().lower())
    return r if len(r) >= 4 else ""


def ask_model(rows: Sequence[Dict[str, Any]], *,
              text_fields: Sequence[str] = (), session: Any = None,
              sample: int = SAMPLE) -> Tuple[List[Topic], str]:
    """Спросить у модели темы потребностей по выборке записей.

    Returns:
        Пара «темы, пояснение». Пустой список — законный исход: модели нет,
        она не ответила или назвала только выдумки.
    """
    from .. import config
    if not config.hypotheses_default():
        return [], "модель выключена флагом — работает словарь"
    texts = [t for t in (_texts(r, text_fields) for r in rows) if t.strip()]
    if not texts:
        return [], "текстовых полей в записях нет"

    try:
        if session is None:
            from ..llm.session import Budget, LocalSession
            session = LocalSession(budget=Budget(max_calls=2, max_seconds=90.0),
                                   temperature=0.2)
        if not getattr(session, "available", False):
            return [], "локальной модели на машине нет — работает словарь"
        usr = json.dumps({"записи": texts[:sample]}, ensure_ascii=False)
        got = session.ask_json("whitespace:topics", _SYSTEM, usr,
                               max_tokens=700, temperature=0.2)
    except Exception:                                   # noqa: BLE001
        return [], "обращение к модели не удалось — работает словарь"
    if not getattr(got, "ok", False) or not getattr(got, "data", None):
        return [], "модель не ответила — работает словарь"

    raw = got.data.get("темы") or got.data.get("topics") or []
    if not isinstance(raw, list):
        return [], "ответ модели не разобран — работает словарь"

    out: List[Topic] = []
    dropped = 0
    for item in raw[:ASK_FOR * 2]:
        if not isinstance(item, dict):
            dropped += 1
            continue
        name = str(item.get("тема") or item.get("topic") or "").strip()
        roots_raw = item.get("корни") or item.get("roots") or []
        roots = [_clean_root(r) for r in roots_raw] if isinstance(roots_raw, list) else []
        roots = [r for r in roots if r]
        # Тема без пригодных корней искать себя не умеет — она была бы
        # названием без содержания, и движок не смог бы её пересчитать.
        if not name or not roots:
            dropped += 1
            continue
        out.append(Topic(name=name, roots=roots[:5]))
        if len(out) >= ASK_FOR:
            break
    note = f"модель назвала тем: {len(out)}"
    if dropped:
        note += f", отброшено негодных {dropped}"
    return out, note


def count(rows: Sequence[Dict[str, Any]], topics: Sequence[Topic], *,
          text_fields: Sequence[str] = (),
          min_mentions: int = MIN_MENTIONS) -> List[Need]:
    """Пересчитать темы по ВСЕЙ выгрузке. Считает движок, не модель.

    Args:
        rows: все записи организации.
        topics: темы, названные моделью.
        text_fields: где искать.
        min_mentions: ниже этого тема отбрасывается.

    Returns:
        Потребности с числами, которые можно пересчитать вручную.
    """
    total = len(rows) or 1
    out: List[Need] = []
    for t in topics:
        hits: List[str] = []
        for r in rows:
            blob = _texts(r, text_fields)
            if blob.strip() and t.matches(blob):
                hits.append(blob[:160])
        if len(hits) >= min_mentions:
            out.append(Need(topic=t.name, kind="неудовлетворённый спрос",
                            mentions=len(hits), share=len(hits) / total,
                            samples=hits))
    out.sort(key=lambda n: -n.mentions)
    return out


def extract(rows: Sequence[Dict[str, Any]], *,
            text_fields: Sequence[str] = (), session: Any = None,
            min_mentions: int = MIN_MENTIONS) -> Tuple[List[Need], Dict[str, Any]]:
    """Полный текстовый разбор: словарь плюс темы модели, посчитанные движком.

    Returns:
        Пара «потребности, отчёт». В отчёте видно, сколько тем добавила модель
        сверх словаря — то есть была ли она здесь нужна вообще.
    """
    from . import needs as needs_mod

    by_dict = needs_mod.extract(rows, text_fields=text_fields,
                                min_mentions=min_mentions)
    topics, note = ask_model(rows, text_fields=text_fields, session=session)
    by_model = count(rows, topics, text_fields=text_fields,
                     min_mentions=min_mentions)

    seen = {n.topic for n in by_dict}
    added = [n for n in by_model if n.topic not in seen]
    merged = by_dict + added
    merged.sort(key=lambda n: -n.mentions)
    return merged, {
        "словарём найдено": len(by_dict),
        "модель предложила тем": len(topics),
        "модель добавила сверх словаря": len(added),
        "как прошло": note,
        "кто считал": "движок по всей выгрузке; модель только называла темы",
    }


__all__ = ["Topic", "ask_model", "count", "extract", "SAMPLE", "ASK_FOR"]
