"""Proxy de saída local do navegador: a guarda de rede que vale também para os saltos de redirect.

O `page.route` do Playwright só vê a primeira URL de uma cadeia de redirects; o driver continua os saltos 3xx
sozinho, antes de o Python saber deles. Por isso o contexto do navegador sai por este proxy, em 127.0.0.1, que
decide cada conexão (navegação, `fetch`, popup, WebSocket, salto de redirect) antes de abri-la:

- O host passa pela mesma decisão da guarda do `page.route` (`verdict`, injetado pela sessão) e é resolvido uma vez;
  a conexão vai para um dos IPs checados, nunca para o nome de novo (sem DNS rebinding entre checar e conectar).
- Recusa: CONNECT recebe 403 (o Chromium dá `ERR_TUNNEL_CONNECTION_FAILED`); HTTP em texto tem a conexão fechada
  sem resposta (`ERR_EMPTY_RESPONSE`). Nenhum byte sai para o destino recusado.
- HTTP em texto: uma requisição por conexão (`Connection: close`), porque o Chromium reaproveita a conexão com o
  proxy para hosts diferentes. CONNECT (HTTPS, WebSocket) vira túnel cru.
- Credencial aleatória por sessão: outro processo da máquina não usa o proxy.
- Proxy do usuário (`proxy=`): encadeado (http, https, socks5, socks5h). Com proxy http(s) ou socks5h quem resolve o
  destino é o proxy do usuário; a checagem continua, mas o IP fixado não vale do lado dele.

Limite: no CONNECT o proxy só vê `host:porta`, então robots.txt de salto intermediário em HTTPS não é checado aqui;
a URL final continua passando pelo robots na sessão.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hmac
import ipaddress
import logging
import secrets
import ssl
import threading
from collections.abc import Callable
from typing import Any
from urllib.parse import unquote, urlsplit

log = logging.getLogger("raspador")

__all__ = ["EgressProxy", "UPSTREAM_SCHEMES"]

UPSTREAM_SCHEMES = frozenset({"http", "https", "socks5", "socks5h"})
_MAX_HEAD = 64 * 1024
_CONNECT_TIMEOUT = 30.0
_RESPONSE_TIMEOUT = 150.0  # acima do teto de timeout do MCP (120 s): só corta o que a página já abandonou
_IDLE_TIMEOUT = 300.0  # túnel ou corpo sem nenhum byte nesse tempo é fechado
_MAX_CONNECTIONS = 256
_HOP_HEADERS = frozenset({"proxy-authorization", "proxy-connection", "connection", "keep-alive", "te", "trailer"})
_RESP_DROP = frozenset({"connection", "keep-alive", "proxy-connection", "proxy-authenticate"})

# verdict(host) -> ("ok", [ips]) | (motivo, []). Motivo "interno" vira RSP-N002 na sessão.
Verdict = Callable[[str], tuple[str, list[str]]]


class _Refused(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _split_hostport(value: str, default_port: int) -> tuple[str, int]:
    """`host:porta` ou `[v6]:porta` -> (host sem colchetes, em minúsculas, porta). ValueError se malformado."""
    if value.startswith("["):
        end = value.index("]")
        host, rest = value[1:end], value[end + 1 :]
        if rest and not rest.startswith(":"):
            raise ValueError(value)
        port = int(rest[1:]) if rest else default_port
    elif value.count(":") == 1:
        host, _, p = value.partition(":")
        port = int(p)
    elif ":" in value:
        raise ValueError(value)  # IPv6 sem colchetes é ambíguo
    else:
        host, port = value, default_port
    if not host or not 0 < port < 65536:
        raise ValueError(value)
    return host.lower().rstrip("."), port


def _parse_head(raw: bytes) -> tuple[str, list[tuple[str, str]]]:
    text = raw.decode("latin-1")
    lines = text.split("\r\n")
    headers: list[tuple[str, str]] = []
    for line in lines[1:]:
        if not line:
            continue
        name, sep, value = line.partition(":")
        if not sep or not name or name != name.strip():
            raise ValueError("header malformado")
        headers.append((name, value.strip()))
    return lines[0], headers


def _header(headers: list[tuple[str, str]], name: str) -> str:
    return next((v for k, v in headers if k.lower() == name), "")


async def _read_head(reader: asyncio.StreamReader) -> tuple[bytes, bytes]:
    """Cabeçalho até a linha em branco (teto de 64 KiB) e o que já veio do corpo."""
    buf = b""
    while b"\r\n\r\n" not in buf:
        if len(buf) > _MAX_HEAD:
            raise ValueError("cabeçalho grande demais")
        chunk = await reader.read(4096)
        if not chunk:
            raise ConnectionError("conexão fechada antes do cabeçalho")
        buf += chunk
    head, _, rest = buf.partition(b"\r\n\r\n")
    return head, rest


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while chunk := await asyncio.wait_for(reader.read(65536), timeout=_IDLE_TIMEOUT):
            writer.write(chunk)
            await writer.drain()
    except (ConnectionError, asyncio.IncompleteReadError, OSError, TimeoutError):
        pass
    finally:
        with contextlib.suppress(Exception):
            if writer.can_write_eof():
                writer.write_eof()


def _close(writer: asyncio.StreamWriter | None) -> None:
    if writer is not None:
        with contextlib.suppress(Exception):
            writer.close()


class EgressProxy:
    """Servidor em thread própria (serve sessões sync e async). `start()` devolve o dict de proxy do Playwright."""

    def __init__(self, verdict: Verdict, upstream: str | None = None) -> None:
        self._verdict = verdict
        self._upstream = urlsplit(upstream) if upstream else None
        if self._upstream is not None and self._upstream.scheme.lower() not in UPSTREAM_SCHEMES:
            raise ValueError(f"esquema de proxy sem suporte no navegador: {self._upstream.scheme}")
        self._user = "raspador-" + secrets.token_hex(8)
        self._password = secrets.token_urlsafe(24)
        self._expected = "Basic " + base64.b64encode(f"{self._user}:{self._password}".encode()).decode()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: asyncio.base_events.Server | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._refused: list[tuple[str, str]] = []  # (destino, motivo) desde o último take_refusals()
        self._slots: asyncio.Semaphore | None = None
        self.port = 0

    # -- ciclo de vida ----------------------------------------------------------------------------------------------
    def start(self) -> dict[str, str]:
        ready = threading.Event()
        errors: list[BaseException] = []

        def run() -> None:
            loop = asyncio.new_event_loop()
            self._loop = loop
            self._slots = asyncio.Semaphore(_MAX_CONNECTIONS)
            try:
                self._server = loop.run_until_complete(asyncio.start_server(self._handle, "127.0.0.1", 0))
                self.port = self._server.sockets[0].getsockname()[1]
            except BaseException as e:  # porta negada (sandbox): a sessão falha fechada
                errors.append(e)
                ready.set()
                loop.close()
                return
            ready.set()
            try:
                loop.run_forever()
            finally:
                with contextlib.suppress(Exception):
                    pending = asyncio.all_tasks(loop)
                    for t in pending:
                        t.cancel()
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.close()

        self._thread = threading.Thread(target=run, name="raspador-egress", daemon=True)
        self._thread.start()
        ready.wait()
        if errors:
            raise errors[0]
        return {"server": f"http://127.0.0.1:{self.port}", "username": self._user, "password": self._password}

    def stop(self) -> None:
        loop, server = self._loop, self._server
        if loop is None or loop.is_closed():
            return

        def shutdown() -> None:
            if server is not None:
                server.close()
            loop.stop()

        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(shutdown)
        if self._thread is not None:
            self._thread.join(timeout=5)

    def take_refusals(self) -> list[tuple[str, str]]:
        with self._lock:
            out, self._refused = self._refused, []
        return out

    def _refuse(self, target: str, reason: str) -> None:
        with self._lock:
            self._refused.append((target, reason))
        log.info("proxy de saída recusou %s (%s)", target, reason)

    # -- conexão do navegador -----------------------------------------------------------------------------------------
    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        assert self._slots is not None
        if self._slots.locked():  # teto de conexões simultâneas: a excedente fecha (o navegador vê erro de rede)
            _close(writer)
            return
        async with self._slots:
            await self._serve(reader, writer)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        upstream_writer: asyncio.StreamWriter | None = None
        try:
            head, rest = await asyncio.wait_for(_read_head(reader), timeout=_CONNECT_TIMEOUT)
            request_line, headers = _parse_head(head)
            method, target, version = request_line.split(" ")
            if not version.startswith("HTTP/1."):
                raise ValueError("versão")
            if not hmac.compare_digest(_header(headers, "proxy-authorization").encode(), self._expected.encode()):
                writer.write(
                    b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                    b'Proxy-Authenticate: Basic realm="raspador"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n'
                )
                await writer.drain()
                return
            if method.upper() == "CONNECT":
                host, port = _split_hostport(target, 443)
                try:
                    up_r, upstream_writer = await self._open(host, port, tunnel=True)
                except _Refused as e:
                    self._refuse(f"https://{_netloc(host, port)}/", e.reason)
                    writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                    await writer.drain()
                    return
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                if rest:
                    upstream_writer.write(rest)
                await asyncio.gather(_pipe(reader, upstream_writer), _pipe(up_r, writer))
                return
            parts = urlsplit(target)
            if parts.scheme.lower() != "http" or not parts.hostname:
                raise ValueError("só http:// absoluto fora do CONNECT")
            host, port = _split_hostport(parts.netloc.rpartition("@")[2], 80)
            try:
                up_r, upstream_writer = await self._open(host, port, tunnel=False)
            except _Refused as e:
                self._refuse(f"http://{_netloc(host, port)}{parts.path or '/'}", e.reason)
                return  # fecha sem resposta: nada da página chega a ver
            line = f"{method} {target if self._via_http_upstream() else _origin_form(parts)} HTTP/1.1"
            out = [line]
            out += [f"{k}: {v}" for k, v in headers if k.lower() not in _HOP_HEADERS]
            if self._via_http_upstream() and (auth := self._upstream_auth()):
                out.append(f"Proxy-Authorization: {auth}")
            out.append("Connection: close")
            upstream_writer.write(("\r\n".join(out) + "\r\n\r\n").encode("latin-1") + rest)
            await upstream_writer.drain()
            body_up = asyncio.ensure_future(_pipe(reader, upstream_writer))
            try:
                resp_head, resp_rest = await asyncio.wait_for(_read_head(up_r), timeout=_RESPONSE_TIMEOUT)
                status_line, resp_headers = _parse_head(resp_head)
                lines = [status_line] + [f"{k}: {v}" for k, v in resp_headers if k.lower() not in _RESP_DROP]
                lines.append("Connection: close")
                writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + resp_rest)
                await writer.drain()
                await _pipe(up_r, writer)
            finally:
                body_up.cancel()
        except (ValueError, ConnectionError, OSError, TimeoutError, asyncio.IncompleteReadError) as e:
            log.debug("proxy de saída: conexão descartada (%s)", type(e).__name__)
        finally:
            _close(upstream_writer)
            _close(writer)

    # -- decisão e conexão de saída -----------------------------------------------------------------------------------
    async def _open(self, host: str, port: int, tunnel: bool) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        try:
            reason, addrs = await asyncio.wait_for(asyncio.to_thread(self._verdict, host), timeout=_CONNECT_TIMEOUT)
        except Exception:  # inclui TimeoutError do DNS
            raise _Refused("erro na checagem") from None  # falha fechada
        if reason != "ok" or not addrs:
            raise _Refused(reason if reason != "ok" else "sem endereço")
        if self._upstream is None:
            return await self._connect_direct(addrs, port)
        return await self._connect_upstream(host, addrs, port, tunnel)

    async def _connect_direct(self, addrs: list[str], port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        last: Exception | None = None
        for addr in addrs:  # só IPs checados: o nome não é resolvido de novo
            try:
                return await asyncio.wait_for(asyncio.open_connection(addr, port), timeout=_CONNECT_TIMEOUT)
            except (OSError, TimeoutError) as e:
                last = e
        raise ConnectionError(f"sem conexão com o destino ({type(last).__name__})")

    def _via_http_upstream(self) -> bool:
        return self._upstream is not None and self._upstream.scheme.lower() in ("http", "https")

    def _upstream_auth(self) -> str:
        u = self._upstream
        if u is None or not u.username:
            return ""
        cred = f"{unquote(u.username)}:{unquote(u.password or '')}"
        return "Basic " + base64.b64encode(cred.encode()).decode()

    async def _connect_upstream(
        self, host: str, addrs: list[str], port: int, tunnel: bool
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        u = self._upstream
        assert u is not None
        scheme = u.scheme.lower()
        default = {"http": 80, "https": 443}.get(scheme, 1080)
        ctx = ssl.create_default_context() if scheme == "https" else None
        r, w = await asyncio.wait_for(
            asyncio.open_connection(u.hostname, u.port or default, ssl=ctx), timeout=_CONNECT_TIMEOUT
        )
        try:
            if scheme in ("http", "https"):
                if tunnel:
                    lines = [f"CONNECT {_netloc(host, port)} HTTP/1.1", f"Host: {_netloc(host, port)}"]
                    if auth := self._upstream_auth():
                        lines.append(f"Proxy-Authorization: {auth}")
                    w.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
                    await w.drain()
                    head, rest = await asyncio.wait_for(_read_head(r), timeout=_CONNECT_TIMEOUT)
                    status = head.split(b"\r\n", 1)[0].split(b" ")
                    if len(status) < 2 or status[1] != b"200" or rest:
                        raise ConnectionError("proxy do usuário recusou o túnel")
                return r, w
            # socks5 resolve aqui (IP checado); socks5h manda o nome para o proxy resolver
            await _socks5_connect(r, w, host if scheme == "socks5h" else addrs[0], port, u)
            return r, w
        except BaseException:
            _close(w)
            raise


def _netloc(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def _origin_form(parts: Any) -> str:
    return (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


async def _socks5_connect(r: asyncio.StreamReader, w: asyncio.StreamWriter, dest: str, port: int, u: Any) -> None:
    user, password = unquote(u.username or ""), unquote(u.password or "")
    w.write(b"\x05\x02\x00\x02" if user else b"\x05\x01\x00")
    await w.drain()
    ver, method = await r.readexactly(2)
    if ver != 5 or method not in (0, 2):
        raise ConnectionError("socks5: método recusado")
    if method == 2:
        ub, pb = user.encode(), password.encode()
        w.write(bytes([1, len(ub)]) + ub + bytes([len(pb)]) + pb)
        await w.drain()
        if (await r.readexactly(2))[1] != 0:
            raise ConnectionError("socks5: autenticação recusada")
    try:
        ip = ipaddress.ip_address(dest)
        addr = (b"\x01" if ip.version == 4 else b"\x04") + ip.packed
    except ValueError:
        name = dest.encode("idna")
        addr = b"\x03" + bytes([len(name)]) + name
    w.write(b"\x05\x01\x00" + addr + port.to_bytes(2, "big"))
    await w.drain()
    rep = await r.readexactly(4)
    if rep[1] != 0:
        raise ConnectionError(f"socks5: destino recusado ({rep[1]})")
    atyp = rep[3]
    n = 4 if atyp == 1 else 16 if atyp == 4 else (await r.readexactly(1))[0]
    await r.readexactly(n + 2)
