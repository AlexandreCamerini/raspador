"""Backend de storage adaptativo plugável: `adaptive.configure(storage=Classe)`.

O padrão continua o SQLite em `$RASPADOR_HOME/adaptive.db`. Uma classe própria herda `StorageSystemMixin` do
upstream e recebe só a `url` da página; o raspador embrulha em `lru_cache` (uma instância por URL), como o upstream
exige, e a usa em todos os pontos de entrada: `raspador.Selector`, `selector_config()` e respostas HTTP.
"""

import pytest
from scrapling.core.storage import StorageSystemMixin
from scrapling.core.utils import _StorageTools

import raspador
from raspador import adaptive

V1 = """<html><body><div class="produto"><h1>Café</h1>
<span id="preco" class="valor destaque">R$ 32,90</span></div></body></html>"""

V2 = """<html><body><main><section class="item-card"><h2>Café</h2>
<div class="info"><p class="valor destaque novo" data-k="p">R$ 34,50</p></div></section></main></body></html>"""


class Memoria(StorageSystemMixin):
    """Backend em memória: chave (domínio, identifier), como o SQLite do upstream."""

    dados: dict = {}
    urls: list = []

    def __init__(self, url=None):
        super().__init__(url)
        Memoria.urls.append(url)

    def save(self, element, identifier):
        Memoria.dados[(self._get_base_url(), identifier)] = _StorageTools.element_to_dict(element)

    def retrieve(self, identifier):
        return Memoria.dados.get((self._get_base_url(), identifier))


@pytest.fixture
def memoria():
    Memoria.dados = {}
    Memoria.urls = []
    adaptive.configure(storage=Memoria)
    yield Memoria
    adaptive.reset()


def test_selector_usa_o_backend_configurado(memoria):
    antes = raspador.Selector(V1, url="https://loja.exemplo.com/cafe", adaptive=True)
    antes.css("#preco", auto_save=True)
    assert list(memoria.dados) == [("exemplo.com", "#preco")]
    assert not adaptive.path().exists()  # nada foi para o SQLite

    depois = raspador.Selector(V2, url="https://loja.exemplo.com/cafe", adaptive=True)
    assert depois.css("#preco", adaptive=True)[0].text == "R$ 34,50"


def test_backend_recebe_a_url_e_isola_dominios(memoria):
    raspador.Selector(V1, url="https://loja.exemplo.com/cafe", adaptive=True).css("#preco", auto_save=True)
    outro = raspador.Selector(V2, url="https://outra.exemplo.org/cafe", adaptive=True)
    assert outro.css("#preco", adaptive=True) == []
    assert "https://loja.exemplo.com/cafe" in memoria.urls and "https://outra.exemplo.org/cafe" in memoria.urls


def test_uma_instancia_por_url(memoria):
    for _ in range(3):
        raspador.Selector(V1, url="https://loja.exemplo.com/cafe", adaptive=True)
    assert memoria.urls.count("https://loja.exemplo.com/cafe") == 1


def test_resposta_http_e_selector_config_usam_o_backend(site, memoria):
    site({"https://loja.exemplo.com/robots.txt": (404, "", {}), "https://loja.exemplo.com/cafe": (200, V1, {})})
    with raspador.http_session(selector_config=adaptive.selector_config()) as s:
        s.get("https://loja.exemplo.com/cafe").css("#preco", auto_save=True)
    assert ("exemplo.com", "#preco") in memoria.dados
    assert adaptive.selector_config()["storage"].__wrapped__.__mro__[1] is Memoria


def test_reset_e_configure_com_caminho_voltam_ao_sqlite(memoria, tmp_path):
    adaptive.reset()
    raspador.Selector(V1, url="https://loja.exemplo.com/cafe", adaptive=True).css("#preco", auto_save=True)
    assert memoria.dados == {} and adaptive.path().exists()

    adaptive.configure(storage=Memoria)
    destino = adaptive.configure(tmp_path / "outro.db")
    raspador.Selector(V1, url="https://loja.exemplo.com/cafe", adaptive=True).css("#preco", auto_save=True)
    assert memoria.dados == {} and destino.exists()


class SemMixin:
    def save(self, element, identifier): ...
    def retrieve(self, identifier): ...


class Abstrata(StorageSystemMixin):
    def save(self, element, identifier): ...


@pytest.mark.parametrize("valor", [Memoria(), SemMixin, Abstrata, "sqlite", 42])
def test_backend_invalido_e_recusado(valor):
    with pytest.raises(TypeError):
        adaptive.configure(storage=valor)
    assert adaptive.selector_config()["storage"] is adaptive.RaspadorStorage


def test_caminho_e_backend_juntos_ou_nenhum_e_recusado(tmp_path):
    with pytest.raises(ValueError):
        adaptive.configure(tmp_path / "x.db", storage=Memoria)
    with pytest.raises(ValueError):
        adaptive.configure()
