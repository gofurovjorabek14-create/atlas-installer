# -*- coding: utf-8 -*-
"""Атлас сам узнаёт отрасль клиента по его данным (iki/опознание_отрасли.py).

ЗАЧЕМ (06.10.2026). Владелец: «на любом устройстве при запуске Атлас должен
сам понять, в какой отрасли работает клиент — дроны, фарма, текстиль, нефть
или галактическая корпорация с миллионами шахт». Проверяется на синтетике
(живые файлы клиентов — личные данные, в тесты не идут):

* пять отраслей узнаются по файлам, колонкам и значениям;
* нет данных — нет и отрасли; только общие колонки — отрасль не называется
  (тот же принцип, что у test_otrasl_ne_vydumyvaetsya: угаданная хуже пустой);
* личная колонка не попадает в объяснение, даже если в ней «отраслевые» слова;
* галактика → планета → шахта складывается в иерархию и в «новую отрасль»;
* миллион строк проходит с ограниченной памятью.
"""

from __future__ import annotations

import random
import time
import tracemalloc

import pytest

from iki import опознание_отрасли as О


def _поток(строки, bid="b1"):
    def поток():
        for i, p in enumerate(строки):
            yield {"binding_id": bid, "pk": str(i), "props": p, "pii_fields": []}
    return поток


def _дроны(n=600):
    rnd = random.Random(1)
    модели = ["Квадрокоптер Агро-4", "Мультикоптер Картограф", "FPV дрон Учебный"]
    узлы = ["полётный контроллер", "пропеллер 10x4.5", "рама карбон", "подвес камеры"]
    return [{"дата": f"2026-0{1 + i % 9}-1{i % 9}", "модель": rnd.choice(модели),
             "узел": rnd.choice(узлы), "серийный_номер": f"SN{i:06d}",
             "время_полёта_мин": rnd.randint(18, 45), "цена": rnd.randint(900, 4000)}
            for i in range(n)]


def _фарма(n=600):
    rnd = random.Random(2)
    атх = ["N02BE01", "J01CA04", "A02BC01", "C09AA05"]
    формы = ["таблетки", "капсулы", "раствор для инъекций"]
    return [{"препарат": rnd.choice(["Парацетамол", "Амоксициллин", "Омепразол"]),
             "код_атх": rnd.choice(атх), "лекарственная_форма": rnd.choice(формы),
             "дозировка_мг": rnd.choice([250, 500]), "серия": f"B{i // 50:04d}",
             "выход_годного_%": round(rnd.uniform(94, 99.5), 1)}
            for i in range(n)]


def _текстиль(n=600):
    rnd = random.Random(3)
    return [{"операция": rnd.choice(["прядение", "ткачество", "крашение"]),
             "артикул_ткани": f"Ткань бязь {rnd.randint(1, 40)}",
             "пряжа_текс": rnd.choice([20, 25, 30]),
             "выпуск_м": rnd.randint(100, 900), "брак_%": round(rnd.uniform(0, 3), 2),
             "дата": "2026-05-01"}
            for i in range(n)]


def _нефть(n=600):
    rnd = random.Random(4)
    return [{"месторождение": f"Месторождение {i % 4}", "скважина": f"СКВ-{i % 40}",
             "дебит_нефти_т": round(rnd.uniform(5, 80), 1),
             "обводненность_%": round(rnd.uniform(10, 90), 1),
             "api": round(rnd.uniform(28, 40), 1), "дата": f"2026-04-{1 + i % 28:02d}"}
            for i in range(n)]


def _галактика(n=20000, rus=False):
    rnd = random.Random(5)
    гал = ["Андромеда", "Треугольник", "Млечный Путь"]
    типы = ["открытая", "глубинная", "ледяная", "газовая", "кристаллическая"]
    руды = ["иридий", "гелий-3", "железо", "палладий"]
    строки = []
    for i in range(n):
        m = i % 1200
        p = m % 60
        if rus:
            строки.append({"галактика": гал[p % 3], "планета": f"Планета-{p}",
                           "шахта": f"Шахта-{m}", "тип_шахты": типы[m % 5],
                           "добыто_т": rnd.randint(1, 900), "смена": i % 3})
        else:
            строки.append({"galaxy": гал[p % 3], "planet": f"KX-{p}",
                           "mine": f"M-{m}", "mine_type": типы[m % 5],
                           "ore": руды[m % 4], "extracted_t": rnd.randint(1, 900),
                           "date": f"2026-0{1 + i % 9}-01"})
    return строки


