"""Redirect seguido pelo Chromium passa pela guarda de rede antes do GET.

O `page.route` do Playwright só vê a primeira URL de uma cadeia de redirects: o driver continua os saltos 3xx sozinho
(`Fetch.continueRequest`) antes de o Python saber deles. A guarda que vale para os saltos é o proxy de saída local
(`raspador.egress`), por onde o contexto do navegador manda todo o tráfego.

Os testes com Chromium real usam um servidor "canário" em 127.0.0.1 que conta acessos: o redirect aponta para ele,
e o teste trava se o canário recebeu qualquer requisição.
"""

import http.server
import socket
import threading

import pytest

from raspador import browser
from raspador.http import RedirectBlocked

# --- decisão do proxy de saída (sem rede) ----------------------------------------------------------------------------


@pytest.fixture
def dns(monkeypatch):
    import raspador.http

    tabela: dict[str, list[str]] = {}

    def resolve(host):
        if host not in tabela:
            raise socket.gaierror("NXDOMAIN")
        return tabela[host]

    monkeypatch.setattr(raspador.http, "resolve", resolve)
    return tabela


@pytest.mark.parametrize(
    ("host", "motivo"),
    [
        ("169.254.169.254", "interno"),
        ("10.0.0.5", "interno"),
        ("::1", "interno"),
        ("::ffff:10.0.0.5", "interno"),
        ("localhost", "interno"),
        ("api.localhost", "interno"),
        ("interno.test", "interno"),  # nome que resolve para rede privada
        ("misto.test", "interno"),  # um dos IPs é interno: recusa
        ("anuncio.test", "bloqueado"),
        ("sub.anuncio.test", "bloqueado"),
        ("nxdomain.test", "dns"),
    ],
)
def test_veredito_recusa(dns, host, motivo):
    dns.update({"interno.test": ["10.1.2.3"], "misto.test": ["93.184.216.34", "192.168.0.1"]})
    assert browser.egress_verdict(host, "ex.com", frozenset({"anuncio.test"})) == (motivo, [])


def test_veredito_libera_publico_com_os_ips_checados(dns):
    dns["pub.test"] = ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"]
    assert browser.egress_verdict("PUB.test.", "ex.com") == (
        "ok",
        ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"],
    )
    assert browser.egress_verdict("93.184.216.34", "ex.com") == ("ok", ["93.184.216.34"])


def test_veredito_alvo_e_allow_private_liberam_a_rede_interna(dns):
    dns["intranet.corp"] = ["10.0.0.9"]
    assert browser.egress_verdict("intranet.corp", "intranet.corp") == ("ok", ["10.0.0.9"])
    assert browser.egress_verdict("127.0.0.1", "127.0.0.1") == ("ok", ["127.0.0.1"])
    assert browser.egress_verdict("intranet.corp", "ex.com", allow_private=True) == ("ok", ["10.0.0.9"])
    assert browser.egress_verdict("169.254.169.254", "ex.com", allow_private=True) == ("ok", ["169.254.169.254"])
    # domínio bloqueado continua bloqueado com allow_private
    assert browser.egress_verdict("anuncio.test", "ex.com", frozenset({"anuncio.test"}), True) == ("bloqueado", [])


def test_veredito_do_alvo_usa_os_ips_fixados_e_nao_resolve_de_novo(dns):
    """DNS rebinding no alvo: depois do pin, o alvo passou a apontar para 127.0.0.1; o proxy segue no IP fixado."""
    dns["evil.test"] = ["127.0.0.1"]
    assert browser.egress_verdict("evil.test", "evil.test", target_ips=["93.184.216.34"]) == ("ok", ["93.184.216.34"])
    assert browser.egress_verdict("EVIL.test.", "evil.test", target_ips=["93.184.216.34"]) == ("ok", ["93.184.216.34"])
    assert browser.egress_verdict("evil.test", "evil.test", target_ips=[]) == ("dns", [])  # alvo sem DNS no pin
    # outro host continua resolvendo e sendo checado
    assert browser.egress_verdict("outro.test", "evil.test", target_ips=["93.184.216.34"]) == ("dns", [])


