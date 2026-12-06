"""M4: feeds XML/CSV, ShopifySpider e integração com Scrapy, todos com a política do raspador."""

import pytest

from raspador.policy import PolicyError
from raspador.spiders import CSVFeedSpider, ShopifySpider, XMLFeedSpider

TESTE = {"download_delay": 0.0, "autothrottle_enabled": False, "policy_override": "teste automatizado em memória"}
ROBOTS_OK = (200, "User-agent: *\nAllow: /", {})


def test_templates_novos_herdam_robots_obrigatorio():
    for base in (XMLFeedSpider, CSVFeedSpider, ShopifySpider):
        with pytest.raises(PolicyError):
            type("S", (base,), {"name": "x", "robots_txt_obey": False})


def test_xml_feed_itera_por_tag(site, tmp_path):
    rss = """<?xml version="1.0"?><rss><channel><item><title>Um</title></item>
    <item><title>Dois</title></item></channel></rss>"""
    site(
        {
            "https://ex.com/robots.txt": ROBOTS_OK,
            "https://ex.com/feed.xml": (200, rss, {"content-type": "application/rss+xml"}),
        }
    )

    class Feed(XMLFeedSpider):
        name = "feed"
        start_urls = ["https://ex.com/feed.xml"]
        itertag = "item"
        audit_path = tmp_path / "a.jsonl"
        vars().update(TESTE)

        async def parse_node(self, response, node):
            yield {"t": node.findtext("title")}  # node é um elemento lxml, não um Selector

    assert [i["t"] for i in Feed().start().items] == ["Um", "Dois"]


def test_csv_feed_itera_por_linha(site, tmp_path):
    site(
        {
            "https://ex.com/robots.txt": ROBOTS_OK,
            "https://ex.com/precos.csv": (200, "produto,preco\ncafé,32.90\nchá,7.50\n", {"content-type": "text/csv"}),
        }
    )

    class Precos(CSVFeedSpider):
        name = "precos"
        start_urls = ["https://ex.com/precos.csv"]
        audit_path = tmp_path / "a.jsonl"
        vars().update(TESTE)

        async def parse_row(self, response, row):
            yield {"produto": row["produto"], "preco": float(row["preco"])}

    assert Precos().start().items == [{"produto": "café", "preco": 32.9}, {"produto": "chá", "preco": 7.5}]


def test_shopify_respeita_robots_da_loja(site, tmp_path):
    fake = site({"https://loja.ex.com/robots.txt": (200, "User-agent: *\nDisallow: /collections", {})})

    class Loja(ShopifySpider):
        name = "loja"
        target_website = "loja.ex.com"
        audit_path = tmp_path / "a.jsonl"
        vars().update(TESTE)

    assert Loja().start().items == []
    assert not any("/collections" in u for u in fake.urls())


