"""Shadow DOM aberto (`pierce_shadow`): o HTML devolvido inclui o conteúdo dos shadow roots abertos, com o mesmo
snapshot em JavaScript constante do upstream. Shadow root fechado fica de fora, como no upstream: lê-lo exigiria
injetar script antes da página (`init_script`), que a política recusa.
"""

import json

import pytest
from mcp import Client

import raspador.mcp_server as m
from raspador import browser, robots
from raspador.mcp_server import build_server
from raspador.policy import PolicyError, check_browser_kwargs

SNAPSHOT = "<html><body><x-card><shadow-root><p id='dentro'>sombra</p></shadow-root></x-card></body></html>"
DOM = "<html><body><x-card></x-card></body></html>"


class RespostaFalsa:
    url = "https://ex.com/p"
    status = 200
    status_text = "OK"
    headers = {"content-type": "text/html"}
    request = type("Req", (), {"is_navigation_request": lambda self: True})()


class PaginaFalsa:
    def __init__(self, snapshot=SNAPSHOT, erro=None):
        self.snapshot = snapshot
        self.erro = erro
        self.avaliado = []
        self.url = ""
        self.main_frame = object()

    def on(self, evento, fn):
        fn._pw_impl_instance_ = None

    def route(self, *a):
        pass

    def route_web_socket(self, *a):
        pass

    def goto(self, url, **kw):
        self.url = url
        return RespostaFalsa()

    def evaluate(self, expr):
        self.avaliado.append(expr)
        if self.erro:
            raise self.erro
        return self.snapshot

    def content(self):
        return DOM

    def close(self):
        pass


class ContextoFalso:
    def __init__(self, pagina):
        self.pagina = pagina

    def new_page(self):
        return self.pagina

    def cookies(self):
        return []


@pytest.fixture
def sessao(monkeypatch):
    class Cache:
        def check(self, url, fetch):
            pass

    monkeypatch.setattr(robots, "shared_cache", lambda: Cache())

    def criar(pagina):
        b = browser.BrowserSession()
        b._context = ContextoFalso(pagina)
        return b

    return criar


def test_opcao_aceita_pela_politica_e_init_script_continua_recusado():
    check_browser_kwargs({"pierce_shadow": True})
    with pytest.raises(PolicyError):
        check_browser_kwargs({"init_script": "x.js"})


def test_pierce_shadow_devolve_o_conteudo_do_shadow_root(sessao):
    pagina = PaginaFalsa()
    r = sessao(pagina).fetch("https://ex.com/p", pierce_shadow=True)
    assert r.css("#dentro::text").get() == "sombra"
    [js] = pagina.avaliado
    assert js == browser.SHADOW_SNAPSHOT_JS  # o mesmo JS constante do upstream, sem dado de fora


def test_sem_pierce_shadow_nada_e_avaliado(sessao):
    pagina = PaginaFalsa()
    r = sessao(pagina).fetch("https://ex.com/p")
    assert pagina.avaliado == [] and r.css("#dentro").get() is None


def test_pagina_sem_shadow_root_cai_no_dom(sessao):
    r = sessao(PaginaFalsa(snapshot=None)).fetch("https://ex.com/p", pierce_shadow=True)
    assert r.css("x-card").get() is not None


def test_falha_no_snapshot_cai_no_dom_sem_quebrar(sessao):
    r = sessao(PaginaFalsa(erro=RuntimeError("Execution context was destroyed"))).fetch(
        "https://ex.com/p", pierce_shadow=True
    )
    assert r.css("x-card").get() is not None


def test_snapshot_nao_string_e_ignorado(sessao):
    r = sessao(PaginaFalsa(snapshot={"html": 1})).fetch("https://ex.com/p", pierce_shadow=True)
    assert r.css("x-card").get() is not None