def test_pin_target(dns):
    from raspador.http import InternalAddressBlocked

    dns.update({"pub.test": ["93.184.216.34"], "interno.test": ["10.0.0.5"], "localhost": ["127.0.0.1"]})
    assert browser.pin_target("https://pub.test/x", require_public=True) == ["93.184.216.34"]
    assert browser.pin_target("http://interno.test/") == ["10.0.0.5"]  # biblioteca: o alvo é escolha sua
    assert browser.pin_target("http://127.0.0.1:8080/") == ["127.0.0.1"]
    assert browser.pin_target("http://nxdomain.test/") == []
    for url in ("http://interno.test/", "http://localhost/", "http://169.254.169.254/", "http://a.localhost/"):
        with pytest.raises(InternalAddressBlocked):
            browser.pin_target(url, require_public=True)


def test_public_target_so_vale_sem_allow_private():
    assert browser.BrowserSession(public_target=True)._public_target is True
    assert browser.BrowserSession(public_target=True, allow_private=True)._public_target is False
    assert browser.BrowserSession()._public_target is False


def test_mcp_abre_navegador_com_alvo_publico():
    import inspect

    import raspador.mcp_server as m

    assert "public_target=True" in inspect.getsource(m.build_server)


def test_launch_restringe_webrtc_ao_proxy():
    assert browser.BrowserSession()._launch_kwargs()["args"] == [
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"
    ]


def test_fetches_simultaneos_nao_trocam_os_ips_fixados(dns):
    """Spider async: fetch A (evil.test) e fetch B (intranet) em curso ao mesmo tempo. A página de A nunca recebe
    os IPs internos de B, e o nome de B continua isento só para os IPs dele."""
    dns.update({"evil.test": ["93.184.216.34"], "wiki.corp": ["10.0.0.9"]})
    s = browser.BrowserSession()
    s._egress = object()  # type: ignore[assignment]  # só para o _pin fixar (sem rede)
    a = s._pin("http://evil.test/")
    b = s._pin("http://wiki.corp/")
    dns.update({"evil.test": ["127.0.0.1"]})  # rebinding de A depois do pin
    assert s._verdict("evil.test") == ("ok", ["93.184.216.34"])
    assert s._verdict("wiki.corp") == ("ok", ["10.0.0.9"])
    s._unpin(b)
    assert s._verdict("wiki.corp") == ("interno", [])  # B terminou: o nome dele volta à checagem completa
    assert s._verdict("evil.test") == ("ok", ["93.184.216.34"])
    s._unpin(a)
    assert s._verdict("evil.test") == ("interno", [])
    assert s._pins == {}


def test_pin_conta_fetches_do_mesmo_alvo(dns):
    dns["pub.test"] = ["93.184.216.34"]
    s = browser.BrowserSession()
    s._egress = object()  # type: ignore[assignment]
    k1, k2 = s._pin("https://pub.test/a"), s._pin("https://PUB.test./b")
    assert k1 == k2 == "pub.test"
    s._unpin(k1)
    assert s._verdict("pub.test") == ("ok", ["93.184.216.34"])  # o segundo fetch ainda está em curso
    s._unpin(k2)
    assert s._pins == {}


def test_popups_rastreados_pela_pagina_de_origem():
    class Pagina:
        def __init__(self):
            self.handlers = {}

        def on(self, evento, fn):
            self.handlers[evento] = fn

    raiz, filho, neto = Pagina(), Pagina(), Pagina()
    out: list = []
    browser._track_popups(raiz, out)
    raiz.handlers["popup"](filho)
    filho.handlers["popup"](neto)
    assert out == [filho, neto]


def test_veredito_erro_inesperado_no_dns_propaga(monkeypatch):
    """O proxy trata a exceção como recusa (falha fechada); o veredito não a engole como "liberado"."""
    import raspador.http

    def quebra(host):
        raise RuntimeError("resolvedor quebrado")

    monkeypatch.setattr(raspador.http, "resolve", quebra)
    with pytest.raises(RuntimeError):
        browser.egress_verdict("pub.test", "ex.com")


