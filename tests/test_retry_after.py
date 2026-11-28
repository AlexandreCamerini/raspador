"""Retry-After próprio do raspador.Spider e caracterização do AutoThrottle do upstream.

O upstream só honra Retry-After dentro do AutoThrottle, e trunca o valor em `autothrottle_max_delay`: um
`Retry-After: 300` com o teto padrão de 60 s faz o retry sair antes do que o site pediu. O raspador guarda um
prazo absoluto por domínio e espera por ele antes de qualquer request ao domínio, com ou sem AutoThrottle. Acima
de `max_retry_after` o domínio para.

Relógio e sleep são trocados só nos aliases do raspador (`_agora`, `_esperar`): o loop do engine faz polling com
`anyio.sleep` e não pode ser tocado.
"""

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import pytest

import raspador.spiders as sp
from raspador.policy import PolicyError
from raspador.spiders import DomainStopped, Spider

ROBOTS_OK = (200, "User-agent: *\nAllow: /", {})


class Base(Spider):
    name = "retry"
    download_delay = 0.0
    autothrottle_enabled = False
    concurrent_requests = 1
    policy_override = "teste automatizado em memória"


@pytest.fixture
def relogio(monkeypatch):
    """Relógio falso: `_esperar(s)` avança o tempo em vez de dormir e registra cada espera."""

    class Relogio:
        t = 1000.0
        esperas: list[float] = []
        ao_esperar = None

        def agora(self):
            return self.t

        async def esperar(self, s):
            self.esperas.append(round(s, 6))
            self.t += s
            if self.ao_esperar:
                self.ao_esperar()

    r = Relogio()
    r.esperas = []
    monkeypatch.setattr(sp, "_agora", r.agora)
    monkeypatch.setattr(sp, "_esperar", r.esperar)
    return r


def _cura(fake, url, body="<h1>ok</h1>"):
    """O servidor se recupera depois da espera: a próxima resposta de `url` é 200."""
    return lambda: fake.pages.__setitem__(url, (200, body, {}))


# --- parser ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("valor", "esperado"),
    [("120", 120.0), ("0", 0.0), ("1.5", 1.5), ("-5", 0.0), (" 30 ", 30.0)],
)
def test_retry_after_em_segundos(valor, esperado):
    assert sp._retry_after({"Retry-After": valor}) == esperado


@pytest.mark.parametrize("valor", ["nan", "inf", "-inf", "1e999", "abc", "", "  "])
def test_retry_after_ilegivel_ou_nao_finito_e_ignorado(valor):
    assert sp._retry_after({"Retry-After": valor}) is None


def test_retry_after_ausente_e_chave_sem_caixa():
    assert sp._retry_after({}) is None
    assert sp._retry_after({"retry-after": "7"}) == 7.0


def test_retry_after_como_data_http():
    futuro = format_datetime(datetime.now(UTC) + timedelta(seconds=90), usegmt=True)
    passado = format_datetime(datetime.now(UTC) - timedelta(seconds=90), usegmt=True)
    assert 85 <= (sp._retry_after({"Retry-After": futuro}) or 0) <= 91
    assert sp._retry_after({"Retry-After": passado}) == 0.0


# --- spider ------------------------------------------------------------------------------------------------------


def test_retry_after_e_honrado_sem_autothrottle(site, relogio, tmp_path):
    fake = site({"https://ex.com/robots.txt": ROBOTS_OK, "https://ex.com/": (429, "", {"Retry-After": "30"})})
    relogio.ao_esperar = _cura(fake, "https://ex.com/")

    class S(Base):
        start_urls = ["https://ex.com/"]
        audit_path = tmp_path / "a.jsonl"

        async def parse(self, response):
            yield {"h1": response.css("h1::text").get()}

    assert S().start().items == [{"h1": "ok"}]
    assert relogio.esperas == [30.0]
    assert fake.urls().count("https://ex.com/") == 2


def test_retry_after_acima_do_max_delay_do_autothrottle_nao_e_truncado(site, relogio, tmp_path):
    fake = site({"https://ex.com/robots.txt": ROBOTS_OK, "https://ex.com/": (503, "", {"Retry-After": "200"})})
    relogio.ao_esperar = _cura(fake, "https://ex.com/")

    class S(Base):
        start_urls = ["https://ex.com/"]
        audit_path = tmp_path / "a.jsonl"
        autothrottle_enabled = True
        autothrottle_start_delay = 0.0
        autothrottle_max_delay = 0.01  # o upstream sozinho esperaria só isso

        async def parse(self, response):
            yield {"h1": response.css("h1::text").get()}

    assert S().start().items == [{"h1": "ok"}]
    assert relogio.esperas == [200.0]


