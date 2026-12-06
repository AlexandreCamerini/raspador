"""Arquivo pelo navegador: corpo não-HTML devolvido cru, como no conversor do upstream, e anexo (download do
Chromium) lido do disco com as mesmas guardas da navegação.

Os testes sem Chromium usam uma página falsa com a API do Playwright que o fetch usa; os com Chromium real
rodam no CI.
"""

import asyncio
import json

import pytest
from mcp import Client

import raspador.mcp_server as m
from raspador import browser, robots
from raspador.http import RedirectBlocked, ResponseTooLarge
from raspador.mcp_server import build_server

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
PDF = b"%PDF-1.4\n" + b"0" * 200


# --- funções puras -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers, esperado",
    [
        ({"content-type": "text/html; charset=utf-8"}, True),
        ({"Content-Type": "application/xhtml+xml"}, True),
        ({}, True),  # sem tipo: o Chromium decide; fica o HTML renderizado
        ({"content-type": "image/png"}, False),
        ({"content-type": "application/pdf"}, False),
        ({"content-type": "application/json"}, False),
    ],
)
def test_html_ou_corpo_cru(headers, esperado):
    assert browser._is_html(headers) is esperado


def test_tamanho_declarado_acima_do_teto_e_recusado_antes_de_ler():
    with pytest.raises(ResponseTooLarge):
        browser._check_declared_size("https://ex.com/a.pdf", {"Content-Length": "5000"}, 1000)
    browser._check_declared_size("https://ex.com/a.pdf", {"content-length": "999"}, 1000)
    browser._check_declared_size("https://ex.com/a.pdf", {"content-length": "lixo"}, 1000)
    browser._check_declared_size("https://ex.com/a.pdf", {"content-length": "5000"}, None)


def test_arquivo_acima_do_teto_nao_e_lido(tmp_path, monkeypatch):
    p = tmp_path / "a.bin"
    p.write_bytes(b"x" * 2000)
    lidos = []
    monkeypatch.setattr(browser.Path, "read_bytes", lambda self: lidos.append(self) or b"")
    with pytest.raises(ResponseTooLarge):
        browser._download_bytes(str(p), "https://ex.com/a.bin", 1000)
    assert lidos == []


def test_response_com_bytes_crus_preserva_o_corpo():
    r = browser.build_response(
        "https://ex.com/a.png", PNG, 200, "OK", {"content-type": "image/png"}, {}, None, encoding="utf-8"
    )
    assert r.body == PNG and r.status == 200


# --- sessão com página falsa ---------------------------------------------------------------------------------------


class RespostaFalsa:
    def __init__(self, url, status=200, headers=None, body=b"", main=True):
        self.url = url
        self.status = status
        self.status_text = "OK" if status == 200 else ""
        self.headers = headers or {}
        self._body = body
        self.lidos = 0
        self.main = main
        self.frame = None
        self.request = type("Req", (), {"is_navigation_request": lambda self: True})()

    def body(self):
        self.lidos += 1
        return self._body


class DownloadFalso:
    def __init__(self, url, path):
        self.url = url
        self._path = path
        self.cancelado = self.apagado = False

    def path(self):
        return self._path

    def cancel(self):
        self.cancelado = True

    def delete(self):
        self.apagado = True


class PaginaFalsa:
    """Imita o que o fetch usa do Playwright. `cenario` é a resposta da navegação ou um download."""

    def __init__(self, cenario, html="<html><body><h1>oi</h1></body></html>"):
        self.cenario = cenario
        self.html = html
        self.url = ""
        self.handlers = {}
        self.main_frame = object()

    def on(self, evento, fn):
        fn._pw_impl_instance_ = None  # como o Playwright: um builtin (list.append) quebra aqui
        self.handlers.setdefault(evento, []).append(fn)

    def _emitir(self, evento, valor):
        if evento == "response":
            valor.frame = self.main_frame if valor.main else object()
        for fn in self.handlers.get(evento, []):
            fn(valor)

    def set_extra_http_headers(self, h):
        pass

    def route(self, *a):
        pass

    def route_web_socket(self, *a):
        pass

    def goto(self, url, **kw):
        c = self.cenario
        if isinstance(c, BaseException):
            raise c
        if isinstance(c, tuple):  # (resposta da navegação ou None, download)
            nav, dl = c
            if nav is not None:
                self._emitir("response", nav)
            self._emitir("download", dl)
            raise Exception("Page.goto: Download is starting")
        self.url = c.url
        self._emitir("response", c)
        return c

    def content(self):
        return self.html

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
def robots_vistos(monkeypatch):
    vistos = []

    class Cache:
        def check(self, url, fetch):
            vistos.append(url)

        async def check_async(self, url, fetch):
            vistos.append(url)

    monkeypatch.setattr(robots, "shared_cache", lambda: Cache())
    import raspador.http

    monkeypatch.setattr(raspador.http, "resolve", lambda host: ["93.184.216.34"])
    return vistos


