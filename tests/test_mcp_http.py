"""Transporte HTTP do MCP: token obrigatório, Host conferido, nada de expor fora do loopback sem lista.

Os testes usam o app ASGI em memória (httpx2.ASGITransport): nenhuma porta é aberta, então rodam no sandbox. O
teste `localnet` abre porta de verdade e fala com o cliente MCP oficial (roda no CI).
"""

import json

import httpx2
import pytest
from click.testing import CliRunner

from raspador import mcp_http
from raspador.cli import main
from raspador.mcp_server import TOOL_NAMES, build_server

TOKEN = "k3Q9vX2pL7mN4rT8wY1zA6bC5dE0fGhJ"  # 32+ caracteres variados
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "teste", "version": "1"}},
}
ACCEPT = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


async def _post(app, headers, host="127.0.0.1:8000"):
    # o lifespan do Starlette sobe o gerenciador de sessões do MCP
    async with app.app.router.lifespan_context(app.app):
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url=f"http://{host}") as c:
            return await c.post("/mcp", headers=headers, content=json.dumps(INIT))


def _app(host="127.0.0.1", allowed=()):
    return mcp_http.build_http_app(build_server(), TOKEN, host, 8000, allowed)


@pytest.mark.parametrize(
    "auth", [None, "", "Bearer ", "Bearer errado", f"Basic {TOKEN}", f"Bearer {TOKEN}x", f"Bearer  {TOKEN}", TOKEN]
)
async def test_sem_token_certo_e_401_antes_do_mcp(auth):
    headers = dict(ACCEPT) | ({"authorization": auth} if auth is not None else {})
    r = await _post(_app(), headers)
    assert r.status_code == 401
    assert r.headers["www-authenticate"].startswith("Bearer")
    assert "mcp" not in r.text.lower() or "unauthorized" in r.text


@pytest.mark.parametrize("esquema", ["Bearer", "bearer", "BEARER"])
async def test_com_token_inicializa(esquema):
    r = await _post(_app(), ACCEPT | {"authorization": f"{esquema} {TOKEN}"})
    assert r.status_code == 200, r.text
    assert "raspador" in r.text  # serverInfo


async def test_host_estranho_e_recusado_mesmo_com_token():
    # DNS rebinding: uma página em evil.com resolvendo para 127.0.0.1 manda Host: evil.com
    r = await _post(_app(), ACCEPT | {"authorization": f"Bearer {TOKEN}"}, host="evil.com:8000")
    assert r.status_code in (400, 403, 421)


async def test_fora_do_loopback_so_aceita_o_host_listado():
    app = _app(host="0.0.0.0", allowed=["mcp.exemplo.com:8000"])
    ok = await _post(app, ACCEPT | {"authorization": f"Bearer {TOKEN}"}, host="mcp.exemplo.com:8000")
    assert ok.status_code == 200, ok.text
    app = _app(host="0.0.0.0", allowed=["mcp.exemplo.com:8000"])
    ruim = await _post(app, ACCEPT | {"authorization": f"Bearer {TOKEN}"}, host="127.0.0.1:8000")
    assert ruim.status_code in (400, 403, 421)


def test_fora_do_loopback_sem_lista_e_recusado():
    with pytest.raises(ValueError, match="--allowed-host"):
        _app(host="0.0.0.0")


@pytest.mark.parametrize(
    "host, loop", [("127.0.0.1", True), ("localhost", True), ("::1", True), ("0.0.0.0", False), ("10.0.0.1", False)]
)
def test_is_loopback(host, loop):
    assert mcp_http.is_loopback(host) is loop


def test_token_vem_do_ambiente_ou_e_gerado_e_curto_e_recusado():
    assert mcp_http.resolve_token({"RASPADOR_MCP_TOKEN": TOKEN}) == (TOKEN, False)
    gerado, novo = mcp_http.resolve_token({})
    assert novo and len(gerado) >= mcp_http.MIN_TOKEN_CHARS
    assert mcp_http.resolve_token({})[0] != gerado
    for ruim in ("curto", " " * 40, "a" * 40, "ab" * 20, TOKEN[:16] + " " + TOKEN[16:]):
        with pytest.raises(ValueError):
            mcp_http.resolve_token({"RASPADOR_MCP_TOKEN": ruim})
    assert mcp_http.resolve_token({"RASPADOR_MCP_TOKEN": f"  {TOKEN}\n"}) == (TOKEN, False)