# ------------------------------------------------------------- отрасли --

def test_дроны():
    р = О.опознать(_поток(_дроны()), имена_источников={"b1": "Сборка_БПЛА_2026.xlsx"})
    assert р["есть"] and р["отрасль"]["код_isic"] == "3030", р
    assert р["уверенно"], р
    assert any("БПЛА" in п or "бпла" in п for п in р["почему"]), р["почему"]


def test_фарма():
    р = О.опознать(_поток(_фарма()), имена_источников={"b1": "Партии_АФИ_2026.xlsx"})
    assert р["отрасль"]["код_isic"] == "2100", р
    assert р["уверенно"]
    assert any("АТХ" in п for п in р["почему"]), р["почему"]
    assert any("выход годного" in п for п in р["показатели"]), р["показатели"]


def test_текстиль():
    р = О.опознать(_поток(_текстиль()))
    assert р["отрасль"]["код_isic"] in {"1311", "1312", "1313"}, р
    assert р["отрасль"]["надгруппа"] == "manufacturing"
    assert not р["новая_отрасль"]


def test_нефть():
    р = О.опознать(_поток(_нефть()), имена_источников={"b1": "Добыча_по_скважинам.csv"})
    assert р["отрасль"]["код_isic"] == "0610", р
    assert р["уверенно"]
    assert [у["уровень"] for у in р["иерархия"]] == ["Месторождение", "Скважина"], р["иерархия"]


@pytest.mark.parametrize("rus", [False, True])
def test_галактическая_добыча(rus):
    р = О.опознать(_поток(_галактика(rus=rus)))
    assert р["есть"] and р["новая_отрасль"], р
    уровни = [у["уровень"] for у in р["иерархия"]]
    assert уровни[:3] == ["Галактика", "Планета", "Шахта"], р["иерархия"]
    assert р["иерархия"][0]["различных"] == 3
    assert "шахтах" in р["отрасль"]["название"], р["отрасль"]
    assert "планеты" in р["отрасль"]["название"] and "галактики" in р["отрасль"]["название"]
    assert р["отрасль"]["название"].startswith("добыча")
    # ближайший класс добычи — первой альтернативой
    assert р["альтернативы"] and р["альтернативы"][0]["код_isic"][:2] in {"05", "07", "08"}, р["альтернативы"]
    assert not р["уверенно"]


# -------------------------------------------------- честность и личное --

def test_нет_данных_нет_отрасли():
    р = О.опознать(lambda: iter(()))
    assert р["есть"] is False
    assert р["отрасль"]["код_isic"] is None and р["отрасль"]["название"] == ""
    assert р["уверенно"] is False


def test_общие_колонки_отрасли_не_дают():
    rnd = random.Random(7)
    строки = [{"дата": "2026-01-01", "сумма": rnd.randint(1, 999), "клиент": f"К{i % 50}",
               "количество": rnd.randint(1, 9), "цена": rnd.randint(10, 99)}
              for i in range(500)]
    р = О.опознать(_поток(строки))
    assert р["есть"]
    assert р["отрасль"]["код_isic"] is None and not р["отрасль"]["название"], р
    assert not р["уверенно"] and not р["новая_отрасль"]


def test_одно_слово_отрасль_не_называет():
    строки = [{"дата": "2026-01-01", "сумма": i} for i in range(100)]
    р = О.опознать(_поток(строки), имена_источников={"b1": "Дроны.xlsx"})
    assert р["отрасль"]["код_isic"] is None, р
    assert not р["уверенно"]


def test_личная_колонка_не_в_объяснении():
    строки = [{"фио_пациента": "Таблеткин Пётр", "телефон": "+998901234567",
               "контакт": "таблетки капсулы ампулы", "сумма": i, "дата": "2026-01-01"}
              for i in range(300)]

    def поток():
        for i, p in enumerate(строки):
            yield {"binding_id": "b1", "pk": str(i), "props": p, "pii_fields": ["контакт"]}

    р = О.опознать(поток)
    текст = " ".join(р["почему"])
    for личное in ("фио_пациента", "телефон", "контакт", "Таблеткин", "998"):
        assert личное not in текст, (личное, р["почему"])
    assert р["отрасль"]["код_isic"] is None
    assert "контакт" not in р["масштаб"]["оценки_различных"]


