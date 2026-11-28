"""Lifecycle hooks herdados do upstream (on_start, on_close, on_error) no raspador.Spider.

O código é do engine do Scrapling; o que se trava aqui é o contrato visto por quem usa o raspador: a ordem das
chamadas, o `resuming` com crawldir e quais recusas da camada de compliance chegam ao `on_error` (e quais não).
"""

import pytest

import raspador
from raspador.policy import PolicyError
from raspador.robots import RobotsDenied
from raspador.spiders import DomainStopped, OffsiteRequest, Spider

ROBOTS_OK = (200, "User-agent: *\nAllow: /", {})
ROBOTS_PRIVADO = (200, "User-agent: *\nDisallow: /privado\n", {})


class Base(Spider):
    name = "hooks"
    download_delay = 0.0
    autothrottle_enabled = False
    concurrent_requests = 1
    policy_override = "teste automatizado em memória"


def _spider(base=Base, **attrs):
    """Spider que registra cada hook em `self.log`; `attrs` sobrescreve atributos e métodos."""

    class S(base):
        async def on_start(self, resuming=False):
            self.log.append(("start", resuming))

        async def on_close(self):
            self.log.append(("close",))

        async def on_error(self, request, error):
            self.log.append(("error", request.url, error))

        async def parse(self, response):
            yield {"url": response.url}

    for k, v in attrs.items():
        setattr(S, k, v)
    return S


def _novo(cls, tmp_path, **kw):
    s = cls(**kw)
    s.log = []
    s.audit_path = tmp_path / "audit.jsonl"
    return s


def _erros(s):
    return [(url, err) for _, url, err in (e for e in s.log if e[0] == "error")]


def test_on_start_antes_de_qualquer_request_e_on_close_depois_do_ultimo_item(site, tmp_path):
    fake = site({"https://ex.com/robots.txt": ROBOTS_OK, "https://ex.com/": (200, "<h1>x</h1>", {})})
    vistos = []

    async def on_start(self, resuming=False):
        vistos.append(len(fake.requests))  # nem o robots.txt saiu ainda
        self.log.append(("start", resuming))

    async def on_close(self):
        vistos.append(len(fake.requests))
        self.log.append(("close",))

    s = _novo(_spider(start_urls=["https://ex.com/"], on_start=on_start, on_close=on_close), tmp_path)
    result = s.start()
    assert result.items == [{"url": "https://ex.com/"}]
    assert s.log == [("start", False), ("close",)]
    assert vistos == [0, 2]  # on_close vê o robots.txt e a página já feitos


def test_excecao_no_callback_vai_para_on_error_e_on_close_ainda_roda(site, tmp_path):
    site({"https://ex.com/robots.txt": ROBOTS_OK, "https://ex.com/": (200, "<h1>x</h1>", {})})

    async def parse(self, response):
        yield {"antes": True}
        raise ValueError("quebrou no parse")

    s = _novo(_spider(start_urls=["https://ex.com/"], parse=parse), tmp_path)
    result = s.start()
    assert result.items == [{"antes": True}]  # o que saiu antes do erro fica
    [(url, err)] = _erros(s)
    assert url == "https://ex.com/" and isinstance(err, ValueError)
    assert s.log[-1] == ("close",)


def test_recusa_de_politica_no_fetch_chega_ao_on_error(site, tmp_path):
    fake = site({"https://ex.com/robots.txt": ROBOTS_OK, "https://ex.com/": (200, "<h1>x</h1>", {})})

    async def parse(self, response):
        yield raspador.spiders.Request("https://ex.com/b", impersonate="chrome")

    s = _novo(_spider(start_urls=["https://ex.com/"], parse=parse), tmp_path)
    s.start()
    [(url, err)] = _erros(s)
    assert url == "https://ex.com/b"
    assert isinstance(err, PolicyError) and err.code == "RSP-P002"
    assert "https://ex.com/b" not in fake.urls()