@pytest.mark.parametrize(
    "cdp", ["ws://127.0.0.1:9222/devtools/browser/x", "http://localhost:9222", "http://[::1]:9222"]
)
def test_cdp_no_loopback_e_compativel(cdp):
    browser.check_egress_compatible(cdp, None)


def test_cdp_na_rede_privada_e_recusado_sem_abrir_navegador():
    from raspador.policy import PolicyError

    with pytest.raises(PolicyError) as exc:
        browser.BrowserSession(cdp_url="http://192.168.0.10:9222")
    assert exc.value.code == "RSP-B003"


@pytest.mark.parametrize("proxy", ["socks4://p.test:1080", "socks4a://p.test:1080"])
def test_proxy_socks4_e_recusado_no_navegador(proxy):
    from raspador.policy import PolicyError

    with pytest.raises(PolicyError) as exc:
        browser.BrowserSession(proxy=proxy)
    assert exc.value.code == "RSP-B003"


@pytest.mark.parametrize(
    "proxy", ["http://p.test:8080", "https://p.test:8443", "socks5://p.test:1080", "socks5h://p.test:1080"]
)
def test_proxy_encadeavel_e_aceito(proxy):
    browser.BrowserSession(proxy=proxy)


def test_contexto_sai_pelo_proxy_de_saida_com_loopback_incluido():
    s = browser.BrowserSession()
    assert "proxy" not in s._context_kwargs()  # sem __enter__, nada iniciado
    s._egress_conf = {"server": "http://127.0.0.1:1", "username": "u", "password": "p", "bypass": "<-loopback>"}
    kw = s._context_kwargs()
    assert kw["proxy"]["bypass"] == "<-loopback>" and kw["proxy"]["server"].startswith("http://127.0.0.1:")


def test_recusa_interna_vira_rsp_n002():
    s = browser.BrowserSession()

    class Falso:
        def __init__(self, recusas):
            self.recusas = recusas

        def take_refusals(self):
            out, self.recusas = self.recusas, []
            return out

    s._egress = Falso([("http://127.0.0.1:9/meta-data", "interno")])  # type: ignore[assignment]
    with pytest.raises(RedirectBlocked) as exc:
        s._refused_error(RuntimeError("net::ERR_EMPTY_RESPONSE at https://ex.com/p"))
    assert exc.value.code == "RSP-N002"
    s._egress = Falso([("https://anuncio.test:443/", "bloqueado")])  # type: ignore[assignment]
    s._refused_error(RuntimeError("net::ERR_TUNNEL_CONNECTION_FAILED"))  # não é rede interna: erro original segue
    s._egress = Falso([("https://10.0.0.1:443/", "interno")])  # type: ignore[assignment]
    s._refused_error(RuntimeError("Timeout 30000ms exceeded"))  # outro erro: não é mascarado como N002


@pytest.mark.parametrize(
    ("valor", "esperado"),
    [
        ("ex.com:443", ("ex.com", 443)),
        ("[::1]:8080", ("::1", 8080)),
        ("EX.com.", ("ex.com", 80)),
        ("[::1]", ("::1", 80)),
    ],
)
def test_split_hostport(valor, esperado):
    from raspador.egress import _split_hostport

    assert _split_hostport(valor, 80) == esperado


@pytest.mark.parametrize("valor", ["::1:80", "ex.com:0", "ex.com:99999", ":80", "[::1]x", "ex.com:abc"])
def test_split_hostport_recusa_malformado(valor):
    from raspador.egress import _split_hostport

    with pytest.raises(ValueError):
        _split_hostport(valor, 80)


# --- Chromium real + porta local (CI) -------------------------------------------------------------------------------


def _pode_abrir_porta_local() -> bool:
    try:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
        return True
    except OSError:
        return False


def _chromium_abre() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            p.chromium.launch(headless=True).close()
        return True
    except Exception:
        return False


localnet = pytest.mark.skipif(not _pode_abrir_porta_local(), reason="sandbox bloqueia porta local (EPERM)")
chromium = pytest.mark.skipif(not _chromium_abre(), reason="Chromium não abre neste ambiente")
ROBOTS = (200, "User-agent: *\nAllow: /\n", {})


