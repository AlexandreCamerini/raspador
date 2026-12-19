"""Painel v2: escrita com liberação, screenshot, crawl com checkpoint e histórico.

Mesma técnica do `test_webui.py`: o handler é função pura, a rede é a fixture `site`. O crawl roda de verdade (thread
própria com event loop), contra o site falso; o ritmo mínimo da política é trocado na classe já validada, só para o
teste não esperar meio segundo por página.
"""

import base64
import json
import stat
import time

import pytest
from click.testing import CliRunner

from raspador import webui
from raspador import webui_crawl as wc
from raspador.webui import Painel

ROBOTS_OK = (200, "User-agent: *\nAllow: /", {})
PORTA = 8765
TOKEN = "t" * 43
HTML = {"Content-Type": "text/html; charset=utf-8"}


def _painel(**kw) -> Painel:
    return Painel(port=PORTA, token=TOKEN, **kw)


def _api(p: Painel, rota: str, dados=None):
    h = {"Host": f"127.0.0.1:{PORTA}", "Content-Type": "application/json", "X-Raspador-Token": TOKEN}
    r = p.handle("POST", rota, h, json.dumps(dados or {}).encode())
    return r.status, json.loads(r.body)


@pytest.fixture
def rapido(monkeypatch):
    """Classe do spider validada com o ritmo do pedido; depois o atraso vira `atraso` para o teste andar."""
    estado = {"atraso": 0.0}
    original = wc._classe_spider

    def classe(job, contact, allow_private, proxy=None):
        c = original(job, contact, allow_private, proxy)
        c.download_delay = estado["atraso"]
        c.autothrottle_enabled = False
        return c

    monkeypatch.setattr(wc, "_classe_spider", classe)
    return estado


def _esperar(p: Painel, job_id: str, ate=lambda j: j["status"] not in wc.ATIVOS, prazo=15.0) -> dict:
    fim = time.monotonic() + prazo
    while time.monotonic() < fim:
        _, j = _api(p, "/api/crawl/estado", {"id": job_id})
        if ate(j["job"]):
            return j["job"]
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} não chegou ao estado esperado: {j}")


def _pagina(titulo: str, links=(), itens=()) -> tuple[int, str, dict]:
    corpo = f"<html><head><title>{titulo}</title></head><body>"
    corpo += "".join(
        f'<div class="q"><span class="t">{t}</span><a class="au" href="/autor/{t}">a</a></div>' for t in itens
    )
    corpo += "".join(f'<a class="prox" href="{h}">p</a>' for h in links)
    return (200, corpo + "</body></html>", HTML)


# --- /api/info ---------------------------------------------------------------------------------------------------


def test_info_mostra_flags_e_limites_novos(tmp_path):
    _, j = _api(_painel(), "/api/info")
    assert j["allow_write"] is False and j["crawl_persistente"] is False
    assert j["limites"]["max_paginas"] == [1, 500] and j["limites"]["max_itens"] == wc.MAX_ITENS
    _, j = _api(_painel(allow_write=True, crawl_dir=tmp_path / "c"), "/api/info")
    assert j["allow_write"] is True and j["crawl_persistente"] is True
    assert not (tmp_path / "c").exists()  # abrir o painel não cria diretório


# --- /api/ler ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("campo", ["wait_selector", "network_idle", "disable_resources"])
def test_ler_opcao_de_navegador_sem_js_da_400(campo, site):
    fake = site({})
    valor = "main" if campo == "wait_selector" else True
    st, _ = _api(_painel(), "/api/ler", {"url": "https://ex.com/", campo: valor})
    assert st == 400 and fake.urls() == []


@pytest.mark.parametrize(
    "campo", ["user_agent", "proxy", "headers", "cookies", "impersonate", "stealth", "robots_txt_obey", "metodo"]
)
def test_ler_campo_de_identidade_ou_evasao_da_400(campo, site):
    fake = site({})
    st, j = _api(_painel(allow_write=True), "/api/ler", {"url": "https://ex.com/", campo: "x"})
    assert st == 400 and campo in j["erro"]["message"] and fake.urls() == []


def test_ler_devolve_cabecalhos_sem_set_cookie_e_motor(site):
    site(
        {
            "https://ex.com/robots.txt": ROBOTS_OK,
            "https://ex.com/": (200, "<p>oi</p>", {**HTML, "Set-Cookie": "sid=segredo", "X-A": "1"}),
        }
    )
    _, j = _api(_painel(), "/api/ler", {"url": "https://ex.com/"})
    assert j["ok"] is True and j["motor"] == "http"
    cab = dict(j["headers"])
    assert cab["Set-Cookie"] == "«omitido»" and cab["X-A"] == "1"
    assert "segredo" not in json.dumps(j)


