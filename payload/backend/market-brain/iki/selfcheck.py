# -*- coding: utf-8 -*-
"""Проверка узла на месте: что здесь работает, а что нет и почему.

    python -m iki.selfcheck
    python -m iki.selfcheck --json      # для скрипта развёртывания

Зачем это нужно при массовом запуске. Атлас устроен так, что переживает почти
любую нехватку: нет модели — считает без неё, нет numpy — считает медленнее,
нет ускорителя — считает на процессоре. Это правильно для одной установки и
опасно для сотни: продукт запустится ВЕЗДЕ и нигде не пожалуется, а половина
машин будет тихо работать в урезанном режиме. Разница видна только по времени
ответа и по отсутствию блока «модель предложила проверить» в отчёте — то есть
не видна.

Отчёт отвечает на три вопроса, и только на них:

* **запустится ли платформа вообще** (Python, окружение, порт, данные);
* **включится ли локальная модель** — и если нет, то по какой причине:
  файла нет, движка нет, процессор без AVX2, не хватило памяти;
* **что именно из-за этого не будет работать** — списком, а не намёком.

Ничего не чинит и ничего не устанавливает. Проверка, которая молча правит
окружение, — это установщик, а не проверка.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List

#: сколько памяти нужно модели 3B в Q8 сверх обычного расхода, ГБ
MODEL_RAM_GB = 4.0

#: сколько всего памяти на машине делает запуск модели осмысленным, ГБ.
#:
#: Порог НАМЕРЕННО ниже круглых 8 ГБ. ``GlobalMemoryStatusEx`` возвращает
#: физическую память за вычетом того, что забрала прошивка и встроенная
#: графика, и машина с восемью гигабайтами планок рапортует 7,7–7,9 — Windows
#: и сам пишет «8,00 ГБ (доступно: 7,77 ГБ)». Порог, поставленный ровно на
#: 8.0, отсекал поэтому ровно те машины, для которых был написан: на i3-12100
#: с 8 ГБ самопроверка объявляла «локальная модель не поместится», хотя модель
#: на 3 ГБ там помещается свободно.
#:
#: 7.0 — это 3 ГБ на модель, ~0,5 на окно и остальное системе с запасом.
MIN_RAM_GB = 7.0

#: сколько места нужно установке с моделью, ГБ
MIN_DISK_GB = 8.0

OK, WARN, FAIL = "ок", "внимание", "нет"


def _res(name: str, status: str, detail: str, impact: str = "") -> Dict[str, str]:
    return {"проверка": name, "статус": status, "подробности": detail,
            "чем грозит": impact}


# ==========================================================================
# Железо и система
# ==========================================================================
def check_platform() -> Dict[str, str]:
    """Windows ли это и та ли разрядность."""
    bits = platform.architecture()[0]
    machine = platform.machine()
    if machine.lower() not in ("amd64", "x86_64"):
        return _res("разрядность", FAIL, f"архитектура {machine}",
                    "поставка собрана под 64-разрядный x86: колёса numpy и "
                    "движка модели сюда не встанут")
    if bits != "64bit":
        return _res("разрядность", FAIL, f"Python {bits}",
                    "нужен 64-разрядный Python: 32-разрядный не адресует "
                    "память под модель")
    return _res("разрядность", OK, f"{platform.system()} {machine}, {bits}")


def check_python() -> Dict[str, str]:
    """Версия интерпретатора."""
    v = sys.version_info
    text = f"{v.major}.{v.minor}.{v.micro}"
    if (v.major, v.minor) < (3, 10):
        return _res("Python", FAIL, text,
                    "платформе нужен 3.10 или новее")
    return _res("Python", OK, text)


def _has_avx2() -> "bool | None":
    """Есть ли AVX2. ``None`` — спросить не удалось.

    Три состояния, а не два, и это принципиально: пустой ответ означал бы
    сразу и «инструкций нет», и «узнать не смог». На машине без AVX2 отчёт
    тогда говорил бы «не удалось определить» — то есть молчал ровно там, ради
    чего проверка и заведена.
    """
    try:
        if platform.system() == "Windows":
            # Списка флагов Windows не отдаёт; спрашиваем у ядра ровно нужное:
            # PF_AVX2_INSTRUCTIONS_AVAILABLE = 40.
            import ctypes
            return bool(ctypes.windll.kernel32.IsProcessorFeaturePresent(40))
        if platform.system() == "Linux":
            text = Path("/proc/cpuinfo").read_text(encoding="utf-8",
                                                   errors="ignore")
            for line in text.splitlines():
                if line.lower().startswith("flags"):
                    return "avx2" in line.lower().split()
            return None
        if platform.system() == "Darwin":
            import subprocess
            from .подпроцесс import без_окна
            out = subprocess.run(["sysctl", "-n", "machdep.cpu.leaf7_features"],
                                 capture_output=True, text=True, timeout=5,
                                 **без_окна())
            if out.returncode == 0:
                return "avx2" in out.stdout.lower()
            return None
    except Exception:
        return None
    return None


def check_avx2() -> Dict[str, str]:
    """Главная проверка узла: потянет ли процессор локальную модель.

    Без AVX2 движок ставится и падает при загрузке весов (0xc000001d).
    Платформа это переживает, но модель не включится НИКОГДА — и на сотне
    машин это надо знать до раздачи, а не после.
    """
    name = platform.processor() or "процессор"
    has = _has_avx2()
    if has is None:
        return _res("AVX2", WARN, f"{name}: спросить не удалось",
                    "если инструкций нет, локальная модель не запустится — "
                    "проверьте запуском с --deep")
    if not has:
        return _res("AVX2", FAIL, f"{name}: инструкций AVX2 нет",
                    "локальная модель на этой машине НЕ ЗАПУСТИТСЯ; всё "
                    "остальное в Атласе работает")
    return _res("AVX2", OK, f"{name}: AVX2 есть")


def _total_ram_gb() -> float:
    try:
        if platform.system() == "Windows":
            import ctypes

            class _MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong),
                            ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong),
                            ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            st = _MS()
            st.dwLength = ctypes.sizeof(_MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
            return float(st.ullTotalPhys) / (1024 ** 3)
        return (os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
                ) / (1024 ** 3)
    except Exception:
        return 0.0


def check_memory() -> Dict[str, str]:
    """Хватит ли памяти на модель."""
    gb = _total_ram_gb()
    if gb <= 0:
        return _res("память", WARN, "определить не удалось",
                    f"модели нужно около {MODEL_RAM_GB:g} ГБ сверх обычного")
    text = f"{gb:.1f} ГБ"
    if gb < MIN_RAM_GB:
        return _res("память", FAIL, text,
                    f"меньше {MIN_RAM_GB:g} ГБ: локальная модель не поместится, "
                    f"остальное работает")
    return _res("память", OK, text)


def check_disk(root: Path) -> Dict[str, str]:
    """Хватит ли места."""
    try:
        free = shutil.disk_usage(str(root)).free / (1024 ** 3)
    except OSError as e:
        return _res("место на диске", WARN, str(e))
    text = f"{free:.1f} ГБ свободно"
    if free < MIN_DISK_GB:
        return _res("место на диске", FAIL, text,
                    f"установке с моделью нужно около {MIN_DISK_GB:g} ГБ")
    return _res("место на диске", OK, text)


# ==========================================================================
# Платформа
# ==========================================================================
def check_engine_imports() -> Dict[str, str]:
    """Поднимается ли сам движок."""
    try:
        import iki                    # noqa: F401
        from iki import orchestrator  # noqa: F401
        from iki.reasoning import synthesize  # noqa: F401
    except Exception as e:
        return _res("движок", FAIL, f"{type(e).__name__}: {e}",
                    "платформа не запустится")
    return _res("движок", OK, "импортируется")


def check_numpy() -> Dict[str, str]:
    """numpy ускоряет большие популяции, но не обязателен."""
    try:
        import numpy
        return _res("numpy", OK, str(numpy.__version__))
    except ImportError:
        return _res("numpy", WARN, "не установлен",
                    "движок считает на чистом Python — медленнее на больших "
                    "выборках, результат тот же")


def check_typed_contour() -> Dict[str, str]:
    """Типизированный контур модели (pydantic + pyyaml)."""
    missing = []
    for mod in ("pydantic", "yaml"):
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    if missing:
        return _res("контур atlas.core.llm", WARN,
                    f"нет: {', '.join(missing)}",
                    "причинные цепочки и федеративный шлюз работать не будут; "
                    "ответ клиенту собирается как обычно")
    try:
        import atlas.core.llm          # noqa: F401
    except Exception as e:
        return _res("контур atlas.core.llm", WARN, f"{type(e).__name__}: {e}",
                    "причинные цепочки недоступны")
    return _res("контур atlas.core.llm", OK, "готов")


def check_model_file() -> Dict[str, str]:
    """Лежит ли файл весов там, где платформа его ищет."""
    try:
        from iki.hypotheses import runtime
        path = runtime.find_model_file()
    except Exception as e:
        return _res("файл модели", WARN, f"{type(e).__name__}: {e}")
    if not path:
        return _res("файл модели", FAIL, "не найден",
                    "локальная модель не включится: положите .gguf в "
                    "backend\\market-brain\\models")
    size = 0.0
    try:
        size = Path(path).stat().st_size / (1024 ** 3)
    except OSError:
        pass
    return _res("файл модели", OK, f"{Path(path).name} ({size:.2f} ГБ)")


def check_model_engine() -> Dict[str, str]:
    """Установлен ли движок модели."""
    import importlib.util
    if importlib.util.find_spec("llama_cpp") is None:
        return _res("движок модели", FAIL, "llama_cpp не установлен",
                    "модель не запустится; колесо лежит в backend\\wheels и "
                    "ставится при первом запуске автоматически")
    return _res("движок модели", OK, "llama_cpp установлен")


def check_model_loads(*, deep: bool = False) -> Dict[str, str]:
    """САМАЯ ВАЖНАЯ проверка: поднимается ли модель на этой машине.

    Args:
        deep: действительно поднять модель. Это десятки секунд и гигабайты
            памяти, поэтому по умолчанию выключено: при массовой раскатке
            обычно достаточно знать, что файл, движок и AVX2 на месте.

    Returns:
        Результат проверки. Без ``deep`` — «похоже, взлетит» по косвенным
        признакам, с ``deep`` — проверено загрузкой.
    """
    if not deep:
        return _res("запуск модели", WARN, "не проверялся",
                    "запустите с --deep, чтобы поднять модель по-настоящему")
    try:
        from iki.hypotheses import runtime
        runtime.reset()
        sender = runtime.in_process_sender()
    except Exception as e:
        return _res("запуск модели", FAIL, f"{type(e).__name__}: {e}",
                    "локальная модель на этой машине не работает")
    if sender is None:
        why = ""
        try:
            from iki.hypotheses import runtime as _rt
            why = _rt.last_error()
        except Exception:
            pass
        hint = ("процессор без AVX2 или не хватило памяти"
                if "c000001d" in why or "illegal" in why.lower()
                else "см. причину выше")
        return _res("запуск модели", FAIL, why or "не поднялась",
                    f"локальная модель работать не будет: {hint}")
    return _res("запуск модели", OK, "модель поднялась и отвечает")


def check_flags() -> Dict[str, str]:
    """Включён ли контур модели флагом."""
    try:
        from iki import config
        on = config.hypotheses_default()
    except Exception as e:
        return _res("флаг IKI_HYPOTHESES", WARN, f"{type(e).__name__}: {e}")
    if not on:
        return _res("флаг IKI_HYPOTHESES", WARN, "выключен",
                    "модель не будет участвовать в разборе, даже если она "
                    "установлена; флаг ставит run_atlas.bat и Atlas.exe")
    return _res("флаг IKI_HYPOTHESES", OK, "включён")


def scan_for_external_ai(root: Path) -> List[str]:
    """Найти в дереве настоящие пути к внешнему ИИ. Возвращает файлы.

    Ищется КОД, а не слово: импорт ``anthropic``, чтение ключа как строкового
    литерала, адрес чужого API. Комментарий «этот путь убран» — не путь, и
    поиск по подстроке, который на нём срабатывает, приучает убирать из кода
    объяснения вместо дыр.

    Args:
        root: корень дерева с исходниками.

    Returns:
        Пути файлов, где путь наружу действительно есть. Пустой список —
        отправлять нечем.
    """
    import ast
    guilty: List[str] = []
    myself = Path(__file__).resolve()
    for p in Path(root).rglob("*.py"):
        if "__pycache__" in p.parts:
            continue
        # Аудитор исключает САМ СЕБЯ: его образцы для поиска — это те же
        # строки, и без исключения он находил бы себя на каждом прогоне и
        # блокировал сборку. Сам он проверяется отдельными тестами
        # (tests/test_no_anthropic_at_all.py), а не собой.
        try:
            if p.resolve() == myself:
                continue
        except OSError:
            pass
        try:
            src = p.read_text(encoding="utf-8")
        except OSError:
            continue
        if "api.anthropic.com" in src:
            guilty.append(str(p))
            continue
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and node.value == "ANTHROPIC_API_KEY":
                guilty.append(str(p))
                break
            if isinstance(node, ast.Import) and any(
                    a.name.split(".")[0] == "anthropic" for a in node.names):
                guilty.append(str(p))
                break
            if isinstance(node, ast.ImportFrom) and (
                    node.module or "").split(".")[0] == "anthropic":
                guilty.append(str(p))
                break
    return sorted(set(guilty))


def check_no_external_ai() -> Dict[str, str]:
    """Нет ли в этой установке пути наружу.

    Проверка обещания, которое клиент читает в каждом отчёте. Дешевле
    убедиться при раскатке, чем объясняться потом.
    """
    try:
        from iki.analyst.factory import external_reasoning_available, get_analyst
        if external_reasoning_available() or get_analyst().name == "anthropic":
            return _res("внешний ИИ", FAIL, "внешний слой доступен",
                        "данные клиента могут уйти наружу — эту сборку "
                        "раздавать нельзя")
    except Exception as e:
        return _res("внешний ИИ", WARN, f"{type(e).__name__}: {e}")
    return _res("внешний ИИ", OK, "отсутствует, отправлять нечем")


# ==========================================================================
# Сборка отчёта
# ==========================================================================
#: проверки, которые ПРЕДСКАЗЫВАЮТ, потянет ли машина модель, — в отличие от
#: «запуска модели», который её действительно поднимает и спрашивает.
_PREDICTIVE = ("память", "AVX2")


def _measured_beats_predicted(checks: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """Измеренное побеждает предсказанное.

    Живой случай: на i3-12100 с 7,8 ГБ отчёт написал «запустится БЕЗ локальной
    модели» — и строкой ниже «модель поднялась и отвечает». Оба утверждения в
    одном отчёте, одно из них ложное, и читатель не знает, какое. Предсказание
    по объёму памяти пережило собственное опровержение, потому что вердикт
    считался по списку отказов, куда оно попало наравне с фактами.

    Правило: если модель ДЕЙСТВИТЕЛЬНО поднялась и ответила, ни одна проверка,
    которая лишь предполагала обратное, не имеет права называться отказом.
    Она понижается до замечания и остаётся в отчёте — запас памяти всё ещё
    стоит знать, — но вердикт больше не выводится из опровергнутой догадки.

    Args:
        checks: результаты всех проверок в исходном виде.

    Returns:
        Тот же список; предсказания, опровергнутые фактом, понижены до WARN.
    """
    launched = next((c for c in checks if c["проверка"] == "запуск модели"), None)
    if launched is None or launched["статус"] != OK:
        return checks
    out: List[Dict[str, str]] = []
    for c in checks:
        if c["проверка"] in _PREDICTIVE and c["статус"] == FAIL:
            c = dict(c, статус=WARN, **{
                "чем грозит": (
                    f"{c.get('чем грозит', '')} — но модель на этой машине "
                    f"поднялась и ответила, то есть запас всё же есть; следите "
                    f"за памятью под нагрузкой").strip(" —")})
        out.append(c)
    return out


def run(*, deep: bool = False, root: Path = None) -> Dict[str, Any]:
    """Прогнать все проверки.

    Args:
        deep: поднимать ли модель по-настоящему.
        root: каталог установки для проверки места.

    Returns:
        Отчёт: список проверок, сводный вердикт и краткий список того, что
        не будет работать.
    """
    base = Path(root) if root else Path(__file__).resolve().parents[1]
    checks = [
        check_platform(), check_python(), check_memory(), check_disk(base),
        check_avx2(),
        check_engine_imports(), check_numpy(), check_typed_contour(),
        check_no_external_ai(), check_flags(),
        check_model_file(), check_model_engine(), check_model_loads(deep=deep),
    ]
    checks = _measured_beats_predicted(checks)
    fails = [c for c in checks if c["статус"] == FAIL]
    blocking = [c for c in fails if c["проверка"] in
                ("разрядность", "Python", "движок", "внешний ИИ")]
    if blocking:
        verdict = "НЕ ЗАПУСТИТСЯ"
    elif fails:
        verdict = "запустится без локальной модели"
    elif any(c["статус"] == WARN for c in checks):
        verdict = "запустится, есть замечания"
    else:
        verdict = "готово полностью"
    return {
        "узел": platform.node(),
        "вердикт": verdict,
        "проверки": checks,
        "не будет работать": [c["чем грозит"] for c in fails if c["чем грозит"]],
    }


def main(argv: List[str] = None) -> int:
    """Точка входа командной строки."""
    args = list(argv if argv is not None else sys.argv[1:])
    report = run(deep="--deep" in args)
    if "--json" in args:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    else:
        print(f"Узел: {report['узел']}")
        print(f"Вердикт: {report['вердикт']}\n")
        for c in report["проверки"]:
            mark = {OK: "  ", WARN: " !", FAIL: "!!"}[c["статус"]]
            print(f"{mark} {c['проверка']:<22} {c['статус']:<9} {c['подробности']}")
            if c["чем грозит"]:
                print(f"     └ {c['чем грозит']}")
        if report["не будет работать"]:
            print("\nЧто не будет работать:")
            for x in report["не будет работать"]:
                print(f"  — {x}")
    return 0 if report["вердикт"] != "НЕ ЗАПУСТИТСЯ" else 1


if __name__ == "__main__":
    raise SystemExit(main())
