# -*- coding: utf-8 -*-
"""Подставной IMAP-сервер (стандартная библиотека) для проверки приёма из почты.

Понимает ровно то, что шлёт ``imaplib`` при чтении: CAPABILITY, LOGIN,
EXAMINE/SELECT, UID SEARCH, UID FETCH, LOGOUT — и записывает каждую команду,
чтобы проверка могла убедиться: ящик только читали (EXAMINE и BODY.PEEK, ни
STORE, ни COPY, ни EXPUNGE).
"""
from __future__ import annotations

import socketserver
import threading
from email.message import EmailMessage
from typing import List, Optional, Tuple

ЛОГИН, ПАРОЛЬ = "reports@firma.uz", "pochta-parol-1"


def письмо(от: str, тема: str, вложения: List[Tuple[str, bytes]]) -> bytes:
    п = EmailMessage()
    п["From"] = от
    п["To"] = ЛОГИН
    п["Subject"] = тема
    п.set_content("Отчёт во вложении.")
    for имя, данные in вложения:
        п.add_attachment(данные, maintype="application", subtype="octet-stream", filename=имя)
    return п.as_bytes()


class ПодставнаяПочта:
    def __init__(self, письма: Optional[List[bytes]] = None, *, uidvalidity: int = 7) -> None:
        self.письма = list(письма or [])          # UID = номер в списке + 1
        self.uidvalidity = uidvalidity
        self.пароль = ПАРОЛЬ
        self.команды: List[str] = []
        self._сервер: Optional[socketserver.ThreadingTCPServer] = None

    @property
    def порт(self) -> int:
        return self._сервер.server_address[1]

    def __enter__(self) -> "ПодставнаяПочта":
        почта = self

        class Обработчик(socketserver.StreamRequestHandler):
            def _ответ(self, строка: str) -> None:
                self.wfile.write(строка.encode("utf-8") + b"\r\n")

            def handle(self):
                self._ответ("* OK IMAP4rev1 подставной сервер готов")
                вошёл = False
                while True:
                    сырьё = self.rfile.readline()
                    if not сырьё:
                        return
                    строка = сырьё.decode("utf-8", "replace").rstrip("\r\n")
                    метка, _, остаток = строка.partition(" ")
                    команда, _, аргументы = остаток.partition(" ")
                    команда = команда.upper()
                    почта.команды.append(команда + (" " + аргументы if команда != "LOGIN" else " ***"))
                    if команда == "CAPABILITY":
                        self._ответ("* CAPABILITY IMAP4rev1")
                        self._ответ(f"{метка} OK CAPABILITY готово")
                    elif команда == "LOGIN":
                        логин, _, пароль = аргументы.partition(" ")
                        пароль = пароль.strip('"').replace('\\"', '"').replace("\\\\", "\\")
                        if логин.strip('"') == ЛОГИН and пароль == почта.пароль:
                            вошёл = True
                            self._ответ(f"{метка} OK LOGIN готово")
                        else:
                            self._ответ(f"{метка} NO [AUTHENTICATIONFAILED] неверный логин или пароль")
                    elif команда == "AUTHENTICATE" and аргументы.upper() == "PLAIN":
                        self.wfile.write(b"+ \r\n")
                        import base64
                        try:
                            _, логин, пароль = base64.b64decode(self.rfile.readline().strip()).decode("utf-8").split("\0")
                        except Exception:                      # noqa: BLE001
                            логин = пароль = ""
                        if логин == ЛОГИН and пароль == почта.пароль:
                            вошёл = True
                            self._ответ(f"{метка} OK AUTHENTICATE готово")
                        else:
                            self._ответ(f"{метка} NO [AUTHENTICATIONFAILED] неверный логин или пароль")
                    elif команда in ("EXAMINE", "SELECT") and вошёл:
                        self._ответ(f"* {len(почта.письма)} EXISTS")
                        self._ответ(f"* OK [UIDVALIDITY {почта.uidvalidity}] номера действительны")
                        self._ответ(f"{метка} OK [READ-ONLY] {команда} готово" if команда == "EXAMINE"
                                    else f"{метка} OK [READ-WRITE] SELECT готово")
                    elif команда == "UID" and вошёл:
                        под, _, хвост = аргументы.partition(" ")
                        под = под.upper()
                        if под == "SEARCH":
                            # «UID n:*» — номера от n; по правилам IMAP «*» — последний номер
                            # ящика, поэтому n больше последнего всё равно даёт последний.
                            нижний = int(хвост.split()[-1].split(":")[0])
                            номера = [i for i in range(1, len(почта.письма) + 1) if i >= нижний]
                            if not номера and почта.письма:
                                номера = [len(почта.письма)]
                            self._ответ("* SEARCH " + " ".join(map(str, номера)))
                            self._ответ(f"{метка} OK SEARCH готово")
                        elif под == "FETCH":
                            номер = int(хвост.split()[0])
                            данные = почта.письма[номер - 1]
                            self.wfile.write(f"* {номер} FETCH (UID {номер} BODY[] {{{len(данные)}}}\r\n"
                                             .encode())
                            self.wfile.write(данные + b")\r\n")
                            self._ответ(f"{метка} OK FETCH готово")
                        else:
                            self._ответ(f"{метка} BAD не поддерживается")
                    elif команда == "LOGOUT":
                        self._ответ("* BYE до свидания")
                        self._ответ(f"{метка} OK LOGOUT готово")
                        return
                    else:
                        self._ответ(f"{метка} BAD команда {команда} не поддерживается")

        self._сервер = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Обработчик)
        self._сервер.daemon_threads = True
        threading.Thread(target=self._сервер.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *a) -> None:
        if self._сервер is not None:
            self._сервер.shutdown()
            self._сервер.server_close()
