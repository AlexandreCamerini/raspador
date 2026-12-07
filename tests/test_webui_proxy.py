"""Painel com proxy fixo (`raspador ui --proxy`): a saída de leitura, screenshot e crawl passa pelo proxy da execução.

A página não escolhe nem troca de proxy; a credencial nunca volta para ela.
"""

import json

import pytest
from click.testing import CliRunner

from raspador import webui
from raspador import webui_crawl as wc
from raspador.cli import main
from raspador.webui import Painel, checar_proxy

PORTA = 8765
TOKEN = "t" * 43
PROXY = "socks5h://usuario:segredo@127.0.0.1:1080"


def _api(p: Painel, rota: str, dados=None):
    h = {"Host": f"127.0.0.1:{PORTA}", "Content-Type": "application/json", "X-Raspador-Token": TOKEN}
    r = p.handle("POST", rota, h, json.dumps(dados or {}).encode())
    return r.status, json.loads(r.body), r.body


class Pagina:
    url = "https://ex.com/"
    status = 200
    headers = {"content-type": "text/html"}


@pytest.mark.parametrize(
    "proxy",
    ["socks5h://127.0.0.1:1080", "socks5://h.exemplo:1080", "http://u:p@proxy.exemplo:8080", "https://p.exemplo:443"],
)
def test_checar_proxy_aceita_esquemas_encadeaveis(proxy):
    assert checar_proxy(proxy) == proxy


@pytest.mark.parametrize(
    "proxy",
    [
        "ftp://h:21",
        "socks4://h:1080",
        "http://sem-porta.exemplo",
        "http://h:8080/caminho",
        "h:8080",
        "http://:8080",
        "http://h:porta",
    ],
)
def test_checar_proxy_recusa_o_resto(proxy):
    with pytest.raises(ValueError, match="proxy inválido"):
        checar_proxy(proxy)


def test_erro_de_proxy_invalido_nao_mostra_a_senha():
    with pytest.raises(ValueError) as e:
        checar_proxy("ftp://usuario:segredo@h:21")
    assert "segredo" not in str(e.value)


def test_painel_recusa_proxy_invalido_na_montagem():
    with pytest.raises(ValueError):
        Painel(port=PORTA, token=TOKEN, proxy="socks4://h:1080")


def test_ler_http_sai_pelo_proxy(monkeypatch):
    chamadas = []

    def get(url, **kw):
        chamadas.append(kw)
        return Pagina()

    monkeypatch.setattr(webui.http, "get", get)
    monkeypatch.setattr(webui.http, "check_public_url", lambda url: None)
    monkeypatch.setattr(webui, "render", lambda page, fmt, sel, sanitize: "ok")
    _, j, _ = _api(Painel(port=PORTA, token=TOKEN, proxy=PROXY), "/api/ler", {"url": "https://ex.com/"})
    assert j["ok"] is True
    assert chamadas[0]["proxy"] == PROXY


def test_ler_sem_proxy_nao_manda_proxy(monkeypatch):
    chamadas = []
    monkeypatch.setattr(webui.http, "get", lambda url, **kw: chamadas.append(kw) or Pagina())
    monkeypatch.setattr(webui.http, "check_public_url", lambda url: None)
    monkeypatch.setattr(webui, "render", lambda page, fmt, sel, sanitize: "ok")
    _api(Painel(port=PORTA, token=TOKEN), "/api/ler", {"url": "https://ex.com/"})
    assert "proxy" not in chamadas[0]


def test_navegador_sai_pelo_proxy(monkeypatch):
    inits = []

    class Sessao:
        def __init__(self, contact, **kw):
            inits.append(kw)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def fetch(self, url, **kw):
            return Pagina()

    monkeypatch.setattr(webui, "_browser_session", lambda: Sessao)
    monkeypatch.setattr(webui.http, "check_public_url", lambda url: None)
    monkeypatch.setattr(webui, "render", lambda page, fmt, sel, sanitize: "ok")
    _api(Painel(port=PORTA, token=TOKEN, proxy=PROXY), "/api/ler", {"url": "https://ex.com/", "js": True})
    assert inits == [{"allow_private": False, "public_target": True, "proxy": PROXY}]


def test_pagina_nao_escolhe_proxy(monkeypatch):
    monkeypatch.setattr(webui.http, "get", lambda url, **kw: pytest.fail("não devia buscar"))
    status, j, _ = _api(Painel(port=PORTA, token=TOKEN), "/api/ler", {"url": "https://ex.com/", "proxy": PROXY})
    assert status == 400 and j["ok"] is False


def test_info_mostra_proxy_sem_a_credencial():
    _, j, corpo = _api(Painel(port=PORTA, token=TOKEN, proxy=PROXY), "/api/info")
    assert j["proxy"] == "socks5h://***@127.0.0.1:1080"
    assert b"segredo" not in corpo and b"usuario" not in corpo


