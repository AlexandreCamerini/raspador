"""A Agent Skill não pode mentir: frontmatter válido, ferramentas MCP e códigos de erro que existem, exemplos que
compilam e ritmo que bate com a política."""

import re
from pathlib import Path

import pytest

from raspador.mcp_server import TOOL_NAMES

RAIZ = Path(__file__).resolve().parents[1]
SKILL = RAIZ / "skills" / "raspador" / "SKILL.md"
TEXTO = SKILL.read_text()


def test_frontmatter_tem_nome_e_descricao():
    m = re.match(r"^---\nname: (.+)\ndescription: (.+)\n---\n", TEXTO)
    assert m, "frontmatter ausente ou fora do formato"
    assert m.group(1) == "raspador"
    assert 50 < len(m.group(2)) <= 1024


def test_lista_exatamente_as_ferramentas_do_servidor():
    citadas = set(re.findall(r"`((?:browser|make|open|session|list|close)_[a-z_]+|search_web)`", TEXTO))
    assert citadas == set(TOOL_NAMES)


def test_codigos_citados_existem_no_codigo():
    no_codigo: set[str] = set()
    for arquivo in (RAIZ / "src" / "raspador").rglob("*.py"):
        no_codigo |= set(re.findall(r"RSP-[A-Z]\d{3}", arquivo.read_text()))
    assert set(re.findall(r"RSP-[A-Z]\d{3}", TEXTO)) <= no_codigo


@pytest.mark.parametrize("bloco", re.findall(r"```python\n(.*?)```", TEXTO, re.S))
def test_exemplos_python_compilam(bloco):
    compile(bloco, "SKILL.md", "exec")


def test_ritmo_citado_bate_com_a_politica():
    from raspador.spiders import Spider

    assert Spider.download_delay == 1.0 and "1 s entre requisições" in TEXTO
    assert "0,5 s" in TEXTO
