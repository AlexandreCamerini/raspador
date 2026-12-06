"""Transporte HTTP streamable do servidor MCP, com token obrigatório.

O stdio continua o padrão: só o processo que abriu o servidor fala com ele. Em HTTP, qualquer processo da máquina
(e, fora do loopback, qualquer um na rede) alcançaria a porta, então:

- Token bearer obrigatório em toda requisição, comparado em tempo constante. Vem de `RASPADOR_MCP_TOKEN` (nunca de
  argumento de linha de comando, que aparece no `ps`); sem a variável, um token aleatório é gerado e mostrado uma vez.
- Escuta em 127.0.0.1 por padrão. Outro endereço exige `--allowed-host` explícito: o header Host é conferido
  (proteção contra DNS rebinding do SDK), e sem lista o SDK não protege nada fora do loopback.
- Sem CORS: página web não chama o servidor com o token do usuário.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import os
import secrets
from collections.abc import Iterable
from typing import Any

__all__ = [
    "MIN_TOKEN_CHARS",
    "TOKEN_ENV",
    "BearerGate",
    "build_http_app",
    "is_loopback",
    "normalize_host",
    "resolve_token",
    "serve",
]

TOKEN_ENV = "RASPADOR_MCP_TOKEN"
MIN_TOKEN_CHARS = 32


def normalize_host(host: str) -> str:
    """`[::1]` → `::1`: o uvicorn quer o endereço sem colchetes."""
    return host.strip().strip("[]")


def is_loopback(host: str) -> bool:
    host = normalize_host(host)
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def stderr_is_tty() -> bool:
    import sys

    return sys.stderr.isatty()


def resolve_token(env: dict[str, str] | None = None) -> tuple[str, bool]:
    """(token, gerado?). Token curto demais é recusado: o servidor fica atrás só dele."""
    raw = (env if env is not None else os.environ).get(TOKEN_ENV)
    if raw is None or raw == "":
        return secrets.token_urlsafe(32), True
    value = raw.strip()  # variável só com espaço cai na recusa abaixo, não vira token gerado
    # o servidor tira espaço do valor do header: token com espaço nunca casaria; poucos símbolos distintos é chute
    if len(value) < MIN_TOKEN_CHARS or any(c.isspace() for c in value) or len(set(value)) < 8:
        raise ValueError(
            f"{TOKEN_ENV} precisa de pelo menos {MIN_TOKEN_CHARS} caracteres, sem espaço e variados "
            "(ex.: python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
        )
    return value, False


class BearerGate:
    """Middleware ASGI: sem `Authorization: Bearer <token>` certo, 401 antes de qualquer coisa do MCP."""

    def __init__(self, app: Any, token: str) -> None:
        self.app = app
        self._expected = token.encode()

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":  # sobe o gerenciador de sessões do MCP
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":  # websocket e o que vier: nada chega ao app
            return
        got = next((v for k, v in scope.get("headers", []) if k == b"authorization"), b"")
        scheme, _, credential = got.partition(b" ")
        # esquema sem diferenciar caixa (RFC 7235); a credencial em tempo constante
        if not (hmac.compare_digest(credential, self._expected) and scheme.lower() == b"bearer"):
            body = json.dumps({"error": "unauthorized", "detail": "token bearer ausente ou errado"}).encode()
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"www-authenticate", b'Bearer realm="raspador"'),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


def build_http_app(server: Any, token: str, host: str, port: int, allowed_hosts: Iterable[str] = ()) -> Any:
    """App ASGI do MCP em `/mcp`, com Host conferido e token obrigatório."""
    from mcp.server.transport_security import TransportSecuritySettings

    host = normalize_host(host)
    allowed = list(allowed_hosts)
    if is_loopback(host):
        own = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        allowed += [own, f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"]
    elif not allowed:
        raise ValueError(
            f"escutar em {host} expõe o servidor à rede: passe --allowed-host com o Host que os clientes usam "
            "(ex.: mcp.exemplo.com:8000)"
        )
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=sorted(set(allowed)),
        allowed_origins=sorted({f"http://{h}" for h in allowed} | {f"https://{h}" for h in allowed}),
    )
    app = server.streamable_http_app(host=host, transport_security=security)
    return BearerGate(app, token)


def serve(app: Any, host: str, port: int) -> None:  # pragma: no cover - abre porta
    import uvicorn

    uvicorn.run(app, host=host, port=port, log_level="warning", proxy_headers=False, server_header=False)