def test_redirect_para_fora_de_allowed_domains_chega_ao_on_error(site, tmp_path):
    site({"https://ex.com/robots.txt": ROBOTS_OK, "https://ex.com/c": (302, "", {"location": "https://fora.com/x"})})
    s = _novo(_spider(start_urls=["https://ex.com/c"], allowed_domains={"ex.com"}), tmp_path)
    assert s.start().items == []
    [(url, err)] = _erros(s)
    assert url == "https://ex.com/c" and isinstance(err, OffsiteRequest)


def test_robots_na_url_pedida_e_silencioso_mas_no_redirect_chega_ao_on_error(site, tmp_path):
    fake = site(
        {
            "https://ex.com/robots.txt": ROBOTS_PRIVADO,
            "https://ex.com/privado/a": (200, "segredo", {}),
            "https://ex.com/r": (302, "", {"location": "/privado/b"}),
            "https://ex.com/privado/b": (200, "segredo", {}),
        }
    )
    s = _novo(_spider(start_urls=["https://ex.com/privado/a", "https://ex.com/r"]), tmp_path)
    result = s.start()
    assert result.items == []
    # URL pedida e proibida: o engine do upstream descarta antes do fetch e só conta, sem on_error
    assert result.stats.robots_disallowed_count == 1
    # destino de redirect proibido: a camada recusa no fetch, e isso é um erro do request
    [(url, err)] = _erros(s)
    assert url == "https://ex.com/r" and isinstance(err, RobotsDenied)
    assert not any("/privado/" in u for u in fake.urls())


def test_dominio_parado_por_bloqueios_chega_ao_on_error(site, tmp_path):
    pages = {"https://ex.com/robots.txt": ROBOTS_OK} | {f"https://ex.com/{i}": (403, "", {}) for i in range(5)}
    site(pages)
    s = _novo(
        _spider(start_urls=[f"https://ex.com/{i}" for i in range(5)], max_blocked_retries=0, max_consecutive_blocks=3),
        tmp_path,
    )
    s.start()
    parados = [url for url, err in _erros(s) if isinstance(err, DomainStopped)]
    assert parados == ["https://ex.com/3", "https://ex.com/4"]


def test_on_start_recebe_resuming_true_ao_retomar_do_crawldir(site, tmp_path):
    site(
        {
            "https://ex.com/robots.txt": ROBOTS_OK,
            "https://ex.com/1": (200, '<a href="/2">2</a>', {}),
            "https://ex.com/2": (200, "<h1>2</h1>", {}),
        }
    )

    async def parse(self, response):
        yield {"url": response.url}
        for href in response.css("a::attr(href)").getall():
            yield response.follow(href)
        if response.url.endswith("/1"):
            self.pause()

    S = _spider(name="hooks-resume", start_urls=["https://ex.com/1"], parse=parse)
    crawldir = tmp_path / "crawl"
    primeira = _novo(S, tmp_path, crawldir=crawldir)
    assert primeira.start().paused is True
    assert primeira.log == [("start", False), ("close",)]  # on_close roda também na pausa

    segunda = _novo(S, tmp_path, crawldir=crawldir)
    assert segunda.start().items == [{"url": "https://ex.com/2"}]
    assert segunda.log == [("start", True), ("close",)]


def test_excecao_no_on_start_propaga_e_on_close_nao_roda(site, tmp_path):
    fake = site({"https://ex.com/robots.txt": ROBOTS_OK, "https://ex.com/": (200, "<h1>x</h1>", {})})

    async def on_start(self, resuming=False):
        raise RuntimeError("setup falhou")

    s = _novo(_spider(start_urls=["https://ex.com/"], on_start=on_start), tmp_path)
    with pytest.raises(RuntimeError, match="setup falhou"):
        s.start()
    assert s.log == []  # contrato do upstream: on_close só cobre o que roda depois de on_start
    assert fake.requests == []