_PADRAO = (200, {"Content-Type": "text/html"}, b"<html><body><p id='canario'>segredo interno</p></body></html>")


class _Canario:
    """Servidor HTTP em 127.0.0.1 que anota cada requisição recebida. `rotas` troca a resposta de um caminho por
    (status, headers, corpo); sem rota, responde a página do canário."""

    def __init__(self, rotas: dict[str, tuple[int, dict[str, str], bytes]] | None = None) -> None:
        self.acessos: list[str] = []
        self.rotas = rotas if rotas is not None else {}
        dono = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                dono.acessos.append(self.path)
                status, headers, corpo = dono.rotas.get(self.path, _PADRAO)
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(corpo)))
                self.end_headers()
                self.wfile.write(corpo)

            def log_message(self, format, *args):  # noqa: A002 (nome da assinatura da base)
                pass

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.porta = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def url(self, caminho: str = "/meta-data", host: str = "127.0.0.1") -> str:
        return f"http://{host}:{self.porta}{caminho}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def canario():
    c = _Canario()
    yield c
    c.close()


PAGINA_FETCH = b"""<html><body><p id='ok'>pagina</p><script>
fetch('/redir').catch(() => {}).finally(() => document.body.setAttribute('data-pronto', '1'));
</script></body></html>"""


@pytest.fixture
def site_local(canario):
    """Cenário 2: página em `http://localhost:<porta>` cujo `fetch('/redir')` (mesmo host, permitido) recebe 302
    para o canário em 127.0.0.1 (outro host, interno). Origem em loopback: o Local Network Access do Chromium não
    interfere, e quem precisa barrar o salto é a guarda do raspador. (Com a página numa origem pública, o próprio
    Chromium recusa o `fetch` para loopback, e o teste não travaria nada.)"""
    pagina = _Canario(
        {
            "/p": (200, {"Content-Type": "text/html"}, PAGINA_FETCH),
            "/redir": (302, {"Location": canario.url("/api")}, b""),
        }
    )
    yield pagina
    pagina.close()


def _rotas_navegacao(destino: str):
    """`https://ex.com/p` responde 302 para `destino` (cenário 1: navegação principal)."""

    def rota(route):
        if route.request.url.startswith("https://ex.com/"):
            route.fulfill(status=302, headers={"location": destino})
        else:
            route.fallback()

    async def rota_async(route):
        if route.request.url.startswith("https://ex.com/"):
            await route.fulfill(status=302, headers={"location": destino})
        else:
            await route.fallback()

    return rota, rota_async


@chromium
@localnet
def test_redirect_da_navegacao_para_interno_nao_chega_ao_destino(site, canario):
    site({"https://ex.com/robots.txt": ROBOTS})
    rota, _ = _rotas_navegacao(canario.url())
    with browser.BrowserSession() as b, pytest.raises(RedirectBlocked) as exc:
        b.fetch("https://ex.com/p", page_setup=lambda p: p.route("**/*", rota))
    assert exc.value.code == "RSP-N002"
    assert canario.acessos == []  # o GET interno nem saiu


@chromium
@localnet
async def test_redirect_da_navegacao_para_interno_async(site, canario):
    site({"https://ex.com/robots.txt": ROBOTS})
    _, rota = _rotas_navegacao(canario.url())

    async def setup(page):
        await page.route("**/*", rota)

    async with browser.AsyncBrowserSession() as b:
        with pytest.raises(RedirectBlocked):
            await b.fetch("https://ex.com/p", page_setup=setup)
    assert canario.acessos == []


def _dns_local(monkeypatch) -> None:
    """O `site` instala um DNS falso (tudo público); o alvo `localhost` precisa chegar ao servidor local de verdade."""
    import raspador.http

    monkeypatch.setattr(
        raspador.http, "resolve", lambda host: ["127.0.0.1"] if host == "localhost" else ["93.184.216.34"]
    )


