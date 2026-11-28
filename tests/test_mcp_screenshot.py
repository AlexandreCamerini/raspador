"""MCP `browser_screenshot`: imagem da página carregada pelo navegador da sessão.

A captura acontece dentro do `fetch` do raspador (robots, guarda de rede, URL final), no gancho `page_action`.
Os testes sem Chromium trocam o `fetch` por um que chama o gancho com uma página falsa; o teste com Chromium real
roda no CI.
"""

import base64
import json

import pytest
from mcp import Client

import raspador.mcp_server as m
from raspador.mcp_server import build_server

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100


def _textos(r):
    return "\n".join(c.text for c in r.content if getattr(c, "type", "") == "text")


def _imagens(r):
    return [c for c in r.content if getattr(c, "type", "") == "image"]


class PaginaFalsa:
    def __init__(self, altura=900, elementos=1, imagem=JPEG):
        self.altura = altura
        self.elementos = elementos
        self.imagem = imagem
        self.viewport_size = {"width": 1280, "height": 720}
        self.chamadas = []

    async def screenshot(self, **kw):
        self.chamadas.append(("page", kw))
        return self.imagem

    async def evaluate(self, expr):
        self.chamadas.append(("evaluate", expr))
        return self.altura

    def locator(self, css):
        pagina = self

        class Loc:
            @property
            def first(self):
                return self

            async def count(self):
                return pagina.elementos

            async def screenshot(self, **kw):
                pagina.chamadas.append(("element", css, kw))
                return pagina.imagem

        return Loc()


class Resposta:
    def __init__(self, url, status=200):
        self.url = url
        self.status = status


@pytest.fixture
def navegador(site, monkeypatch):
    """Navegador falso: registra os fetch e roda o page_action com uma PaginaFalsa. `site` dá o DNS falso."""
    site({})
    estado = {"pagina": PaginaFalsa(), "fetches": [], "status": 200}

    async def aenter(self):
        self._is_alive = True
        return self

    async def aexit(self, *a):
        self._is_alive = False

    async def fetch(self, url, **kw):
        estado["fetches"].append((url, kw))
        await kw["page_action"](estado["pagina"])
        return Resposta(url, estado["status"])

    monkeypatch.setattr(m.AsyncBrowserSession, "__aenter__", aenter)
    monkeypatch.setattr(m.AsyncBrowserSession, "__aexit__", aexit)
    monkeypatch.setattr(m.AsyncBrowserSession, "fetch", fetch)
    return estado


async def _shot(args, **server_kw):
    async with Client(build_server(**server_kw)) as c:
        sid = json.loads(_textos(await c.call_tool("browser_open", {})))["session_id"]
        return await c.call_tool("browser_screenshot", {"session_id": sid, **args})


async def test_ferramenta_listada():
    assert "browser_screenshot" in m.TOOL_NAMES
    async with Client(build_server()) as c:
        assert "browser_screenshot" in {t.name for t in (await c.list_tools()).tools}


async def test_viewport_devolve_jpeg_e_aviso_de_dado(navegador):
    r = await _shot({"url": "https://ex.com/p"})
    assert not r.is_error, _textos(r)
    [img] = _imagens(r)
    assert img.mime_type == "image/jpeg" and base64.b64decode(img.data) == JPEG
    assert "https://ex.com/p" in _textos(r) and "dado" in _textos(r)
    [(url, kw)] = navegador["fetches"]
    assert url == "https://ex.com/p"
    [(onde, opts)] = navegador["pagina"].chamadas
    assert onde == "page" and opts["type"] == "jpeg" and not opts.get("full_page")


async def test_pagina_inteira_e_cortada_na_altura_maxima(navegador):
    navegador["pagina"] = PaginaFalsa(altura=50_000)
    r = await _shot({"url": "https://ex.com/p", "full_page": True})
    assert not r.is_error, _textos(r)
    [_, (onde, opts)] = navegador["pagina"].chamadas
    assert onde == "page" and opts["full_page"] is True
    assert opts["clip"]["height"] == m.MAX_SCREENSHOT_HEIGHT
    assert "cortada" in _textos(r)


async def test_pagina_inteira_curta_nao_e_cortada(navegador):
    navegador["pagina"] = PaginaFalsa(altura=900)
    r = await _shot({"url": "https://ex.com/p", "full_page": True})
    [_, (_, opts)] = navegador["pagina"].chamadas
    assert opts["clip"]["height"] == 900 and "cortada" not in _textos(r)