def test_ler_opcoes_de_navegador_vao_ao_fetch(monkeypatch):
    chamadas = []

    class SessaoFalsa:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def fetch(self, url, **kw):
            chamadas.append(kw)

            class Pagina:
                status, url, headers = 200, "https://ex.com/", {}

            return Pagina()

    monkeypatch.setattr(webui, "_browser_session", lambda: SessaoFalsa)
    monkeypatch.setattr(webui, "render", lambda page, fmt, sel, sanitize: "ok")
    monkeypatch.setattr(webui.http, "check_public_url", lambda url: None)
    dados = {"url": "https://ex.com/", "js": True, "wait_selector": "main", "network_idle": True}
    _, j = _api(_painel(), "/api/ler", {**dados, "disable_resources": True})
    assert j["ok"] is True and j["motor"] == "navegador"
    assert chamadas == [{"timeout": 30_000, "wait_selector": "main", "network_idle": True, "disable_resources": True}]


# --- /api/enviar -------------------------------------------------------------------------------------------------


def test_enviar_sem_allow_write_e_recusado_sem_sair_requisicao(site):
    fake = site({})
    st, j = _api(_painel(), "/api/enviar", {"url": "https://ex.com/f", "metodo": "POST", "corpo": "{}"})
    assert st == 403 and j["erro"]["code"] == "RSP-I003" and "--allow-write" in j["erro"]["hint"]
    assert fake.urls() == []


@pytest.mark.parametrize(
    ("tipo", "corpo", "esperado"),
    [("json", '{"a": 1}', {"json": {"a": 1}}), ("form", "a=1&b=2", {"data": "a=1&b=2"})],
)
def test_enviar_com_allow_write_manda_o_metodo_e_o_corpo(tipo, corpo, esperado, site):
    fake = site(
        {
            "https://ex.com/robots.txt": ROBOTS_OK,
            "https://ex.com/f": (201, "<p>criado</p>", HTML),
        }
    )
    _, j = _api(
        _painel(allow_write=True),
        "/api/enviar",
        {"url": "https://ex.com/f", "metodo": "PUT", "tipo_corpo": tipo, "corpo": corpo},
    )
    assert j["ok"] is True and j["status"] == 201
    req = next(r for r in fake.requests if r["url"] == "https://ex.com/f")
    assert req["method"] == "PUT"
    for k, v in esperado.items():
        assert req["final"][k] == v


@pytest.mark.parametrize(
    "dados",
    [
        {"url": "https://ex.com/", "metodo": "DELETE"},
        {"url": "https://ex.com/", "metodo": "GET"},
        {"url": "https://ex.com/", "tipo_corpo": "xml"},
        {"url": "https://ex.com/", "tipo_corpo": "json", "corpo": "{nao json"},
        {"url": "https://ex.com/", "corpo": "x" * (webui.MAX_CORPO + 1)},
        {"url": "https://ex.com/", "corpo": 1},
        {"url": "https://ex.com/", "headers": {"X": "1"}},
        {"url": "https://ex.com/", "js": True},
    ],
)
def test_enviar_entrada_invalida_da_400(dados, site):
    fake = site({})
    st, _ = _api(_painel(allow_write=True), "/api/enviar", dados)
    assert st == 400 and fake.urls() == []


def test_enviar_para_rede_privada_e_recusado(site, monkeypatch):
    fake = site({})
    monkeypatch.setattr(webui.http, "resolve", lambda host: ["10.0.0.9"])
    _, j = _api(_painel(allow_write=True), "/api/enviar", {"url": "https://interno.ex.com/", "corpo": "{}"})
    assert j["erro"]["code"] == "RSP-N002" and fake.urls() == []


def test_enviar_respeita_robots(site):
    fake = site({"https://ex.com/robots.txt": (200, "User-agent: *\nDisallow: /f", {})})
    _, j = _api(_painel(allow_write=True), "/api/enviar", {"url": "https://ex.com/f", "corpo": "{}"})
    assert j["erro"]["code"] == "RSP-R001"
    assert "https://ex.com/f" not in fake.urls()


# --- /api/captura ------------------------------------------------------------------------------------------------

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100


class _Locator:
    def __init__(self, n):
        self.n = n
        self.first = self

    def count(self):
        return self.n

    def screenshot(self, **opts):
        return JPEG


class _PaginaPw:
    def __init__(self, altura=1000, elementos=1, imagem=JPEG):
        self.altura, self.elementos, self.imagem = altura, elementos, imagem
        self.viewport_size = {"width": 1280, "height": 720}
        self.opts: list[dict] = []

    def locator(self, sel):
        return _Locator(self.elementos)

    def evaluate(self, script):
        assert script == "() => document.documentElement.scrollHeight"  # script fixo, nunca da página do painel
        return self.altura

    def screenshot(self, **opts):
        self.opts.append(opts)
        return self.imagem


