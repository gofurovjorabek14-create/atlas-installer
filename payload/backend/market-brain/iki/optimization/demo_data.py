# -*- coding: utf-8 -*-
"""Синтетическая площадка для проверки и показа: девять разнородных файлов без пояснений.

Всё выдумано (депо вокруг Ташкента, три грузовика, станок, датчики) и собрано так, чтобы
у каждого шага приёма был известный ответ: сколько треков, где выбросы, какое депо
задерживает машины, какое звено дорог узкое. Настоящих данных здесь нет.

    fleet.csv     телеметрия без заголовка: объект, время Unix, две координаты
    registry.db   SQLite: реестр депо с координатами
    roads.csv     звенья дорог: откуда; куда; км; пропускная
    orders.csv    заявки: откуда; куда; тонн
    sensors.csv   датчики раз в секунду: давление, расход, температура
    machine.nc    программа станка (G-код) без меток времени
    gps.nmea      трек приёмника в NMEA 0183 (одна фраза испорчена)
    plc.bin       двоичные записи контроллера по 14 байт
    events.log    журнал событий станков «ключ=значение»
"""

from __future__ import annotations

import datetime as dt
import math
import sqlite3
import struct
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np

T0 = 1794300000                                           # 10.11.2026
DEPOTS: Dict[str, Tuple[float, float, str]] = {
    "D1": (41.3111, 69.2797, "Склад Чиланзар"), "D2": (41.3385, 69.3346, "Терминал Север"),
    "D3": (41.2646, 69.2163, "База Сергели"), "D4": (41.3562, 69.2260, "Цех Алмазар"),
    "D5": (41.2995, 69.3601, "Порт Восток")}
ROADS = [("D1", "D2", 40), ("D1", "D3", 30), ("D1", "D4", 25), ("D2", "D5", 35), ("D2", "D4", 20),
         ("D3", "D4", 15), ("D1", "D5", 10)]
ORDERS = [("D3", "D5", 20), ("D4", "D5", 20), ("D3", "D2", 10)]
ROUTES = {"TRK-1": ["D1", "D2", "D5", "D2", "D1"], "TRK-2": ["D3", "D1", "D4", "D3"],
          "TRK-3": ["D4", "D2", "D4", "D1"]}
SLOW_DEPOT, DWELL, DWELL_SLOW = "D2", 360.0, 1200.0


def km(a: str, b: str) -> float:
    (la1, lo1, _), (la2, lo2, _) = DEPOTS[a], DEPOTS[b]
    x = math.radians(lo2 - lo1) * math.cos(math.radians((la1 + la2) / 2))
    return 6371.0 * math.hypot(x, math.radians(la2 - la1))


def _nmea(body: str) -> str:
    x = 0
    for ch in body:
        x ^= ord(ch)
    return f"${body}*{x:02X}"


def _dm(v: float, width: int) -> str:
    d = int(abs(v))
    return f"{d:0{width}d}{(abs(v) - d) * 60:07.4f}"


