"""Estratégia de crawl BFS/DFS: `crawl_strategy` na classe do spider, validado pela política (RSP-P011).

O upstream já ordena a fila por (prioridade, contador): o contador cresce no BFS (o mais antigo sai primeiro) e
decresce no DFS (o mais novo sai primeiro). O raspador só expõe a opção e valida o valor na definição da classe,
para que um valor inválido vire PolicyError com código e dica, e não um `ValueError` cru no meio do `start()`.
Com `concurrent_requests = 1` a ordem de visita é determinística.
"""

import pytest

import raspador.spiders as sp
from raspador.policy import PolicyError
from raspador.spiders import Spider

ROBOTS_OK = (200, "User-agent: *\nAllow: /", {})

# Árvore de dois níveis: / -> a, b; a -> a1, a2; b -> b1, b2
ARVORE = {
    "https://ex.com/robots.txt": ROBOTS_OK,
    "https://ex.com/": (200, '<a href="/a">a</a><a href="/b">b</a>', {}),
    "https://ex.com/a": (200, '<a href="/a1">a1</a><a href="/a2">a2</a>', {}),
    "https://ex.com/b": (200, '<a href="/b1">b1</a><a href="/b2">b2</a>', {}),
    "https://ex.com/a1": (200, "<h1>a1</h1>", {}),
    "https://ex.com/a2": (200, "<h1>a2</h1>", {}),
    "https://ex.com/b1": (200, "<h1>b1</h1>", {}),
    "https://ex.com/b2": (200, "<h1>b2</h1>", {}),
}

ORDEM_BFS = ["/", "/a", "/b", "/a1", "/a2", "/b1", "/b2"]
# DFS do upstream: o filho enfileirado por último sai primeiro, então o ramo b vem antes do a
ORDEM_DFS = ["/", "/b", "/b2", "/b1", "/a", "/a2", "/a1"]


_PADRAO = object()


def _spider(estrategia: object = _PADRAO, pausar_em: str | None = None):
    attrs: dict = {
        "name": "estrategia",
        "start_urls": ["https://ex.com/"],
        "download_delay": 0.0,
        "autothrottle_enabled": False,
        "concurrent_requests": 1,
        "policy_override": "teste automatizado em memória",
    }
    if estrategia is not _PADRAO:
        attrs["crawl_strategy"] = estrategia

    async def parse(self, response):
        for href in response.css("a::attr(href)").getall():
            yield response.follow(href)
        if pausar_em is not None and response.url == f"https://ex.com{pausar_em}":
            self.pause()

    attrs["parse"] = parse
    return type("S", (Spider,), attrs)


def _visitas(fake) -> list[str]:
    return [u.removeprefix("https://ex.com") for u in fake.urls() if not u.endswith("/robots.txt")]


# --- ordem de visita -----------------------------------------------------------------------------------------------


def test_padrao_e_bfs(site):
    fake = site(dict(ARVORE))
    S = _spider()
    assert S.crawl_strategy == "bfs"
    S().start()
    assert _visitas(fake) == ORDEM_BFS


def test_bfs_explicito_visita_por_nivel(site):
    fake = site(dict(ARVORE))
    _spider("bfs")().start()
    assert _visitas(fake) == ORDEM_BFS


def test_dfs_desce_no_ramo_antes_de_voltar(site):
    fake = site(dict(ARVORE))
    _spider("dfs")().start()
    assert _visitas(fake) == ORDEM_DFS


@pytest.mark.parametrize("estrategia", ["bfs", "dfs"])
def test_prioridade_vence_a_estrategia(site, estrategia):
    """A estratégia só desempata requests de mesma prioridade; prioridade maior sai primeiro nas duas."""

    class S(_spider(estrategia)):
        async def parse(self, response):
            if response.url == "https://ex.com/":
                # no BFS sairia /a primeiro e no DFS /c; com prioridade, /b vence nas duas
                yield response.follow("/a")
                yield response.follow("/b", priority=10)
                yield response.follow("/c")

    paginas = dict(ARVORE) | {"https://ex.com/c": (200, "<h1>c</h1>", {})}
    fake = site(paginas)
    S().start()
    esperado = {"bfs": ["/", "/b", "/a", "/c"], "dfs": ["/", "/b", "/c", "/a"]}[estrategia]
    assert _visitas(fake) == esperado


# --- checkpoint --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("estrategia", "ordem"), [("dfs", ORDEM_DFS), ("bfs", ORDEM_BFS)])
def test_retomada_do_checkpoint_preserva_a_ordem(site, tmp_path, estrategia, ordem):
    """Pausar no meio e retomar visita o resto na mesma ordem de um crawl sem pausa, sem repetir página."""
    fake = site(dict(ARVORE))
    crawldir = tmp_path / "crawl"
    S = _spider(estrategia, pausar_em="/b")

    primeira = S(crawldir=crawldir).start()
    assert primeira.paused is True
    feitas = _visitas(fake)
    assert feitas == ordem[: ordem.index("/b") + 1]

    segunda = S(crawldir=crawldir).start()
    assert segunda.paused is False
    assert _visitas(fake) == ordem


# --- política ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("valor", ["BFS", "random", "", None, 1, True, ["dfs"]])
def test_valor_invalido_e_recusado_na_definicao_da_classe(valor):
    with pytest.raises(PolicyError) as e:
        _spider(valor)
    assert e.value.code == "RSP-P011"
    assert e.value.option == "crawl_strategy"
    assert "bfs" in str(e.value) and "dfs" in str(e.value)


def test_valor_invalido_e_recusado_mesmo_com_policy_override():
    with pytest.raises(PolicyError) as e:

        class S(Spider):
            name = "x"
            policy_override = "tenho motivo"
            crawl_strategy = "aleatorio"  # type: ignore[assignment]

    assert e.value.code == "RSP-P011"


def test_dfs_nao_muda_o_ritmo_por_dominio():
    """DFS só muda a ordem da fila: os limites de ritmo continuam valendo sem policy_override."""
    with pytest.raises(PolicyError) as e:

        class S(Spider):
            name = "x"
            crawl_strategy = "dfs"
            download_delay = 0.0

    assert e.value.code == "RSP-P005"

    class Ok(Spider):
        name = "ok"
        crawl_strategy = "dfs"

    assert Ok.download_delay == 1.0
    assert Ok.concurrent_requests_per_domain == 1


def test_dfs_respeita_retry_after(site, monkeypatch):
    """Um 503 com Retry-After no meio de um ramo DFS espera o prazo exato antes do retry, como no BFS."""
    esperas: list[float] = []
    t = [1000.0]

    async def esperar(s):
        esperas.append(round(s, 6))
        t[0] += s
        fake.pages["https://ex.com/b2"] = (200, "<h1>b2</h1>", {})

    monkeypatch.setattr(sp, "_agora", lambda: t[0])
    monkeypatch.setattr(sp, "_esperar", esperar)
    paginas = dict(ARVORE)
    paginas["https://ex.com/b2"] = (503, "ocupado", {"Retry-After": "30"})
    fake = site(paginas)

    _spider("dfs")().start()
    assert any(abs(x - 30.0) < 1e-6 for x in esperas)
    visitas = _visitas(fake)
    # o upstream baixa a prioridade do retry em 1: ele sai depois de toda a fila de prioridade 0, nas duas
    # estratégias, e a espera do Retry-After acontece quando ele sai
    assert visitas == [*ORDEM_DFS, "/b2"]