@pytest.fixture
def navegador(monkeypatch):
    estado = {"pagina": _PaginaPw(), "status": 200, "fetch": []}

    class Sessao:
        def __init__(self, contact, **kw):
            estado["init"] = kw

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def fetch(self, url, **kw):
            estado["fetch"].append(kw)
            kw["page_action"](estado["pagina"])

            class R:
                status, headers = estado["status"], {}

            R.url = url
            return R()

    monkeypatch.setattr(webui, "_browser_session", lambda: Sessao)
    monkeypatch.setattr(webui.http, "check_public_url", lambda url: None)
    return estado


def test_captura_janela_devolve_jpeg_em_base64(navegador):
    _, j = _api(_painel(), "/api/captura", {"url": "https://ex.com/"})
    assert j["ok"] is True and j["mime"] == "image/jpeg"
    assert base64.b64decode(j["imagem_b64"])[:3] == b"\xff\xd8\xff"
    assert j["bytes"] == len(JPEG) and j["cortada"] is False
    assert navegador["init"] == {"allow_private": False, "public_target": True}


def test_captura_pagina_inteira_corta_em_8000(navegador):
    navegador["pagina"] = _PaginaPw(altura=20_000)
    _, j = _api(_painel(), "/api/captura", {"url": "https://ex.com/", "alvo": "pagina"})
    assert j["cortada"] is True and j["altura_pagina"] == 20_000
    assert navegador["pagina"].opts[0]["clip"]["height"] == webui.MAX_SCREENSHOT_HEIGHT


def test_captura_elemento_sem_match_da_i007(navegador):
    navegador["pagina"] = _PaginaPw(elementos=0)
    _, j = _api(_painel(), "/api/captura", {"url": "https://ex.com/", "alvo": "elemento", "css_selector": "#x"})
    assert j["erro"]["code"] == "RSP-I007"


def test_captura_acima_do_teto_da_i008(navegador):
    navegador["pagina"] = _PaginaPw(imagem=b"\xff" * (webui.MAX_SCREENSHOT_BYTES + 1))
    _, j = _api(_painel(), "/api/captura", {"url": "https://ex.com/"})
    assert j["erro"]["code"] == "RSP-I008" and "imagem_b64" not in j


def test_captura_http_403_e_bloqueio(navegador):
    navegador["status"] = 403
    _, j = _api(_painel(), "/api/captura", {"url": "https://ex.com/"})
    assert j["erro"]["code"] == "RSP-H403" and "imagem_b64" not in j


@pytest.mark.parametrize(
    "dados",
    [
        {"url": "https://ex.com/", "alvo": "elemento"},
        {"url": "https://ex.com/", "alvo": "tudo"},
        {"url": "https://ex.com/", "full_page": True},
        {"url": "https://ex.com/", "quality": 100},
        {"alvo": "janela"},
    ],
)
def test_captura_entrada_invalida_da_400(dados, navegador):
    st, _ = _api(_painel(), "/api/captura", dados)
    assert st == 400 and navegador["fetch"] == []


def test_captura_guarda_de_rede_antes_do_navegador(monkeypatch):
    abriu = []
    monkeypatch.setattr(webui, "_browser_session", lambda: abriu.append(1))
    monkeypatch.setattr(webui.http, "resolve", lambda host: ["169.254.169.254"])
    _, j = _api(_painel(), "/api/captura", {"url": "https://meta.ex.com/"})
    assert j["erro"]["code"] == "RSP-N002" and abriu == []


# --- /api/crawl/validar ------------------------------------------------------------------------------------------


def test_crawl_validar_devolve_politica_efetiva_sem_rede(site):
    fake = site({})
    _, j = _api(_painel(), "/api/crawl/validar", {"url": "https://ex.com/", "seguir": "a.prox"})
    assert j["ok"] is True and j["efetivo"]["robots_txt_obey"] is True
    assert j["efetivo"]["download_delay"] == 1.0 and j["efetivo"]["max_paginas"] == 50
    assert fake.urls() == []


@pytest.mark.parametrize(
    ("dados", "code"),
    [
        ({"download_delay": 0.1}, "RSP-P005"),
        ({"concurrent_requests_per_domain": 9}, "RSP-P005"),
        ({"crawl_strategy": "random"}, "RSP-P011"),
        ({"seguir": "a["}, "RSP-U002"),
        ({"url": "ftp://ex.com/"}, "RSP-U001"),
    ],
)
def test_crawl_validar_recusa_com_codigo(dados, code, site):
    site({})
    _, j = _api(_painel(), "/api/crawl/validar", {"url": "https://ex.com/", **dados})
    assert j["ok"] is False and j["erro"]["code"] == code