@chromium
@localnet
def test_redirect_de_fetch_da_pagina_para_interno_nao_chega_ao_destino(site, canario, site_local, monkeypatch):
    alvo = site_local.url("/p", host="localhost")
    site({site_local.url("/robots.txt", host="localhost"): ROBOTS})
    _dns_local(monkeypatch)
    with browser.BrowserSession() as b:
        r = b.fetch(alvo, wait_selector="body[data-pronto]")
    assert r.css("#ok::text").get() == "pagina"
    assert "/redir" in site_local.acessos  # o fetch saiu e recebeu o 302
    assert canario.acessos == []  # o salto para o interno não


@chromium
@localnet
async def test_redirect_de_fetch_da_pagina_para_interno_async(site, canario, site_local, monkeypatch):
    alvo = site_local.url("/p", host="localhost")
    site({site_local.url("/robots.txt", host="localhost"): ROBOTS})
    _dns_local(monkeypatch)
    async with browser.AsyncBrowserSession() as b:
        r = await b.fetch(alvo, wait_selector="body[data-pronto]")
    assert r.css("#ok::text").get() == "pagina"
    assert "/redir" in site_local.acessos
    assert canario.acessos == []


@chromium
@localnet
@chromium
@localnet
def test_alvo_e_resolvido_uma_vez_so_por_fetch(site, canario, monkeypatch):
    """O proxy usa o IP fixado no início do fetch para o alvo, inclusive nos recursos da própria página: um DNS que
    troca de resposta depois (rebinding) não é consultado de novo."""
    import raspador.http

    canario.rotas["/p"] = (
        200,
        {"Content-Type": "text/html"},
        b"<html><body><script>fetch('/x').finally(() => document.body.setAttribute('data-pronto', '1'));"
        b"</script></body></html>",
    )
    alvo = f"http://alvo.test:{canario.porta}"
    site({f"{alvo}/robots.txt": ROBOTS})
    consultas: list[str] = []

    def resolve(host):
        consultas.append(host)
        return ["127.0.0.1"]

    monkeypatch.setattr(raspador.http, "resolve", resolve)
    with browser.BrowserSession() as b:
        b.fetch(f"{alvo}/p", wait_selector="body[data-pronto]")
    assert canario.acessos == ["/p", "/x"]
    assert consultas.count("alvo.test") == 1


@chromium
@localnet
def test_popup_aberto_pelo_fetch_fecha_junto(site, canario):
    canario.rotas["/p"] = (
        200,
        {"Content-Type": "text/html"},
        b"<html><body><script>window.open('/popup');</script></body></html>",
    )
    site({f"http://127.0.0.1:{canario.porta}/robots.txt": ROBOTS})
    with browser.BrowserSession() as b:
        b.fetch(canario.url("/p"), wait=500)
        assert b._context.pages == []


@chromium
@localnet
def test_webrtc_nao_manda_udp_para_a_rede_interna(site):
    """STUN para 127.0.0.1 sairia por UDP, fora de qualquer proxy; com a política do WebRTC só via proxy, nada sai."""
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind(("127.0.0.1", 0))
    udp.settimeout(0.2)
    porta = udp.getsockname()[1]
    pagina = f"""<html><body><script>
    const pc = new RTCPeerConnection({{iceServers: [{{urls: 'stun:127.0.0.1:{porta}'}}]}});
    pc.createDataChannel('x');
    pc.createOffer().then(o => pc.setLocalDescription(o));
    setTimeout(() => document.body.setAttribute('data-pronto', '1'), 1500);
    </script></body></html>"""

    def rota(route):
        route.fulfill(status=200, body=pagina, content_type="text/html")

    site({"https://ex.com/robots.txt": ROBOTS})
    try:
        with browser.BrowserSession() as b:
            b.fetch("https://ex.com/p", wait_selector="body[data-pronto]", page_setup=lambda p: p.route("**/*", rota))
        recebidos = []
        try:
            while True:
                recebidos.append(udp.recv(2048))
        except TimeoutError:
            pass
    finally:
        udp.close()
    assert recebidos == []