def test_shopify_extrai_um_item_por_variante_sem_repetir(site, tmp_path):
    """Caminho completo do JSON público: coleções paginadas, coleção vazia pulada, variante repetida em outra
    coleção não sai duas vezes, preço antigo zero vira vazio e HTML da descrição vira texto."""
    import json

    j = {"content-type": "application/json"}
    base = "https://loja.ex.com"
    produto = {
        "title": "Café",
        "handle": "cafe",
        "vendor": "Torra Boa",
        "body_html": "<p>Grão <b>arábica</b></p>",
        "images": [{"src": "https://cdn.ex.com/cafe.jpg"}],
        "variants": [
            {"id": 1, "title": "250 g", "price": "32.90", "sku": "C250", "available": True, "compare_at_price": "0.00"},
            {"id": 2, "title": "1 kg", "price": "99.00", "available": False, "compare_at_price": "120.00"},
        ],
    }
    caneca = {
        "title": "Caneca",
        "handle": "caneca",
        "vendor": "Barro",
        "images": [],
        "variants": [
            {"id": 3, "title": "Default Title", "price": "45.00", "available": True},
        ],
    }
    colecoes = {
        "collections": [
            {"handle": "graos-especiais", "products_count": 1},
            {"handle": "vazia", "products_count": 0},
            {"handle": "promo", "products_count": 2},
        ]
    }
    fake = site(
        {
            f"{base}/robots.txt": ROBOTS_OK,
            f"{base}/collections.json?page=1&limit=250": (200, json.dumps(colecoes), j),
            f"{base}/collections.json?page=2&limit=250": (200, '{"collections": []}', j),
            f"{base}/collections/graos-especiais/products.json?page=1&limit=250": (
                200,
                json.dumps({"products": [produto]}),
                j,
            ),
            f"{base}/collections/graos-especiais/products.json?page=2&limit=250": (200, '{"products": []}', j),
            f"{base}/collections/promo/products.json?page=1&limit=250": (
                200,
                json.dumps({"products": [produto, caneca]}),
                j,
            ),
            f"{base}/collections/promo/products.json?page=2&limit=250": (200, '{"products": []}', j),
        }
    )

    class Loja(ShopifySpider):
        name = "loja"
        target_website = "loja.ex.com"
        audit_path = tmp_path / "a.jsonl"
        vars().update(TESTE)

    itens = sorted(Loja().start().items, key=lambda i: i["identifier"])
    assert [i["identifier"] for i in itens] == [1, 2, 3]  # variante 1 e 2 vêm uma vez, apesar de duas coleções
    v250, v1kg, caneca_item = itens
    assert v250["name"] == "Café - 250 g" and v250["price"] == "32.90" and v250["sku"] == "C250"
    assert v250["old_price"] == "" and v250["stock"] is None  # disponível: estoque desconhecido, não zero
    assert v250["description"] == "Grão arábica" and v250["brand"] == "Torra Boa"
    assert v250["image_url"] == "https://cdn.ex.com/cafe.jpg"
    assert v1kg["old_price"] == "120.00" and v1kg["stock"] == 0
    assert caneca_item["name"] == "Caneca" and caneca_item["image_url"] == "" and caneca_item["category"] == "Promo"
    assert caneca_item["url"] == f"{base}/collections/promo/products/caneca"
    assert not any("/collections/vazia/" in u for u in fake.urls())
    assert all(u.startswith(base) for u in fake.urls())  # nada fora da loja


def _resposta_scrapy():
    from scrapy.http import HtmlResponse

    return HtmlResponse(
        "https://loja.exemplo.com/cafe",
        body=b'<span id="preco">R$ 32,90</span>',
        encoding="utf-8",
        headers={"Content-Type": "text/html", "Set-Cookie": "s=1; Path=/"},
    )


def test_integracao_scrapy_converte_e_usa_storage_do_raspador():
    # o decorador do upstream reconhece a resposta por isinstance: sem o Scrapy de verdade o teste não diz nada
    pytest.importorskip("scrapy", reason="a integração do upstream exige Scrapy instalado (extra pesado, could)")
    from raspador.adaptive import RaspadorStorage
    from raspador.integrations.scrapy import convert_response, scrapling_response

    r = convert_response(_resposta_scrapy(), adaptive=True)
    assert r.css("#preco::text").get() == "R$ 32,90"
    assert isinstance(r._storage, RaspadorStorage.__wrapped__)

    class Spider:
        @scrapling_response
        def parse(self, response):
            yield {"preco": response.css("#preco::text").get()}

        @scrapling_response(adaptive=True)
        async def parse_async(self, response):
            return response.css("#preco::text").get(), type(response._storage)

    assert list(Spider().parse(_resposta_scrapy())) == [{"preco": "R$ 32,90"}]

    import asyncio

    # forma parametrizada e callback coroutine: storage adaptativo continua o do raspador
    assert asyncio.run(Spider().parse_async(_resposta_scrapy())) == ("R$ 32,90", RaspadorStorage.__wrapped__)
