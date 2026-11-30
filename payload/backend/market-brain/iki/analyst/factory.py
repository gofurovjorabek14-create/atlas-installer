"""Выбор реализации Analyst. Реализация ровно одна — локальная.

Внешнего рассуждающего слоя в Атласе БОЛЬШЕ НЕТ. Не «выключен флагом», не
«требует явного согласия» — его нет в дереве: клиент :mod:`anthropic_client`
удалён, ``ANTHROPIC_API_KEY`` не читается нигде, зависимость ``anthropic``
убрана из пакета.

Почему так, а не «оставим на всякий случай». Пока путь наружу существовал,
обещание «данные клиента не покидают машину» держалось на настройке: одна
переменная окружения — и разбор внутренних данных уезжал в чужой сервис. Такое
обещание проверить нельзя, его можно только пообещать ещё раз. Теперь оно
проверяется чтением дерева: отправлять некому и нечем.

Рассуждает платформа сама — детерминированными контурами и локальной моделью
рядом с движком (см. :mod:`iki.llm`, :mod:`iki.hypotheses`,
:mod:`iki.reasoning`). Аргумент ``mode`` сохранён, чтобы не ломать вызовы и
командную строку, но выбирать больше нечего: любое значение даёт локальный
разбор.
"""

from __future__ import annotations

from typing import Optional

from .base import Analyst
from .offline import OfflineAnalyst


def get_analyst(mode: Optional[str] = None) -> Analyst:
    """Вернуть разбор. Локальной моделью, если она на машине есть.

    Шесть функций рассуждения выполняет :class:`~iki.analyst.local.LocalAnalyst`
    — надстройка над детерминированной реализацией: числа и структуру считает
    движок, модель добавляет формулировки и выбирает из закрытых списков. Нет
    модели или выключено флагом — возвращается сама детерминированная
    реализация, и поведение узла прежнее байт-в-байт.

    Args:
        mode: ``"offline"`` заставляет взять детерминированную реализацию даже
            при наличии модели. Прочие значения (``"auto"``, ``None`` и любые
            исторические) ни на что не влияют — внешнего слоя нет.

    Returns:
        :class:`~iki.analyst.local.LocalAnalyst` либо
        :class:`~iki.analyst.offline.OfflineAnalyst`.
    """
    if (mode or "").strip().lower() == "offline":
        return OfflineAnalyst()
    try:
        from .. import config
        if not config.hypotheses_default():
            return OfflineAnalyst()
        from ..hypotheses import runtime
        if not runtime.find_model_file() and not runtime.is_loaded():
            return OfflineAnalyst()
        from .local import LocalAnalyst
        return LocalAnalyst()
    except Exception:
        # поиск модели — удобство, а не условие работы: любой срыв означает
        # обычный детерминированный разбор, а не отказ отвечать
        return OfflineAnalyst()


def external_reasoning_available() -> bool:
    """Есть ли в платформе внешний рассуждающий слой. Всегда ``False``.

    Функция существует, чтобы этот ответ был ОДИН и его можно было проверить
    тестом, а не выводить заново в каждом месте вызова.
    """
    return False


__all__ = ["get_analyst", "external_reasoning_available"]