@chromium
@localnet
def test_allow_private_segue_o_redirect_interno(site, canario):
    """Com `allow_private`, a intranet é permitida: o proxy encaminha o salto e a página chega."""
    site({"https://ex.com/robots.txt": ROBOTS, f"http://127.0.0.1:{canario.porta}/robots.txt": ROBOTS})
    rota, _ = _rotas_navegacao(canario.url())
    with browser.BrowserSession(allow_private=True) as b:
        r = b.fetch("https://ex.com/p", page_setup=lambda p: p.route("**/*", rota))
    assert canario.acessos == ["/meta-data"]
    assert r.css("#canario::text").get() == "segredo interno"


@chromium
@localnet
def test_pagina_real_carrega_pelo_proxy_de_saida(site, canario):
    """Alvo é o próprio host local: a navegação passa pelo proxy (HTTP em texto) e chega."""
    site({f"http://127.0.0.1:{canario.porta}/robots.txt": ROBOTS})
    with browser.BrowserSession() as b:
        r = b.fetch(canario.url("/pagina"))
        r2 = b.fetch(canario.url("/outra"))  # segunda requisição: conexão nova, mesmo destino
    assert r.status == 200 and r.css("#canario::text").get() == "segredo interno"
    assert r2.status == 200
    assert canario.acessos == ["/pagina", "/outra"]


# --- proxy de saída sem Chromium (porta local) ----------------------------------------------------------------------


class _Ouvinte:
    """Servidor TCP cru: anota cada conexão aceita e o que chegou nela; responde `resposta` e fecha."""

    def __init__(self, resposta: bytes = b"") -> None:
        self.recebido: list[bytes] = []
        self.resposta = resposta
        self._sock = socket.socket()
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen()
        self.porta = self._sock.getsockname()[1]
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        while True:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(2)
                dados = b""
                try:
                    while b"\r\n\r\n" not in dados and (parte := conn.recv(4096)):
                        dados += parte
                except OSError:
                    pass
                self.recebido.append(dados)
                if self.resposta:
                    conn.sendall(self.resposta)

    def close(self) -> None:
        self._sock.close()


def _proxy(verdict, upstream=None):
    from raspador.egress import EgressProxy

    p = EgressProxy(verdict, upstream)
    conf = p.start()
    return p, conf


def _auth(conf) -> str:
    import base64

    return "Basic " + base64.b64encode(f"{conf['username']}:{conf['password']}".encode()).decode()