def test_предел_строк():
    р = О.опознать(_поток(_нефть(600)), предел_строк=100)
    assert р["масштаб"]["строк"] == 100


# ------------------------------------------------------------- масштаб --

def test_миллион_строк_память_ограничена():
    """Миллион строк, 30 000 шахт: пик памяти под tracemalloc.

    Записи заготовлены заранее (30 000 штук) и отдаются по кругу через
    itertools — иначе tracemalloc мерил бы и замедлял генератор теста, а не
    модуль. Замер 06.10.2026 на машине владельца: 1,5–3 МБ пика, 65–140 с
    под трассировкой на ДВА миллиона строк (без неё ~28 с). Миллион — ЗАЧЕМ:
    память от числа строк не зависит (резервуар и счётчики ограничены), а
    тест вдвое дешевле на машине, где параллельно работают другие агенты;
    граница пика та же."""
    import itertools
    N = 1_000_000
    гал = ("Андромеда", "Треугольник", "Млечный Путь")
    записи = [{"binding_id": "b1", "pk": m,
               "props": {"galaxy": гал[m % 3], "planet": f"KX-{m % 300}",
                         "mine": f"M-{m}", "extracted_t": m % 500},
               "pii_fields": ()} for m in range(30000)]

    def поток():
        return itertools.islice(itertools.cycle(записи), N)

    О._словарь()            # словарь строится один раз на процесс — не в замер
    tracemalloc.start()
    t0 = time.perf_counter()
    р = О.опознать(поток)
    сек = time.perf_counter() - t0
    _тек, пик = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    print(f"\n1M строк: {сек:.1f} с, пик tracemalloc {пик / 1e6:.1f} МБ")
    assert р["масштаб"]["строк"] == N
    assert пик < 60e6, пик
    assert сек < 300, сек
    оц = р["масштаб"]["оценки_различных"]
    assert abs(оц["mine"] - 30000) / 30000 < 0.12, оц
    # HyperLogLog на 1024 регистра: σ ≈ 3,3%, а hash() Python солится в
    # каждом процессе — допуск 3σ (±10%), как и заявлено в модуле.
    assert оц["galaxy"] == 3 and abs(оц["planet"] - 300) <= 30, оц
    assert [у["уровень"] for у in р["иерархия"]][:2] == ["Галактика", "Планета"], р["иерархия"]


# ---------------------------------------------------- хранение и API --

def test_сохранение_и_пустой_приём(monkeypatch, tmp_path):
    monkeypatch.setenv("IKI_DATA_DIR", str(tmp_path))
    assert О.последнее() is None
    р = О.опознать_по_приёму()
    assert р["есть"] is False
    assert О.последнее()["есть"] is False
    assert (tmp_path / "client_profile" / "опознание.json").exists()
    assert О.применить(р) is False


def test_применить_только_уверенно(monkeypatch, tmp_path):
    monkeypatch.setenv("IKI_DATA_DIR", str(tmp_path))
    слабый = О.опознать(_поток([{"сумма": 1}] * 10))
    assert О.применить(слабый) is False


@pytest.fixture()
def сервер(monkeypatch, tmp_path):
    import threading
    monkeypatch.setenv("IKI_DATA_DIR", str(tmp_path))
    import iki.api.server as S
    S.Handler.store = S.ReportStore()
    S.Handler.accounts = S.AccountManager()
    S.Handler.verifier = S.VerificationService()
    S.Handler.access = None
    monkeypatch.setattr(S.Handler, "open_user",
                        type("U", (), {"display_name": "тест"})(), raising=False)
    httpd = S._DaemonThreadingHTTPServer(("127.0.0.1", 0), S.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()


def _вызов(port, method, path):
    import http.client
    import json
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    c.request(method, path, body=b"{}" if method == "POST" else None,
              headers={"Content-Type": "application/json"})
    r = c.getresponse()
    return r.status, json.loads(r.read() or b"{}")


def test_api_recognize(сервер):
    s, r = _вызов(сервер, "GET", "/api/client-profile/recognize")
    assert s == 200, r
    assert r["есть"] is False and "отрасль" in r
    s, r = _вызов(сервер, "POST", "/api/client-profile/recognize")
    assert s == 200, r
    assert r["есть"] is False
