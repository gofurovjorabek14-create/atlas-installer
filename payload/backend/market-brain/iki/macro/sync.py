# -*- coding: utf-8 -*-
"""Граница самохостинга: что имеет право покинуть машину клиента.

Правило владельца сформулировано жёстко: сырые данные предприятия и его файлы
остаются на его машине ВСЕГДА; на центральный узел синхронизируются только
обобщённые аналитические векторы и причинные веса. Этот модуль — единственное
место, где формируется исходящая полезная нагрузка макро-контура, и построен
он так, чтобы нарушить правило было трудно, а не «не принято».

Как именно:

* нагрузка собирается **белым списком** — перечислены поля, которые уходят.
  Не «убираем чувствительное из полного объекта» (при таком подходе новое поле
  утекает по умолчанию, стоит кому-то его добавить), а наоборот: новое поле не
  уходит, пока его явно не внесли в список;
* ни одной абсолютной величины в деньгах: суммы заменяются безразмерными
  долями и знаками. По доле нельзя восстановить оборот клиента;
* ни одного имени: колонок, поставщиков, регионов, контрагентов, заголовков
  новостей. Канал воздействия (``cost.materials``) — это словарь платформы, а
  не данные клиента;
* :func:`assert_no_raw_leak` — проверка, которую гоняют тесты: нагрузка не
  должна содержать ни одной строки из локального среза.

Транспорт здесь не изобретается: доставка идёт тем же store-and-forward
отправителем, что и обучающий сигнал прогноз↔факт (``iki.telemetry_outbound``),
у которого уже есть очередь на диске и гарантия «не потерять».
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence

from .exposure import ClientExposure
from .loop import MacroOutcome, MacroPrediction

#: ЕДИНСТВЕННЫЙ разрешённый состав исходящей записи. Поле, которого здесь нет,
#: наружу не уходит — даже если оно появилось в MacroPrediction/MacroOutcome.
ALLOWED_FIELDS = (
    "channel",             # словарь платформы, не данные клиента
    "industry",            # надгруппа каталога (одна из десяти), не название фирмы
    "expected_direction",  # знак
    "observed_direction",  # знак
    "direction_hit",       # булево
    "magnitude_hit",
    "verdict",             # hit | partial | miss | no_move
    "relative_delta",      # БЕЗРАЗМЕРНАЯ доля, не сумма
    "expected_band",       # безразмерная полоса
    "horizon_days",
    "variance_culprit",    # какая ось подвела: subject | spatial | temporal | magnitude
    "n_records_bucket",    # порядок величины выборки, не её размер
)


def _bucket(n: int) -> str:
    """Порядок величины вместо точного числа записей: точный размер выборки —
    сам по себе признак, по которому клиента можно узнать в небольшом флоте."""
    if n <= 0:
        return "0"
    if n < 100:
        return "<100"
    if n < 1000:
        return "100-1k"
    if n < 10000:
        return "1k-10k"
    return ">10k"


def vector_from_outcome(prediction: MacroPrediction, outcome: MacroOutcome,
                        exposure: Optional[ClientExposure] = None
                        ) -> Dict[str, Any]:
    """Одна закрытая цепочка → обобщённый вектор. Белым списком, не фильтром."""
    band = (outcome.variance or {}).get("expected_band") or [0.0, 0.0]
    raw: Dict[str, Any] = {
        "channel": prediction.channel,
        "industry": (exposure.industry if exposure else ""),
        "expected_direction": int(prediction.expected_direction),
        "observed_direction": int(outcome.observed_direction),
        "direction_hit": bool(outcome.direction_hit),
        "magnitude_hit": bool(outcome.magnitude_hit),
        "verdict": outcome.verdict,
        "relative_delta": round(float(outcome.actual_delta), 6),
        "expected_band": [round(float(x), 6) for x in band],
        "horizon_days": int(prediction.horizon_days),
        "variance_culprit": (outcome.variance or {}).get("culprit", "none"),
        "n_records_bucket": _bucket(exposure.n_records if exposure else 0),
    }
    return {k: raw[k] for k in ALLOWED_FIELDS if k in raw}


#: разрешённый состав ПРИЧИННОГО ВЕСА. Это уже не наблюдение одного клиента, а
#: обобщение по нескольким его исходам: канал, знак, средняя сила, объём опоры.
#: Ни метрики, ни сумм, ни идентификаторов прогнозов — узел получает форму
#: закономерности, а не историю конкретного предприятия.
ALLOWED_WEIGHT_FIELDS = (
    "cause_key", "effect_key", "sign", "magnitude", "magnitude_sd",
    "n_outcomes", "industry", "confidence",
)


def causal_weights(store: Any, exposure: Optional[ClientExposure] = None,
                   **kwargs: Any) -> List[Dict[str, Any]]:
    """Накопленные причинные веса в обобщённом виде — второе, что вправе уйти.

    ``confidence`` жёстко зафиксирован ``candidate``: узел обязан знать, что
    получил НЕподтверждённое наблюдение. Иначе достаточно собрать одинаковые
    кандидатские веса с нескольких машин, чтобы принять их за знание — ровно
    тот чёрный ход в лестницу уверенности, которого в платформе быть не должно.
    """
    from .loop import lessons_from_outcomes
    out: List[Dict[str, Any]] = []
    for claim in lessons_from_outcomes(store, **kwargs):
        raw = dict(claim)
        raw["industry"] = exposure.industry if exposure else ""
        raw["confidence"] = "candidate"
        out.append({k: raw[k] for k in ALLOWED_WEIGHT_FIELDS if k in raw})
    return out


def build_payload(pairs: Sequence[tuple], exposure: Optional[ClientExposure] = None,
                  *, client_id: str = "", weights: Optional[Sequence[Dict[str, Any]]] = None
                  ) -> Dict[str, Any]:
    """Пачка закрытых цепочек (+ причинные веса) → то, что уйдёт на узел."""
    payload = {"kind": "macro_vectors", "client_id": client_id,
               "vectors": [vector_from_outcome(p, o, exposure) for p, o in pairs]}
    if weights:
        payload["causal_weights"] = [
            {k: w[k] for k in ALLOWED_WEIGHT_FIELDS if k in w} for w in weights]
    return payload


#: СЛОВАРЬ САМОЙ ПЛАТФОРМЫ — он одинаков на всех развёртываниях и потому не
#: несёт ни бита информации о клиенте. Вычитается из «секретов»: без этого
#: проверка ловила ложные утечки на ровном месте (у клиента колонка `material`
#: — и наш собственный канал `cost.materials` объявлялся его данными), а
#: проверка, которая кричит без повода, кончается тем, что её отключают.
_PLATFORM_VOCABULARY = frozenset({
    "cost", "energy", "materials", "finance", "logistics", "leadtime",
    "demand", "consumer", "supply", "availability", "regulation", "burden",
    "fx", "local", "channel", "industry", "expected", "observed", "direction",
    "hit", "miss", "partial", "verdict", "relative", "delta", "band",
    "magnitude", "horizon", "days", "variance", "culprit", "records",
    "bucket", "subject", "spatial", "temporal", "none", "no", "move", "data",
    "macro", "vectors", "kind", "client", "id", "yes", "rate",
})


def _tokens(text: str) -> set:
    """Слова, а не подстроки. Подстрочное сравнение здесь принципиально
    непригодно: почти любое короткое имя колонки случайно входит в какой-нибудь
    служебный ключ, и проверка вырождается в шум."""
    out, cur = set(), []
    for ch in str(text).lower():
        if ch.isalnum():
            cur.append(ch)
        elif cur:
            out.add("".join(cur))
            cur = []
    if cur:
        out.add("".join(cur))
    return out


def _strings(obj: Any) -> Iterable[str]:
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            for s in _strings(v):
                yield s
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            for s in _strings(v):
                yield s


def local_secrets(exposure: ClientExposure,
                  advisories: Optional[Sequence[Any]] = None) -> List[str]:
    """Всё, что является ЛОКАЛЬНЫМ и наружу выходить не должно.

    Имена колонок, регионы, поставщики, заголовки новостей, абсолютные суммы.
    Отрасль сознательно НЕ здесь: надгрупп всего десять, это обобщение, а не
    идентификатор клиента — и без неё центральный узел не сможет отличить
    закономерность ритейла от закономерности завода.
    """
    out: List[str] = []
    out += [f for f in exposure.fields if f]
    out += [g for g in exposure.geos if g]
    out += [c for c in exposure.commodities if c]
    out += [s.label for s in exposure.suppliers if s.label]
    out += [s.supplier_id for s in exposure.suppliers if s.supplier_id]
    if exposure.value_field:
        out.append(exposure.value_field)
    if exposure.geo_field:
        out.append(exposure.geo_field)
    for a in (advisories or []):
        head = getattr(a, "headline", "")
        if head:
            out.append(head)
    return [s for s in out if len(s) > 2]


def assert_no_raw_leak(payload: Dict[str, Any], exposure: ClientExposure,
                       advisories: Optional[Sequence[Any]] = None) -> None:
    """Бросить, если в исходящую нагрузку попало хоть что-то локальное.

    Вызывается тестами и — при желании — самим отправителем: проверка стоит
    микросекунды, а цена ошибки здесь — вся модель доверия к продукту.
    """
    outgoing = set()
    for s in _strings(payload):
        outgoing |= _tokens(s)
    for secret in local_secrets(exposure, advisories):
        own = _tokens(secret) - _PLATFORM_VOCABULARY
        if own and own <= outgoing:
            raise AssertionError(
                f"в исходящую нагрузку попало локальное значение «{secret}» — "
                f"сырые данные предприятия не имеют права покидать машину клиента")
    for value in _numbers(payload):
        if exposure.total_value and abs(value - exposure.total_value) < 1e-6:
            raise AssertionError(
                "в исходящую нагрузку попала абсолютная сумма клиента")


def _numbers(obj: Any) -> Iterable[float]:
    if isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        yield float(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            for n in _numbers(v):
                yield n
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            for n in _numbers(v):
                yield n


def http_post(endpoint: str, payload: Dict[str, Any], token: str,
              *, timeout: float = 15.0) -> List[str]:
    """Реальный транспорт: POST JSON, Bearer-токен, ответ ``{"accepted": [...]}``.

    Живёт ЗДЕСЬ, а не берётся из модуля телеметрии: контур макро-разведки не
    должен зависеть от подсистемы, которой в конкретном развёртывании может не
    быть вовсе (в государственном контуре её и нет). Протокол тот же, приёмник
    тот же — общий только формат, не код.

    Любая сетевая/HTTP-ошибка ПРОБРАСЫВАЕТСЯ: это сигнал «дверь закрыта», по
    нему отправитель оставляет записи в очереди до следующего раза.
    """
    import json as _json
    import urllib.request

    body = _json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    data = _json.loads(raw) if raw.strip() else {}
    accepted = data.get("accepted", [])
    return [str(x) for x in accepted] if isinstance(accepted, list) else []


def flush(store: Any, exposure: ClientExposure, post_fn: Any, *,
          endpoint: str = "", token: str = "", client_id: str = "",
          verify: bool = True) -> Dict[str, Any]:
    """Отправить неотправленное. Store-and-forward: приёмник закрыт — ждём.

    Транспорт ИНЪЕЦИРУЕТСЯ (``post_fn``), как и у обучающего сигнала: тесты не
    ходят в сеть, а прод подставляет реальный POST. ``verify`` прогоняет
    :func:`assert_no_raw_leak` ПЕРЕД отправкой — проверка стоит микросекунды, а
    цена ошибки здесь равна доверию к продукту, поэтому по умолчанию включена.
    """
    pairs = store.unsynced_pairs()
    if not pairs:
        return {"attempted": 0, "delivered": 0, "reachable": True}
    payload = build_payload(pairs, exposure, client_id=client_id,
                            weights=causal_weights(store, exposure))
    if verify:
        assert_no_raw_leak(payload, exposure)
    try:
        accepted = post_fn(endpoint, payload, token)
    except Exception as e:
        # дверь закрыта — записи остаются в очереди до следующего раза
        return {"attempted": len(pairs), "delivered": 0, "reachable": False,
                "error": f"{type(e).__name__}: {e}"}
    ids = list(accepted) if accepted else [p.prediction_id for p, _ in pairs]
    return {"attempted": len(pairs), "delivered": store.mark_synced(ids),
            "reachable": True}


__all__ = ["ALLOWED_FIELDS", "ALLOWED_WEIGHT_FIELDS", "vector_from_outcome",
           "causal_weights", "build_payload", "http_post", "flush",
           "local_secrets", "assert_no_raw_leak"]