def _troca(porta: int, dados: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", porta), timeout=5) as c:
        c.sendall(dados)
        out = b""
        try:
            while parte := c.recv(65536):
                out += parte
        except TimeoutError:
            pass
        return out


RESPOSTA_OK = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: keep-alive\r\nKeep-Alive: timeout=5\r\n\r\nok"


@localnet
def test_proxy_sem_credencial_responde_407_e_nao_conecta():
    destino = _Ouvinte(RESPOSTA_OK)
    p, conf = _proxy(lambda h: ("ok", ["127.0.0.1"]))
    try:
        out = _troca(p.port, f"GET http://x.test:{destino.porta}/ HTTP/1.1\r\nHost: x.test\r\n\r\n".encode())
        errada = _troca(
            p.port,
            f"GET http://x.test:{destino.porta}/ HTTP/1.1\r\nProxy-Authorization: Basic eDp5\r\n\r\n".encode(),
        )
    finally:
        p.stop()
        destino.close()
    assert out.startswith(b"HTTP/1.1 407") and errada.startswith(b"HTTP/1.1 407")
    assert destino.recebido == []


@localnet
def test_proxy_recusa_sem_abrir_conexao_com_o_destino():
    destino = _Ouvinte(RESPOSTA_OK)
    p, conf = _proxy(lambda h: ("interno", []))
    try:
        auth = _auth(conf)
        tunel = _troca(
            p.port, f"CONNECT 127.0.0.1:{destino.porta} HTTP/1.1\r\nProxy-Authorization: {auth}\r\n\r\n".encode()
        )
        texto = _troca(
            p.port, f"GET http://127.0.0.1:{destino.porta}/x HTTP/1.1\r\nProxy-Authorization: {auth}\r\n\r\n".encode()
        )
        recusas = p.take_refusals()
    finally:
        p.stop()
        destino.close()
    assert tunel.startswith(b"HTTP/1.1 403")
    assert texto == b""  # fechada sem resposta
    assert destino.recebido == []
    assert [m for _, m in recusas] == ["interno", "interno"]
    assert recusas[1][0] == f"http://127.0.0.1:{destino.porta}/x"


@localnet
def test_proxy_veredito_que_quebra_recusa():
    destino = _Ouvinte(RESPOSTA_OK)

    def quebra(h):
        raise RuntimeError("x")

    p, conf = _proxy(quebra)
    try:
        out = _troca(
            p.port,
            f"CONNECT 127.0.0.1:{destino.porta} HTTP/1.1\r\nProxy-Authorization: {_auth(conf)}\r\n\r\n".encode(),
        )
    finally:
        p.stop()
        destino.close()
    assert out.startswith(b"HTTP/1.1 403") and destino.recebido == []


@localnet
def test_proxy_http_conecta_ao_ip_checado_e_forca_uma_requisicao_por_conexao():
    destino = _Ouvinte(RESPOSTA_OK)
    vistos = []

    def verdict(h):
        vistos.append(h)
        return "ok", ["127.0.0.1"]  # o nome "nome.test" não existe: só o IP checado é usado

    p, conf = _proxy(verdict)
    try:
        out = _troca(
            p.port,
            (
                f"GET http://nome.test:{destino.porta}/a?b=1 HTTP/1.1\r\nHost: nome.test\r\n"
                f"Proxy-Authorization: {_auth(conf)}\r\nProxy-Connection: keep-alive\r\nConnection: keep-alive\r\n\r\n"
            ).encode(),
        )
    finally:
        p.stop()
        destino.close()
    assert vistos == ["nome.test"]
    pedido = destino.recebido[0].decode()
    assert pedido.startswith("GET /a?b=1 HTTP/1.1\r\n")
    assert "Proxy-Authorization" not in pedido and conf["password"] not in pedido
    assert "keep-alive" not in pedido.lower() and "Connection: close" in pedido
    assert out.startswith(b"HTTP/1.1 200 OK") and out.endswith(b"ok")
    assert b"Connection: close" in out and b"keep-alive" not in out.lower()


@localnet
def test_proxy_connect_vira_tunel_cru():
    destino = _Ouvinte(b"PONG")
    p, conf = _proxy(lambda h: ("ok", ["127.0.0.1"]))
    try:
        out = _troca(
            p.port,
            f"CONNECT nome.test:{destino.porta} HTTP/1.1\r\nProxy-Authorization: {_auth(conf)}\r\n\r\n".encode()
            + b"PING\r\n\r\n",
        )
    finally:
        p.stop()
        destino.close()
    assert out == b"HTTP/1.1 200 Connection Established\r\n\r\nPONG"
    assert destino.recebido == [b"PING\r\n\r\n"]


@localnet
def test_proxy_encadeia_no_proxy_do_usuario_com_a_credencial_dele():
    from urllib.parse import quote

    upstream = _Ouvinte(RESPOSTA_OK)
    senha = "s3nh@:/up"
    p, conf = _proxy(
        lambda h: ("ok", ["93.184.216.34"]), f"http://u:{quote(senha, safe='')}@127.0.0.1:{upstream.porta}"
    )
    try:
        out = _troca(
            p.port,
            f"GET http://pub.test/x HTTP/1.1\r\nHost: pub.test\r\nProxy-Authorization: {_auth(conf)}\r\n\r\n".encode(),
        )
    finally:
        p.stop()
        upstream.close()
    import base64

    pedido = upstream.recebido[0].decode()
    assert pedido.startswith("GET http://pub.test/x HTTP/1.1\r\n")  # forma absoluta para o proxy do usuário
    assert f"Proxy-Authorization: Basic {base64.b64encode(f'u:{senha}'.encode()).decode()}" in pedido
    assert conf["password"] not in pedido
    assert out.endswith(b"ok")


@localnet
def test_proxy_cabecalho_gigante_e_descartado():
    p, conf = _proxy(lambda h: ("ok", ["127.0.0.1"]))
    try:
        out = _troca(p.port, b"GET http://x.test/ HTTP/1.1\r\nX: " + b"a" * 70_000)
    finally:
        p.stop()
    assert out == b""