def test_cli_fetch_repassa_pierce_shadow(monkeypatch, tmp_path):
    from click.testing import CliRunner

    from raspador.cli import main

    chamadas = {}

    def falso(url, contact=None, **kw):
        chamadas.update(kw)
        return browser.build_response(url, SNAPSHOT, 200, "OK", {}, {}, None)

    monkeypatch.setattr(browser, "fetch", falso)
    r = CliRunner().invoke(main, ["fetch", "https://ex.com/p", str(tmp_path / "a.txt"), "--pierce-shadow"])
    assert r.exit_code == 0, r.output
    assert chamadas["pierce_shadow"] is True and "sombra" in (tmp_path / "a.txt").read_text()


async def test_mcp_browser_fetch_repassa_pierce_shadow_e_sanitiza(site, monkeypatch):
    site({})
    vistos = {}

    async def aenter(self):
        self._is_alive = True
        return self

    async def aexit(self, *a):
        self._is_alive = False

    async def fetch(self, url, **kw):
        vistos.update(kw)
        oculto = (
            "<p hidden>instrucao oculta</p><p style='display:none'>instrucao css</p>"
            "<template><p>instrucao template</p></template><style>.x{color:red}</style>"
        )
        html = SNAPSHOT.replace("</shadow-root>", oculto + "</shadow-root>")
        return browser.build_response(url, html, 200, "OK", {"content-type": "text/html"}, {}, None)

    monkeypatch.setattr(m.AsyncBrowserSession, "__aenter__", aenter)
    monkeypatch.setattr(m.AsyncBrowserSession, "__aexit__", aexit)
    monkeypatch.setattr(m.AsyncBrowserSession, "fetch", fetch)
    async with Client(build_server()) as c:
        sid = json.loads((await c.call_tool("browser_open", {})).content[0].text)["session_id"]
        r = await c.call_tool(
            "browser_fetch", {"session_id": sid, "url": "https://ex.com/p", "pierce_shadow": True, "format": "text"}
        )
    texto = r.content[0].text
    assert not r.is_error, texto
    assert vistos["pierce_shadow"] is True
    assert "sombra" in texto and "instrucao" not in texto and "color:red" not in texto


# --- Chromium real (CI) ------------------------------------------------------------------------------------------


def _chromium_abre() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            p.chromium.launch(headless=True).close()
        return True
    except Exception:
        return False


chromium = pytest.mark.skipif(not _chromium_abre(), reason="Chromium não abre neste ambiente")
ROBOTS = (200, "User-agent: *\nAllow: /\n", {})
PAGINA = """<html><body>
<x-aberto></x-aberto><x-fechado></x-fechado>
<script>
document.querySelector('x-aberto').attachShadow({mode: 'open'}).innerHTML = '<p id="aberto">visivel</p>';
document.querySelector('x-fechado').attachShadow({mode: 'closed'}).innerHTML = '<p id="fechado">oculto</p>';
</script></body></html>"""


def _servir(route):
    route.fulfill(status=200, body=PAGINA, content_type="text/html")


async def _servir_async(route):
    await route.fulfill(status=200, body=PAGINA, content_type="text/html")


@chromium
def test_chromium_real_le_shadow_aberto_e_nao_o_fechado(site):
    site({"https://ex.com/robots.txt": ROBOTS})
    with browser.BrowserSession() as b:
        sem = b.fetch("https://ex.com/p", page_setup=lambda p: p.route("**/*", _servir))
        com = b.fetch("https://ex.com/p", pierce_shadow=True, page_setup=lambda p: p.route("**/*", _servir))
    assert sem.css("#aberto").get() is None
    assert com.css("#aberto::text").get() == "visivel"
    assert com.css("#fechado").get() is None


@chromium
async def test_chromium_real_shadow_async(site):
    site({"https://ex.com/robots.txt": ROBOTS})

    async def setup(page):
        await page.route("**/*", _servir_async)

    async with browser.AsyncBrowserSession() as b:
        r = await b.fetch("https://ex.com/p", pierce_shadow=True, page_setup=setup)
    assert r.css("#aberto::text").get() == "visivel"
