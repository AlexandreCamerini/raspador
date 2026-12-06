"""MCP `browser_actions`, `browser_save_state` e `browser_load_state` sem Chromium: esquema das ações, recusa
de campo secreto, log do lote, guarda de escrita e robots do escopo, e o arquivo de estado (permissão, link
simbólico, nome, valores fora da saída). Os testes com Chromium real estão em `test_mcp_chromium.py`."""

import asyncio
import json
import os
import stat

import pytest
from mcp import Client
from pydantic import TypeAdapter, ValidationError

import raspador.mcp_server as m
from raspador import browser, robots
from raspador.mcp_actions import (
    Action,
    SecretField,
    StateError,
    read_state,
    run_actions,
    state_dir,
    state_summary,
    write_state,
)
from raspador.mcp_server import build_server

ACOES = TypeAdapter(list[Action])


def _textos(r):
    return "\n".join(c.text for c in r.content if getattr(c, "type", "") == "text")


# -- esquema ------------------------------------------------------------------------------------------------
def test_acoes_validas_viram_modelos_tipados():
    acoes = ACOES.validate_python(
        [
            {"type": "click", "ref": "e12"},
            {"type": "click", "ref": "f1e3", "button": "right"},
            {"type": "textbox", "selector": "#q", "text": "café"},
            {"type": "press_key", "key": "Enter"},
            {"type": "press_key", "key": "Shift+Tab", "ref": "e2"},
            {"type": "dialog", "accept": False},
            {"type": "wait_time", "ms": 500},
        ]
    )
    assert [a.type for a in acoes] == ["click", "click", "textbox", "press_key", "press_key", "dialog", "wait_time"]


@pytest.mark.parametrize(
    "acao",
    [
        {"type": "click"},  # sem alvo
        {"type": "click", "ref": "e1", "selector": "a"},  # dois alvos
        {"type": "click", "ref": "aria-ref=e1"},  # só a ref, sem o prefixo do motor
        {"type": "click", "ref": "e1 >> xpath=//a"},  # encadear outro motor do Playwright
        {"type": "click", "ref": "e1", "slowly": True},  # atraso "humano" do upstream é evasão: fora
        {"type": "wait_time", "ms": 60_000},  # acima do teto
        {"type": "press_key", "key": "Enter Enter"},
        {"type": "press_key", "key": "a"},  # caractere: texto só pelo textbox, que confere o campo
        {"type": "press_key", "key": "Shift+4"},
        {"type": "press_key", "key": "Control+V"},
        {"type": "textbox", "selector": "#q", "text": "x" * 5_001},
        {"type": "upload", "selector": "input", "path": "/etc/passwd"},  # tipo inexistente
        {"type": "evaluate", "script": "1"},
    ],
)
def test_acoes_invalidas_sao_recusadas_no_esquema(acao):
    with pytest.raises(ValidationError):
        ACOES.validate_python([acao])


async def test_lote_vazio_ou_grande_demais_e_recusado_pelo_mcp(site):
    site({})
    async with Client(build_server()) as c:
        vazio = await c.call_tool("browser_actions", {"session_id": "x", "url": "https://ex.com/", "actions": []})
        muitas = [{"type": "wait_time", "ms": 1}] * 31
        grande = await c.call_tool("browser_actions", {"session_id": "x", "url": "https://ex.com/", "actions": muitas})
    assert vazio.is_error and grande.is_error


async def test_seletor_invalido_e_recusado_antes_da_rede(site):
    site({})
    async with Client(build_server()) as c:
        r = await c.call_tool(
            "browser_actions",
            {"session_id": "x", "url": "https://ex.com/", "actions": [{"type": "click", "selector": "a[[["}]},
        )
    assert r.is_error and "RSP-U002" in _textos(r), _textos(r)