@pytest.mark.parametrize(
    "extra",
    [
        {"policy_override": "quero rápido"},
        {"robots_txt_obey": False},
        {"crawldir": "/tmp/x"},
        {"module": "os"},
        {"code": "print(1)"},
        {"user_agent": "Mozilla"},
        {"campos": [{"nome": "_url", "seletor": "a"}]},
        {"campos": [{"nome": "a", "seletor": "b"}, {"nome": "a", "seletor": "c"}]},
        {"campos": [{"nome": f"c{i}", "seletor": "a"} for i in range(wc.MAX_CAMPOS + 1)]},
        {"campos": [{"nome": "a", "seletor": "b", "eval": "x"}]},
        {"max_paginas": 0},
        {"max_paginas": 501},
        {"max_paginas": True},
    ],
)
def test_crawl_campo_fora_da_lista_da_400(extra, site):
    fake = site({})
    for rota in ("/api/crawl/validar", "/api/crawl/iniciar"):
        st, _ = _api(_painel(), rota, {"url": "https://ex.com/", **extra})
        assert st == 400, (rota, extra)
    assert fake.urls() == []


def test_crawl_iniciar_url_interna_nao_cria_job(site, monkeypatch, tmp_path):
    site({})
    monkeypatch.setattr(webui.http, "resolve", lambda host: ["127.0.0.1"])
    p = _painel(crawl_dir=tmp_path / "base")
    _, j = _api(p, "/api/crawl/iniciar", {"url": "https://interno.ex.com/"})
    assert j["erro"]["code"] == "RSP-N002"
    _, lista = _api(p, "/api/crawl/lista")
    assert lista["jobs"] == [] and list((tmp_path / "base").iterdir()) == []


# --- crawl de ponta a ponta --------------------------------------------------------------------------------------


def _site_paginado(n: int) -> dict:
    paginas = {"https://ex.com/robots.txt": ROBOTS_OK}
    for i in range(n):
        links = [f"/p{i + 1}"] if i + 1 < n else []
        links += ["https://outro.com/x", "mailto:a@b.c", "#topo"]
        paginas[f"https://ex.com/p{i}" if i else "https://ex.com/"] = _pagina(f"pag {i}", links, [f"t{i}a", f"t{i}b"])
    return paginas


CFG = {
    "url": "https://ex.com/",
    "seguir": "a.prox",
    "item": "div.q",
    "campos": [{"nome": "texto", "seletor": "span.t::text"}, {"nome": "autor", "seletor": "a.au::attr(href)"}],
}


def test_crawl_extrai_itens_segue_so_o_host_e_para_no_limite(site, rapido, tmp_path):
    fake = site(_site_paginado(30))
    p = _painel(crawl_dir=tmp_path / "base")
    _, j = _api(p, "/api/crawl/iniciar", {**CFG, "max_paginas": 10})
    assert j["ok"] is True and j["job"]["status"] == "rodando"
    job = _esperar(p, j["job"]["id"])
    assert job["status"] == "concluido" and job["paginas"] == 10
    visitas = [u for u in fake.urls() if not u.endswith("robots.txt")]
    assert len(visitas) == 10 and len(set(visitas)) == 10
    assert all(u.startswith("https://ex.com/") for u in fake.urls())
    assert job["itens"] == 20
    assert {"texto": "t0a", "autor": "https://ex.com/autor/t0a", "_url": "https://ex.com/"} in job["lote"]
    assert job["stats"]["requests_count"] >= 10
    # checkpoint e itens no diretório do job, 0700, dentro da base
    d = tmp_path / "base" / job["id"]
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    assert len((d / "items.jsonl").read_text().splitlines()) == 20
    for nome in ("items.jsonl", "job.json"):
        assert stat.S_IMODE((d / nome).stat().st_mode) == 0o600, nome


def test_crawl_sem_item_nem_campos_da_um_titulo_por_pagina(site, rapido):
    site(_site_paginado(3))
    p = _painel()
    _, j = _api(p, "/api/crawl/iniciar", {"url": "https://ex.com/", "seguir": "a.prox"})
    job = _esperar(p, j["job"]["id"])
    assert sorted(i["titulo"] for i in job["lote"]) == ["pag 0", "pag 1", "pag 2"]


def test_crawl_estado_pagina_os_itens_com_desde(site, rapido):
    site(_site_paginado(3))
    p = _painel()
    _, j = _api(p, "/api/crawl/iniciar", CFG)
    job_id = j["job"]["id"]
    _esperar(p, job_id)
    _, e = _api(p, "/api/crawl/estado", {"id": job_id, "desde": 4})
    assert e["job"]["desde"] == 4 and len(e["job"]["lote"]) == 2
    st, _ = _api(p, "/api/crawl/estado", {"id": job_id, "desde": -1})
    assert st == 400