def _sessao(pagina, **kw):
    b = browser.BrowserSession(**kw)
    b._context = ContextoFalso(pagina)
    return b


def test_imagem_inline_volta_crua_com_status_e_headers(robots_vistos):
    nav = RespostaFalsa("https://ex.com/a.png", headers={"content-type": "image/png"}, body=PNG)
    r = _sessao(PaginaFalsa(nav)).fetch("https://ex.com/a.png")
    assert r.body == PNG and r.status == 200 and r.headers["content-type"] == "image/png"


def test_html_continua_vindo_do_dom_renderizado(robots_vistos):
    nav = RespostaFalsa("https://ex.com/p", headers={"content-type": "text/html"}, body=b"<p>cru</p>")
    r = _sessao(PaginaFalsa(nav)).fetch("https://ex.com/p")
    assert r.css("h1::text").get() == "oi" and nav.lidos == 0


def test_inline_com_tamanho_declarado_acima_do_teto_nem_le_o_corpo(robots_vistos):
    nav = RespostaFalsa(
        "https://ex.com/a.png", headers={"content-type": "image/png", "content-length": "5000"}, body=PNG
    )
    with pytest.raises(ResponseTooLarge):
        _sessao(PaginaFalsa(nav)).fetch("https://ex.com/a.png", max_bytes=1000)
    assert nav.lidos == 0


def test_anexo_vem_do_download_e_o_arquivo_e_apagado(robots_vistos, tmp_path):
    arq = tmp_path / "dl"
    arq.write_bytes(PDF)
    nav = RespostaFalsa("https://ex.com/a.pdf", headers={"content-type": "application/pdf"})
    dl = DownloadFalso("https://ex.com/a.pdf", str(arq))
    r = _sessao(PaginaFalsa((nav, dl))).fetch("https://ex.com/a.pdf")
    assert r.body == PDF and r.status == 200 and r.headers["content-type"] == "application/pdf"
    assert r.url == "https://ex.com/a.pdf"
    assert dl.apagado


def test_anexo_sem_resposta_de_navegacao_nao_inventa_status(robots_vistos, tmp_path):
    arq = tmp_path / "dl"
    arq.write_bytes(PDF)
    dl = DownloadFalso("https://ex.com/a.pdf", str(arq))
    r = _sessao(PaginaFalsa((None, dl))).fetch("https://ex.com/a.pdf")
    assert r.body == PDF and r.status == 0
    assert r.headers["content-type"] == "application/octet-stream"  # nunca tratado como texto


def test_anexo_nao_herda_status_de_outra_navegacao(robots_vistos, tmp_path):
    arq = tmp_path / "dl"
    arq.write_bytes(PDF)
    outra = RespostaFalsa("https://ex.com/p", headers={"content-type": "text/html"})
    dl = DownloadFalso("https://cdn.ex.net/a.pdf", str(arq))
    r = _sessao(PaginaFalsa((outra, dl))).fetch("https://ex.com/p")
    assert r.status == 0 and r.headers["content-type"] == "application/octet-stream"


