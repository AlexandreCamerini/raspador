"""Benchmark de parsing: o caso "5000 nested elements" do benchmark do Scrapling.

Documento com N `div.item` aninhados; mede parse + `css(".item::text").getall()`. Três medidas:

- `raspador_ms`: `raspador.Selector` (o que o usuário usa);
- `upstream_ms`: `scrapling.parser.Selector` cru. A razão raspador/upstream é o custo da camada;
- `lxml_ms`: lxml cru com as mesmas opções de parser, avaliando a mesma XPath que o Selector compila para o
  `::text`. A razão raspador/lxml é o custo dos wrappers sobre o lxml.

`lxml_css_ms` (cssselect + `.text`, sem o `::text`) é só informativo: a XPath do `::text` é bem mais cara no
libxml2 em árvore profunda, e comparar com ela esconderia isso.

Limite conhecido: o libxml2 corta a árvore HTML em ~2.046 níveis de profundidade, mesmo com `huge_tree`; o
resto do documento some. Com N=5000 os três extraem o mesmo resultado truncado.

Uso: `python benchmarks/parsing.py [repeticoes]`. Não entra no wheel.
"""

from __future__ import annotations

import statistics
import sys
import time
from collections.abc import Callable

from lxml.html import HTMLParser, fromstring
from scrapling.core.translator import css_to_xpath
from scrapling.parser import Selector as UpstreamSelector

from raspador import Selector

N = 5000
CSS = ".item::text"
# Tetos aceitos pelo teste. Medido em 2026-11-28 (ver DECISIONS.md): camada 0,98-1,01x, lxml 0,98-1,05x.
# Folga para ruído de CI sem aceitar regressão de ordem de grandeza.
RAZAO_MAXIMA_CAMADA = 1.5
RAZAO_MAXIMA_LXML = 3.0


def documento(n: int = N) -> str:
    if n < 1:
        raise ValueError("n precisa ser >= 1")
    abre = "".join(f'<div class="item">{i}' for i in range(n))
    return f"<html><body>{abre}{'</div>' * n}</body></html>"


def _parser() -> HTMLParser:
    # Mesmas opções que o Selector do upstream passa ao lxml (scrapling/parser.py).
    return HTMLParser(recover=True, remove_blank_text=True, remove_comments=True, compact=True, huge_tree=True)


def extrair_raspador(html: str) -> list[str]:
    return [str(t) for t in Selector(html, adaptive=False).css(CSS).getall()]


def extrair_upstream(html: str) -> list[str]:
    return [str(t) for t in UpstreamSelector(html, adaptive=False).css(CSS).getall()]


def extrair_lxml(html: str) -> list[str]:
    raiz = fromstring(html, parser=_parser())
    return [str(t) for t in raiz.xpath(css_to_xpath(CSS))]


def extrair_lxml_css(html: str) -> list[str]:
    raiz = fromstring(html, parser=_parser())
    return [e.text or "" for e in raiz.cssselect(".item")]


def _mediana_ms(fn: Callable[[str], list[str]], html: str, repeticoes: int) -> float:
    fn(html)  # aquecimento: compila o seletor e popula caches
    tempos = []
    for _ in range(repeticoes):
        t0 = time.perf_counter()
        fn(html)
        tempos.append((time.perf_counter() - t0) * 1000)
    return statistics.median(tempos)


def medir(repeticoes: int = 20, n: int = N) -> dict[str, float]:
    if repeticoes < 1:
        raise ValueError("repeticoes precisa ser >= 1")
    html = documento(n)
    r = _mediana_ms(extrair_raspador, html, repeticoes)
    up = _mediana_ms(extrair_upstream, html, repeticoes)
    lx = _mediana_ms(extrair_lxml, html, repeticoes)
    lx_css = _mediana_ms(extrair_lxml_css, html, repeticoes)
    return {
        "n": n,
        "extraidos": len(extrair_raspador(html)),
        "repeticoes": repeticoes,
        "raspador_ms": r,
        "upstream_ms": up,
        "lxml_ms": lx,
        "lxml_css_ms": lx_css,
        "razao_camada": r / up,
        "razao_lxml": r / lx,
    }


if __name__ == "__main__":
    reps = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    res = medir(reps)
    print(
        f"n={res['n']} extraidos={res['extraidos']} repeticoes={res['repeticoes']} "
        f"raspador={res['raspador_ms']:.2f}ms upstream={res['upstream_ms']:.2f}ms "
        f"lxml={res['lxml_ms']:.2f}ms lxml_css={res['lxml_css_ms']:.2f}ms "
        f"camada={res['razao_camada']:.2f}x vs_lxml={res['razao_lxml']:.2f}x"
    )