def test_crawl_robots_negado_e_pulado_e_contado(site, rapido):
    paginas = _site_paginado(3)
    paginas["https://ex.com/robots.txt"] = (200, "User-agent: *\nDisallow: /p1", {})
    fake = site(paginas)
    p = _painel()
    _, j = _api(p, "/api/crawl/iniciar", CFG)
    job = _esperar(p, j["job"]["id"])
    assert "https://ex.com/p1" not in fake.urls()
    assert job["stats"]["robots_disallowed_count"] == 1


def test_crawl_robots_inalcancavel_falha_e_nao_conta_como_negado(site, rapido):
    from curl_cffi import CurlError

    fake = site({"https://ex.com/robots.txt": CurlError("Could not resolve host"), "https://ex.com/": _pagina("x")})
    p = _painel()
    _, j = _api(p, "/api/crawl/iniciar", CFG)
    job = _esperar(p, j["job"]["id"])
    assert "https://ex.com/" not in fake.urls()  # fail closed: nenhuma página buscada
    assert job["status"] == "erro" and job["paginas"] == 0
    assert job["stats"]["robots_disallowed_count"] == 0
    assert job["stats"]["robots_unavailable_count"] == 1
    e = job["lista_erros"][0]
    assert e["code"] == "RSP-R002" and "robots.txt" in e["message"] and "rede" in e["hint"]


def test_crawl_429_nao_tenta_outra_identidade(site, rapido):
    paginas = _site_paginado(2)
    paginas["https://ex.com/p1"] = (429, "devagar", {"Retry-After": "9999"})
    fake = site(paginas)
    p = _painel()
    _, j = _api(p, "/api/crawl/iniciar", CFG)
    _esperar(p, j["job"]["id"])
    pedidos = [r for r in fake.requests if r["url"] == "https://ex.com/p1"]
    assert len(pedidos) == 1  # Retry-After acima de max_retry_after: o domínio para
    assert len({json.dumps(r["final"].get("headers"), sort_keys=True, default=str) for r in pedidos}) == 1


def test_crawl_link_do_mesmo_host_que_passa_a_resolver_interno_e_recusado(site, rapido, monkeypatch):
    fake = site(_site_paginado(3))
    chamadas = {"n": 0}

    def resolve(host):
        chamadas["n"] += 1
        return ["93.184.216.34"] if chamadas["n"] == 1 else ["10.0.0.1"]  # rebinding depois da URL inicial

    monkeypatch.setattr(webui.http, "resolve", resolve)
    p = _painel()
    _, j = _api(p, "/api/crawl/iniciar", CFG)
    job = _esperar(p, j["job"]["id"])
    assert job["recusados"] == 1 and job["lista_erros"][0]["code"] == "RSP-N002"
    assert "https://ex.com/p1" not in fake.urls()


def test_crawl_com_allow_private_nao_checa_cada_link(site, rapido, monkeypatch):
    fake = site(_site_paginado(2))
    monkeypatch.setattr(webui.http, "resolve", lambda host: ["10.0.0.1"])
    p = _painel(allow_private=True)
    _, j = _api(p, "/api/crawl/iniciar", CFG)
    job = _esperar(p, j["job"]["id"])
    assert job["status"] == "concluido" and "https://ex.com/p1" in fake.urls()


def test_crawl_pausa_com_checkpoint_e_retoma_sem_repetir(site, rapido, tmp_path):
    rapido["atraso"] = 0.15
    fake = site(_site_paginado(8))
    p = _painel(crawl_dir=tmp_path / "base")
    _, j = _api(p, "/api/crawl/iniciar", CFG)
    job_id = j["job"]["id"]
    _esperar(p, job_id, ate=lambda e: e["paginas"] >= 2)
    st, r = _api(p, "/api/crawl/pausar", {"id": job_id})
    assert st == 200 and r["job"]["status"] in ("pausando", "pausado")
    job = _esperar(p, job_id)
    assert job["status"] == "pausado" and job["retomavel"] is True
    assert (tmp_path / "base" / job_id / "checkpoint.pkl").exists()
    feitas = len([u for u in fake.urls() if not u.endswith("robots.txt")])
    assert feitas < 8

    # outro painel sobre o mesmo --crawl-dir reencontra o job retomável
    p2 = _painel(crawl_dir=tmp_path / "base")
    _, lista = _api(p2, "/api/crawl/lista")
    assert [(x["id"], x["status"]) for x in lista["jobs"]] == [(job_id, "pausado")]
    assert lista["jobs"][0]["itens"] == job["itens"]

    rapido["atraso"] = 0.0
    _, r = _api(p2, "/api/crawl/retomar", {"id": job_id})
    assert r["ok"] is True
    job = _esperar(p2, job_id)
    assert job["status"] == "concluido"
    visitas = [u for u in fake.urls() if not u.endswith("robots.txt")]
    assert sorted(visitas) == sorted(set(visitas)) and len(visitas) == 8
    assert job["itens"] == 16