def test_info_sem_proxy():
    _, j, _ = _api(Painel(port=PORTA, token=TOKEN), "/api/info")
    assert j["proxy"] is None


def _job():
    cfg = wc.validar_config({"url": "https://ex.com/", "item": "div", "campos": [{"nome": "t", "seletor": "::text"}]})
    return wc.Job(id="0" * 12, cfg=cfg, dir=wc.Path())


def test_crawl_sai_pelo_proxy_fixo_da_sessao():
    classe = wc._classe_spider(_job(), None, False, PROXY)
    sessoes = {}

    class Gerenciador:
        def add(self, nome, sessao, **kw):
            sessoes[nome] = sessao

    classe.configure_sessions(object.__new__(classe), Gerenciador())
    assert getattr(sessoes["default"], "_default_proxy", None) == PROXY


def test_crawl_sem_proxy_usa_a_sessao_padrao():
    from raspador.spiders import Spider

    assert wc._classe_spider(_job(), None, False).configure_sessions is Spider.configure_sessions


def test_cli_ui_recusa_proxy_invalido_sem_mostrar_senha():
    r = CliRunner().invoke(main, ["ui", "--no-browser", "--proxy", "ftp://usuario:segredo@h:21"])
    assert r.exit_code == 2
    assert "proxy inválido" in r.output and "segredo" not in r.output


def test_cli_ui_le_proxy_da_variavel(monkeypatch):
    recebido = {}

    def make_server(**kw):
        recebido.update(kw)
        raise OSError(98, "porta ocupada")

    monkeypatch.setattr(webui, "make_server", make_server)
    CliRunner(env={"RASPADOR_PROXY": PROXY}).invoke(main, ["ui", "--no-browser"])
    assert recebido["proxy"] == PROXY


@pytest.mark.parametrize(
    "proxy",
    ["http://h:8080\n", "http://u:p w@h:8080", 'http://u:"x@h:8080', "http://u:p<@h:80", "http://h:0"],
)
def test_checar_proxy_segue_a_regra_da_biblioteca(proxy):
    with pytest.raises(ValueError, match="proxy inválido"):
        checar_proxy(proxy)


def test_cli_ui_recusa_variavel_de_proxy_vazia(monkeypatch):
    monkeypatch.setattr(webui, "make_server", lambda **kw: pytest.fail("não devia abrir o painel"))
    r = CliRunner(env={"RASPADOR_PROXY": ""}).invoke(main, ["ui", "--no-browser"])
    assert r.exit_code == 2 and "proxy vazio" in r.output


def test_impressao_egress_nao_guarda_senha_e_ignora_grafia():
    a = wc.impressao_egress("http://u:segredo@Proxy.Exemplo:8080")
    assert a.startswith("proxy:") and "segredo" not in a and "exemplo" not in a.lower()
    assert a == wc.impressao_egress("HTTP://u:outra@proxy.exemplo:8080/")
    assert a != wc.impressao_egress("http://u:segredo@outro.exemplo:8080")
    assert wc.impressao_egress(None) == "direto"


@pytest.mark.parametrize(("antes", "depois"), [(PROXY, None), (None, PROXY), (PROXY, "http://outro.exemplo:3128")])
def test_retomar_por_outra_saida_e_recusado(tmp_path, antes, depois):
    g1 = wc.Gerente(base=tmp_path, proxy=antes)
    cfg = _job().cfg
    job = wc.Job(id="a" * 12, cfg=cfg, dir=tmp_path / ("a" * 12), egress=wc.impressao_egress(antes))
    job.dir.mkdir(mode=0o700)
    job._salvar_meta()
    assert b"segredo" not in (job.dir / "job.json").read_bytes()
    (job.dir / "checkpoint.pkl").write_bytes(b"")  # checkpoint presente: volta como pausado
    del g1
    g2 = wc.Gerente(base=tmp_path, proxy=depois)
    assert g2.jobs[job.id].status == "pausado"
    with pytest.raises(wc.Recusa) as e:
        g2.retomar(job.id)
    assert "saída de rede" in str(e.value)


def test_job_antigo_sem_egress_conta_como_direto(tmp_path):
    job = wc.Job(id="b" * 12, cfg=_job().cfg, dir=tmp_path / ("b" * 12))
    job.dir.mkdir(mode=0o700)
    job._salvar_meta()
    meta = json.loads((job.dir / "job.json").read_text())
    del meta["egress"]
    (job.dir / "job.json").write_text(json.dumps(meta))
    assert wc.Gerente(base=tmp_path).jobs[job.id].egress == "direto"