async def test_mcp_texto_recusa_anexo_sem_content_type(site, monkeypatch):
    """O anexo sem resposta de navegação sai marcado como binário; o MCP não o converte em texto."""
    site({})

    async def aenter(self):
        self._is_alive = True
        return self

    async def aexit(self, *a):
        self._is_alive = False

    async def fetch(self, url, **kw):
        _, headers = browser._download_meta(None, DownloadFalso(url, None))
        return browser.build_response(url, PDF, 0, "", headers, {}, None)

    monkeypatch.setattr(m.AsyncBrowserSession, "__aenter__", aenter)
    monkeypatch.setattr(m.AsyncBrowserSession, "__aexit__", aexit)
    monkeypatch.setattr(m.AsyncBrowserSession, "fetch", fetch)
    async with Client(build_server()) as c:
        sid = json.loads(_textos(await c.call_tool("browser_open", {})))["session_id"]
        r = await c.call_tool("browser_fetch", {"session_id": sid, "url": "https://ex.com/a.pdf"})
    assert "RSP-M009" in _textos(r)


def test_anexo_redirecionado_para_rede_interna_nao_e_lido(robots_vistos, tmp_path):
    arq = tmp_path / "dl"
    arq.write_bytes(PDF)
    dl = DownloadFalso("http://10.0.0.5/segredo.pdf", str(arq))
    lidos = []
    b = _sessao(PaginaFalsa((None, dl)))
    orig = browser._download_bytes
    browser._download_bytes = lambda *a: lidos.append(a) or orig(*a)
    try:
        with pytest.raises(RedirectBlocked):
            b.fetch("https://ex.com/a.pdf")
    finally:
        browser._download_bytes = orig
    assert lidos == [] and dl.cancelado and dl.apagado


def test_anexo_redirecionado_passa_pelo_robots_da_url_final(robots_vistos, tmp_path):
    arq = tmp_path / "dl"
    arq.write_bytes(PDF)
    dl = DownloadFalso("https://cdn.ex.net/a.pdf", str(arq))
    r = _sessao(PaginaFalsa((None, dl))).fetch("https://ex.com/a.pdf")
    assert "https://cdn.ex.net/a.pdf" in robots_vistos and r.url == "https://cdn.ex.net/a.pdf"


def test_anexo_acima_do_teto_e_recusado_e_apagado(robots_vistos, tmp_path):
    arq = tmp_path / "dl"
    arq.write_bytes(b"x" * 5000)
    dl = DownloadFalso("https://ex.com/a.pdf", str(arq))
    with pytest.raises(ResponseTooLarge):
        _sessao(PaginaFalsa((None, dl))).fetch("https://ex.com/a.pdf", max_bytes=1000)
    assert dl.apagado


def test_anexo_com_tamanho_declarado_acima_do_teto_e_cancelado_sem_esperar(robots_vistos, tmp_path):
    nav = RespostaFalsa("https://ex.com/a.pdf", headers={"content-length": "5000"})
    esperou = []
    dl = DownloadFalso("https://ex.com/a.pdf", None)
    dl.path = lambda: esperou.append(1)
    with pytest.raises(ResponseTooLarge):
        _sessao(PaginaFalsa((nav, dl))).fetch("https://ex.com/a.pdf", max_bytes=1000)
    assert esperou == [] and dl.cancelado and dl.apagado


def test_erro_de_navegacao_que_nao_e_download_sobe(robots_vistos):
    with pytest.raises(TimeoutError):
        _sessao(PaginaFalsa(TimeoutError("Page.goto: Timeout 30000ms exceeded"))).fetch("https://ex.com/p")


# --- assíncrono ---------------------------------------------------------------------------------------------------


class PaginaFalsaAsync(PaginaFalsa):
    async def set_extra_http_headers(self, h):
        pass

    async def route(self, *a):
        pass

    async def route_web_socket(self, *a):
        pass

    async def goto(self, url, **kw):
        return PaginaFalsa.goto(self, url, **kw)

    async def content(self):
        return self.html

    async def close(self):
        pass


class ContextoFalsoAsync(ContextoFalso):
    async def new_page(self):
        return self.pagina

    async def cookies(self):
        return []


class DownloadFalsoAsync(DownloadFalso):
    def __init__(self, url, path, demora=0.0):
        super().__init__(url, path)
        self.demora = demora

    async def path(self):
        await asyncio.sleep(self.demora)
        return self._path

    async def cancel(self):
        self.cancelado = True

    async def delete(self):
        self.apagado = True


class RespostaFalsaAsync(RespostaFalsa):
    async def body(self):
        self.lidos += 1
        return self._body


