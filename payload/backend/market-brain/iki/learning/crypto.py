# -*- coding: utf-8 -*-
"""Шифрование знания, уходящего с машины клиента в центральное ядро.

Что защищается. По каналу федерации идёт НЕ сырьё клиента, а извлечённое
знание — но и оно ценность: по нему видно, чем занимается организация и что
она поняла про свой рынок. Канал обязан быть закрыт.

==========================================================================
ПОЧЕМУ 256 БИТ, А НЕ «ПОБОЛЬШЕ»
==========================================================================

Число комбинаций не назначают — оно вытекает из длины ключа. Ключ 256 бит даёт
2**256 ≈ 1,2·10**77 вариантов: примерно столько атомов в наблюдаемой Вселенной.
Перебор упирается не в скорость машин, а в физику — на одно только
пересчитывание такого числа состояний уйдёт больше энергии, чем звезда излучает
за всю жизнь. Увеличивать бессмысленно: ключ длиной в терабайт не станет
безопаснее, он станет неработоспособным.

Для сравнения, чтобы было видно масштаб ошибки: триллион комбинаций — это
2**40. Обычная видеокарта перебирает порядка 10**10 вариантов в секунду, то есть
такой «замок» открывается примерно за минуту. Между 2**40 и 2**256 нет «чуть
надёжнее» — там пропасть.

Квантовый перебор (алгоритм Гровера) срезает стойкость вдвое: 256 бит
превращаются в эффективные 128. Это по-прежнему за пределом возможного — и это
ровно та причина, по которой здесь взято 256, а не 128.

==========================================================================
ЧТО ЛОМАЕТ ШИФРЫ НА САМОМ ДЕЛЕ
==========================================================================

Не перебор. Крадут ключ, выдают себя за центр, подсовывают старое сообщение
заново. Поэтому здесь, кроме шифра:

* **подлинность** — сообщение с испорченным хотя бы одним битом отвергается
  ЦЕЛИКОМ и не расшифровывается вовсе (сначала проверка, потом расшифровка);
* **защита от повтора** — у каждого сообщения свой номер и метка времени;
  повтор принятого номера отвергается, старьё отвергается;
* **каждому сообщению — свой поток** — одноразовое число (nonce) не повторяется,
  поэтому два одинаковых сообщения выглядят по-разному.

==========================================================================
ЧЕСТНАЯ ГРАНИЦА
==========================================================================

Здесь собрана схема «зашифруй, потом подпиши» на примитивах стандартной
библиотеки: вывод ключа — scrypt, поток — HMAC-SHA256 в режиме счётчика,
подпись — HMAC-SHA256. Все три примитива стандартные и проверенные, но САМА
СБОРКА написана здесь и внешнего аудита не проходила.

Поэтому она не заменяет TLS, а дополняет его: адрес ядра должен быть ``https``,
и тогда транспорт закрывает признанная реализация, а этот слой защищает
содержимое отдельно — на случай, если TLS где-то оканчивается раньше, чем
данные доходят до места (обратный прокси, журнал, промежуточное хранилище).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

#: длина ключа. См. рассуждение в шапке модуля — это потолок осмысленного,
#: а не компромисс.
KEY_BITS = 256
KEY_BYTES = KEY_BITS // 8

#: параметры вывода ключа из пароля. scrypt выбран из-за требования к ПАМЯТИ:
#: он одинаково неудобен и процессору, и специализированному железу, поэтому
#: перебор слабого пароля не ускоряется покупкой видеокарт.
SCRYPT_N = 1 << 14      # 16384
SCRYPT_R = 8
SCRYPT_P = 1

#: одноразовое число на сообщение. 16 байт — вероятность повтора пренебрежима
#: даже без счётчика, а счётчик тут есть отдельно.
NONCE_BYTES = 16

#: за сколько секунд сообщение протухает. Защита от повтора спустя время:
#: перехваченный пакет нельзя будет «доиграть» через сутки.
MAX_AGE_SECONDS = 24 * 3600

#: алфавит четверичной записи. Два бита на знак.
QUATERNARY = "0123"

_VERSION = "iki-fed-1"


class SealError(Exception):
    """Сообщение не прошло проверку подлинности или устарело.

    Один тип на все случаи намеренно: подробность «подпись не сошлась» против
    «номер уже видели» — подсказка тому, кто подбирает. Внутрь пишется причина,
    наружу отдаётся факт отказа.
    """


# ------------------------------------------------------------- четверичный код
def to_quaternary(data: bytes) -> str:
    """Байты → строка из знаков 0–3, по четыре знака на байт.

    Это ЗАПИСЬ, а не защита. Перевод в другой алфавит не скрывает ничего:
    алфавит известен всякому, кто открыл исходники. Стойкость даёт шифр выше,
    и только он. Здесь — форма провода, выбранная владельцем продукта.

    Цена формы: четыре знака на байт, то есть пакет вчетверо длиннее
    двоичного. Для знания федерации это несущественно (пакеты малы), для
    сырых данных было бы существенно — но сырьё по этому каналу и не ходит.
    """
    out = []
    for byte in data:
        out.append(QUATERNARY[(byte >> 6) & 3])
        out.append(QUATERNARY[(byte >> 4) & 3])
        out.append(QUATERNARY[(byte >> 2) & 3])
        out.append(QUATERNARY[byte & 3])
    return "".join(out)


def from_quaternary(text: str) -> bytes:
    """Строка из знаков 0–3 → байты. Любой посторонний знак — отказ."""
    s = "".join(str(text or "").split())
    if len(s) % 4:
        raise SealError("четверичная запись повреждена: длина не кратна четырём")
    out = bytearray()
    for i in range(0, len(s), 4):
        byte = 0
        for ch in s[i:i + 4]:
            digit = QUATERNARY.find(ch)
            if digit < 0:
                raise SealError("четверичная запись повреждена: посторонний знак")
            byte = (byte << 2) | digit
        out.append(byte)
    return bytes(out)


# ------------------------------------------------------------------ ключи
def new_secret() -> str:
    """Новый общий секрет — 256 бит настоящей случайности.

    Берётся из ``secrets``, а не из ``random``: обычный генератор псевдослучаен
    и предсказуем по нескольким выданным значениям.
    """
    return to_quaternary(secrets.token_bytes(KEY_BYTES))


def derive_keys(secret: str, salt: bytes) -> Tuple[bytes, bytes]:
    """Общий секрет + соль → два независимых ключа: шифрования и подписи.

    Ключи РАЗНЫЕ намеренно. Один и тот же ключ на шифрование и на подпись —
    классическая ошибка: взаимодействие двух схем на общем ключе даёт атаки,
    которых нет ни у одной из них по отдельности.

    Соль привязывает ключи к конкретной установке: одинаковый пароль у двух
    клиентов не даёт одинаковых ключей.
    """
    material = hashlib.scrypt(str(secret).encode("utf-8"), salt=salt,
                              n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P,
                              dklen=2 * KEY_BYTES)
    return material[:KEY_BYTES], material[KEY_BYTES:]


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    """Поток шифрования: HMAC-SHA256 в режиме счётчика.

    Счётчик обязателен: без него блоки повторялись бы, и одинаковые куски
    открытого текста давали бы одинаковые куски шифротекста.
    """
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hmac.new(key, nonce + counter.to_bytes(8, "big"),
                         hashlib.sha256).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def _xor(data: bytes, stream: bytes) -> bytes:
    return bytes(a ^ b for a, b in zip(data, stream))


# ----------------------------------------------------------------- пакет
@dataclass
class Sealed:
    """Запечатанное сообщение. Всё, кроме содержимого, открыто и проверяемо."""

    version: str
    sender: str
    counter: int
    issued_at: float
    salt: str            # четверичная запись
    nonce: str           # четверичная запись
    payload: str         # четверичная запись шифротекста
    tag: str             # четверичная запись подписи

    def to_dict(self) -> Dict[str, Any]:
        return {"version": self.version, "sender": self.sender,
                "counter": self.counter, "issued_at": self.issued_at,
                "salt": self.salt, "nonce": self.nonce,
                "payload": self.payload, "tag": self.tag}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Sealed":
        try:
            return cls(version=str(d["version"]), sender=str(d["sender"]),
                       counter=int(d["counter"]), issued_at=float(d["issued_at"]),
                       salt=str(d["salt"]), nonce=str(d["nonce"]),
                       payload=str(d["payload"]), tag=str(d["tag"]))
        except (KeyError, TypeError, ValueError):
            raise SealError("пакет повреждён: нет обязательных полей")


def _header(version: str, sender: str, counter: int, issued_at: float,
            salt: bytes, nonce: bytes) -> bytes:
    """То, что подписывается вместе с шифротекстом.

    Заголовок входит в подпись целиком. Иначе отправителя, номер или время
    можно было бы подменить, не тронув содержимого, — и защита от повтора
    обходилась бы правкой одного числа.
    """
    return b"|".join([version.encode("utf-8"), sender.encode("utf-8"),
                      str(int(counter)).encode("ascii"),
                      repr(float(issued_at)).encode("ascii"), salt, nonce])


def seal(data: Any, secret: str, *, sender: str, counter: int,
         clock=time.time) -> Sealed:
    """Зашифровать и подписать. Сначала шифруем, потом подписываем шифротекст.

    Порядок именно такой. При обратном («подписать открытый текст, потом
    зашифровать») получателю пришлось бы расшифровать чужое сообщение прежде,
    чем он узнает, что оно поддельное, — то есть работать с данными атакующего.
    """
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(NONCE_BYTES)
    k_enc, k_mac = derive_keys(secret, salt)
    issued_at = float(clock())
    plain = json.dumps(data, ensure_ascii=False, separators=(",", ":")
                       ).encode("utf-8")
    cipher = _xor(plain, _keystream(k_enc, nonce, len(plain)))
    head = _header(_VERSION, sender, counter, issued_at, salt, nonce)
    tag = hmac.new(k_mac, head + cipher, hashlib.sha256).digest()
    return Sealed(version=_VERSION, sender=sender, counter=int(counter),
                  issued_at=issued_at,
                  salt=to_quaternary(salt), nonce=to_quaternary(nonce),
                  payload=to_quaternary(cipher), tag=to_quaternary(tag))


def unseal(sealed: Any, secret: str, *, seen: Optional[Any] = None,
           max_age: float = MAX_AGE_SECONDS, clock=time.time) -> Any:
    """Проверить и расшифровать. Любое несоответствие — отказ, не «почти».

    ``seen`` — множество уже принятых пар ``(отправитель, номер)``. Передаётся
    снаружи, потому что хранение принятых номеров — забота принимающей стороны,
    а не шифра.
    """
    pack = sealed if isinstance(sealed, Sealed) else Sealed.from_dict(sealed)
    if pack.version != _VERSION:
        raise SealError("неизвестная версия формата пакета")

    age = float(clock()) - pack.issued_at
    if age > max_age:
        raise SealError("пакет просрочен")
    if age < -max_age:
        # время из будущего — либо разъехались часы, либо подделка. Принимать
        # нельзя: иначе меткой времени можно отключить проверку срока.
        raise SealError("пакет датирован будущим")

    key = (pack.sender, pack.counter)
    if seen is not None and key in seen:
        raise SealError("пакет с таким номером уже принимался")

    salt = from_quaternary(pack.salt)
    nonce = from_quaternary(pack.nonce)
    cipher = from_quaternary(pack.payload)
    tag = from_quaternary(pack.tag)
    k_enc, k_mac = derive_keys(secret, salt)

    head = _header(pack.version, pack.sender, pack.counter, pack.issued_at,
                   salt, nonce)
    want = hmac.new(k_mac, head + cipher, hashlib.sha256).digest()
    # сравнение за ПОСТОЯННОЕ время: обычное «==» выходит из цикла на первом
    # различии, и по времени ответа подпись подбирается побайтно
    if not hmac.compare_digest(want, tag):
        raise SealError("подпись не сходится: пакет подделан или ключ не тот")

    plain = _xor(cipher, _keystream(k_enc, nonce, len(cipher)))
    try:
        data = json.loads(plain.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SealError("содержимое не читается")
    if seen is not None:
        try:
            seen.add(key)
        except AttributeError:
            pass
    return data


def strength() -> Dict[str, Any]:
    """Паспорт стойкости — для показа человеку, а не для расчётов."""
    return {
        "key_bits": KEY_BITS,
        "combinations": f"2**{KEY_BITS}",
        "combinations_decimal": "≈1,2·10**77",
        "quaternary_key_symbols": KEY_BITS // 2,
        "after_quantum_bits": KEY_BITS // 2,
        "kdf": f"scrypt N={SCRYPT_N} r={SCRYPT_R} p={SCRYPT_P}",
        "scheme": "зашифровать, затем подписать (HMAC-SHA256)",
        "wire": "четверичный код, 4 знака на байт",
        "note": ("стойкость даёт длина ключа, а не запись; четверичная форма "
                 "ничего не скрывает и введена как формат провода"),
    }


__all__ = ["seal", "unseal", "Sealed", "SealError", "derive_keys",
           "new_secret", "to_quaternary", "from_quaternary", "strength",
           "KEY_BITS", "KEY_BYTES", "MAX_AGE_SECONDS", "QUATERNARY"]
