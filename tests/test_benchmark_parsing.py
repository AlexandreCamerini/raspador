"""Benchmark de parsing (features.csv: "Performance de parsing no nível de lxml").

Reproduz o caso do upstream (5.000 elementos aninhados, `css(".item::text")`) e trava duas razões: raspador
contra o Selector do upstream (custo da camada) e contra o lxml cru com a mesma XPath. As barras são relativas,
para não depender da máquina do CI.
"""

import importlib.util
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "benchmarks" / "parsing.py"


@pytest.fixture(scope="module")
def bench():
    spec = importlib.util.spec_from_file_location("bench_parsing", _SCRIPT)
    assert spec and spec.loader, f"script ausente: {_SCRIPT}"
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_documento_tem_5000_elementos_aninhados(bench):
    assert bench.N == 5000
    assert bench.documento().count('<div class="item">') == 5000
    with pytest.raises(ValueError):
        bench.documento(0)


def test_raspador_upstream_e_lxml_extraem_o_mesmo_resultado(bench):
    html = bench.documento()
    r = bench.extrair_raspador(html)
    assert r == bench.extrair_upstream(html) == bench.extrair_lxml(html) == bench.extrair_lxml_css(html)
    assert r[:3] == ["0", "1", "2"]


def test_libxml2_trunca_arvore_profunda(bench):
    """Limite conhecido (README): acima de ~2.046 níveis o libxml2 descarta o resto, com ou sem huge_tree."""
    r = bench.extrair_raspador(bench.documento())
    assert 0 < len(r) < 5000
    assert "4999" not in r
    assert len(bench.extrair_raspador(bench.documento(1000))) == 1000


def test_medir_rejeita_repeticoes_invalidas(bench):
    with pytest.raises(ValueError):
        bench.medir(repeticoes=0)


def test_raspador_fica_no_nivel_do_upstream_e_do_lxml(bench):
    res = bench.medir(repeticoes=5)
    assert res["n"] == 5000
    assert min(res["raspador_ms"], res["upstream_ms"], res["lxml_ms"]) > 0
    assert res["razao_camada"] <= bench.RAZAO_MAXIMA_CAMADA, res
    assert res["razao_lxml"] <= bench.RAZAO_MAXIMA_LXML, res