def _sessao_async(pagina):
    b = browser.AsyncBrowserSession()
    b._context = ContextoFalsoAsync(pagina)
    return b


async def test_async_imagem_inline_volta_crua(robots_vistos):
    nav = RespostaFalsaAsync("https://ex.com/a.png", headers={"content-type": "image/png"}, body=PNG)
    r = await _sessao_async(PaginaFalsaAsync(nav)).fetch("https://ex.com/a.png")
    assert r.body == PNG


async def test_async_anexo_vem_do_download(robots_vistos, tmp_path):
    arq = tmp_path / "dl"
    arq.write_bytes(PDF)
    dl = DownloadFalsoAsync("https://ex.com/a.pdf", str(arq))
    r = await _sessao_async(PaginaFalsaAsync((None, dl))).fetch("https://ex.com/a.pdf")
    assert r.body == PDF and dl.apagado


async def test_async_download_que_nao_termina_no_timeout_e_cancelado(robots_vistos, tmp_path):
    dl = DownloadFalsoAsync("https://ex.com/a.pdf", str(tmp_path / "x"), demora=5)
    with pytest.raises(TimeoutError):
        await _sessao_async(PaginaFalsaAsync((None, dl))).fetch("https://ex.com/a.pdf", timeout=100)
    assert dl.cancelado and dl.apagado


class PaginaComDownloadNaFila(PaginaFalsa):
    """Como no flake do CI: o `goto` levanta "Download is starting" antes de o handler `download` rodar; o evento
    só chega quando algo bombeia a fila do dispatcher. Um `wait_for_event` registrado agora nunca o veria."""

    def __init__(self, dl, bombeadas_ate_chegar=1):
        super().__init__(None)
        self.dl = dl
        self.faltam = bombeadas_ate_chegar
        self.esperas = 0

    def goto(self, url, **kw):
        raise Exception("Page.goto: Download is starting")

    def wait_for_event(self, *a, **kw):
        raise AssertionError("wait_for_event perde o evento que já está na fila")

    def wait_for_timeout(self, ms):
        self.esperas += 1
        if self.dl is not None:
            self.faltam -= 1
            if self.faltam == 0:
                self._emitir("download", self.dl)


class PaginaComDownloadNaFilaAsync(PaginaComDownloadNaFila):
    async def goto(self, url, **kw):
        super().goto(url, **kw)

    async def wait_for_timeout(self, ms):
        super().wait_for_timeout(ms)

    async def set_extra_http_headers(self, h):
        pass

    async def route(self, *a):
        pass

    async def route_web_socket(self, *a):
        pass

    async def close(self):
        pass


def test_download_com_handler_ainda_na_fila_nao_espera_o_timeout(robots_vistos, tmp_path):
    arq = tmp_path / "dl"
    arq.write_bytes(PDF)
    pagina = PaginaComDownloadNaFila(DownloadFalso("https://ex.com/a.pdf", str(arq)), bombeadas_ate_chegar=3)
    r = _sessao(pagina).fetch("https://ex.com/a.pdf")
    assert r.body == PDF and pagina.esperas == 3


def test_download_que_nunca_chega_falha_no_timeout_do_playwright(robots_vistos, monkeypatch):
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    from raspador import erros

    relogio = [0.0]
    monkeypatch.setattr(browser.time, "monotonic", lambda: relogio[0])
    pagina = PaginaComDownloadNaFila(None)
    pagina_espera = pagina.wait_for_timeout

    def espera(ms):  # o relógio anda o que a espera "demorou", inclusive além do nominal
        relogio[0] += 0.08
        pagina_espera(ms)

    pagina.wait_for_timeout = espera
    with pytest.raises(PlaywrightTimeout, match="download não começou") as exc:
        _sessao(pagina).fetch("https://ex.com/a.pdf", timeout=200)
    assert pagina.esperas == 3  # 0,08 s por espera: passa de 200 ms na terceira, não na quarta nominal
    f = erros.descrever(exc.value, "cli")
    assert f is not None and f.code == "RSP-B002"  # navegador, não "falha de rede"


