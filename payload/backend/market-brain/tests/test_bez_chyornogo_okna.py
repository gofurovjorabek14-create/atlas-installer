# -*- coding: utf-8 -*-
"""Ни одна дочерняя программа не рисует чёрное окно.

Атлас — оконное приложение без консоли; консольная программа, запущенная из
него без CREATE_NO_WINDOW, мигает чёрным прямоугольником. Владелец видел
«терминал сам включается и выключается». Сторож текстовый: у каждого
`subprocess.run(`/`Popen(` в рабочем коде рядом стоит `без_окна()`.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_КОРЕНЬ = Path(__file__).resolve().parent.parent
#: Скрипты сборки и запуска с консоли — не платформа, у них окно есть по праву.
_ВНЕ = {"start_pc.py", "run_demo.py"}


def _вызовы(текст: str):
    for m in re.finditer(r"subprocess\.(?:run|Popen|check_output|call)\(", текст):
        нач = m.start()
        # Ищем закрывающую скобку вызова с учётом вложенности.
        глубина, i = 0, m.end() - 1
        while i < len(текст):
            if текст[i] == "(":
                глубина += 1
            elif текст[i] == ")":
                глубина -= 1
                if глубина == 0:
                    break
            i += 1
        yield текст[нач:i + 1]


def test_kazhdyy_vyzov_podprocessa_bez_okna():
    нарушители = []
    for файл in list((_КОРЕНЬ / "iki").rglob("*.py")) + list((_КОРЕНЬ / "atlas_core").rglob("*.py")):
        if файл.name in _ВНЕ or файл.name == "подпроцесс.py":
            continue
        текст = файл.read_text(encoding="utf-8", errors="replace")
        for вызов in _вызовы(текст):
            if "без_окна()" not in вызов and "_без_окна()" not in вызов:
                нарушители.append(f"{файл.relative_to(_КОРЕНЬ)}: {вызов[:80]}")
    assert not нарушители, "\n".join(нарушители)


def test_bez_okna_dayot_flag_na_windows():
    import os
    from iki.подпроцесс import без_окна
    н = без_окна()
    if os.name == "nt":
        assert н["creationflags"] == 0x08000000 and "startupinfo" in н
    else:
        assert н == {}


def test_storozh_lovit_vyzov_bez_pomoshchnika():
    """Сторож проверен на случае с известным ответом."""
    плохой = 'subprocess.run(["tasklist"], capture_output=True)'
    хороший = 'subprocess.run(["tasklist"], capture_output=True, **без_окна())'
    assert [в for в in _вызовы(плохой) if "без_окна()" not in в]
    assert not [в for в in _вызовы(хороший) if "без_окна()" not in в]