def test_cli_recusa_token_curto_e_host_publico_sem_lista(monkeypatch):
    servidos = []
    monkeypatch.setattr(mcp_http, "serve", lambda *a: servidos.append(a))
    monkeypatch.setenv("RASPADOR_MCP_TOKEN", "curto")
    r = CliRunner().invoke(main, ["mcp", "--transport", "http"])
    assert r.exit_code == 2 and "RASPADOR_MCP_TOKEN" in r.output
    monkeypatch.setenv("RASPADOR_MCP_TOKEN", TOKEN)
    r = CliRunner().invoke(main, ["mcp", "--transport", "http", "--host", "0.0.0.0"])
    assert r.exit_code == 2 and "--allowed-host" in r.output
    assert servidos == []


def test_cli_nao_mostra_token_do_ambiente_e_mostra_o_gerado(monkeypatch):
    servidos = []
    monkeypatch.setattr(mcp_http, "serve", lambda app, host, port: servidos.append((host, port)))
    monkeypatch.setenv("RASPADOR_MCP_TOKEN", TOKEN)
    r = CliRunner().invoke(main, ["mcp", "--transport", "http", "--port", "8123"])
    assert r.exit_code == 0, r.output
    assert TOKEN not in r.output and servidos == [("127.0.0.1", 8123)]
    monkeypatch.delenv("RASPADOR_MCP_TOKEN")
    monkeypatch.setattr(mcp_http, "stderr_is_tty", lambda: True)
    r = CliRunner().invoke(main, ["mcp", "--transport", "http"])
    assert r.exit_code == 0 and "Token desta execução" in r.output


def test_cli_sem_terminal_ou_fora_do_loopback_nao_gera_token(monkeypatch):
    servidos = []
    monkeypatch.setattr(mcp_http, "serve", lambda *a: servidos.append(a))
    monkeypatch.delenv("RASPADOR_MCP_TOKEN", raising=False)
    monkeypatch.setattr(mcp_http, "stderr_is_tty", lambda: False)  # contêiner, CI: stderr vai para log
    r = CliRunner().invoke(main, ["mcp", "--transport", "http"])
    assert r.exit_code == 2 and "RASPADOR_MCP_TOKEN" in r.output
    monkeypatch.setattr(mcp_http, "stderr_is_tty", lambda: True)
    r = CliRunner().invoke(main, ["mcp", "--transport", "http", "--host", "0.0.0.0", "--allowed-host", "a:8000"])
    assert r.exit_code == 2 and "RASPADOR_MCP_TOKEN" in r.output
    assert servidos == []


async def test_websocket_nao_chega_ao_app():
    chamadas = []

    async def app(scope, receive, send):
        chamadas.append(scope["type"])

    gate = mcp_http.BearerGate(app, TOKEN)
    await gate({"type": "websocket", "headers": [(b"authorization", f"Bearer {TOKEN}".encode())]}, None, None)
    await gate({"type": "lifespan"}, None, None)
    assert chamadas == ["lifespan"]


@pytest.mark.parametrize("host", ["::1", "[::1]"])
async def test_host_ipv6_com_ou_sem_colchetes(host):
    r = await _post(_app(host=host), ACCEPT | {"authorization": f"Bearer {TOKEN}"}, host="[::1]:8000")
    assert r.status_code == 200, r.text


async def test_cliente_mcp_oficial_por_http_lista_as_ferramentas():
    """Cliente streamable HTTP do SDK, com o token: as mesmas ferramentas do stdio."""
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    app = _app()
    async with app.app.router.lifespan_context(app.app):
        http_client = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), headers={"authorization": f"Bearer {TOKEN}"}
        )
        async with (
            http_client,
            Client(streamable_http_client("http://127.0.0.1:8000/mcp", http_client=http_client)) as c,
        ):
            nomes = {tool.name for tool in (await c.list_tools()).tools}
    assert nomes == set(TOOL_NAMES)
