# <split:package-only>
import os
import shutil
import sys
from pathlib import Path

from ..config.rules import (
    ДЕРЕВО, УСТАНОВЛЕННАЯ, ЦЕЛЬ, ИСКЛЮЧИТЬ_ПАКЕТЫ, ИСКЛЮЧИТЬ_ВЕБ,
    ФАЙЛЫ_КОРНЯ_ДВИЖКА, ФАЙЛЫ_КОРНЯ_ПРОДУКТА, БАНК_СЦЕНАРИИ, МУСОР,
    ТЕСТ_ВЫРЕЗАННОГО,
)
from ..fsutil.copying import мусор, копировать_дерево


# </split:package-only>
def main():
    if ЦЕЛЬ.exists():
        print("Папка сборки уже есть — удалите её вручную (в Корзину):", ЦЕЛЬ)
        sys.exit(1)
    ЦЕЛЬ.mkdir(parents=True)
    движок_из = ДЕРЕВО / "backend" / "market-brain"
    движок = ЦЕЛЬ / "backend" / "market-brain"
    движок.mkdir(parents=True)

    for ф in ФАЙЛЫ_КОРНЯ_ПРОДУКТА:
        shutil.copy2(ДЕРЕВО / ф, ЦЕЛЬ / ф)
    (ЦЕЛЬ / "bank.profile").write_text(
        "Банковская версия Атласа (поставка разработчикам, 28.11.2026).\n", encoding="utf-8")

    # Соседи движка: ядро-хаб iki_core (его проверяет envcheck), компонент цикла,
    # локальные колёса для пересборки окружения без сети.
    for имя in ("iki_core", "atlas-cycle-component", "wheels"):
        копировать_дерево(ДЕРЕВО / "backend" / имя, ЦЕЛЬ / "backend" / имя)
    shutil.copy2(ДЕРЕВО / "backend" / "pyproject.toml", ЦЕЛЬ / "backend" / "pyproject.toml")

    for ф in ФАЙЛЫ_КОРНЯ_ДВИЖКА:
        shutil.copy2(движок_из / ф, движок / ф)
    for пакет in ("atlas", "atlas_core", "atlas_trade"):
        копировать_дерево(движок_из / пакет, движок / пакет)

    def лишнее_iki(папка, имена):
        выкинуть = мусор(папка, имена)
        п = Path(папка)
        if п == движок_из / "iki":
            выкинуть += [и for и in имена if и in ИСКЛЮЧИТЬ_ПАКЕТЫ]
        if п == движок_из / "iki" / "api" / "web":
            выкинуть += [и for и in имена if и in ИСКЛЮЧИТЬ_ВЕБ]
        return выкинуть
    копировать_дерево(движок_из / "iki", движок / "iki", лишнее_iki)

    # Тесты — без касающихся вырезанного.
    тесты_из, тесты = движок_из / "tests", движок / "tests"
    ушло = []
    for корень, папки, файлы in os.walk(тесты_из):
        папки[:] = [п for п in папки if п not in МУСОР]
        отн = Path(корень).relative_to(тесты_из)
        for ф in файлы:
            if ф.endswith((".pyc", ".pyo")):
                continue
            src = Path(корень) / ф
            if ф.endswith(".py"):
                текст = src.read_text(encoding="utf-8", errors="replace")
                # Банковские сценарии из ретро_проверка/показ едут — строки о них не в счёт.
                текст = "\n".join(с for с in текст.splitlines()
                                  if not any(б in с for б in БАНК_СЦЕНАРИИ))
                if ТЕСТ_ВЫРЕЗАННОГО.search(текст):
                    ушло.append(str(отн / ф))
                    continue
            (тесты / отн).mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, тесты / отн / ф)

    # Данные: только условный банк и каталоги продукта.
    данные_из, данные = движок_из / "data", движок / "data"
    (данные / "банк").mkdir(parents=True)
    for ф in ("банк.sqlite", "расчёт.json"):
        shutil.copy2(данные_из / "банк" / ф, данные / "банк" / ф)
    (данные / "банк_как_настоящий").mkdir()
    for ф in ("абс.sqlite", "сопоставление.json"):
        shutil.copy2(данные_из / "банк_как_настоящий" / ф, данные / "банк_как_настоящий" / ф)
    for каталог in ("atlas_domains_catalog", "market_world_rules"):
        копировать_дерево(данные_из / каталог, данные / каталог)

    показ = движок / "ретро_проверка" / "показ"
    показ.mkdir(parents=True)
    for ф in БАНК_СЦЕНАРИИ:
        shutil.copy2(движок_из / "ретро_проверка" / "показ" / ф, показ / ф)

    # Модель — из установленной копии (в дереве её нет).
    (движок / "models").mkdir()
    for м in (УСТАНОВЛЕННАЯ / "backend" / "market-brain" / "models").glob("*.gguf"):
        shutil.copy2(м, движок / "models" / м.name)

    # Встроенный Python. Без editable-ссылок: они держат абсолютный путь этого ПК;
    # пакеты находятся через относительные строки python312._pth.
    def лишнее_venv(папка, имена):
        выкинуть = мусор(папка, имена)
        if Path(папка) == УСТАНОВЛЕННАЯ / ".venv":
            выкинуть += [и for и in имена if и in ("Scripts-прежний", "pyvenv.cfg")]
        выкинуть += [и for и in имена if и.startswith("__editable__")
                     or (и.endswith(".egg-link"))]
        return выкинуть
    копировать_дерево(УСТАНОВЛЕННАЯ / ".venv", ЦЕЛЬ / ".venv", лишнее_venv)

    print("Тестов убрано (касаются вырезанного):", len(ушло))
    (ЦЕЛЬ.parent / "убранные_тесты.txt").write_text("\n".join(ушло), encoding="utf-8")
    print("Готово:", ЦЕЛЬ)


if __name__ == "__main__":
    main()
