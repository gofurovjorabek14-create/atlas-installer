"""Governance приёма — согласие, ToS, минимизация данных, PII.

Это то, что делает «максимизацию сбора» ЗАКОННОЙ, а не харвестингом:

* **согласие** — без ``ConsentScope.granted`` и валидного правового основания приём
  запрещён целиком;
* **ToS** — платформа с ``tos_allows_automated=False`` не опрашивается;
* **минимизация данных** — из сырой записи берутся ТОЛЬКО явно смапленные поля
  (``field_map``); всё остальное отбрасывается (обратное харвестингу «забрать всё»);
* **PII** — поля, помеченные как персональные, тегируются в провенансе (для
  политики удержания/редакции ниже по потоку);
* **категории** — если согласие ограничивает категории полей, поля вне их не берутся.

Всё детерминированно и чисто (без сети).
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

from .autobind import parse_number, АДДИТИВНЫЕ_РОЛИ
from .schema import (IntegrationBinding, Platform, FieldMapping, LAWFUL_BASES)


def consent_ok(binding: IntegrationBinding) -> Tuple[bool, str]:
    """Валидно ли согласие для приёма по этому биндингу."""
    c = binding.consent
    if not c.granted:
        return False, "consent_not_granted"
    if c.lawful_basis not in LAWFUL_BASES:
        return False, "invalid_lawful_basis"
    if c.client_id != binding.client_id:
        return False, "consent_client_mismatch"
    return True, "ok"


def tos_ok(platform: Platform) -> Tuple[bool, str]:
    """Допускает ли ToS платформы автоматический приём."""
    if not platform.tos_allows_automated:
        return False, "tos_forbids_automated"
    return True, "ok"


def _apply_transform(value: Any, transform: str) -> Any:
    if value is None:
        return None
    if transform == "lower":
        return str(value).lower()
    if transform == "to_number":
        # parse_number понимает и "5000000", и "5 000 000" / "1 234,56" —
        # форматы русских/узбекских выгрузок 1С и Excel-RU, не только US-формат.
        return parse_number(value)
    if transform == "round2":
        n = parse_number(value)
        return round(n, 2) if n is not None else value
    return value


def _ключ_колонки(имя: Any) -> str:
    """Имя колонки, приведённое к сравнимому виду.

    Схлопывает любые пробельные символы — включая перенос строки внутри
    заголовка — и снимает регистр. Ровно та же чистка, что делает осмотр
    папки, иначе два читателя одного файла расходятся.
    """
    return " ".join(str(имя or "").split()).strip().lower()


def minimize(raw: Dict[str, Any], binding: IntegrationBinding
             ) -> Tuple[Dict[str, Any], List[str]]:
    """Минимизация данных: оставить ТОЛЬКО смапленные (и разрешённые категорией) поля.

    Возвращает (свойства_объекта, список_PII_полей). Немапленные ключи сырья
    отбрасываются — принципиальная приватность, не «забрать всё».
    """
    allowed = set(binding.consent.allowed_categories or ())
    props: Dict[str, Any] = {}
    pii: List[str] = []
    # ИМЯ КОЛОНКИ СВЕРЯЕТСЯ ПО СМЫСЛУ, А НЕ ПОБУКВЕННО.
    #
    # Осмотр папки чистит заголовки (``c.strip()``), приём сверял их точным
    # сравнением. Таблица, которую человек правил руками — с пробелами по
    # краям и переносом строки внутри заголовка, — проходила обнаружение с
    # пятнадцатью опознанными полями и принималась НУЛЁМ строк: карта полей
    # ссылалась на «НОМЕР ДОГОВОРА», а в файле стояло «  НОМЕР\nДОГОВОРА ».
    #
    # Найдено репетицией приёма. Третий случай подряд, когда две половины
    # платформы читают один файл по-разному (метка BOM, кодировка 1С, теперь
    # пробелы в шапке), и каждый раз это выглядело как «данных нет».
    по_смыслу = {_ключ_колонки(к): к for к in raw}
    for m in binding.field_map:
        if allowed and m.category not in allowed:
            continue                                  # категория не разрешена согласием
        исходное = m.source_field
        if исходное not in raw:
            исходное = по_смыслу.get(_ключ_колонки(m.source_field))
            if исходное is None:
                continue
        val = _apply_transform(raw[исходное], m.transform)
        if val is None:
            continue
        # АДДИТИВНЫЕ РОЛИ СКЛАДЫВАЮТСЯ, А НЕ ПЕРЕЗАПИСЫВАЮТСЯ. У помесячной
        # таблицы клиента расходы разложены по статьям (Аренда, ФОТ,
        # Маркетинг, Прочие) — раньше в cost доезжала ОДНА колонка, остальные
        # отбрасывались, и убыточный месяц выглядел прибыльным: кассовый срок
        # отвечал «касса не кончится» там, где подушки на ~13 месяцев.
        # Ошибка в самую успокаивающую сторону; поймана сверкой с эталоном
        # синтетики 27.08.2026. Складываются только ЧИСЛА и только роли из
        # списка: у прочих ролей второй маппинг — по-прежнему конфликт.
        if (m.target_prop in АДДИТИВНЫЕ_РОЛИ
                and isinstance(props.get(m.target_prop), (int, float))
                and isinstance(val, (int, float))):
            props[m.target_prop] += val
        else:
            props[m.target_prop] = val
        if m.is_pii:
            pii.append(m.target_prop)
    # ОБЕЗЛИЧИВАНИЕ НА ВХОДЕ (09.10.2026, этап 2 ТЗ приёма). Здесь — единственная
    # точка, через которую проходит каждая принятая запись до журнала, сводки
    # партии и онтологии: личные поля заменяются отпечатком ДО записи на диск.
    if props:
        from .. import обезличивание
        if обезличивание.включено():
            виды = {}
            for m in binding.field_map:
                # Ссылка 1С (этап 4) — непрозрачный GUID записи, а не личные
                # данные: «Клиент_Key» по имени похож на ФИО, но отпечаток
                # вместо GUID разорвал бы связь документа с карточкой клиента
                # (поля самой карточки обезличиваются как обычно).
                if m.category == "ссылка":
                    continue
                if m.target_prop in props and m.target_prop not in виды:
                    вид = _вид_личного(m.target_prop, m.source_field)
                    if вид:
                        виды[m.target_prop] = вид
            if виды:
                props = обезличивание.обезличить_поля(props, виды)
                pii.extend(п for п in виды if п not in pii)
    return props, pii


@lru_cache(maxsize=4096)
def _вид_личного(свойство: str, колонка: str) -> Optional[str]:
    """Вид личного поля по целевому свойству, иначе по исходной колонке."""
    from ..обезличивание import вид_поля
    return вид_поля(свойство) or вид_поля(колонка)


def gate(binding: IntegrationBinding, platform: Platform) -> Tuple[bool, str]:
    """Единый предохранитель приёма: согласие И ToS. Иначе — отказ с причиной."""
    ok, why = consent_ok(binding)
    if not ok:
        return False, why
    ok, why = tos_ok(platform)
    if not ok:
        return False, why
    if not binding.enabled:
        return False, "binding_disabled"
    return True, "ok"


def ключ_без_личного(значение: Any, binding: IntegrationBinding) -> str:
    """Первичный ключ записи из сырой колонки ``pk_field`` — обезличенный, если
    колонка личная (ключом бывают паспорт или ПИНФЛ: ключ ложится в журнал
    рядом с записью и обязан пройти тот же путь, что её поля)."""
    ключ = str(значение)
    from .. import обезличивание
    if not обезличивание.включено():
        return ключ
    свойство = next((m.target_prop for m in binding.field_map
                     if m.source_field == binding.pk_field), "")
    вид = _вид_личного(свойство, binding.pk_field)
    return str(обезличивание.обезличить_значение(вид, ключ)) if вид else ключ


__all__ = ["consent_ok", "tos_ok", "minimize", "gate", "ключ_без_личного"]
