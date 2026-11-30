"""Рантайм интеграций — синк из авторизованной платформы в world-model/онтологию.

``IntegrationHub.sync`` — конвейер приёма: гейт governance (согласие+ToS) → коннектор
тянет сырьё (инъектированный транспорт) → минимизация до смапленных полей + пометка
PII → ``IngestRecord`` с провенансом → леджер. Затем принятое проецируется в
``wde.NormalizedRecord`` и/или объекты онтологии — данные клиента становятся
объектами, над которыми работают действия и каскад-симуляция.

Детерминированно; сеть/БД/файл инъектируются (``transport``). При запрете согласия
или ToS приём отклоняется целиком с зафиксированной причиной (ничего не течёт молча).
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..wde.model import NormalizedRecord, content_hash
from . import governance
from . import directory
from .base import DEFAULT_CONNECTORS, PlatformConnector
from .schema import IntegrationBinding, IngestRecord, IngestReport
from .store import IntegrationStore


class IntegrationHub:
    """Реестр коннекторов + приём по биндингам с governance и провенансом."""

    def __init__(self, store: Optional[IntegrationStore] = None,
                 connectors: Optional[Dict[str, PlatformConnector]] = None,
                 clock: Callable[[], float] = time.time):
        self.store = store or IntegrationStore()
        self.connectors = dict(connectors or DEFAULT_CONNECTORS)
        self._clock = clock

    def register_binding(self, binding: IntegrationBinding) -> str:
        return self.store.put_binding(binding)

    #: Сколько принятых записей уходит в журнал одним дописыванием.
    #:
    #: ЗАМЕР: приём миллиона платежей шёл 587 с, и виноват был не разбор, а
    #: миллион отдельных неделимых дописываний. Пакет из двух тысяч строк —
    #: это ~1 МБ буфера и в тысячи раз меньше обращений к диску; неделимость
    #: сохраняется (пакет ложится одним обращением, см. `дописать_многие`).
    ПАКЕТ = 2000

    def sync(self, binding: IntegrationBinding, transport: Any, *,
             собирать_записи: bool = False) -> IngestReport:
        """Забрать данные по биндингу в леджер приёма (с гейтом и минимизацией).

        ПРИЁМ НЕ КОПИТ СТРОКИ В ПАМЯТИ — ни сырые, ни разобранные.

        ЗАМЕР, ИЗ-ЗА КОТОРОГО ЭТО ПЕРЕПИСАНО. Полный приём миллиона платежей
        прошёл за 587 с с пиком ~897 МБ: чтение файла уже шло потоком, но
        `sync` складывал `разобранные` (ключ, поля, PII на каждую строку) и
        `report.records` (IngestRecord на каждую) до конца файла — ~897 байт
        на запись, O(строк). На 5 млн это 4,5 ГБ: приём падал бы по памяти
        задолго до конца, а на машине клиента с 4 ГБ — и на двух миллионах.

        Теперь два ПОТОКОВЫХ прохода по источнику:

        1. узнать, уникален ли ключ (см. ниже, почему это нужно ДО записи).
           В памяти — множество ключей, O(договоров), а не O(платежей): у
           журнала событий первый же повтор ключа даёт ответ, и проход
           обрывается;
        2. минимизировать, назначить ключ, СРАЗУ дописать пакетом.

        Второй проход читает источник заново, если он умеет это (файл на
        диске, потоковый читатель); материализованный список (память,
        REST, SQL, вебхук — они и так уже в ОЗУ целиком) используется как
        есть, без копии. Источник, который ни то ни другое, буферизуется —
        прежнее поведение.

        ``собирать_записи`` — держать ли `report.records` (IngestRecord на
        каждую строку, O(строк)). По умолчанию НЕТ: их читают только
        проекции (онтология, отраслевая панель), и звать их на миллионах
        строк незачем. Вызывающий, которому они нужны, просит явно; в отчёте
        стоит `records_kept`, чтобы пустой список нельзя было прочитать как
        «ничего не принято».
        """
        report = IngestReport(binding_id=binding.binding_id)
        report.records_kept = bool(собирать_записи)
        try:
            platform = directory.get_platform(binding.platform_key)
        except KeyError:
            report.reject("unknown_platform")
            report.note = "платформа не в каталоге"
            return report

        ok, why = governance.gate(binding, platform)
        if not ok:
            report.reject(why)
            report.note = f"приём заблокирован governance: {why}"
            return report

        connector = self.connectors.get(platform.transport)
        if connector is None:
            report.reject("no_connector_for_transport")
            return report

        consent_id = binding.consent.resolved_id()
        # ИНКРЕМЕНТ (09.10.2026, этап 3 ТЗ приёма; флаг IKI_INCREMENTAL): у
        # подключения с подтверждённым водяным знаком забирается только то, что
        # выше последнего принятого значения. Без знака или без флага — целиком.
        from . import инкремент
        инкр = инкремент.режим(binding, platform, transport)
        состояние = (self.store.состояние_инкремента(binding.binding_id)
                     if инкр and hasattr(self.store, "состояние_инкремента") else {})
        последнее = инкремент.из_хранимого(состояние.get("последнее")) if инкр else None

        def тянуть() -> Any:
            if инкр:
                return connector.pull_incremental(binding, transport, последнее)
            return connector.pull(binding, transport)

        raw_rows = тянуть()

        # ЖУРНАЛ СОБЫТИЙ — НЕ СНИМОК СОСТОЯНИЯ, И ПУТАТЬ ИХ НЕЛЬЗЯ.
        #
        # Хранилище схлопывает записи по паре «источник + ключ» (см.
        # store.ingest_log): повторная синхронизация того же файла не должна
        # удваивать выручку. Для реестра договоров это верно — там одна строка
        # на договор, и обновление обязано заменить прежнюю.
        #
        # Но журнал ПЛАТЕЖЕЙ устроен иначе: у одного договора десятки строк, а
        # ключом стоит тот же номер договора. Схлопывание оставляло по ОДНОЙ
        # строке на договор: клиенту показывалось «принято 47 838», а в расчёт
        # шло 6069 — без единого признака потери на экране. Найдено при
        # постройке недельных обещаний: ряд поступлений вышел вчетверо короче,
        # чем позволяет история платежей.
        #
        # Признак журнала событий проверяется по самим данным: ключ в файле НЕ
        # уникален. Тогда к ключу добавляется отпечаток строки, и события
        # перестают затирать друг друга. Повторный приём того же файла
        # по-прежнему схлопывается: у одинаковых строк одинаковый отпечаток.
        #
        # ПРОХОД 1 — только вопрос «ключ уникален?». Ничего не пишется и не
        # копится, кроме множества ключей. Материализованный источник
        # (список) обходится как есть; ленивый — буферизуется, только если
        # его нельзя прочитать второй раз.
        # Инкрементную SQL-выборку второй проход повторяет от того же значения:
        # держать в памяти первую загрузку миллиона строк незачем. Так же — 1С
        # (этап 4): обрыв на втором проходе не двигает водяной знак, повтор
        # начинается с того же значения, и записи схлопываются по ключу.
        повторно = инкр in ("sql", "odata") or _читается_снова(connector, binding, raw_rows)
        буфер: Optional[List[Any]] = None
        if isinstance(raw_rows, (list, tuple)):
            буфер = list(raw_rows) if isinstance(raw_rows, tuple) else raw_rows
        elif not повторно:
            буфер = []
        # Заодно первый проход собирает кардинальности полей — первый из двух
        # проходов накопителя рядов (`insights.Кардинальности`): по ним
        # второй проход копит помесячную сводку партии, и экран на большом
        # журнале читает её, а не журнал. Тот же объект, что у `ряды()`.
        сводка = _СводкаПартии()
        видели = set()
        ключ_не_уникален = False
        # Кандидат в водяной знак (этап 3): SQL/REST без подтверждённого знака
        # при включённом инкременте — образец строк для предложения человеку.
        образец: Optional[List[Dict[str, Any]]] = (
            [] if (not инкр and инкремент.включено() and platform.transport in ("sql", "rest")
                   and not binding.watermark_field and hasattr(self.store, "состояние_инкремента"))
            else None)
        for row in raw_rows:
            if буфер is not None and буфер is not raw_rows:
                буфер.append(row)
            if not isinstance(row, dict):
                continue
            if образец is not None and len(образец) < 50:
                образец.append(row)
            props, pii = governance.minimize(row, binding)
            if not props:
                continue
            сводка.кардинальности(props, pii)
            if ключ_не_уникален:
                continue                      # ответ есть; кардинальности дочитываем
            pk = _row_pk(row, props, binding)
            if pk in видели:
                ключ_не_уникален = True
            else:
                видели.add(pk)
        del видели
        # Вид источника (журнал событий / снимок) решает ПЕРВАЯ полная загрузка:
        # на пачке из тысячи новых строк ключ может случайно оказаться
        # уникальным, и журнал платежей схлопнулся бы как снимок.
        if инкр and состояние.get("журнал_событий") is not None:
            ключ_не_уникален = bool(состояние["журнал_событий"])
        if буфер is None:
            raw_rows = тянуть()
        else:
            raw_rows = буфер

        # ПРОХОД 2 — минимизация, ключ, запись пакетами. В памяти — один
        # пакет, а не файл.
        много = getattr(self.store, "append_ingest_many", None)
        пакет: List[IngestRecord] = []
        pii_видели: Dict[str, None] = {}
        первая = последняя = None
        знак_макс: Any = None
        ключ_знака: Optional[str] = None
        забрано = 0
        for row in raw_rows:
            if not isinstance(row, dict):
                report.reject("non_dict_row")
                continue
            if инкр:
                # Водяной знак двигается по ВСЕМ забранным строкам, включая
                # отброшенные минимизацией: их уже видели, второй раз не нужны.
                забрано += 1
                if ключ_знака is None:
                    ключ_знака = next((к for к in row if str(к).lower()
                                       == binding.watermark_field.lower()), binding.watermark_field)
                знач = row.get(ключ_знака)
                if знач is not None:
                    try:
                        if знак_макс is None or знач > знак_макс:
                            знак_макс = знач
                    except TypeError:
                        знак_макс = знач
            props, pii = governance.minimize(row, binding)
            if not props:
                report.reject("empty_after_minimization")   # минимизация данных
                continue
            pk = _row_pk(row, props, binding)
            if ключ_не_уникален:
                pk = f"{pk}:{content_hash(binding.binding_id, props)[:12]}"
            rec = IngestRecord(
                binding_id=binding.binding_id, client_id=binding.client_id,
                platform_key=binding.platform_key, pk=pk, props=props,
                pii_fields=pii, fetched_at=self._clock(), consent_id=consent_id)
            report.accepted += 1
            if первая is None:
                первая = rec.fetched_at
            последняя = rec.fetched_at
            сводка.добавить(props)
            for п in pii:
                pii_видели[п] = None
            if собирать_записи:
                report.records.append(rec)
            if callable(много):
                пакет.append(rec)
                if len(пакет) >= self.ПАКЕТ:
                    много(пакет)
                    пакет = []
            else:
                self.store.append_ingest(rec)
        if пакет:
            много(пакет)
        if report.accepted and первая is not None:
            сводка.сохранить(self.store, binding.binding_id, (первая, последняя))
        report.pii_fields_seen.extend(pii_видели)
        report.note = (f"принято {report.accepted}, отклонено {report.rejected} "
                       f"(минимизация до {len(binding.field_map)} смапленных полей)")
        # ОБРЕЗКА ВЫБОРКИ — ВСЛУХ (этап 3 ТЗ приёма, замер 09.10.2026): полная
        # SQL-выборка упирается в предел транспорта (100 000 строк), и таблица в
        # миллион строк принималась на десятую часть молча. Ровно предел строк
        # — признак обрезки: отчёт помечается, демон пишет заход как ошибку
        # (источник краснеет в плашке здоровья с этой причиной).
        предел = getattr(transport, "max_rows", None)
        # 1С (этап 4) знает точно, была ли запись сверх предела (`обрезано`);
        # SQL — по признаку «ровно предел строк».
        обрезано = getattr(transport, "обрезано", None)
        if (not инкр and platform.transport in ("sql", "odata") and предел
                and (обрезано if обрезано is not None
                     else report.accepted + report.rejected >= int(предел))):
            report.truncated = True
            строк = f"{int(предел):,}".replace(",", " ")      # разряды — только в числе
            report.note += (f"; ВНИМАНИЕ: источник отдал {строк} строк — это предел "
                            f"одного захода, остальное не принято. Подтвердите водяной знак "
                            f"(инкремент, IKI_INCREMENTAL) — он забирает таблицу пачками")
        if образец:
            предложение = инкремент.кандидат(образец)
            было = self.store.состояние_инкремента(binding.binding_id)
            if предложение and было.get("предложено") != предложение:
                self.store.записать_состояние_инкремента(
                    binding.binding_id, {**было, "предложено": предложение})
        if инкр:
            # Состояние пишется ТОЛЬКО после того, как всё принятое легло в
            # журнал: упади запись посередине — следующий заход начнёт с того же
            # значения, и строки не потеряются (повтор схлопнется по ключу).
            новое = dict(состояние)
            if знак_макс is not None:
                новое["последнее"] = инкремент.в_хранимое(знак_макс)
            if новое.get("журнал_событий") is None:
                новое["журнал_событий"] = bool(ключ_не_уникален)
            if последнее is None:
                # Первая загрузка — полная: она же и первая сверка.
                новое["сверка_at"] = self._clock()
                новое["синхронизаций_с_сверки"] = 0
            else:
                новое["синхронизаций_с_сверки"] = int(новое.get("синхронизаций_с_сверки") or 0) + 1
            новое["последний_заход"] = {"at": self._clock(), "забрано": забрано,
                                        "после": инкремент.в_хранимое(последнее)}
            self.store.записать_состояние_инкремента(binding.binding_id, новое)
            report.note += (f"; инкремент по «{binding.watermark_field}»: забрано {забрано} "
                            + (f"строк после {последнее}" if последнее is not None
                               else "строк — первая, полная загрузка"))
        if report.accepted:
            _забыть_прошлые_ответы()
        return report

    # -- проекции принятого ------------------------------------------------
    @staticmethod
    def to_world_records(report: IngestReport) -> List[NormalizedRecord]:
        """Спроецировать принятое в ``wde.NormalizedRecord`` (сущности) с провенансом."""
        out: List[NormalizedRecord] = []
        for r in report.records:
            out.append(NormalizedRecord(
                key=f"{r.platform_key}:{r.pk}", kind="entity",
                category="integration", source_key=r.platform_key,
                value=r.props, confidence=1.0).with_id())
        return out

    @staticmethod
    def to_ontology_objects(report: IngestReport, ontology,
                            object_type: str, pk_field: str = "") -> List[Any]:
        """Создать объекты онтологии из принятых записей (данные клиента → объекты).

        ``ontology`` — рантайм :class:`iki.ontology.Ontology` с зарегистрированным
        ``object_type``. Немапленные/неизвестные типу свойства онтология отбросит
        (двойная минимизация)."""
        created = []
        for r in report.records:
            pk = str(r.props.get(pk_field, r.pk)) if pk_field else r.pk
            created.append(ontology.create_object(
                object_type, pk, r.props, note=f"ingest:{r.platform_key}"))
        return created


def _забыть_прошлые_ответы() -> None:
    """После приёма новых данных прошлый ответ экрана становится враньём.

    ДЕФЕКТ, КОТОРЫЙ ЭТО СНИМАЕТ. Тяжёлые экраны сервер держит в памяти до
    пятнадцати минут — иначе каждый заход пересчитывал бы портфель заново.
    Функция сброса (``server.сбросить_кеш_ответов``) была написана и НЕ
    ВЫЗЫВАЛАСЬ НИОТКУДА: клиент подключал свежую выгрузку, счётчик показывал
    «принято», а экраны ещё четверть часа рисовали картину ДО выгрузки. Хуже
    того, это молчаливая ошибка: расхождение выглядит не как сбой, а как
    «платформа считает иначе, чем я вижу в файле», и веры платформе оно стоит
    больше, чем любой отказ.

    Сброс стоит ЗДЕСЬ, в единственном месте, через которое проходят все пути
    приёма (и push через сервер, и разбор файла, и демон), а не в каждом из
    них по отдельности: расхождение двух списков об одном на этом проекте
    ловилось уже шесть раз.

    Импорт ленивый и под своим ``except``. Слой приёма обязан работать там,
    где сервер не поднят вовсе (демон, разбор из командной строки, проверки),
    и отсутствие сервера означает «сбрасывать нечего», а не отказ приёма.
    Общий ``except`` здесь запрещён по той же причине: он бы съел настоящую
    ошибку сброса вместе с безобидным отсутствием модуля.
    """
    try:
        from ..api.server import сбросить_кеш_ответов
    except ImportError:
        return
    сбросить_кеш_ответов()


class _СводкаПартии:
    """Помесячная сводка принимаемой партии — тем же накопителем, что и
    экран (`iki.insights.НакопительРядов`), только по одной строке в момент
    приёма. Осечка сводки НЕ роняет приём: без сводки экран посчитает
    проходом по журналу (медленнее, но верно) и допишет её сам."""

    def __init__(self) -> None:
        try:
            from ..insights import Кардинальности
            self._кард = Кардинальности()
        except Exception:                                    # noqa: BLE001
            self._кард = None
        self._нак = None

    def кардинальности(self, props: Dict[str, Any], pii: Any) -> None:
        if self._кард is not None:
            self._кард.добавить(props, pii)

    def добавить(self, props: Dict[str, Any]) -> None:
        if self._кард is None:
            return
        if self._нак is None:
            self._нак = self._кард.накопитель()
        self._нак.добавить(props)

    def сохранить(self, store: Any, binding_id: str,
                  окно: Tuple[float, float]) -> None:
        if self._нак is None:
            return
        записать = getattr(store, "записать_сводку", None)
        if not callable(записать):
            return
        try:
            from ..insights import СВОДКА_РЯДОВ
            записать(СВОДКА_РЯДОВ, binding_id, окно, self._нак.to_dict())
        except OSError:
            return


def _читается_снова(connector: PlatformConnector, binding: IntegrationBinding,
                    raw_rows: Any) -> bool:
    """Можно ли прочитать источник второй раз, не буферизуя первый.

    Да — для файла на диске, который коннектор отдаёт ПОТОКОМ (xlsx и все
    форматы «приёма любого»): второй `pull` откроет тот же файл заново.
    Текстовые форматы (csv/tsv/json) коннектор и так материализует списком,
    и список используется как есть. Всё остальное (генератор от чужого
    коннектора, сеть) второй раз не читается — буферизуется.
    """
    if isinstance(raw_rows, (list, tuple)):
        return False
    if getattr(connector, "transport", "") != "file":
        return False
    endpoint = binding.endpoint or ""
    суффикс = endpoint.lower().rsplit(".", 1)[-1] if "." in endpoint else ""
    if суффикс in ("csv", "tsv", "json"):
        return False
    import os
    return bool(endpoint) and os.path.exists(endpoint)


def _row_pk(row: Dict[str, Any], props: Dict[str, Any],
            binding: IntegrationBinding) -> str:
    """Первичный ключ записи: поле pk из сырья/пропсов, иначе контент-хэш.

    Из сырья — обезличенный, если колонка ключа личная (этап 2 ТЗ приёма):
    ключ пишется в журнал так же, как поля записи."""
    if binding.pk_field and row.get(binding.pk_field) is not None:
        return governance.ключ_без_личного(row[binding.pk_field], binding)
    if binding.pk_field and props.get(binding.pk_field) is not None:
        return str(props[binding.pk_field])
    return "r_" + content_hash(binding.binding_id, props)[:12]


__all__ = ["IntegrationHub"]
