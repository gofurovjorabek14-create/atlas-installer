# -*- coding: utf-8 -*-
"""Что у ЭТОГО клиента вообще может быть задето макро-событием.

Срез собственных данных предприятия, приведённый к тем же ключам, которыми
описано событие (:mod:`extract`): география, валюты, сырьё, поставщики,
маршруты, активы, деньги. Без этого шага корреляция сравнивала бы новость
с воздухом.

Откуда берётся — только уже существующие источники платформы, ничего нового
клиент подключать не должен:

* леджер приёма (``iki.integrations.store.IntegrationStore.ingest_log``) —
  таблицы, которые клиент уже синхронизировал: выручка по регионам, позиции,
  контрагенты;
* реестр промышленного контура (``iki.industry_store``) — активы и поставщики
  со сроками поставки: это и есть «склад и маршруты» в терминах платформы;
* профиль клиента (``iki.client_profile``) — отрасль.

Жёсткое правило: **всё остаётся здесь**. Этот модуль читает сырые данные
предприятия, но наружу из контура уходит не он, а обобщённые векторы
(см. :mod:`iki.macro.sync`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

# Осознанное переиспользование разбора таблиц клиента из автоскана: там уже
# решено, как отличать числовую колонку от категориальной на РЕАЛЬНЫХ данных
# (включая приём русских/узбекских значений). Вторая реализация того же
# разбора неизбежно разошлась бы с первой.
from ..autoscan import _group_totals, _numeric_and_categorical, _props
from .extract import _COM_PAT, _CUR_PAT, _GEO_PAT


@dataclass
class SupplierExposure:
    """Поставщик глазами риск-контура: чем длиннее плечо, тем больнее срыв."""
    supplier_id: str
    label: str = ""
    avg_lead_time: float = 0.0
    max_lead_time: float = 0.0
    avg_defect_rate: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {"supplier_id": self.supplier_id, "label": self.label,
                "avg_lead_time": round(self.avg_lead_time, 2),
                "max_lead_time": round(self.max_lead_time, 2),
                "avg_defect_rate": round(self.avg_defect_rate, 4)}


@dataclass
class ClientExposure:
    """Полный срез уязвимости клиента. Пустой — значит корреляции не будет."""

    industry: str = ""
    geos: List[str] = field(default_factory=list)
    currencies: List[str] = field(default_factory=list)
    commodities: List[str] = field(default_factory=list)
    #: сколько денег (или иной ведущей числовой метрики) завязано на гео
    value_by_geo: Dict[str, float] = field(default_factory=dict)
    total_value: float = 0.0
    value_field: str = ""          # какая колонка взята за «деньги»
    geo_field: str = ""            # какая колонка взята за «где»
    n_records: int = 0
    suppliers: List[SupplierExposure] = field(default_factory=list)
    n_assets: int = 0
    #: имена колонок клиента — нужны, чтобы объяснить человеку, откуда вывод
    fields: List[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not (self.geos or self.commodities or self.currencies
                    or self.suppliers or self.n_assets)

    def geo_share(self, geo: str) -> float:
        """Доля ведущей метрики, завязанная на это гео (0..1)."""
        if self.total_value <= 0:
            return 0.0
        return self.value_by_geo.get(geo, 0.0) / self.total_value

    def to_dict(self) -> Dict[str, Any]:
        return {"industry": self.industry, "geos": list(self.geos),
                "currencies": list(self.currencies),
                "commodities": list(self.commodities),
                "value_by_geo": {k: round(v, 2)
                                 for k, v in sorted(self.value_by_geo.items())},
                "total_value": round(self.total_value, 2),
                "value_field": self.value_field, "geo_field": self.geo_field,
                "n_records": self.n_records, "n_assets": self.n_assets,
                "suppliers": [s.to_dict() for s in self.suppliers],
                "fields": list(self.fields)}


def _match_keys(values: Sequence[str], patterns: Dict[str, Any]) -> List[str]:
    """Значения колонок клиента → канонические ключи события (те же словари)."""
    blob = " ".join(str(v) for v in values if v)
    return sorted(k for k, pat in patterns.items() if pat.search(blob))


def _pick_geo_field(rows: List[Dict[str, Any]], cats: Sequence[str]
                    ) -> Optional[str]:
    """Категориальная колонка, чьи значения РЕАЛЬНО распознаются как гео.

    Не по имени колонки («region», «регион»): у реального клиента она может
    называться `filial`, `sklad`, `branch_code`. Смотрим на содержимое —
    единственный способ, работающий на чужой схеме.

    Считается ДОЛЯ СТРОК, где значение опознано как география, а не число
    разных найденных стран. Разница решающая: уличный адрес («Go'zalkent MFY
    Maxtumquli 4-uy») случайно совпадает на 8% строк и по счёту стран выглядит
    ровно так же, как колонка филиала, совпадающая на всех 100%. Побеждал
    адрес — и доля клиента в задетом регионе выходила 8% вместо 100%, из-за
    чего связь с внешним событием не дотягивала до порога НИКОГДА: контур
    собирал повестку, находил совпадение по стране и всё равно молчал.
    Вдобавок адрес — персональные данные, и роль «география клиента» ему не по
    чину.
    """
    best, best_share = None, 0.0
    for f in cats:
        vals = [row.get(f) for row in rows if isinstance(row.get(f), str)]
        if not vals:
            continue
        matched = sum(1 for v in vals if _match_keys([v], _GEO_PAT))
        share = matched / len(vals)
        if share > best_share:
            best, best_share = f, share
    return best


def build_exposure(records: Optional[List[Dict[str, Any]]] = None, *,
                   assets: Optional[Sequence[Any]] = None,
                   suppliers: Optional[Sequence[Any]] = None,
                   client_profile: Any = None) -> ClientExposure:
    """Собрать срез уязвимости из данных, которые клиент уже подключил."""
    rows = _props(records or [])
    exp = ClientExposure(
        industry=(getattr(client_profile, "business_category", "") or "").strip(),
        n_records=len(rows))

    if rows:
        nums, cats = _numeric_and_categorical(rows)
        exp.fields = list(nums) + list(cats)
        all_values = [row.get(f) for row in rows for f in cats]
        exp.geos = _match_keys(all_values, _GEO_PAT)
        exp.commodities = _match_keys(all_values, _COM_PAT)
        # валюту ищем и в значениях, и в ИМЕНАХ колонок (`sum_usd`, `выручка_eur`)
        exp.currencies = _match_keys(list(all_values) + exp.fields, _CUR_PAT)
        geo_field = _pick_geo_field(rows, cats)
        if geo_field and nums:
            exp.geo_field = geo_field
            exp.value_field = nums[0]
            totals = _group_totals(rows, geo_field, nums[0])
            for group, total in totals.items():
                for key in _match_keys([group], _GEO_PAT):
                    exp.value_by_geo[key] = exp.value_by_geo.get(key, 0.0) + total
            exp.total_value = sum(totals.values())

    for s in (suppliers or []):
        lead = [float(x) for x in (getattr(s, "lead_times", None) or [])]
        defects = [float(x) for x in (getattr(s, "defect_rates", None) or [])]
        exp.suppliers.append(SupplierExposure(
            supplier_id=getattr(s, "supplier_id", ""),
            label=getattr(s, "label", "") or getattr(s, "supplier_id", ""),
            avg_lead_time=(sum(lead) / len(lead)) if lead else 0.0,
            max_lead_time=max(lead) if lead else 0.0,
            avg_defect_rate=(sum(defects) / len(defects)) if defects else 0.0))
    exp.suppliers.sort(key=lambda s: -s.max_lead_time)
    exp.n_assets = len(list(assets or []))
    return exp


def load_exposure(client_profile: Any = None) -> ClientExposure:
    """То же, но из реальных хранилищ развёртывания (рантайм-путь демона)."""
    records: List[Dict[str, Any]] = []
    assets: List[Any] = []
    suppliers: List[Any] = []
    try:
        from ..integrations.store import IntegrationStore
        records = IntegrationStore().ingest_log()
    except Exception:
        records = []
    try:
        from ..industry_store import IndustryStore
        istore = IndustryStore()
        assets, suppliers = istore.all_assets(), istore.all_suppliers()
    except Exception:
        assets, suppliers = [], []
    if client_profile is None:
        try:
            from ..client_profile import ClientProfileStore
            client_profile = ClientProfileStore().get()
        except Exception:
            client_profile = None
    return build_exposure(records, assets=assets, suppliers=suppliers,
                          client_profile=client_profile)


__all__ = ["ClientExposure", "SupplierExposure", "build_exposure", "load_exposure"]
