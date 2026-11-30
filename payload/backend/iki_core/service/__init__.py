"""Сервис-накопитель — единый инстанс контура на все платформы (уровень 2→3).

До сих пор каждый мост платформы поднимал СВОЙ `UnifiedPipeline` (свой накопитель).
Здесь появляется ОДИН общий инстанс: `AccumulatorService` владеет единственным
контуром (consent + псевдонимизация + k-анонимный накопитель + content-vault +
метрики), потокобезопасен и доступен как процессный синглтон. Все платформы пишут
в него — это и есть «единый сервер», куда стекаются данные всех слоёв, с сохранением
приватности и маршрутизацией по чувствительности.
"""

from iki_core.service.accumulator import (
    AccumulatorService,
    configure_accumulator,
    get_accumulator,
    reset_accumulator,
)
from iki_core.service.net import AccumulatorClient, AccumulatorHTTPServer

__all__ = [
    "AccumulatorService",
    "configure_accumulator",
    "get_accumulator",
    "reset_accumulator",
    # сетевой сервис — один общий накопитель между процессами
    "AccumulatorClient",
    "AccumulatorHTTPServer",
]
