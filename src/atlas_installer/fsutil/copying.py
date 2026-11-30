# <split:package-only>
import shutil
from pathlib import Path

from ..config.rules import МУСОР


# </split:package-only>
def мусор(_, имена):
    return [и for и in имена if и in МУСОР or и.endswith((".pyc", ".pyo"))]


def копировать_дерево(откуда: Path, куда: Path, лишнее=мусор):
    shutil.copytree(откуда, куда, ignore=лишнее, dirs_exist_ok=True)