def test_crawl_um_job_por_vez_e_cancelar_mantem_itens(site, rapido):
    rapido["atraso"] = 0.2
    site(_site_paginado(20))
    p = _painel()
    _, j = _api(p, "/api/crawl/iniciar", CFG)
    job_id = j["job"]["id"]
    st, outro = _api(p, "/api/crawl/iniciar", CFG)
    assert st == 409 and outro["erro"]["code"] == "RSP-I002"
    _esperar(p, job_id, ate=lambda e: e["itens"] >= 2)
    _, r = _api(p, "/api/crawl/cancelar", {"id": job_id})
    job = _esperar(p, job_id)
    assert job["status"] == "cancelado" and job["itens"] >= 2 and job["retomavel"] is False
    st, r = _api(p, "/api/crawl/retomar", {"id": job_id})
    assert st == 409 and r["erro"]["code"] == "RSP-I005"


@pytest.mark.parametrize("job_id", ["../etc", "/tmp/x", "", 12, None, "ABCDEF012345", "0" * 13])
def test_crawl_id_forjado_da_400_sem_tocar_o_disco(job_id, tmp_path):
    p = _painel(crawl_dir=tmp_path / "base")
    for rota in ("/api/crawl/estado", "/api/crawl/pausar", "/api/crawl/retomar", "/api/crawl/cancelar"):
        st, _ = _api(p, rota, {"id": job_id})
        assert st == 400, rota
    assert not (tmp_path / "base").exists()


def test_crawl_id_inexistente_da_i004():
    st, j = _api(_painel(), "/api/crawl/estado", {"id": "0123456789ab"})
    assert st == 404 and j["erro"]["code"] == "RSP-I004"


def test_crawl_dir_de_outro_job_com_checkpoint_forjado_e_ignorado(tmp_path):
    """Só diretórios com id do painel e job.json válido entram na lista; o pickle nunca é lido aqui."""
    base = tmp_path / "base"
    base.mkdir(mode=0o700)
    lixo = base / "naoehid"
    lixo.mkdir(mode=0o700)
    (lixo / "checkpoint.pkl").write_bytes(b"pickle malicioso")
    ruim = base / "0123456789ab"
    ruim.mkdir(mode=0o700)
    (ruim / "job.json").write_text(json.dumps({"config": {"url": "https://ex.com/", "module": "os"}}))
    _, j = _api(_painel(crawl_dir=base), "/api/crawl/lista")
    assert j["jobs"] == []


# --- histórico ---------------------------------------------------------------------------------------------------


def test_historico_registra_sem_credencial_e_sem_corpo(site):
    site({"https://ex.com/robots.txt": ROBOTS_OK, "https://ex.com/a": (200, "<p>x</p>", HTML)})
    p = _painel(allow_write=True)
    _api(p, "/api/ler", {"url": "https://user:senha@ex.com/a?q=1", "css_selector": "p"})
    _api(p, "/api/enviar", {"url": "https://ex.com/a", "corpo": '{"segredo": 1}'})
    _api(p, "/api/ler", {"url": "http://127.0.0.1/"})
    _, h = _api(p, "/api/historico")
    texto = json.dumps(h)
    assert "senha" not in texto and "segredo" not in texto
    tipos = [(e["tipo"], e["ok"], e["code"]) for e in h["entradas"]]
    assert tipos[0] == ("ler", False, "RSP-N002")
    assert tipos[1][0] == "enviar"
    assert h["entradas"][2]["url"] == "https://ex.com/a?q=1" and h["entradas"][2]["params"]["css_selector"] == "p"
    _, r = _api(p, "/api/historico/limpar")
    assert r["ok"] is True
    _, h = _api(p, "/api/historico")
    assert h["entradas"] == []


def test_historico_tem_teto(site):
    site({})
    p = _painel()
    for _ in range(webui.MAX_HISTORICO + 5):
        _api(p, "/api/ler", {"url": "http://10.0.0.1/"})
    _, h = _api(p, "/api/historico")
    assert len(h["entradas"]) == webui.MAX_HISTORICO


@pytest.mark.parametrize("rota", ["/api/historico", "/api/historico/limpar", "/api/crawl/lista"])
def test_rotas_sem_campos_recusam_campo(rota):
    st, _ = _api(_painel(), rota, {"x": 1})
    assert st == 400


# --- portões valem para as rotas novas ---------------------------------------------------------------------------

ROTAS_NOVAS = [
    "/api/enviar",
    "/api/captura",
    "/api/crawl/validar",
    "/api/crawl/iniciar",
    "/api/crawl/lista",
    "/api/crawl/estado",
    "/api/crawl/pausar",
    "/api/crawl/retomar",
    "/api/crawl/cancelar",
    "/api/historico",
    "/api/historico/limpar",
]