def make_demo(folder: Any, seed: int = 0) -> Dict[str, Any]:
    """Записать площадку в ``folder``. Возвращает то, что должно получиться при разборе."""
    rng = np.random.default_rng(seed)
    p = Path(folder)
    p.mkdir(parents=True, exist_ok=True)

    con = sqlite3.connect(p / "registry.db")
    con.execute("CREATE TABLE депо (код TEXT, название TEXT, широта REAL, долгота REAL)")
    con.executemany("INSERT INTO депо VALUES (?,?,?,?)", [(k, v[2], v[0], v[1]) for k, v in DEPOTS.items()])
    con.commit()
    con.close()

    rows = ["откуда;куда;км;пропускная"]
    for a, b, cap in ROADS:
        rows += [f"{a};{b};{km(a, b):.1f};{cap}", f"{b};{a};{km(a, b):.1f};{cap}"]
    (p / "roads.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    (p / "orders.csv").write_text("откуда;куда;тонн\n" + "\n".join(f"{a};{b};{q}" for a, b, q in ORDERS) + "\n",
                                  encoding="utf-8")

    fleet: List[Tuple[float, str, float, float]] = []
    outliers = {"TRK-1": 120, "TRK-2": 50}
    for name, route in ROUTES.items():
        pts: List[Tuple[float, float]] = []
        for i, d in enumerate(route):
            la, lo, _ = DEPOTS[d]
            pts += [(la, lo)] * int((DWELL_SLOW if d == SLOW_DEPOT else DWELL) / 10)
            if i + 1 < len(route):
                la2, lo2, _ = DEPOTS[route[i + 1]]
                k = max(2, int(km(d, route[i + 1]) * 1000 / 12.0 / 10))
                pts += [(la + (la2 - la) * j / k, lo + (lo2 - lo) * j / k) for j in range(1, k)]
        for i, (la, lo) in enumerate(pts):
            la += rng.normal(0, 4.0) / 111_320.0
            lo += rng.normal(0, 4.0) / (111_320.0 * math.cos(math.radians(la)))
            if outliers.get(name) == i:
                la += 0.05
            fleet.append((T0 + 10.0 * i, name, la, lo))
    fleet.sort()
    (p / "fleet.csv").write_text("\n".join(f"{n},{int(t)},{la:.6f},{lo:.6f}" for t, n, la, lo in fleet) + "\n",
                                 encoding="utf-8")

    x = np.array([4.0, 0.0])
    temp, lines = 21.0, ["время,давление,расход,температура"]
    th, rho = 0.12, 0.985                                  # поворот со сжатием: устойчивый колебательный контур
    A = rho * np.array([[math.cos(th), math.sin(th)], [-math.sin(th), math.cos(th)]])
    for i in range(900):
        x = A @ x + rng.normal(0, 0.08, 2)
        temp += 0.1 * (0.5 * x[0] - (temp - 21.0)) + rng.normal(0, 0.02)
        stamp = dt.datetime.fromtimestamp(T0 + i, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        lines.append(f"{stamp},{100 + x[0]:.3f},{-7 + 0.4 * x[1]:.3f},{temp:.3f}")
    (p / "sensors.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")

    prog = ["(деталь 17, шесть проходов)", "G21", "G90", "M3 S1200"]
    for _ in range(6):
        prog += ["G0 X0 Y0 Z5", "G1 Z-1 F100", "G1 X50 Y0 F300", "G1 X50 Y30", "G4 P45 (ждёт охлаждения)",
                 "G1 X0 Y30", "G1 X0 Y0", "G0 Z5"]
    (p / "machine.nc").write_text("\n".join(prog + ["M5", "M30"]) + "\n", encoding="utf-8")

    la, lo = DEPOTS["D1"][0], DEPOTS["D1"][1]
    out = []
    for i in range(120):
        hms = f"{8 + (5 * i) // 3600:02d}{((5 * i) // 60) % 60:02d}{(5 * i) % 60:02d}.00"
        a, o = la + 0.0003 * i, lo + 0.0002 * i
        pos = f"{_dm(a, 2)},N,{_dm(o, 3)},E"
        out.append(_nmea(f"GPRMC,{hms},A,{pos},19.4,33.0,101126,,,A"))
        out.append(_nmea(f"GPGGA,{hms},{pos},1,09,0.9,{455 + 0.1 * i:.1f},M,,M,,"))
    out[41] = out[41][:-2] + "00"                         # испорченная контрольная сумма
    (p / "gps.nmea").write_text("\n".join(out) + "\n", encoding="ascii")

    with open(p / "plc.bin", "wb") as f:
        for i in range(1000):
            f.write(struct.pack("<Iffh", T0 + 2 * i, 0.5 + 0.1 * math.sin(i / 15) + rng.normal(0, 0.02),
                                12.0 + rng.normal(0, 0.4), int(215 + 0.02 * i + rng.normal(0, 1.5))))

    ev, part = [], 1000
    for m, wait in (("M1", 60), ("M2", 900), ("M3", 90)):
        t = T0
        for _ in range(14):
            for state, dur in (("SETUP", 120), ("RUN", 600), ("WAIT_MATERIAL", wait), ("IDLE", 45)):
                part += state == "RUN"
                stamp = dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
                ev.append((t, f"{stamp} machine={m} state={state} part=P-{part}"))
                t += int(dur * rng.uniform(0.8, 1.2))
    (p / "events.log").write_text("\n".join(l for _, l in sorted(ev)) + "\n", encoding="utf-8")

    return {"files": 9, "tracks": 4, "fleet_outliers": 2, "slow_depot": SLOW_DEPOT, "tight_arc": ("D1", "D5"),
            "orders_total": sum(q for _, _, q in ORDERS), "gcode_bottleneck": "G4", "plc_record": 14}
