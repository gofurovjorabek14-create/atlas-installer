# -*- coding: utf-8 -*-
"""Кластерный риск: то, чего поштучный скоринг не видит принципиально.

Сорок займов сотрудникам одного работодателя выглядят как сорок независимых
решений и являются ОДНИМ. Когда предприятие останавливается, они портятся
вместе. Скоринговая карта оценивает каждого по отдельности и не может этого
увидеть — не потому что плохо обучена, а потому что смотрит на заёмщика, а не
на его окружение.

Модель — логистическая регрессия со случайным эффектом сообщества (shared
frailty):

    logit(PD_i) = x_i·β + u_c(i),   u_c ~ N(0, σ²_u)

Оценивается методом Лапласа: чередуются шаг по β при текущих ``u`` и шаг по
``u`` при текущем β, затем обновляется ``σ²_u``. Полное численное интегрирование
здесь избыточно — при сотнях сообществ приближение Лапласа даёт ту же оценку
σ²_u с точностью, которая много меньше разброса самих данных.

Практический выход — не улучшение AUC на пару пунктов, а ДВЕ ВЕЛИЧИНЫ, которых
нет в поштучной модели:

* **σ²_u** — сколько риска сидит не в заёмщике, а в его кластере;
* **лимит концентрации** — сколько можно выдать в одно сообщество, чтобы
  одновременный дефолт остался в пределах допустимого убытка.

ИНВАРИАНТ: сообщество меньше порога не получает собственного эффекта. Оценка
случайного эффекта по трём заёмщикам — это шум, который выглядит как знание о
кластере и приводит к отказу всем троим.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

#: минимальный размер сообщества для собственного случайного эффекта
MIN_COMMUNITY = 8

#: предел итераций внешнего цикла
MAX_ITERS = 60

#: критерий сходимости по σ². Точнее не нужно: σ² используется для лимита
#: концентрации, где четвёртый знак не меняет ни одного решения, а требование
#: недостижимой точности превращало бы сошедшуюся модель в «несошедшуюся».
TOL = 1e-3

#: стартовая дисперсия случайного эффекта
SIGMA2_START = 0.25

#: доля наблюдений в крупнейшем сообществе, выше которой разбиение
#: признаётся выродившимся (см. groundtruth.overlap.GIANT_SHARE)
GIANT_SHARE = 0.5

#: предел |u|. Сообщество, где ВСЕ заёмщики без дефолта (или все с дефолтом),
#: даёт полную сепарацию: правдоподобие растёт монотонно, и оценка эффекта
#: уходит в бесконечность. Приор её удерживает лишь пока σ² конечна, а σ²
#: сама оценивается из u — получается положительная обратная связь, и модель
#: взрывается. Сообществ без дефолтов на реальном портфеле большинство,
#: поэтому предел здесь обязателен, а не перестраховка.
#: exp(3) ≈ 20: двадцатикратные шансы — уже за пределом правдоподобного.
MAX_U = 3.0

#: предел дисперсии. σ² = 4 соответствует ICC ≈ 0.55: больше половины риска
#: объясняется принадлежностью к кластеру. Выше — не оценка, а расходимость.
MAX_SIGMA2 = 4.0


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))


@dataclass
class FrailtyModel:
    """Оценённая модель: фиксированные веса, эффекты сообществ, σ²_u."""

    beta: List[float] = field(default_factory=list)
    intercept: float = 0.0
    u: Dict[Any, float] = field(default_factory=dict)
    sigma2: float = 0.0
    converged: bool = False
    iters: int = 0
    n_communities: int = 0
    n_small: int = 0
    note: str = ""

    def predict(self, x: Sequence[float], community: Any = None) -> float:
        """PD с учётом эффекта сообщества.

        Заёмщик из сообщества без собственного эффекта (мелкого или нового)
        получает ноль — то есть средний уровень. Это не «безопасно», а честно:
        про его окружение мы ничего не знаем.
        """
        z = self.intercept + sum(self.beta[j] * x[j]
                                 for j in range(min(len(self.beta), len(x))))
        return _sigmoid(z + self.u.get(community, 0.0))

    def community_multiplier(self, community: Any) -> float:
        """Во сколько раз шансы дефолта в сообществе выше среднего."""
        return math.exp(self.u.get(community, 0.0))

    def icc(self) -> float:
        """Доля дисперсии, объяснённая принадлежностью к сообществу.

        Для логистической модели остаточная дисперсия равна π²/3. ICC около
        0.1 означает, что десятая часть риска — свойство окружения, а не
        человека; поштучная модель эту часть не видит вовсе.
        """
        return self.sigma2 / (self.sigma2 + math.pi ** 2 / 3.0)

    def to_dict(self) -> Dict[str, Any]:
        return {"beta": [round(b, 5) for b in self.beta],
                "intercept": round(self.intercept, 5),
                "sigma2": round(self.sigma2, 5), "icc": round(self.icc(), 4),
                "converged": self.converged, "iters": self.iters,
                "n_communities": self.n_communities, "n_small": self.n_small,
                "top_communities": sorted(
                    ({"community": str(k), "u": round(v, 4),
                      "multiplier": round(math.exp(v), 3)}
                     for k, v in self.u.items()),
                    key=lambda d: -d["u"])[:10],
                "note": self.note}


def fit_frailty(X: Sequence[Sequence[float]], y: Sequence[int],
                communities: Sequence[Any], *, min_community: int = MIN_COMMUNITY,
                max_iters: int = MAX_ITERS, lr: float = 0.3,
                l2: float = 0.05) -> FrailtyModel:
    """Оценить модель со случайным эффектом сообщества.

    Несходимость возвращается флагом, а не проглатывается: модель, у которой
    σ²_u скачет между итерациями, не даёт лимита концентрации, и выдавать её
    оценку за результат нельзя.
    """
    n = len(y)
    m = FrailtyModel()
    if n < min_community * 3 or sum(y) < 5 or sum(y) == n:
        m.note = "наблюдений или дефолтов не хватает — эффект не оценивается"
        return m

    groups: Dict[Any, List[int]] = {}
    for i, c in enumerate(communities):
        groups.setdefault(c, []).append(i)
    big = {c: idx for c, idx in groups.items() if len(idx) >= min_community}
    m.n_communities = len(big)
    m.n_small = len(groups) - len(big)

    # Вырожденное разбиение: одно сообщество покрывает половину наблюдений.
    # Внутри него кластерный эффект усредняется, σ² выходит около нуля, и
    # модель отвечает «кластерного риска нет» вместо «разделить не удалось».
    # Это разные утверждения, и второе обязано быть видно.
    if big:
        giant = max(len(idx) for idx in big.values()) / max(1, n)
        if giant >= GIANT_SHARE:
            m.note = ("разбиение выродилось: крупнейшее сообщество — %.0f%% "
                      "наблюдений; кластерный эффект по нему не оценивается, "
                      "группируйте по работодателю или адресу напрямую"
                      % (100 * giant))
            m.n_communities = 0
            return m
    if not big:
        m.note = ("ни одно сообщество не достигло %d участников — кластерный "
                  "эффект не оценивается" % min_community)
        return m

    k = len(X[0]) if X else 0
    beta = [0.0] * k
    b0 = 0.0
    u: Dict[Any, float] = {c: 0.0 for c in big}
    sigma2 = SIGMA2_START
    prev_sigma2 = None

    for it in range(1, max_iters + 1):
        m.iters = it
        # --- шаг по β при текущих u ---------------------------------------
        for _ in range(30):
            gw = [0.0] * k
            gb = 0.0
            for i in range(n):
                z = b0 + sum(beta[j] * X[i][j] for j in range(k)) \
                    + u.get(communities[i], 0.0)
                e = _sigmoid(z) - y[i]
                for j in range(k):
                    gw[j] += e * X[i][j]
                gb += e
            for j in range(k):
                beta[j] -= lr * (gw[j] / n + l2 * beta[j])
            b0 -= lr * gb / n

        # --- шаг по u при текущем β (штраф от приора N(0, σ²)) ------------
        for c, idx in big.items():
            for _ in range(20):
                g = u[c] / max(sigma2, 1e-3)     # знаменатель ограничен снизу:
                for i in idx:                     # иначе штраф исчезает вместе
                    z = b0 + sum(beta[j] * X[i][j]  # с ростом σ², и u уходит
                                 for j in range(k)) + u[c]
                    g += _sigmoid(z) - y[i]
                u[c] -= lr * g / max(1, len(idx))
                u[c] = max(-MAX_U, min(MAX_U, u[c]))   # защита от сепарации

        # --- центрирование: u отражает ОТКЛОНЕНИЯ, а не общий уровень -----
        # Без него свободный член и средний эффект неотличимы: модель может
        # сдвинуть весь уровень риска в u, и σ² измерит не разброс между
        # сообществами, а базовую вероятность дефолта. На данных без всякого
        # кластерного эффекта это давало σ² у потолка и «обнаружение» кластеров,
        # которых нет.
        mean_u = statistics.fmean(u.values()) if u else 0.0
        for c in u:
            u[c] -= mean_u
        b0 += mean_u

        # --- обновление σ² с поправкой на биномиальный шум ----------------
        # Разброс оценённых эффектов складывается из настоящего кластерного
        # эффекта И из случайных колебаний доли дефолтов внутри маленьких
        # сообществ. В сообществе из двадцати человек при базовой доле 0.24
        # одно только биномиальное дрожание даёт разброс порядка 0.5 в
        # логит-шкале — то есть σ² ≈ 0.27 на данных, где никакого кластерного
        # эффекта нет вовсе. Без вычета этого вклада модель «находит» кластеры
        # в чистом шуме и отказывает целой махалле из-за случайности.
        # Вычитается средняя обратная информация Фишера сообщества — оценка
        # того, какая часть разброса объясняется малостью выборок.
        vals = list(u.values())
        noise = 0.0
        for c, idx in big.items():
            info = 0.0
            for i in idx:
                z = b0 + sum(beta[j] * X[i][j] for j in range(k)) + u[c]
                p = _sigmoid(z)
                info += p * (1.0 - p)
            noise += 1.0 / max(info, 1e-6)
        noise /= max(1, len(big))
        raw = statistics.fmean(v * v for v in vals)
        sigma2 = max(1e-6, min(MAX_SIGMA2, raw - noise))
        if prev_sigma2 is not None and abs(sigma2 - prev_sigma2) < TOL:
            m.converged = True
            break
        prev_sigma2 = sigma2

    m.beta, m.intercept, m.u, m.sigma2 = beta, b0, u, sigma2
    m.note = ("кластерный эффект оценён по %d сообществам; %d мелких оставлены "
              "без собственного эффекта" % (m.n_communities, m.n_small))
    if not m.converged:
        m.note += "; ВНИМАНИЕ: σ² не сошлась — лимит концентрации не выводить"
    at_limit = sum(1 for v in u.values() if abs(abs(v) - MAX_U) < 1e-6)
    if at_limit:
        m.note += ("; %d сообществ упёрлись в предел эффекта (полная сепарация "
                   "— в них не наблюдалось обоих исходов)" % at_limit)
    if sigma2 >= MAX_SIGMA2 - 1e-9:
        m.converged = False
        m.note += ("; σ² упёрлась в потолок %.1f — оценка расходится, "
                   "кластерный эффект не выводить" % MAX_SIGMA2)
    return m


@dataclass(frozen=True)
class ConcentrationLimit:
    """Сколько можно выдать в одно сообщество."""

    community: Any
    size: int
    current_exposure: float
    joint_default_pd: float
    limit: float
    breach: bool
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"community": str(self.community), "size": self.size,
                "current_exposure": round(self.current_exposure, 2),
                "joint_default_pd": round(self.joint_default_pd, 5),
                "limit": round(self.limit, 2), "breach": self.breach,
                "note": self.note}


def concentration_limits(model: FrailtyModel,
                         exposure_by_community: Dict[Any, float],
                         sizes: Dict[Any, int], *, capital: float,
                         max_loss_share: float = 0.05, lgd: float = 0.9
                         ) -> List[ConcentrationLimit]:
    """Лимит на сообщество из допустимого убытка при СОВМЕСТНОМ дефолте.

    Считается не средний убыток, а убыток в неблагоприятном сценарии: когда
    сработал сам кластерный эффект. Поштучная модель даёт лимит по среднему PD
    и оказывается несостоятельной ровно в тот момент, ради которого лимит
    вводился.
    """
    out: List[ConcentrationLimit] = []
    if capital <= 0:
        return out
    budget = capital * max_loss_share
    for c, exp in sorted(exposure_by_community.items(), key=lambda kv: -kv[1]):
        size = sizes.get(c, 0)
        if size < MIN_COMMUNITY:
            continue
        # вероятность неблагоприятного состояния кластера: доля хвоста N(0,σ²)
        # выше текущего эффекта, переведённая в шансы
        u = model.u.get(c, 0.0)
        stress_u = u + 2.0 * math.sqrt(max(model.sigma2, 1e-9))
        joint = _sigmoid(model.intercept + stress_u)
        limit = budget / max(joint * lgd, 1e-9)
        out.append(ConcentrationLimit(
            c, size, exp, joint, limit, exp > limit,
            "лимит из допустимого убытка %.0f при совместном дефолте"
            % budget))
    return out


def build_community_map(loans: Iterable[Any], graph: Any = None, *,
                        group_by: str = "graph") -> Dict[str, Any]:
    """Сопоставить договоры сообществам заёмщиков.

    ``group_by='graph'`` — сообщества из графа связей. ``'employer'`` или
    ``'address'`` — прямая группировка по полю договора. Прямая группировка
    часто честнее: работодатель И ЕСТЬ естественный кластер, а детекция
    сообществ на связном социальном графе схлопывается в гигантскую компоненту
    и теряет ровно тот сигнал, ради которого затевалась.

    Договор заёмщика, которого нет в графе, получает собственное сообщество:
    отсутствие связей — это отсутствие кластерного риска, а не принадлежность
    к общему «прочему» кластеру, где он смешался бы с чужими эффектами.
    """
    out: Dict[str, Any] = {}
    if group_by in ("employer", "address"):
        field_name = "employer_key" if group_by == "employer" else "address_key"
        for l in loans:
            key = getattr(l, field_name, "") or ""
            lid = getattr(l, "loan_id", "")
            out[lid] = ("%s:%s" % (group_by, key)) if key else "solo:%s" % lid
        return out
    labels = graph.communities() if hasattr(graph, "communities") else {}
    for l in loans:
        ck = getattr(l, "client_key", "") or ""
        out[getattr(l, "loan_id", "")] = labels.get(ck, "solo:%s" % ck)
    return out


__all__ = ["FrailtyModel", "fit_frailty", "ConcentrationLimit",
           "concentration_limits", "build_community_map", "MIN_COMMUNITY",
           "GIANT_SHARE"]