def test_prazo_e_absoluto_e_vale_para_todo_o_dominio(site, relogio, tmp_path):
    fake = site(
        {
            "https://ex.com/robots.txt": ROBOTS_OK,
            "https://ex.com/a": (429, "", {"Retry-After": "30"}),
            "https://ex.com/b": (200, "<h1>b</h1>", {}),
        }
    )
    relogio.ao_esperar = _cura(fake, "https://ex.com/a", "<h1>a</h1>")

    class S(Base):
        start_urls = ["https://ex.com/a", "https://ex.com/b"]
        audit_path = tmp_path / "a.jsonl"

        async def parse(self, response):
            yield {"h1": response.css("h1::text").get()}

    items = S().start().items
    assert sorted(i["h1"] for i in items) == ["a", "b"]
    # /b espera o prazo; o retry de /a, que sai depois, já encontra o prazo vencido: uma espera só, não duas
    assert relogio.esperas == [30.0]


def test_retry_after_acima_de_max_retry_after_para_o_dominio(site, relogio, tmp_path):
    fake = site(
        {
            "https://ex.com/robots.txt": ROBOTS_OK,
            "https://ex.com/a": (429, "", {"Retry-After": "3600"}),
            "https://ex.com/b": (200, "<h1>b</h1>", {}),
        }
    )
    erros = []

    class S(Base):
        start_urls = ["https://ex.com/a", "https://ex.com/b"]
        audit_path = tmp_path / "a.jsonl"
        max_retry_after = 300.0

        async def parse(self, response):
            yield {"h1": response.css("h1::text").get()}

        async def on_error(self, request, error):
            erros.append(error)

    assert S().start().items == []
    assert relogio.esperas == []
    assert fake.urls().count("https://ex.com/a") == 1 and "https://ex.com/b" not in fake.urls()
    assert erros and all(isinstance(e, DomainStopped) for e in erros)
    auditoria = (tmp_path / "a.jsonl").read_text()
    assert '"domain_stopped"' in auditoria and "Retry-After" in auditoria


def test_retry_after_ilegivel_nao_gera_espera(site, relogio, tmp_path):
    fake = site({"https://ex.com/robots.txt": ROBOTS_OK, "https://ex.com/": (429, "", {"Retry-After": "nan"})})

    class S(Base):
        start_urls = ["https://ex.com/"]
        audit_path = tmp_path / "a.jsonl"
        max_blocked_retries = 1

        async def parse(self, response):
            yield {"ok": True}

    assert S().start().items == []
    assert relogio.esperas == []
    assert fake.urls().count("https://ex.com/") == 2


@pytest.mark.parametrize("valor", [-1, float("nan"), float("inf"), "300", None])
def test_max_retry_after_invalido_e_recusado_mesmo_com_override(valor):
    with pytest.raises(PolicyError) as e:
        type("S", (Base,), {"max_retry_after": valor})
    assert e.value.option == "max_retry_after"


# --- AutoThrottle do upstream (caracterização) -------------------------------------------------------------------


def _throttle_spider(tmp_path, paginas):
    class S(Base):
        start_urls = paginas
        audit_path = tmp_path / "a.jsonl"
        autothrottle_enabled = True
        autothrottle_start_delay = 0.001
        autothrottle_max_delay = 0.05
        max_blocked_retries = 0

        async def parse(self, response):
            yield {"ok": True}

    return S


def test_autothrottle_dobra_o_delay_em_bloqueio_sem_header(site, relogio, tmp_path):
    site({"https://ex.com/robots.txt": ROBOTS_OK, "https://ex.com/": (503, "", {})})
    delays = _throttle_spider(tmp_path, ["https://ex.com/"])().start().stats.autothrottle_delays
    [delay] = delays.values()
    assert delay >= 0.002  # start_delay * 2: bloqueio nunca acelera


def test_autothrottle_usa_retry_after_e_respeita_o_teto(site, relogio, tmp_path):
    site({"https://ex.com/robots.txt": ROBOTS_OK, "https://ex.com/": (429, "", {"Retry-After": "0.02"})})
    [delay] = _throttle_spider(tmp_path, ["https://ex.com/"])().start().stats.autothrottle_delays.values()
    assert 0.02 <= delay <= 0.05  # >= Retry-After; a latência real pode somar, o teto corta

    site({"https://ex.com/robots.txt": ROBOTS_OK, "https://ex.com/": (429, "", {"Retry-After": "120"})})
    [delay] = _throttle_spider(tmp_path, ["https://ex.com/"])().start().stats.autothrottle_delays.values()
    assert delay == 0.05  # o upstream trunca no max_delay; quem garante os 120 s é o prazo do raspador