# -- execução com página falsa ------------------------------------------------------------------------------
class Elemento:
    def __init__(self, pagina, alvo, attrs=None, falha=None, conta=1):
        self.pagina, self.alvo, self.attrs, self.falha, self.conta = pagina, alvo, attrs or {}, falha, conta

    @property
    def first(self):
        return self

    async def count(self):
        return self.conta

    async def element_handle(self, timeout=None):
        if self.falha:
            raise self.falha
        return self

    async def evaluate(self, js):
        assert "label.control" in js  # o redirecionamento do fill do Playwright
        return [self.attrs.get("type", ""), self.attrs.get("autocomplete", "")]

    async def dispose(self):
        pass

    def __getattr__(self, nome):
        async def acao(*a, **kw):
            if self.falha:
                raise self.falha
            self.pagina.feito.append((nome, self.alvo, a))

        return acao


class Teclado:
    def __init__(self, pagina):
        self.pagina = pagina

    async def press(self, key):
        self.pagina.feito.append(("keyboard.press", key, ()))


class PaginaFalsa:
    def __init__(self, elementos=None):
        self.elementos = elementos or {}
        self.feito = []
        self.handlers = {}
        self.keyboard = Teclado(self)

    def locator(self, alvo):
        return self.elementos.get(alvo) or Elemento(self, alvo)

    def on(self, evento, fn):
        self.handlers[evento] = fn

    async def wait_for_timeout(self, ms):
        await asyncio.sleep(ms / 1000)


async def test_run_actions_resolve_ref_e_css_e_registra_log():
    p = PaginaFalsa()
    acoes = ACOES.validate_python(
        [{"type": "click", "ref": "e5"}, {"type": "textbox", "selector": "#q", "text": "café"}]
    )
    log = await run_actions(p, acoes, 5_000)
    assert [(n, a) for n, a, _ in p.feito] == [("click", "aria-ref=e5"), ("fill", "css=#q")]
    assert log == ["1. click e5: ok", "2. textbox '#q': ok"]


@pytest.mark.parametrize(
    "attrs",
    [{"type": "password"}, {"type": "PASSWORD"}, {"autocomplete": "current-password"}, {"autocomplete": "cc-number"}],
)
async def test_textbox_em_campo_secreto_e_recusado_e_para_o_lote(attrs):
    p = PaginaFalsa()
    p.elementos["css=#senha"] = Elemento(p, "css=#senha", attrs)
    acoes = ACOES.validate_python(
        [{"type": "textbox", "selector": "#senha", "text": "hunter2"}, {"type": "click", "ref": "e9"}]
    )
    log = await run_actions(p, acoes, 5_000)
    assert p.feito == []  # nem o fill nem o clique seguinte
    assert "RSP-M011" in log[0] and len(log) == 1


async def test_press_key_sem_alvo_vai_para_o_teclado():
    p = PaginaFalsa()
    log = await run_actions(p, ACOES.validate_python([{"type": "press_key", "key": "Enter"}]), 5_000)
    assert p.feito == [("keyboard.press", "Enter", ())] and log == ["1. press_key: ok"]


async def test_primeira_falha_encerra_o_lote_com_a_primeira_linha_do_erro():
    p = PaginaFalsa()
    p.elementos["aria-ref=e1"] = Elemento(p, "aria-ref=e1", falha=RuntimeError("alvo sumiu\ncall log: ..."))
    acoes = ACOES.validate_python([{"type": "click", "ref": "e1"}, {"type": "click", "ref": "e2"}])
    log = await run_actions(p, acoes, 5_000)
    assert log == ["1. click e1: falhou (RuntimeError: alvo sumiu); as seguintes não rodaram"]
    assert p.feito == []


async def test_teto_do_lote_vale_para_todas_as_acoes():
    p = PaginaFalsa()
    acoes = ACOES.validate_python([{"type": "wait_time", "ms": 400}, {"type": "click", "ref": "e2"}])
    log = await run_actions(p, acoes, 200)
    assert "tempo esgotado" in log[0] and len(log) == 1 and p.feito == []