@pytest.mark.parametrize("rota", ROTAS_NOVAS)
@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"Host": "evil.com"}, 403),
        ({"Origin": "http://evil.com"}, 403),
        ({"X-Raspador-Token": "errado"}, 401),
        ({"Content-Type": "text/plain"}, 415),
    ],
)
def test_portoes_valem_nas_rotas_novas(rota, headers, status):
    h = {"Host": f"127.0.0.1:{PORTA}", "Content-Type": "application/json", "X-Raspador-Token": TOKEN, **headers}
    r = _painel(allow_write=True).handle("POST", rota, h, b"{}")
    assert r.status == status
    r = _painel().handle("GET", rota, {"Host": f"127.0.0.1:{PORTA}", "X-Raspador-Token": TOKEN}, b"")
    assert r.status in (403, 405) if headers.get("Host") == "evil.com" else r.status == 405


# --- CLI ---------------------------------------------------------------------------------------------------------


def test_cli_ui_repassa_flags_e_avisa_escrita(monkeypatch, tmp_path):
    from raspador.cli import main

    recebido = {}

    class Srv:
        def __init__(self, **kw):
            recebido.update(kw)
            self.painel = Painel(port=1, token=TOKEN)

        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            recebido["fechou"] = True

    monkeypatch.setattr(webui, "make_server", lambda **kw: Srv(**kw))
    r = CliRunner().invoke(main, ["ui", "--no-browser", "--allow-write", "--crawl-dir", str(tmp_path / "c")])
    assert r.exit_code == 0, r.output
    assert recebido["allow_write"] is True and recebido["crawl_dir"] == str(tmp_path / "c")
    assert recebido["fechou"] is True
    assert "--allow-write ligado" in r.output


# --- achados da revisão de segurança -----------------------------------------------------------------------------


@pytest.mark.parametrize("rota", ["/api/crawl/validar", "/api/crawl/iniciar"])
def test_crawl_url_com_credencial_e_recusada(rota, site, tmp_path):
    fake = site({})
    st, j = _api(_painel(crawl_dir=tmp_path / "b"), rota, {"url": "https://usr:SEGREDO@ex.com/"})
    assert st == 400 and "SEGREDO" not in json.dumps(j)
    assert fake.urls() == [] and not (tmp_path / "b").exists()


def test_crawl_pausa_pedida_logo_depois_de_iniciar_nao_se_perde(site, rapido):
    rapido["atraso"] = 0.1
    fake = site(_site_paginado(8))
    p = _painel()
    _, j = _api(p, "/api/crawl/iniciar", CFG)
    _api(p, "/api/crawl/pausar", {"id": j["job"]["id"]})
    job = _esperar(p, j["job"]["id"])
    assert job["status"] == "pausado"
    assert len([u for u in fake.urls() if not u.endswith("robots.txt")]) < 8


def _pausado(p, rapido, fake_pages, site):
    rapido["atraso"] = 0.15
    fake = site(fake_pages)
    _, j = _api(p, "/api/crawl/iniciar", CFG)
    job_id = j["job"]["id"]
    _esperar(p, job_id, ate=lambda e: e["paginas"] >= 1)
    _api(p, "/api/crawl/pausar", {"id": job_id})
    assert _esperar(p, job_id)["status"] == "pausado"
    return fake, job_id


def test_crawl_cancelar_pausado_descarta_checkpoint_e_nao_volta_apos_reiniciar(site, rapido, tmp_path):
    base = tmp_path / "base"
    p = _painel(crawl_dir=base)
    _, job_id = _pausado(p, rapido, _site_paginado(8), site)
    assert (base / job_id / "checkpoint.pkl").exists()
    _, r = _api(p, "/api/crawl/cancelar", {"id": job_id})
    assert r["job"]["status"] == "cancelado"
    assert not (base / job_id / "checkpoint.pkl").exists()
    _, lista = _api(_painel(crawl_dir=base), "/api/crawl/lista")
    assert [(x["id"], x["status"], x["retomavel"]) for x in lista["jobs"]] == [(job_id, "cancelado", False)]


def test_crawl_criado_com_allow_private_nao_retoma_sem_a_flag(site, rapido, tmp_path):
    base = tmp_path / "base"
    fake, job_id = _pausado(_painel(crawl_dir=base, allow_private=True), rapido, _site_paginado(8), site)
    antes = len(fake.urls())
    st, r = _api(_painel(crawl_dir=base), "/api/crawl/retomar", {"id": job_id})
    assert st == 409 and r["erro"]["code"] == "RSP-I005" and "--allow-private" in r["erro"]["hint"]
    assert len(fake.urls()) == antes
    # com a flag de novo, retoma
    p3 = _painel(crawl_dir=base, allow_private=True)
    _, r = _api(p3, "/api/crawl/retomar", {"id": job_id})
    assert r["ok"] is True
    assert _esperar(p3, job_id)["status"] == "concluido"


