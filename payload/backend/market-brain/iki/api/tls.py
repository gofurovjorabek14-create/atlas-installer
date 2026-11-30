# -*- coding: utf-8 -*-
"""Защищённое соединение для трекера — локальный самоподписанный сертификат.

Зачем это понадобилось. Браузеры отдают местоположение только на защищённом
соединении: страница по ``http://192.168.1.50:8000/track`` не получит
координаты ни на одном телефоне. Это правило самих браузеров, и обойти его
нельзя — можно только выполнить.

Обычный путь (получить сертификат от удостоверяющего центра) здесь не
работает: у машины в цеху нет доменного имени и часто нет выхода наружу.
Поэтому сертификат выписывается на месте, для самого себя.

ЧТО ЭТО ЗНАЧИТ ЧЕСТНО. Самоподписанный сертификат защищает канал от
подслушивания в локальной сети, но не доказывает, что сервер — тот самый:
браузер при первом заходе покажет предупреждение, и водителю придётся
согласиться. Это не «поломка» и не «небезопасно» — это цена работы без
внешнего центра сертификации, и говорить об этом надо прямо, а не прятать.

Сертификат кладётся рядом с данными и живёт год. Ключ не покидает машину.
"""

from __future__ import annotations

import os
import shutil
import ssl
import subprocess
from pathlib import Path
from typing import Optional, Tuple

#: сколько живёт выписанный сертификат
_ДНЕЙ = 825


def _каталог() -> Path:
    env = os.environ.get("IKI_DATA_DIR")
    корень = (Path(env) if env
              else Path(__file__).resolve().parent.parent.parent / "data")
    d = корень / "tls"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _openssl() -> str:
    """Путь к openssl. Пусто — если его на машине нет."""
    для_поиска = [shutil.which("openssl")]
    # Git для Windows несёт свой openssl и стоит на большинстве машин,
    # где вообще ведут разработку; для цехового компьютера это не так,
    # поэтому отсутствие openssl — штатная ситуация, а не ошибка.
    для_поиска += [r"C:\Program Files\Git\usr\bin\openssl.exe",
                   r"C:\Program Files\Git\mingw64\bin\openssl.exe",
                   r"C:\Program Files (x86)\Git\usr\bin\openssl.exe"]
    for p in для_поиска:
        if p and Path(p).exists():
            return str(p)
    return ""


def _san(hosts) -> str:
    """Список имён, на которые действует сертификат."""
    строки = []
    for i, h in enumerate(hosts, 1):
        # IP и имя записываются по-разному, иначе браузер сертификат
        # не примет: правило строгое, и ошибиться тут легко
        вид = "IP" if all(c.isdigit() or c == "." for c in h) else "DNS"
        строки.append(f"{вид}.{i} = {h}")
    return "\n".join(строки)


def ensure_cert(hosts: Optional[list] = None) -> Tuple[str, str, str]:
    """Вернуть (файл сертификата, файл ключа, объяснение).

    Пустые пути означают, что защищённое соединение поднять не удалось;
    третьим значением идёт причина человеческими словами.
    """
    d = _каталог()
    крт, ключ = d / "atlas.crt", d / "atlas.key"
    if крт.exists() and ключ.exists():
        return str(крт), str(ключ), ""

    hosts = hosts or local_hosts()
    инструмент = _openssl()
    if not инструмент:
        return "", "", (
            "защищённое соединение не поднято: на машине нет openssl, а без "
            "него выписать сертификат нечем. Поставьте Git для Windows (он "
            "несёт openssl с собой) или OpenSSL — и запустите Атлас снова с "
            "ATLAS_HTTPS=1. Без этого страница трекера будет открываться, но "
            "браузер телефона не отдаст ей координаты")

    конфиг = d / "atlas.cnf"
    конфиг.write_text(
        "[req]\ndistinguished_name=dn\nx509_extensions=v3\nprompt=no\n"
        "[dn]\nCN=Atlas\nO=Atlas\n"
        "[v3]\nsubjectAltName=@san\nbasicConstraints=CA:FALSE\n"
        "keyUsage=digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\n"
        "[san]\n" + _san(hosts) + "\n", encoding="utf-8")
    try:
        from ..подпроцесс import без_окна
        subprocess.run(
            [инструмент, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
             "-keyout", str(ключ), "-out", str(крт),
             "-days", str(_ДНЕЙ), "-config", str(конфиг)],
            capture_output=True, timeout=120, check=True, **без_окна())
    except Exception as e:                                  # noqa: BLE001
        подробность = ""
        if isinstance(e, subprocess.CalledProcessError):
            подробность = (e.stderr or b"").decode("utf-8", "replace")[:200]
        return "", "", (f"защищённое соединение не поднято: openssl не смог "
                        f"выписать сертификат ({type(e).__name__}). "
                        f"{подробность}")
    return str(крт), str(ключ), ""


def local_hosts() -> list:
    """Имена и адреса, по которым к этой машине придут с телефона."""
    import socket
    имена = ["localhost", "127.0.0.1"]
    try:
        имя = socket.gethostname()
        имена.append(имя)
        for сем, _, _, _, адрес in socket.getaddrinfo(имя, None):
            if сем == socket.AF_INET and адрес[0] not in имена:
                имена.append(адрес[0])
    except OSError:
        pass
    return имена


def wrap(sock, certfile: str, keyfile: str):
    """Обернуть слушающий сокет в TLS."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile, keyfile)
    return ctx.wrap_socket(sock, server_side=True)


__all__ = ["ensure_cert", "wrap", "local_hosts"]