async def test_dialogo_usa_a_resposta_pedida_e_recusa_o_resto():
    p = PaginaFalsa()
    acoes = ACOES.validate_python([{"type": "dialog", "accept": True, "prompt_text": "42"}])
    await run_actions(p, acoes, 5_000)
    respostas = []

    class D:
        def __init__(self, msg):
            self.type, self.message = "prompt", msg

        async def accept(self, texto):
            respostas.append(("accept", texto))

        async def dismiss(self):
            respostas.append(("dismiss", None))

    await p.handlers["dialog"](D("idade?"))
    await p.handlers["dialog"](D("de novo?"))
    assert respostas == [("accept", "42"), ("dismiss", None)]


# -- escopo: escrita e robots -------------------------------------------------------------------------------
class Req:
    def __init__(self, url, method="GET", nav=False, top=True):
        self.url, self.method, self._nav = url, method, nav

        class Frame:
            parent_frame = None if top else object()

        self.frame = Frame()

    def is_navigation_request(self):
        return self._nav


def _sessao():
    return browser.AsyncBrowserSession()


async def test_escopo_bloqueia_escrita_e_conta_sem_credencial_na_url():
    s = _sessao()
    async with s.action_scope(block_writes=True) as scope:
        assert await s._scope_decision(Req("https://u:p@ex.com/enviar", "POST")) == "abort"  # fetch/XHR
        assert await s._scope_decision(Req("https://ex.com/enviar", "POST", nav=True)) == "no_content"  # form
        assert await s._scope_decision(Req("https://ex.com/api", "GET")) == "fallback"
        assert await s._scope_decision(Req("https://ex.com/api", "HEAD")) == "fallback"
        for _ in range(100):
            await s._scope_decision(Req("https://ex.com/laco", "POST"))
    assert scope.blocked_count == 102 and len(scope.blocked_writes) == browser.MAX_BLOCKED_SAMPLE
    assert "POST" in scope.blocked_writes[0]
    assert "u:p@" not in scope.blocked_writes[0]
    assert s._scopes == []


async def test_escopo_com_escrita_liberada_deixa_post_passar():
    s = _sessao()
    s._check_robots = False
    async with s.action_scope(block_writes=False) as scope:
        assert await s._scope_decision(Req("https://ex.com/enviar", "POST")) == "fallback"
    assert scope.blocked_writes == []


async def test_escopo_confere_robots_so_em_navegacao_do_frame_principal(site):
    site({"https://ex.com/robots.txt": (200, "User-agent: *\nDisallow: /proibido\n", {})})
    s = _sessao()
    s._http_client = await s._http.__aenter__()  # o robots.txt vem pelo cliente HTTP da sessão
    async with s.action_scope(block_writes=True) as scope:
        assert await s._scope_decision(Req("https://ex.com/proibido/a", nav=False)) == "fallback"  # recurso
        assert await s._scope_decision(Req("https://ex.com/livre", nav=True)) == "fallback"
        # iframe negado não carrega, mas não derruba a chamada
        assert await s._scope_decision(Req("https://ex.com/proibido/a", nav=True, top=False)) == "abort"
        assert scope.denied is None
        assert await s._scope_decision(Req("https://ex.com/proibido/a", nav=True)) == "abort"
    await s._http.__aexit__(None, None, None)
    assert isinstance(scope.denied, robots.RobotsDenied)
    assert not isinstance(scope.denied, robots.RobotsUnavailable)


async def test_websocket_fecha_durante_escopo_com_escrita_bloqueada():
    s = _sessao()
    fechou = []

    class WS:
        url = "wss://ex.com/socket"

        async def close(self):
            fechou.append(True)

        def connect_to_server(self):
            raise AssertionError("não devia conectar")

    async with s.action_scope(block_writes=True) as scope:
        await s._ws_guard_async(WS())
    assert fechou and scope.blocked_ws == 1