# --- achados da revisão ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("valor", ["1_0", "٣٠", "30s", "30, 60", "+5", "0x10"])
def test_retry_after_so_aceita_digitos_ascii(valor):
    assert sp._retry_after({"Retry-After": valor}) is None


def test_retry_after_vale_para_o_host_pedido_e_para_o_final_do_redirect(site, relogio, tmp_path):
    fake = site(
        {
            "https://ex.com/robots.txt": ROBOTS_OK,
            "https://www.ex.com/robots.txt": ROBOTS_OK,
            "https://ex.com/": (301, "", {"location": "https://www.ex.com/"}),
            "https://www.ex.com/": (429, "", {"Retry-After": "30"}),
        }
    )
    relogio.ao_esperar = _cura(fake, "https://www.ex.com/")

    class S(Base):
        start_urls = ["https://ex.com/"]
        allowed_domains = {"ex.com"}
        audit_path = tmp_path / "a.jsonl"

        async def parse(self, response):
            yield {"h1": response.css("h1::text").get()}

    assert S().start().items == [{"h1": "ok"}]
    assert relogio.esperas == [30.0]
    assert fake.urls().count("https://www.ex.com/") == 2


def test_salto_de_redirect_respeita_prazo_do_host_destino(site, relogio, tmp_path):
    fake = site(
        {
            "https://ex.com/robots.txt": ROBOTS_OK,
            "https://www.ex.com/robots.txt": ROBOTS_OK,
            "https://www.ex.com/a": (429, "", {"Retry-After": "30"}),
            "https://ex.com/b": (301, "", {"location": "https://www.ex.com/b"}),
            "https://www.ex.com/b": (200, "<h1>b</h1>", {}),
        }
    )
    b_antes_da_espera = []

    def ao_esperar():
        b_antes_da_espera.append("https://www.ex.com/b" in fake.urls())
        _cura(fake, "https://www.ex.com/a", "<h1>a</h1>")()

    relogio.ao_esperar = ao_esperar

    class S(Base):
        start_urls = ["https://www.ex.com/a", "https://ex.com/b"]
        allowed_domains = {"ex.com"}
        audit_path = tmp_path / "a.jsonl"

        async def parse(self, response):
            yield {"h1": response.css("h1::text").get()}

    assert sorted(i["h1"] for i in S().start().items) == ["a", "b"]
    assert relogio.esperas == [30.0]
    assert b_antes_da_espera == [False]  # o salto para www.ex.com/b esperou o prazo de www.ex.com


def test_dominio_parado_durante_a_espera_nao_recebe_o_request(site, relogio, tmp_path):
    fake = site(
        {
            "https://ex.com/robots.txt": ROBOTS_OK,
            "https://ex.com/a": (429, "", {"Retry-After": "30"}),
            "https://ex.com/b": (200, "<h1>b</h1>", {}),
        }
    )
    erros = []

    class S(Base):
        start_urls = ["https://ex.com/a", "https://ex.com/b"]
        audit_path = tmp_path / "a.jsonl"

        async def parse(self, response):
            yield {"h1": response.css("h1::text").get()}

        async def on_error(self, request, error):
            erros.append((request.url, error))

    s = S()
    relogio.ao_esperar = lambda: s._stopped_domains.add("ex.com")
    s.start()
    assert "https://ex.com/b" not in fake.urls()
    assert any(u == "https://ex.com/b" and isinstance(e, DomainStopped) for u, e in erros)


def test_espera_recalcula_se_o_prazo_foi_estendido_durante_o_sono(site, relogio, tmp_path):
    fake = site({"https://ex.com/robots.txt": ROBOTS_OK, "https://ex.com/": (429, "", {"Retry-After": "30"})})

    class S(Base):
        start_urls = ["https://ex.com/"]
        audit_path = tmp_path / "a.jsonl"

        async def parse(self, response):
            yield {"h1": response.css("h1::text").get()}

    s = S()
    estendido = []

    def ao_esperar():
        if not estendido:  # outra task recebeu Retry-After: 120 enquanto esta dormia
            estendido.append(1)
            s._not_before["ex.com"] = relogio.t + 90
        else:
            _cura(fake, "https://ex.com/")()

    relogio.ao_esperar = ao_esperar
    assert s.start().items == [{"h1": "ok"}]
    assert relogio.esperas == [30.0, 90.0]
    assert fake.urls().count("https://ex.com/") == 2  # nenhum request antes do prazo estendido


def test_max_retry_after_inteiro_enorme_e_recusado_com_policy_error():
    with pytest.raises(PolicyError):
        type("S", (Base,), {"max_retry_after": 1 << 2000})