async def test_async_download_com_handler_ainda_na_fila(robots_vistos, tmp_path):
    arq = tmp_path / "dl"
    arq.write_bytes(PDF)
    pagina = PaginaComDownloadNaFilaAsync(DownloadFalsoAsync("https://ex.com/a.pdf", str(arq)), bombeadas_ate_chegar=2)
    r = await _sessao_async(pagina).fetch("https://ex.com/a.pdf")
    assert r.body == PDF and pagina.esperas == 2


# --- MCP: corpo binário não vira texto ------------------------------------------------------------------------------


def _textos(r):
    return "\n".join(c.text for c in r.content if getattr(c, "type", "") == "text")


async def test_mcp_make_request_recusa_corpo_binario(site):
    site(
        {
            "https://ex.com/robots.txt": (200, "", {}),
            "https://ex.com/a.pdf": (200, PDF, {"Content-Type": "application/pdf"}),
        }
    )
    async with Client(build_server()) as c:
        r = await c.call_tool("make_request", {"url": "https://ex.com/a.pdf"})
    assert r.is_error and "RSP-M009" in _textos(r)


async def test_mcp_make_request_aceita_texto_puro_e_json(site):
    site(
        {
            "https://ex.com/robots.txt": (200, "", {}),
            "https://ex.com/a.txt": (200, "linha", {"Content-Type": "text/plain"}),
            "https://ex.com/a.json": (200, '{"a": 1}', {"Content-Type": "application/json"}),
        }
    )
    async with Client(build_server()) as c:
        for url in ("https://ex.com/a.txt", "https://ex.com/a.json"):
            r = await c.call_tool("make_request", {"url": url, "format": "text"})
            assert not r.is_error, _textos(r)


async def test_mcp_browser_fetch_recusa_corpo_binario(site, monkeypatch):
    site({})

    async def aenter(self):
        self._is_alive = True
        return self

    async def aexit(self, *a):
        self._is_alive = False

    async def fetch(self, url, **kw):
        return browser.build_response(url, PNG, 200, "OK", {"content-type": "image/png"}, {}, None)

    monkeypatch.setattr(m.AsyncBrowserSession, "__aenter__", aenter)
    monkeypatch.setattr(m.AsyncBrowserSession, "__aexit__", aexit)
    monkeypatch.setattr(m.AsyncBrowserSession, "fetch", fetch)
    async with Client(build_server()) as c:
        sid = json.loads(_textos(await c.call_tool("browser_open", {})))["session_id"]
        r = await c.call_tool("browser_fetch", {"session_id": sid, "url": "https://ex.com/a.png"})
    assert r.is_error and "RSP-M009" in _textos(r)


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


def _servir_arquivos(route):
    if route.request.url.endswith(".png"):
        route.fulfill(status=200, body=PNG, content_type="image/png")
    else:
        route.fulfill(
            status=200,
            body=PDF,
            headers={"content-type": "application/pdf", "content-disposition": 'attachment; filename="a.pdf"'},
        )


async def _servir_arquivos_async(route):
    if route.request.url.endswith(".png"):
        await route.fulfill(status=200, body=PNG, content_type="image/png")
    else:
        await route.fulfill(
            status=200,
            body=PDF,
            headers={"content-type": "application/pdf", "content-disposition": 'attachment; filename="a.pdf"'},
        )


@chromium
def test_chromium_real_imagem_e_anexo(site):
    site({"https://ex.com/robots.txt": ROBOTS})
    with browser.BrowserSession() as b:
        png = b.fetch("https://ex.com/a.png", page_setup=lambda p: p.route("**/*", _servir_arquivos))
        pdf = b.fetch("https://ex.com/a.pdf", page_setup=lambda p: p.route("**/*", _servir_arquivos))
    assert png.body == PNG and png.status == 200
    assert pdf.body == PDF and pdf.headers.get("content-type") == "application/pdf"


@chromium
async def test_chromium_real_imagem_e_anexo_async(site):
    site({"https://ex.com/robots.txt": ROBOTS})

    async def setup(page):
        await page.route("**/*", _servir_arquivos_async)

    async with browser.AsyncBrowserSession() as b:
        png = await b.fetch("https://ex.com/a.png", page_setup=setup)
        pdf = await b.fetch("https://ex.com/a.pdf", page_setup=setup)
    assert png.body == PNG and png.status == 200
    assert pdf.body == PDF and pdf.headers.get("content-type") == "application/pdf"