async def test_elemento_por_seletor(navegador):
    r = await _shot({"url": "https://ex.com/p", "css_selector": "#grafico"})
    assert not r.is_error, _textos(r)
    [(onde, css, opts)] = navegador["pagina"].chamadas
    assert onde == "element" and css == "#grafico" and opts["type"] == "jpeg"


async def test_seletor_sem_elemento_e_erro_claro(navegador):
    navegador["pagina"] = PaginaFalsa(elementos=0)
    r = await _shot({"url": "https://ex.com/p", "css_selector": "#nada"})
    assert r.is_error and "RSP-M007" in _textos(r) and not _imagens(r)


async def test_imagem_acima_do_teto_e_recusada(navegador):
    navegador["pagina"] = PaginaFalsa(imagem=b"\xff" * (m.MAX_SCREENSHOT_BYTES + 1))
    r = await _shot({"url": "https://ex.com/p", "full_page": True})
    assert r.is_error and "RSP-M008" in _textos(r) and not _imagens(r)


async def test_status_de_bloqueio_nao_devolve_imagem(navegador):
    navegador["status"] = 403
    r = await _shot({"url": "https://ex.com/p"})
    assert r.is_error and "RSP-H403" in _textos(r) and not _imagens(r)


async def test_endereco_interno_recusado_antes_de_navegar(navegador):
    r = await _shot({"url": "http://169.254.169.254/latest/meta-data/"})
    assert r.is_error and navegador["fetches"] == []


async def test_seletor_invalido_recusado_antes_de_navegar(navegador):
    r = await _shot({"url": "https://ex.com/p", "css_selector": "a[["})
    assert r.is_error and navegador["fetches"] == []


async def test_sessao_inexistente(site):
    site({})
    async with Client(build_server()) as c:
        r = await c.call_tool("browser_screenshot", {"session_id": "nada", "url": "https://ex.com/p"})
    assert r.is_error and "RSP-M001" in _textos(r)


async def test_timeout_fora_da_faixa_e_recusado_pelo_schema(navegador):
    r = await _shot({"url": "https://ex.com/p", "timeout_ms": 999_999})
    assert r.is_error and navegador["fetches"] == []


# --- Chromium real (CI) ------------------------------------------------------------------------------------------


def _chromium_abre() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            p.chromium.launch(headless=True).close()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _chromium_abre(), reason="Chromium não abre neste ambiente")
async def test_screenshot_real_no_chromium(site, monkeypatch):
    site({"https://ex.com/robots.txt": (200, "User-agent: *\nAllow: /", {})})
    original = m.AsyncBrowserSession.fetch

    async def servir(page):
        async def handler(route):
            await route.fulfill(
                status=200, content_type="text/html", body="<html><body><h1 id='t'>oi</h1></body></html>"
            )

        await page.route("**/*", handler)

    async def fetch_servido(self, url, **kw):
        return await original(self, url, page_setup=servir, **kw)

    monkeypatch.setattr(m.AsyncBrowserSession, "fetch", fetch_servido)
    async with Client(build_server()) as c:
        sid = json.loads(_textos(await c.call_tool("browser_open", {})))["session_id"]
        args = {"session_id": sid, "url": "https://ex.com/p", "css_selector": "#t"}
        r = await c.call_tool("browser_screenshot", args)
        await c.call_tool("close_session", {"session_id": sid})
    assert not r.is_error, _textos(r)
    [img] = _imagens(r)
    assert base64.b64decode(img.data)[:3] == b"\xff\xd8\xff"


async def test_erro_depois_da_captura_nao_devolve_imagem(navegador, monkeypatch):
    """Invariante: a captura acontece antes da checagem da URL final; se o fetch falhar depois, nada sai."""
    from raspador.http import RedirectBlocked

    async def fetch(self, url, **kw):
        navegador["fetches"].append((url, kw))
        await kw["page_action"](navegador["pagina"])
        raise RedirectBlocked("RSP-N002: a página terminou num endereço interno.")

    monkeypatch.setattr(m.AsyncBrowserSession, "fetch", fetch)
    r = await _shot({"url": "https://ex.com/p"})
    assert navegador["pagina"].chamadas  # a captura chegou a acontecer
    assert r.is_error and "RSP-N002" in _textos(r) and not _imagens(r)