class Resp:
    def __init__(self, url, status=200):
        self.url, self.status = url, status


def test_status_vem_da_ultima_navegacao_que_virou_a_pagina():
    goto, post = Resp("https://ex.com/"), Resp("https://ex.com/enviar", 201)
    assert browser._last_navigation(goto, [goto, post], "https://ex.com/enviar") is post
    # 204 da guarda de escrita e download não viram documento: a página segue sendo a do goto
    bloqueado, download = Resp("https://ex.com/enviar", 204), Resp("https://ex.com/a.pdf")
    assert browser._last_navigation(goto, [goto, bloqueado, download], "https://ex.com/") is goto
    assert browser._last_navigation(goto, [], "https://ex.com/") is goto
    assert browser._last_navigation(goto, None, "https://ex.com/") is goto


def test_primeira_navegacao_de_popup_sem_frame_conta_como_principal():
    class SemFrame:
        url, method = "https://ex.com/proibido", "GET"

        def is_navigation_request(self):
            return True

        @property
        def frame(self):
            raise RuntimeError("Frame for this navigation request is not available")

    assert browser._top_navigation(SemFrame())


# -- estado salvo -------------------------------------------------------------------------------------------
ESTADO = {
    "cookies": [{"name": "sessao", "value": "SEGREDO123", "domain": ".ex.com", "path": "/"}],
    "origins": [{"origin": "https://ex.com", "localStorage": [{"name": "token", "value": "SEGREDO456"}]}],
}


def test_write_state_cria_0600_em_diretorio_0700_e_le_de_volta():
    write_state("loja", ESTADO, overwrite=False)
    arq = state_dir() / "loja.json"
    assert stat.S_IMODE(arq.stat().st_mode) == 0o600
    assert stat.S_IMODE(state_dir().stat().st_mode) == 0o700
    assert read_state("loja") == ESTADO
    assert not [p for p in state_dir().iterdir() if p.name.endswith(".tmp")]


def test_write_state_nao_sobrescreve_sem_pedir():
    write_state("loja", ESTADO, overwrite=False)
    with pytest.raises(StateError, match="overwrite"):
        write_state("loja", {"cookies": [], "origins": []}, overwrite=False)
    write_state("loja", {"cookies": [], "origins": []}, overwrite=True)
    assert read_state("loja") == {"cookies": [], "origins": []}


def test_write_state_troca_link_simbolico_sem_seguir(tmp_path):
    alvo = tmp_path / "vitima.txt"
    alvo.write_text("intacto")
    (state_dir() / "loja.json").symlink_to(alvo)
    write_state("loja", ESTADO, overwrite=True)
    assert alvo.read_text() == "intacto"
    assert not (state_dir() / "loja.json").is_symlink()


def test_read_state_recusa_link_simbolico_permissao_aberta_e_formato_errado(tmp_path):
    alvo = tmp_path / "fora.json"
    alvo.write_text(json.dumps(ESTADO))
    (state_dir() / "link.json").symlink_to(alvo)
    with pytest.raises(StateError, match="arquivo comum"):
        read_state("link")
    aberto = state_dir() / "aberto.json"
    aberto.write_text(json.dumps(ESTADO))
    os.chmod(aberto, 0o644)
    with pytest.raises(StateError, match="chmod 600"):
        read_state("aberto")
    torto = state_dir() / "torto.json"
    torto.write_text(json.dumps({"cookies": "x"}))
    os.chmod(torto, 0o600)
    with pytest.raises(StateError, match="formato"):
        read_state("torto")


def test_read_state_inexistente_nao_lista_os_salvos():
    write_state("loja", ESTADO, overwrite=False)
    with pytest.raises(StateError) as e:
        read_state("outra")
    assert "loja" not in str(e.value)


def test_read_state_recusa_fifo_sem_travar():
    os.mkfifo(state_dir() / "cano.json", 0o600)
    with pytest.raises(StateError, match="arquivo comum"):
        read_state("cano")


