"""Achados do ultrareview do painel (PR 7): URL malformada, dicas, porta 80, token, URL salva, política e auditoria."""

import json
from decimal import Decimal
from fractions import Fraction

import pytest

from raspador import http
from raspador.policy import PolicyError, check_spider_class, override_ativo
from raspador.spiders import Spider
from raspador.webui import Painel

TOKEN = "t" * 43


def _api(p: Painel, rota: str, dados: dict, host: str | None = None, origin: str | None = None):
    h = {
        "Host": host or f"127.0.0.1:{p.port}",
        "Content-Type": "application/json",
        "X-Raspador-Token": TOKEN,
    }
    if origin is not None:
        h["Origin"] = origin
    r = p.handle("POST", rota, h, json.dumps(dados).encode())
    return r.status, json.loads(r.body)


# --- 2: URL malformada é erro de uso, não bug ----------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://[::1",
        "http://[zz]/",
        "http://" + "a" * 64 + ".com/",
        "http://" + ("a" * 60 + ".") * 5 + "com/",  # nome com mais de 253 caracteres
        "http://ex.com:abc/",
        "http://ex.com:99999/",
    ],
)
def test_url_malformada_vira_invalid_url_antes_de_qualquer_dns(url, monkeypatch):
    monkeypatch.setattr(http, "resolve", lambda host: pytest.fail("não devia consultar o DNS"))
    with pytest.raises(http.InvalidURL):
        http.check_url(url)
    with pytest.raises(http.InvalidURL):
        http.check_public_url(url)


@pytest.mark.parametrize("url", ["http://[::1", "http://" + "a" * 64 + ".com/"])
def test_painel_responde_rsp_u001_para_url_malformada(url):
    st, j = _api(Painel(port=8765, token=TOKEN), "/api/ler", {"url": url})
    assert st == 200 and j["ok"] is False
    assert j["erro"]["code"] == "RSP-U001"


def test_rotulo_de_63_caracteres_continua_valido():
    http.check_url("http://" + "a" * 63 + ".com/")


# --- 3: dica do RSP-N002 coerente com --allow-private ------------------------------------------------------------


def test_url_interna_sem_allow_private_sugere_a_flag():
    _, j = _api(Painel(port=8765, token=TOKEN), "/api/ler", {"url": "http://10.0.0.1/"})
    assert j["erro"]["code"] == "RSP-N002"
    assert "--allow-private" in j["erro"]["hint"]


def test_redirect_interno_nao_sugere_allow_private(site):
    site(
        {
            "https://ex.com/robots.txt": (200, "User-agent: *\nAllow: /", {}),
            "https://ex.com/p": (302, "", {"Location": "http://10.0.0.1/admin"}),
        }
    )
    for allow in (False, True):
        _, j = _api(Painel(port=8765, token=TOKEN, allow_private=allow), "/api/ler", {"url": "https://ex.com/p"})
        assert j["erro"]["code"] == "RSP-N002"
        assert "--allow-private" not in j["erro"]["hint"]
        assert "sempre" in j["erro"]["hint"]


# --- 4: porta 80 sem porta no Host -------------------------------------------------------------------------------


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "127.0.0.1:80"])
def test_porta_80_aceita_host_sem_porta(host):
    st, _ = _api(Painel(port=80, token=TOKEN), "/api/info", {}, host=host, origin=f"http://{host.split(':')[0]}")
    assert st == 200


def test_fora_da_porta_80_host_sem_porta_continua_recusado():
    st, _ = _api(Painel(port=8080, token=TOKEN), "/api/info", {}, host="127.0.0.1")
    assert st == 403
    st, _ = _api(Painel(port=8080, token=TOKEN), "/api/info", {}, origin="http://127.0.0.1")
    assert st == 403


# --- 1 e 5: página --------------------------------------------------------------------------------------------


def _js() -> str:
    p = Painel(port=8765, token=TOKEN)
    return p.handle("GET", "/app.js", {"Host": "127.0.0.1:8765"}, b"").body.decode()


def test_url_lembrada_nao_guarda_credencial_nem_query():
    js = _js()
    assert 'guardar("url", url)' not in js
    assert "semCredencial(url)" in js
    assert 'u.protocol === "http:"' in js
    # origin + pathname: sem userinfo, sem query, sem fragmento
    assert "u.origin + u.pathname" in js


def test_token_e_relido_quando_so_o_fragmento_muda():
    js = _js()
    assert 'addEventListener("hashchange"' in js
    assert "const TOKEN" not in js


# --- 6: mensagem do slots não sugere override que não resolve ---------------------------------------------------


def test_slots_nao_inteiro_nao_sugere_policy_override():
    class Base:
        name = "x"

    with pytest.raises(PolicyError) as e:
        check_spider_class(type("S", (Base,), {"concurrent_requests_per_domain": 2.5, "policy_override": "meu"}))
    assert "policy_override" not in e.value.alternative


# --- 7: auditoria e política com o mesmo critério de override ---------------------------------------------------


@pytest.mark.parametrize(
    ("valor", "ativo"),
    [("motivo", True), ("  x ", True), ("", False), ("  ", False), (None, False), (True, False), (1, False)],
)
def test_override_ativo(valor, ativo):
    assert override_ativo(valor) is ativo


def test_override_em_branco_nao_vai_para_a_auditoria(tmp_path):
    audit = tmp_path / "audit.jsonl"

    class S(Spider):
        name = "branco"
        start_urls = ["https://ex.com/"]
        policy_override = "   "
        audit_path = audit

        async def parse(self, response):
            yield {}

    S()
    eventos = audit.read_text().splitlines() if audit.exists() else []
    assert not any("policy_override" in e for e in eventos)


def test_override_de_verdade_continua_na_auditoria(tmp_path):
    audit = tmp_path / "audit.jsonl"

    class S(Spider):
        name = "real"
        start_urls = ["https://ex.com/"]
        policy_override = "API minha"
        download_delay = 0.1
        audit_path = audit

        async def parse(self, response):
            yield {}

    S()
    assert any("policy_override" in e for e in audit.read_text().splitlines())


# --- 8: tipos numéricos que o sleep aceita --------------------------------------------------------------------


@pytest.mark.parametrize("delay", [Fraction(3, 2), 2, 1.0])
def test_delay_real_nao_builtin_e_aceito(delay):
    class S(Spider):
        name = "fr"
        download_delay = delay

    assert S.download_delay == delay


def test_delay_numpy_e_slots_numpy_sao_aceitos():
    np = pytest.importorskip("numpy")

    class S(Spider):
        name = "np"
        download_delay = np.float64(1.5)
        concurrent_requests_per_domain = np.int64(2)

    assert S.concurrent_requests_per_domain == 2


def test_delay_decimal_e_recusado_com_motivo():
    """Decimal não é numbers.Real e quebra o `loop.call_later` (float + Decimal); recusar cedo é o certo."""
    with pytest.raises(PolicyError) as e:

        class S(Spider):
            name = "dec"
            download_delay = Decimal("1")

    assert e.value.code == "RSP-P005"
