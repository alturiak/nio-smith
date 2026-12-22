"""
Receives the answer to a login with a browser (matrix.login: browser, MSC2964): once the user has approved or denied the
login, the homeserver's OAuth 2.0 server redirects their browser to http://127.0.0.1:<port>/?state=...&code=... (RFC 8252).

It only listens on 127.0.0.1 and only while a login is waiting. A request without the login's state, which is random and
only known to whoever has the login's address, is refused and doesn't affect the login. The addresses requested are never
logged, as they contain the code the bot logs in with.
"""

import asyncio
import hmac
import logging
from http import HTTPStatus
from urllib.parse import parse_qs, urlsplit

logger = logging.getLogger(__name__)

HOST = "127.0.0.1"
# a request's headers may have this many bytes, and take this long to arrive
MAX_REQUEST_BYTES = 16384
REQUEST_SECONDS = 10


class LoginListener:
    """Waits for the browser's request, use it as `async with LoginListener(port) as listener`"""

    def __init__(self, port: int = 0):
        """
        :param port: the port to listen on, any free one if 0
        """

        self.port: int = port
        self.__server: asyncio.Server | None = None
        self.__state: str | None = None
        self.__query: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        # what to tell the user, once the bot has tried to log in with the answer
        self.__result: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        # the request being answered with the result
        self.__answering: asyncio.Task | None = None

    async def __aenter__(self) -> "LoginListener":
        self.__server = await asyncio.start_server(self.__handle, HOST, self.port, limit=MAX_REQUEST_BYTES)
        self.port = self.__server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_) -> None:
        if self.__server:
            self.__server.close()
        self.finish("The bot isn't waiting for this login anymore.")
        if self.__answering:
            await asyncio.wait([self.__answering], timeout=REQUEST_SECONDS)

    async def wait(self, state: str) -> str:
        """
        :param state: the state of the login, which the request has to contain
        :return: the query of the browser's request, with the login's code or error
        """

        self.__state = state
        return await self.__query

    def finish(self, message: str) -> None:
        """Tell the user the result of the login, in the browser"""
        if not self.__result.done():
            self.__result.set_result(message)

    async def __handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            status, message = await self.__answer(reader)
            body: bytes = f"{message}\n".encode()
            head: str = (
                f"HTTP/1.1 {status.value} {status.phrase}\r\n"
                "Content-Type: text/plain; charset=utf-8\r\n"
                f"Content-Length: {len(body)}\r\n"
                "Cache-Control: no-store\r\n"
                "Referrer-Policy: no-referrer\r\n"
                "X-Content-Type-Options: nosniff\r\n"
                "Connection: close\r\n\r\n"
            )
            writer.write(head.encode() + body)
            await asyncio.wait_for(writer.drain(), REQUEST_SECONDS)
        except (OSError, TimeoutError) as err:
            logger.debug(f"A request to the login's address failed: {type(err).__name__}")
        finally:
            writer.close()

    async def __answer(self, reader: asyncio.StreamReader) -> tuple[HTTPStatus, str]:
        """Read a request: the status and text to answer it with"""

        try:
            request: bytes = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), REQUEST_SECONDS)
            method, target, _ = request.split(b"\r\n", 1)[0].decode("ascii").split(" ")
            address = urlsplit(target)
            states: list[str] = parse_qs(address.query).get("state", [])
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError, ValueError):
            return HTTPStatus.BAD_REQUEST, "Bad request."
        if address.path != "/":
            return HTTPStatus.NOT_FOUND, "Not found."
        if method != "GET":
            return HTTPStatus.METHOD_NOT_ALLOWED, "Only GET is supported."
        if self.__state is None or len(states) != 1 or not hmac.compare_digest(states[0].encode(), self.__state.encode()):
            return HTTPStatus.BAD_REQUEST, "This isn't the address of the login the bot is waiting for: use the address it logged last."
        if self.__query.done():
            return HTTPStatus.BAD_REQUEST, "This login has been answered already."
        self.__answering = asyncio.current_task()
        self.__query.set_result(address.query)
        return HTTPStatus.OK, await self.__result