def test_write_state_sem_overwrite_nao_troca_nome_criado_no_meio(monkeypatch):
    import raspador.mcp_actions as ma

    original = ma.os.link

    def link(a, b):
        (state_dir() / "loja.json").write_text("{}")  # alguém criou o nome depois da checagem
        return original(a, b)

    monkeypatch.setattr(ma.os, "link", link)
    with pytest.raises(StateError, match="overwrite"):
        write_state("loja", ESTADO, overwrite=False)
    assert (state_dir() / "loja.json").read_text() == "{}"
    assert not [p for p in state_dir().iterdir() if p.name.endswith(".tmp")]


def test_write_state_acima_do_teto_nao_grava(monkeypatch):
    import raspador.mcp_actions as ma

    monkeypatch.setattr(ma, "MAX_STATE_BYTES", 100)
    with pytest.raises(StateError, match="teto"):
        write_state("loja", ESTADO, overwrite=False)
    assert not (state_dir() / "loja.json").exists()


def test_diretorio_de_estado_aberto_para_outros_e_recusado():
    d = state_dir()
    os.chmod(d, 0o755)
    from raspador.crawldir import UnsafeCrawldir

    with pytest.raises(UnsafeCrawldir):
        state_dir()


def test_resumo_nao_tem_valores():
    resumo = json.dumps(state_summary("loja", ESTADO))
    assert "SEGREDO" not in resumo and "sessao" not in resumo and "token" not in resumo
    assert json.loads(resumo) == {"state": "loja", "cookies": 1, "origins": 1, "domains": ["ex.com"]}


@pytest.fixture
def sessao_falsa(monkeypatch):
    carregado = {}

    async def aenter(self):
        self._is_alive = True
        return self

    async def aexit(self, *a):
        self._is_alive = False

    async def export_state(self):
        return ESTADO

    async def load_state(self, data):
        carregado["data"] = data

    monkeypatch.setattr(m.AsyncBrowserSession, "__aenter__", aenter)
    monkeypatch.setattr(m.AsyncBrowserSession, "__aexit__", aexit)
    monkeypatch.setattr(m.AsyncBrowserSession, "export_state", export_state)
    monkeypatch.setattr(m.AsyncBrowserSession, "load_state", load_state)
    return carregado


async def test_save_e_load_pelo_mcp_sem_vazar_valores(sessao_falsa):
    async with Client(build_server()) as c:
        sid = json.loads(_textos(await c.call_tool("browser_open", {})))["session_id"]
        salvo = await c.call_tool("browser_save_state", {"session_id": sid, "name": "loja"})
        de_novo = await c.call_tool("browser_save_state", {"session_id": sid, "name": "loja"})
        carregado = await c.call_tool("browser_load_state", {"session_id": sid, "name": "loja"})
        falta = await c.call_tool("browser_load_state", {"session_id": sid, "name": "nada"})
    assert not salvo.is_error and "SEGREDO" not in _textos(salvo)
    assert json.loads(_textos(salvo))["cookies"] == 1
    assert de_novo.is_error and "RSP-M012" in _textos(de_novo)
    assert not carregado.is_error and sessao_falsa["data"] == ESTADO
    assert falta.is_error and "RSP-M012" in _textos(falta)


@pytest.mark.parametrize("nome", ["../fora", "Loja", "a/b", "", ".oculto", "x" * 65, "loja.json"])
async def test_nome_de_estado_fora_do_padrao_e_recusado(sessao_falsa, nome):
    async with Client(build_server()) as c:
        sid = json.loads(_textos(await c.call_tool("browser_open", {})))["session_id"]
        r = await c.call_tool("browser_save_state", {"session_id": sid, "name": nome})
    assert r.is_error
    assert not state_dir().exists() or not list(state_dir().iterdir())


def test_secret_field_tem_codigo():
    assert str(SecretField("x")).startswith("RSP-M011")