def test_crawl_retomar_confere_o_alvo_de_novo(site, rapido, tmp_path, monkeypatch):
    base = tmp_path / "base"
    fake, job_id = _pausado(_painel(crawl_dir=base), rapido, _site_paginado(8), site)
    antes = len(fake.urls())
    monkeypatch.setattr(webui.http, "resolve", lambda host: ["10.1.2.3"])
    _, r = _api(_painel(crawl_dir=base), "/api/crawl/retomar", {"id": job_id})
    assert r["erro"]["code"] == "RSP-N002" and len(fake.urls()) == antes


def test_encerrar_apaga_a_base_temporaria_mas_nao_o_crawl_dir(site, rapido, tmp_path):
    site(_site_paginado(2))
    p = _painel()
    _, j = _api(p, "/api/crawl/iniciar", CFG)
    _esperar(p, j["job"]["id"])
    base = p.gerente.base
    assert base.exists()
    p.encerrar()
    assert not base.exists()
    p2 = _painel(crawl_dir=tmp_path / "fica")
    _, j = _api(p2, "/api/crawl/iniciar", CFG)
    _esperar(p2, j["job"]["id"])
    p2.encerrar()
    assert (tmp_path / "fica" / j["job"]["id"] / "items.jsonl").exists()


def test_lote_tem_teto_de_bytes():
    itens = [{"x": "a" * 100_000} for _ in range(30)]
    lote = wc._lote(itens, 0)
    assert 1 <= len(lote) < 30
    assert sum(len(json.dumps(i)) for i in lote) <= wc.MAX_LOTE_BYTES + 100_100


def test_job_json_com_id_trocado_e_ignorado(tmp_path):
    base = tmp_path / "base"
    base.mkdir(mode=0o700)
    d = base / "0123456789ab"
    d.mkdir(mode=0o700)
    (d / "job.json").write_text(json.dumps({"id": "ffffffffffff", "config": {"url": "https://ex.com/"}}))
    _, j = _api(_painel(crawl_dir=base), "/api/crawl/lista")
    assert j["jobs"] == []


# --- painel auto-explicativo: guia por tela e exemplos de um clique ---------------------------------------------------


def test_cada_tela_tem_guia_e_ler_e_crawl_tem_exemplos():
    p = _painel()
    html = p.handle("GET", "/", {"Host": f"127.0.0.1:{PORTA}"}, b"").body.decode()
    assert html.count('class="guia"') == 6
    for ex in ('data-exemplo="citacoes"', 'data-exemplo="livro"', 'data-exemplo="vitrine"'):
        assert ex in html
    for ex in ('data-exemplo-crawl="citacoes"', 'data-exemplo-crawl="livros"'):
        assert ex in html
    # nenhum rótulo cru de parâmetro sem explicação ao lado
    assert '<label for="c-delay">download_delay' not in html
    assert '<label for="ler-wait">wait_selector' not in html


@pytest.mark.parametrize(
    "config",
    [
        {
            "url": "https://quotes.toscrape.com/",
            "seguir": "li.next a",
            "item": "div.quote",
            "max_paginas": 3,
            "download_delay": 1.0,
            "concurrent_requests_per_domain": 1,
            "crawl_strategy": "bfs",
            "campos": [
                {"nome": "texto", "seletor": "span.text"},
                {"nome": "autor", "seletor": "small.author"},
                {"nome": "tags", "seletor": "meta.keywords::attr(content)"},
            ],
        },
        {
            "url": "https://books.toscrape.com/",
            "seguir": "li.next a",
            "item": "article.product_pod",
            "max_paginas": 2,
            "download_delay": 1.0,
            "concurrent_requests_per_domain": 1,
            "crawl_strategy": "bfs",
            "campos": [
                {"nome": "titulo", "seletor": "h3 a::attr(title)"},
                {"nome": "preco", "seletor": ".price_color"},
                {"nome": "estoque", "seletor": ".availability"},
                {"nome": "link", "seletor": "h3 a::attr(href)"},
            ],
        },
    ],
)
def test_exemplos_de_crawl_do_painel_passam_na_validacao(config):
    """Os exemplos de um clique (app.js, EXEMPLOS_CRAWL) precisam passar na validação do servidor e na política."""
    js = _painel().handle("GET", "/app.js", {"Host": f"127.0.0.1:{PORTA}"}, b"").body.decode()
    assert config["item"] in js and config["seguir"] in js
    _, j = _api(_painel(), "/api/crawl/validar", config)
    assert j["ok"] is True, j
    assert j["efetivo"]["robots_txt_obey"] is True
