"""Acervo local em DuckDB: gravação, atualização sem perder texto bom, busca, compactação, CLI e painel. Sem rede."""

from __future__ import annotations

import contextlib
import json
import os
import stat
import sys
import time

import pytest
from click.testing import CliRunner

duckdb = pytest.importorskip("duckdb")

from raspador import _ui, acervo, busca  # noqa: E402
from raspador.cli import main  # noqa: E402
from raspador.webui import Painel  # noqa: E402

LIDA = {
    "url": "https://a.com/p",
    "posicao": 1,
    "titulo": "Energia Solar no Brasil",
    "descricao": "resumo",
    "ok": True,
    "status": 200,
    "url_final": "https://a.com/p",
    "conteudo": "A geração distribuída cresceu em 2026.",
    "truncado": False,
}
NEGADA = {
    "url": "https://b.com/q",
    "posicao": 2,
    "titulo": "B",
    "ok": False,
    "status": 403,
    "erro": {"code": "RSP-H403", "message": "negado", "hint": None},
    "conteudo": "",
}


@pytest.fixture
def arq(tmp_path):
    return tmp_path / "base" / "acervo.duckdb"


def _linhas(arq, sql="SELECT url, ok, status, erro_code, conteudo, lido_em FROM paginas ORDER BY url"):
    con = duckdb.connect(str(arq), read_only=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_grava_pesquisa_e_permissoes(arq):
    g = acervo.gravar("energia solar", "Claude Code", [LIDA, NEGADA], "2026-12-20T10:00:00+00:00", arq)
    assert (g.pesquisa_id, g.resultados, g.lidas, g.novas, g.atualizadas) == (1, 2, 1, 2, 0)
    linhas = _linhas(arq)
    assert linhas[0][:5] == ("https://a.com/p", True, 200, None, LIDA["conteudo"])
    assert linhas[1][:5] == ("https://b.com/q", False, 403, "RSP-H403", None)
    assert _linhas(arq, "SELECT pesquisa_id, url, posicao FROM aparicoes ORDER BY posicao") == [
        (1, "https://a.com/p", 1),
        (1, "https://b.com/q", 2),
    ]
    if os.name == "posix":
        assert stat.S_IMODE(arq.stat().st_mode) == 0o600
        assert stat.S_IMODE(arq.parent.stat().st_mode) == 0o700


def test_leitura_que_falha_depois_nao_apaga_o_texto_bom(arq):
    acervo.gravar("t", "p", [LIDA], "2026-12-20T10:00:00+00:00", arq)
    falha = {**LIDA, "ok": False, "status": 500, "conteudo": "", "erro": {"code": "RSP-H500", "message": "x"}}
    g = acervo.gravar("t", "p", [falha], "2026-12-21T10:00:00+00:00", arq)
    assert (g.novas, g.atualizadas) == (0, 1)
    url, ok, status, code, conteudo, lido_em = _linhas(arq)[0]
    assert (ok, status, code, conteudo) == (False, 500, "RSP-H500", LIDA["conteudo"])
    assert lido_em.isoformat() == "2026-12-20T10:00:00"  # data do texto guardado, não da falha


def test_so_busca_nao_toca_em_texto_nem_status(arq):
    acervo.gravar("t", "p", [LIDA], "2026-12-20T10:00:00+00:00", arq)
    so_busca = {"url": LIDA["url"], "posicao": 3, "titulo": "Título novo", "descricao": ""}
    acervo.gravar("t2", "p", [so_busca], None, arq)
    linha = _linhas(arq, "SELECT ok, status, conteudo, titulo, descricao FROM paginas")[0]
    assert linha == (True, 200, LIDA["conteudo"], "Título novo", "resumo")  # descrição vazia não apaga a antiga


def test_leitura_nova_troca_o_texto(arq):
    acervo.gravar("t", "p", [LIDA], "2026-12-20T10:00:00+00:00", arq)
    acervo.gravar("t", "p", [{**LIDA, "conteudo": "texto novo"}], "2026-12-22T10:00:00+00:00", arq)
    assert _linhas(arq)[0][4] == "texto novo"


def test_url_repetida_na_mesma_gravacao_vira_uma_pagina(arq):
    g = acervo.gravar("t", "p", [LIDA, {**LIDA, "posicao": 2}], None, arq)
    assert (g.novas, g.resultados) == (1, 2)


@pytest.mark.parametrize(
    "linha",
    [
        {"url": "javascript:alert(1)"},
        {"url": "file:///etc/passwd"},
        {"url": "https://"},
        {"url": 3},
        {"url": "https://a.com/", "ok": "sim"},
        {"url": "https://a.com/", "titulo": ["x"]},
    ],
)
def test_entrada_invalida_vira_erro_sem_gravar(arq, linha):
    with pytest.raises(acervo.ErroAcervo) as e:
        acervo.gravar("t", "p", [linha], None, arq)
    assert e.value.code == "RSP-F005"
    assert not arq.exists()  # valida tudo antes de abrir o arquivo


def test_teto_de_linhas(arq):
    with pytest.raises(acervo.ErroAcervo, match="mais de"):
        acervo.gravar("t", "p", ({"url": f"https://a.com/{i}"} for i in range(acervo.MAX_LINHAS + 1)), None, arq)


def test_texto_longo_e_cortado(arq):
    acervo.gravar("t", "p", [{**LIDA, "conteudo": "x" * (acervo.MAX_TEXTO + 10)}], None, arq)
    assert len(_linhas(arq)[0][4]) == acervo.MAX_TEXTO


def test_procurar_sem_acento_nem_maiuscula_e_todas_as_palavras(arq):
    outra = {**LIDA, "url": "https://c.com/r", "titulo": "Outra", "conteudo": "geração eólica"}
    acervo.gravar("t", "p", [LIDA, outra, NEGADA], "2026-12-20T10:00:00+00:00", arq)
    achados = acervo.procurar("GERACAO distribuida", arq)
    assert [a.url for a in achados] == ["https://a.com/p"]
    assert "geração distribuída" in achados[0].trecho
    assert {a.url for a in acervo.procurar("geração", arq)} == {"https://a.com/p", "https://c.com/r"}
    assert acervo.procurar("inexistente", arq) == []


def test_procurar_titulo_vem_antes(arq):
    no_texto = {**LIDA, "url": "https://c.com/r", "titulo": "Outra", "conteudo": "fala de energia solar"}
    acervo.gravar("t", "p", [no_texto, LIDA], "2026-12-20T10:00:00+00:00", arq)
    assert acervo.procurar("solar", arq)[0].url == "https://a.com/p"


@pytest.mark.parametrize("termo", ["%", "_", "' OR 1=1 --", "a'); DROP TABLE paginas; --"])
def test_procurar_trata_termo_como_texto(arq, termo):
    acervo.gravar("t", "p", [LIDA], None, arq)
    assert acervo.procurar(termo, arq) == []
    assert len(_linhas(arq)) == 1


def test_procurar_sem_acervo_e_sem_termo(arq):
    with pytest.raises(acervo.ErroAcervo, match="ainda não existe"):
        acervo.procurar("x", arq)
    acervo.gravar("t", "p", [LIDA], None, arq)
    with pytest.raises(acervo.ErroAcervo, match="pelo menos uma palavra"):
        acervo.procurar("   ", arq)


def test_sql_nao_le_arquivo_externo(arq, tmp_path):
    segredo = tmp_path / "segredo.csv"
    segredo.write_text("a\n1\n")
    acervo.gravar("t", "p", [LIDA], None, arq)
    with acervo._conexao(arq) as con, pytest.raises(duckdb.Error):
        con.execute(f"SELECT * FROM read_csv('{segredo}')")


def test_arquivo_que_nao_e_duckdb(tmp_path):
    falso = tmp_path / "x.duckdb"
    falso.write_text("isto não é um banco")
    with pytest.raises(acervo.ErroAcervo, match="não é um acervo DuckDB válido|não foi possível abrir"):
        acervo.gravar("t", "p", [LIDA], None, falso)


def test_pasta_no_lugar_do_arquivo(tmp_path):
    with pytest.raises(acervo.ErroAcervo, match="é uma pasta"):
        acervo.caminho(tmp_path)


def test_caminho_padrao_e_variavel(monkeypatch, tmp_path):
    monkeypatch.delenv(acervo.ACERVO_ENV, raising=False)
    monkeypatch.setenv("RASPADOR_HOME", str(tmp_path / "home"))
    assert acervo.caminho() == (tmp_path / "home" / "acervo.duckdb").resolve()
    monkeypatch.setenv(acervo.ACERVO_ENV, str(tmp_path / "v.duckdb"))
    assert acervo.caminho() == (tmp_path / "v.duckdb").resolve()
    assert acervo.caminho(tmp_path / "x.duckdb") == (tmp_path / "x.duckdb").resolve()


def test_sem_duckdb_instalado(monkeypatch, arq):
    monkeypatch.setitem(sys.modules, "duckdb", None)
    with pytest.raises(acervo.ErroAcervo) as e:
        acervo.gravar("t", "p", [LIDA], None, arq)
    assert "[acervo]" in (e.value.dica or "")


def test_arquivo_em_uso_por_outro_processo(arq, monkeypatch):
    acervo.gravar("t", "p", [LIDA], None, arq)
    monkeypatch.setattr(acervo, "ESPERA_TRAVA", 0.2)

    def travado(*a, **k):
        raise duckdb.IOException('IO Error: Could not set lock on file "x": Conflicting lock is held')

    monkeypatch.setattr(duckdb, "connect", travado)
    with pytest.raises(acervo.ErroAcervo, match="em uso por outro processo"):
        acervo.gravar("t", "p", [LIDA], None, arq)


def test_formato_compacto_comprime_texto_longo(arq):
    import random

    random.seed(7)
    palavras = [
        "energia",
        "solar",
        "geração",
        "distribuída",
        "aneel",
        "brasil",
        "capacidade",
        "usina",
        "painel",
        "rede",
        "tarifa",
    ]
    linhas = [
        {**LIDA, "url": f"https://s{i}.com/p", "conteudo": " ".join(random.choice(palavras) for _ in range(2500))}
        for i in range(30)
    ]
    acervo.gravar("t", "p", linhas, None, arq)
    bruto = sum(len(x["conteudo"].encode()) for x in linhas)
    assert arq.stat().st_size < bruto / 2  # o padrão do DuckDB guardaria sem compressão, maior que o texto
    compressao = _linhas(
        arq, "SELECT DISTINCT compression FROM pragma_storage_info('paginas') WHERE column_name = 'conteudo'"
    )
    assert ("ZSTD",) in compressao


def test_info_e_compactar(arq):
    acervo.gravar("t", "p", [LIDA, NEGADA], "2026-12-20T10:00:00+00:00", arq)
    for i in range(5):
        acervo.gravar("t", "p", [{**LIDA, "conteudo": f"versão {i} " * 2000}], None, arq)
    d = acervo.info(arq)
    assert (d["paginas"], d["paginas_com_texto"], d["pesquisas"]) == (2, 1, 6)
    antes, depois = acervo.compactar(arq)
    assert depois <= antes
    assert acervo.info(arq)["paginas"] == 2
    g = acervo.gravar("t", "p", [LIDA], None, arq)
    assert g.pesquisa_id == 7  # a sequência sobrevive à compactação
    assert not arq.with_name(arq.name + ".compactando").exists()
    if os.name == "posix":
        assert stat.S_IMODE(arq.stat().st_mode) == 0o600


def test_compactar_com_aspas_no_caminho(tmp_path):
    arq = tmp_path / "pasta d'água" / "a.duckdb"
    acervo.gravar("t", "p", [LIDA], None, arq)
    acervo.compactar(arq)
    assert acervo.info(arq)["paginas"] == 1


# --- CLI -------------------------------------------------------------------------------------------------------------


def test_cli_procurar_info_compactar(arq):
    acervo.gravar("energia", "p", [LIDA, NEGADA], "2026-12-20T10:00:00+00:00", arq)
    r = CliRunner().invoke(main, ["acervo", "procurar", "geracao", "--acervo", str(arq)])
    assert r.exit_code == _ui.EXIT_OK, r.output
    assert "https://a.com/p" in r.stdout and "1 página(s)" in r.stderr
    r = CliRunner().invoke(main, ["acervo", "procurar", "geracao", "--json", "--acervo", str(arq)])
    assert json.loads(r.stdout.splitlines()[0])["lido_em"] == "2026-12-20T10:00:00+00:00"
    r = CliRunner().invoke(main, ["acervo", "procurar", "nada", "--acervo", str(arq)])
    assert r.exit_code == _ui.EXIT_EMPTY
    r = CliRunner().invoke(main, ["acervo", "info", "--acervo", str(arq)])
    assert r.exit_code == 0 and "2 páginas (1 com texto" in r.stdout
    r = CliRunner().invoke(main, ["acervo", "compactar", "--acervo", str(arq)])
    assert r.exit_code == 0 and "KB ->" in r.stdout


def test_cli_acervo_inexistente_sai_com_arquivo(arq):
    r = CliRunner().invoke(main, ["acervo", "info", "--acervo", str(arq)])
    assert r.exit_code == _ui.EXIT_FILE and "RSP-F005" in r.stderr


def test_cli_variavel_de_ambiente(arq, monkeypatch):
    acervo.gravar("energia", "p", [LIDA], None, arq)
    monkeypatch.setenv(acervo.ACERVO_ENV, str(arq))
    r = CliRunner().invoke(main, ["acervo", "procurar", "solar"])
    assert r.exit_code == _ui.EXIT_OK and "https://a.com/p" in r.stdout


# --- painel ----------------------------------------------------------------------------------------------------------

PORTA = 8765
TOKEN = "t" * 43


def _api(p: Painel, rota: str, dados=None):
    h = {"Host": f"127.0.0.1:{PORTA}", "Content-Type": "application/json", "X-Raspador-Token": TOKEN}
    r = p.handle("POST", rota, h, json.dumps(dados or {}).encode())
    return r.status, json.loads(r.body)


@pytest.fixture
def painel(monkeypatch, arq):
    pesquisa = busca.Pesquisa(
        "energia solar",
        [
            busca.Resultado(1, "https://a.com/p", "Página A", "resumo A"),
            busca.Resultado(2, "https://b.com/q", "Página B", "resumo B"),
            busca.Resultado(3, "https://c.com/r", "Página C", "resumo C"),
        ],
        1,
        "Claude Code (WebSearch da assinatura)",
        "claude",
    )
    monkeypatch.setattr(busca, "buscar", lambda *a, **k: pesquisa)
    respostas = {
        "https://a.com/p": {"ok": True, "status": 200, "url_final": "https://a.com/p", "conteudo": "texto A solar"},
        "https://b.com/q": {"ok": False, "status": 403, "erro": {"code": "RSP-H403", "message": "negado"}},
    }
    monkeypatch.setattr(Painel, "_buscar", lambda self, url, *a, **k: dict(respostas[url], ms=1))
    return Painel(port=PORTA, token=TOKEN, acervo=arq)


def test_painel_salva_o_que_ele_mesmo_buscou_e_leu(painel, arq):
    st, r = _api(painel, "/api/pesquisa", {"consulta": "energia solar"})
    assert st == 200 and r["pesquisa_id"] == 1
    for url in ("https://a.com/p", "https://b.com/q"):
        _api(
            painel,
            "/api/ler",
            {"url": url, "formato": "markdown", "max_chars": 20000, "terceiros": True, "pesquisa_id": 1},
        )
    st, g = _api(painel, "/api/acervo/salvar", {"pesquisa_id": 1})
    assert st == 200 and g["ok"], g
    assert (g["resultados"], g["lidas"], g["novas"]) == (3, 1, 3)
    linhas = _linhas(arq)
    assert linhas[0][:5] == ("https://a.com/p", True, 200, None, "texto A solar")
    assert linhas[1][:4] == ("https://b.com/q", False, 403, "RSP-H403")
    assert linhas[2][:2] == ("https://c.com/r", None)  # não lida: só a busca


def test_painel_nao_aceita_conteudo_da_pagina(painel):
    _api(painel, "/api/pesquisa", {"consulta": "energia solar"})
    st, r = _api(painel, "/api/acervo/salvar", {"pesquisa_id": 1, "conteudo": "injetado"})
    assert st == 400 and "campos desconhecidos" in r["erro"]["message"]


@pytest.mark.parametrize("pid", [99, 0, -1])
def test_painel_pesquisa_desconhecida(painel, pid):
    st, r = _api(painel, "/api/acervo/salvar", {"pesquisa_id": pid})
    assert st == 400 and "pesquise de novo" in r["erro"]["message"]


@pytest.mark.parametrize("pid", ["1", True, None, 1.0])
def test_painel_pesquisa_id_de_outro_tipo(painel, pid):
    _api(painel, "/api/pesquisa", {"consulta": "energia solar"})
    st, _ = _api(painel, "/api/acervo/salvar", {"pesquisa_id": pid})
    assert st == 400


def test_painel_leitura_da_tela_ler_pagina_nao_entra_no_acervo(painel, arq):
    _api(painel, "/api/pesquisa", {"consulta": "energia solar"})
    _api(painel, "/api/ler", {"url": "https://a.com/p", "formato": "markdown"})  # sem terceiros: tela Ler página
    _api(painel, "/api/acervo/salvar", {"pesquisa_id": 1})
    assert _linhas(arq)[0][1] is None


def test_painel_info_mostra_o_acervo(painel, arq):
    st, r = _api(painel, "/api/info")
    assert r["acervo"] == {"disponivel": True, "caminho": str(arq.resolve()), "motivo": None}


def test_painel_sem_duckdb(painel, monkeypatch):
    monkeypatch.setitem(sys.modules, "duckdb", None)
    _, info = _api(painel, "/api/info")
    assert info["acervo"]["disponivel"] is False and "[acervo]" in info["acervo"]["motivo"]
    _api(painel, "/api/pesquisa", {"consulta": "energia solar"})
    st, r = _api(painel, "/api/acervo/salvar", {"pesquisa_id": 1})
    assert st == 200 and not r["ok"] and r["erro"]["code"] == "RSP-F005"


def test_painel_guarda_poucas_pesquisas(painel, monkeypatch):
    from raspador import webui

    monkeypatch.setattr(webui, "MAX_PESQUISAS_GUARDADAS", 2)
    for _ in range(3):
        _api(painel, "/api/pesquisa", {"consulta": "energia solar"})
    st, _ = _api(painel, "/api/acervo/salvar", {"pesquisa_id": 1})
    assert st == 400
    st, r = _api(painel, "/api/acervo/salvar", {"pesquisa_id": 3})
    assert st == 200 and r["ok"]


def test_trecho_ignora_url_de_link_e_imagem(arq):
    menu = "[Ir para o conteúdo](https://a.com/geracao-distribuida#view) ![foto](https://a.com/geracao.png) "
    acervo.gravar("t", "p", [{**LIDA, "conteudo": menu + "Texto sobre geração distribuída no país."}], None, arq)
    trecho = acervo.procurar("geracao", arq)[0].trecho
    assert "https://" not in trecho and "geração distribuída no país" in trecho


# --- regressões da revisão adversarial ------------------------------------------------------------------------------


def test_threads_gravando_juntas_nao_dao_erro_nem_duplicam(arq):
    import threading

    acervo.gravar("t", "p", [LIDA], None, arq)
    erros: list[BaseException] = []
    resultados: list[acervo.Gravacao] = []

    def gravar(n):
        try:
            linhas = [{**LIDA, "url": f"https://s{i}.com/p", "conteudo": f"v{n}"} for i in range(30)]
            resultados.append(acervo.gravar(f"t{n}", "p", linhas, None, arq))
        except BaseException as e:  # noqa: BLE001
            erros.append(e)

    threads = [threading.Thread(target=gravar, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert erros == []
    assert _linhas(arq, "SELECT count(*) FROM pesquisas") == [(7,)]
    assert sorted(g.pesquisa_id for g in resultados) == [2, 3, 4, 5, 6, 7]
    assert sum(g.novas for g in resultados) == 30  # cada página nova contada uma vez só


def _gravar_em_outro_processo(arq, fila):
    try:
        g = acervo.gravar("outro", "p", [{**LIDA, "url": "https://outro.com/x"}], None, arq)
        fila.put(("ok", g.pesquisa_id))
    except acervo.ErroAcervo as e:
        fila.put(("erro", e.mensagem))


@pytest.mark.skipif(os.name != "posix", reason="trava de arquivo só em POSIX")
def test_compactar_segura_a_trava_ate_a_troca(arq, monkeypatch):
    """Gravação de outro processo durante a compactação espera e entra no arquivo novo, em vez de se perder."""
    import multiprocessing

    acervo.gravar("t", "p", [LIDA], None, arq)
    ctx = multiprocessing.get_context("spawn")
    fila = ctx.Queue()
    trocar = os.replace
    processo = {}

    def replace_lento(a, b):
        processo["p"] = ctx.Process(target=_gravar_em_outro_processo, args=(arq, fila))
        processo["p"].start()
        time.sleep(1.0)  # o outro processo tenta gravar com a cópia pronta e a troca ainda por fazer
        trocar(a, b)

    monkeypatch.setattr(acervo.os, "replace", replace_lento)
    acervo.compactar(arq)
    processo["p"].join(30)
    assert fila.get(timeout=5)[0] == "ok"
    urls = {u for (u,) in _linhas(arq, "SELECT url FROM paginas")}
    assert "https://outro.com/x" in urls  # não se perdeu


@pytest.mark.skipif(os.name != "posix", reason="trava de arquivo só em POSIX")
def test_leitor_de_outro_processo_faz_a_gravacao_esperar_e_falhar_com_dica(arq, monkeypatch):
    import fcntl

    acervo.gravar("t", "p", [LIDA], None, arq)
    monkeypatch.setattr(acervo, "ESPERA_TRAVA", 0.3)
    fd = os.open(arq.with_name(arq.name + ".lock"), os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_SH)
    try:
        inicio = time.monotonic()
        with pytest.raises(acervo.ErroAcervo, match="em uso") as e:
            acervo.gravar("t", "p", [LIDA], None, arq)
        assert time.monotonic() - inicio >= 0.3
        assert "procurar" in (e.value.dica or "")
        assert acervo.procurar("solar", arq)  # leitura convive com outra leitura
    finally:
        os.close(fd)


def test_painel_le_a_mesma_url_em_duas_pesquisas_sem_misturar(painel, arq, monkeypatch):
    _api(painel, "/api/pesquisa", {"consulta": "energia solar"})
    _api(painel, "/api/pesquisa", {"consulta": "energia solar"})
    ler = {"url": "https://a.com/p", "formato": "markdown", "max_chars": 20000, "terceiros": True}
    _api(painel, "/api/ler", {**ler, "pesquisa_id": 1})
    respostas_falha = {"ok": False, "status": 503, "erro": {"code": "RSP-H503", "message": "fora"}}
    monkeypatch.setattr(Painel, "_buscar", lambda self, url, *a, **k: dict(respostas_falha, ms=1))
    _api(painel, "/api/ler", {**ler, "pesquisa_id": 2})
    _, g1 = _api(painel, "/api/acervo/salvar", {"pesquisa_id": 1})
    assert g1["lidas"] == 1
    assert _linhas(arq)[0][1:5] == (True, 200, None, "texto A solar")
    _, g2 = _api(painel, "/api/acervo/salvar", {"pesquisa_id": 2})
    assert g2["lidas"] == 0
    url, ok, status, code, conteudo, _ = _linhas(arq)[0]
    assert (ok, status, code, conteudo) == (False, 503, "RSP-H503", "texto A solar")  # falha nova, texto mantido


def test_painel_pesquisa_sem_leitura_nao_herda_leitura_de_outra(painel, arq):
    _api(painel, "/api/pesquisa", {"consulta": "energia solar"})
    ler = {"url": "https://a.com/p", "formato": "markdown", "max_chars": 20000, "terceiros": True, "pesquisa_id": 1}
    _api(painel, "/api/ler", ler)
    _api(painel, "/api/pesquisa", {"consulta": "energia solar"})
    _, g = _api(painel, "/api/acervo/salvar", {"pesquisa_id": 2})
    assert g["lidas"] == 0


def test_painel_nao_guarda_navegador_ocupado_nem_erro_de_uso(painel, arq, monkeypatch):
    _api(painel, "/api/pesquisa", {"consulta": "energia solar"})
    for code in ("RSP-I001", "RSP-U001"):
        resposta = {"ok": False, "erro": {"code": code, "message": "x"}}
        monkeypatch.setattr(Painel, "_buscar", lambda self, url, *a, r=resposta, **k: dict(r, ms=1))
        ler = {"url": "https://a.com/p", "formato": "markdown", "terceiros": True, "pesquisa_id": 1}
        _api(painel, "/api/ler", ler)
    _api(painel, "/api/acervo/salvar", {"pesquisa_id": 1})
    assert _linhas(arq)[0][1:4] == (None, None, None)  # entrou só como resultado de busca


def test_painel_leitura_cortada_curta_nao_troca_texto_bom(painel, arq, monkeypatch):
    acervo.gravar("t", "p", [{**LIDA, "conteudo": "texto completo e bom"}], "2026-01-01T00:00:00+00:00", arq)
    _api(painel, "/api/pesquisa", {"consulta": "energia solar"})
    curta = {"ok": True, "status": 200, "url_final": "https://a.com/p", "conteudo": "t", "truncado": True}
    monkeypatch.setattr(Painel, "_buscar", lambda self, url, *a, **k: dict(curta, ms=1))
    ler = {"url": "https://a.com/p", "formato": "markdown", "max_chars": 1, "terceiros": True, "pesquisa_id": 1}
    _api(painel, "/api/ler", ler)
    _api(painel, "/api/acervo/salvar", {"pesquisa_id": 1})
    assert _linhas(arq)[0][4] == "texto completo e bom"


def test_painel_cache_respeita_teto_de_caracteres(painel, monkeypatch):
    from raspador import webui

    monkeypatch.setattr(webui, "MAX_CHARS_GUARDADOS", 25)
    _api(painel, "/api/pesquisa", {"consulta": "energia solar"})
    grande = {"ok": True, "status": 200, "url_final": "u", "conteudo": "x" * 10}
    monkeypatch.setattr(Painel, "_buscar", lambda self, url, *a, **k: dict(grande, ms=1))
    for url in ("https://a.com/p", "https://b.com/q", "https://c.com/r"):
        ler = {"url": url, "formato": "markdown", "max_chars": 20000, "terceiros": True, "pesquisa_id": 1}
        _api(painel, "/api/ler", ler)
    assert painel._chars_lidas <= 25 and len(painel._lidas) == 2
    assert (1, "https://a.com/p") not in painel._lidas  # a mais antiga saiu


def test_painel_pesquisa_id_sem_terceiros_e_recusado(painel):
    _api(painel, "/api/pesquisa", {"consulta": "energia solar"})
    st, _ = _api(painel, "/api/ler", {"url": "https://a.com/p", "pesquisa_id": 1})
    assert st == 400


def test_leitura_mais_antiga_nao_substitui_a_mais_nova(arq):
    acervo.gravar("t", "p", [{**LIDA, "conteudo": "NOVO"}], "2026-02-01T00:00:00+00:00", arq)
    acervo.gravar("t", "p", [{**LIDA, "conteudo": "VELHO"}], "2026-01-01T00:00:00+00:00", arq)
    primeira, atualizado, lido, conteudo = _linhas(
        arq, "SELECT primeira_vez, atualizado_em, lido_em, conteudo FROM paginas"
    )[0]
    assert conteudo == "NOVO" and lido.isoformat() == "2026-02-01T00:00:00"
    assert atualizado.isoformat() == "2026-02-01T00:00:00" and primeira.isoformat() == "2026-01-01T00:00:00"


def test_lido_em_por_linha_vale_sobre_a_data_da_pesquisa(arq):
    acervo.gravar("t", "p", [{**LIDA, "lido_em": "2026-03-01T12:00:00+00:00"}], "2026-03-02T00:00:00+00:00", arq)
    assert _linhas(arq)[0][5].isoformat() == "2026-03-01T12:00:00"


@pytest.mark.parametrize("segunda", [{"url": LIDA["url"]}, {**NEGADA, "url": LIDA["url"]}], ids=["so-busca", "falha"])
def test_url_repetida_combina_pelas_regras(arq, segunda):
    g = acervo.gravar("t", "p", [LIDA, segunda], None, arq)
    assert g.lidas == 1
    # texto bom fica; o status segue a tentativa posterior (só-busca não é tentativa), como em duas gravações
    assert _linhas(arq)[0][4] == LIDA["conteudo"]
    assert _linhas(arq)[0][1] is ("ok" not in segunda)


def test_banco_duckdb_de_outro_uso_nao_e_tocado(tmp_path):
    outro = tmp_path / "meu.duckdb"
    con = duckdb.connect(str(outro))
    con.execute("CREATE TABLE vendas (id INTEGER)")
    con.close()
    antes = outro.stat().st_mode
    for f in (
        lambda: acervo.gravar("t", "p", [LIDA], None, outro),
        lambda: acervo.info(outro),
        lambda: acervo.procurar("x", outro),
        lambda: acervo.compactar(outro),
    ):
        with pytest.raises(acervo.ErroAcervo, match="não é um acervo do raspador"):
            f()
    con = duckdb.connect(str(outro), read_only=True)
    assert [t for (t,) in con.execute("SELECT table_name FROM information_schema.tables").fetchall()] == ["vendas"]
    con.close()
    assert outro.stat().st_mode == antes


def test_tabela_paginas_de_outro_esquema(tmp_path):
    outro = tmp_path / "meu2.duckdb"
    con = duckdb.connect(str(outro))
    for t in ("paginas (id INTEGER, nome VARCHAR)", "pesquisas (id INTEGER)", "aparicoes (id INTEGER)"):
        con.execute(f"CREATE TABLE {t}")
    con.close()
    with pytest.raises(acervo.ErroAcervo, match="não é um acervo do raspador"):
        acervo.gravar("t", "p", [LIDA], None, outro)


def test_acervo_do_formato_inicial_sem_marca_e_aceito_e_ganha_a_marca(arq):
    acervo.gravar("t", "p", [LIDA], None, arq)
    con = duckdb.connect(str(arq))
    con.execute("DROP TABLE acervo_meta")
    con.close()
    assert acervo.info(arq)["paginas"] == 1  # leitura não altera
    acervo.gravar("t", "p", [NEGADA], None, arq)
    assert _linhas(arq, "SELECT valor FROM acervo_meta WHERE chave = 'formato'") == [(acervo.FORMATO,)]


def test_view_no_lugar_da_tabela_e_recusada(tmp_path):
    outro = tmp_path / "v.duckdb"
    acervo.gravar("t", "p", [LIDA], None, outro)
    con = duckdb.connect(str(outro))
    con.execute("ALTER TABLE paginas RENAME TO paginas_velha")
    con.execute("CREATE VIEW paginas AS SELECT * FROM paginas_velha")
    con.close()
    with pytest.raises(acervo.ErroAcervo, match="não é um acervo do raspador"):
        acervo.procurar("solar", outro)


@pytest.mark.skipif(os.name != "posix", reason="permissão POSIX")
def test_arquivo_nasce_privado_mesmo_em_pasta_aberta(tmp_path, monkeypatch):
    pasta = tmp_path / "aberta"
    pasta.mkdir(mode=0o755)
    arq = pasta / "a.duckdb"
    modos = {}
    original = acervo._abrir

    def espiar(*a, **k):
        con = original(*a, **k)
        modos["durante"] = stat.S_IMODE(arq.stat().st_mode)
        return con

    monkeypatch.setattr(acervo, "_abrir", espiar)
    acervo.gravar("t", "p", [LIDA], None, arq)
    assert modos["durante"] == 0o600
    assert stat.S_IMODE(arq.with_name(arq.name + ".lock").stat().st_mode) == 0o600


@pytest.mark.skipif(os.name != "posix", reason="permissão POSIX")
def test_arquivo_antigo_0644_vira_0600_ao_abrir_para_gravar(arq):
    acervo.gravar("t", "p", [LIDA], None, arq)
    arq.chmod(0o644)
    acervo.gravar("t", "p", [LIDA], None, arq)
    assert stat.S_IMODE(arq.stat().st_mode) == 0o600


def test_erro_do_duckdb_no_meio_vira_erro_do_acervo(arq, monkeypatch):
    acervo.gravar("t", "p", [LIDA], None, arq)
    original = acervo._conferir_esquema

    class Falho:
        def __init__(self, con):
            self.con = con

        def execute(self, sql, *a):
            if sql.startswith("INSERT INTO pesquisas"):
                raise duckdb.IOException("IO Error: No space left on device")
            return self.con.execute(sql, *a)

        def __getattr__(self, nome):
            return getattr(self.con, nome)

    @contextlib.contextmanager
    def conexao_falha(p, so_leitura=False):
        with original_conexao(p, so_leitura=so_leitura) as con:
            yield Falho(con)

    original_conexao = acervo._conexao
    monkeypatch.setattr(acervo, "_conexao", conexao_falha)
    with pytest.raises(acervo.ErroAcervo, match="No space left"):
        acervo.gravar("t", "p", [NEGADA], None, arq)
    monkeypatch.setattr(acervo, "_conexao", original_conexao)
    assert _linhas(arq, "SELECT count(*) FROM pesquisas") == [(1,)]  # nada pela metade
    assert original is acervo._conferir_esquema


def test_pasta_sem_permissao_vira_erro_do_acervo(tmp_path):
    if os.name != "posix" or os.geteuid() == 0:
        pytest.skip("permissão POSIX, sem root")
    trancada = tmp_path / "trancada"
    trancada.mkdir(mode=0o500)
    try:
        with pytest.raises(acervo.ErroAcervo):
            acervo.gravar("t", "p", [LIDA], None, trancada / "sub" / "a.duckdb")
        with pytest.raises(acervo.ErroAcervo, match="sem permissão"):
            acervo.verificar_gravavel(trancada / "sub" / "a.duckdb")
    finally:
        trancada.chmod(0o700)


def test_compactar_com_pasta_compactando(arq):
    acervo.gravar("t", "p", [LIDA], None, arq)
    arq.with_name(arq.name + ".compactando").mkdir()
    with pytest.raises(acervo.ErroAcervo, match="existe uma pasta"):
        acervo.compactar(arq)
    assert acervo.info(arq)["paginas"] == 1


def test_compactar_falhando_no_meio_deixa_o_original(arq, monkeypatch):
    acervo.gravar("t", "p", [LIDA], None, arq)

    def falha(a, b):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(acervo.os, "replace", falha)
    with pytest.raises(acervo.ErroAcervo, match="No space left"):
        acervo.compactar(arq)
    assert not arq.with_name(arq.name + ".compactando").exists()
    monkeypatch.undo()
    assert acervo.info(arq)["paginas"] == 1


def test_trecho_com_texto_nfd_e_acento(arq):
    import unicodedata

    texto = unicodedata.normalize("NFD", "ação " * 100) + "ALVO final"
    acervo.gravar("t", "p", [{**LIDA, "conteudo": texto}], None, arq)
    assert "ALVO" in acervo.procurar("alvo", arq)[0].trecho
    assert acervo.procurar("acao", arq)  # texto gravado em NFC, busca sem acento acha


def test_termo_com_ligadura_acha_o_proprio_texto(arq):
    acervo.gravar("t", "p", [{**LIDA, "conteudo": "relatório ﬁnal " + "z " * 300 + "alvo"}], None, arq)
    assert acervo.procurar("ﬁnal", arq)
    assert "alvo" in acervo.procurar("alvo", arq)[0].trecho


def test_info_devolve_data_com_fuso(arq):
    acervo.gravar("t", "p", [LIDA], "2026-12-20T10:00:00-03:00", arq)
    assert acervo.info(arq)["ultima_pesquisa"] == "2026-12-20T13:00:00+00:00"


def test_cli_termo_vazio_e_uso(arq):
    acervo.gravar("t", "p", [LIDA], None, arq)
    r = CliRunner().invoke(main, ["acervo", "procurar", "   ", "--acervo", str(arq)])
    assert r.exit_code == _ui.EXIT_USAGE


def test_cli_info_mostra_hora_local(arq):
    acervo.gravar("t", "p", [LIDA], None, arq)
    r = CliRunner().invoke(main, ["acervo", "info", "--acervo", str(arq)])
    assert "(horário local)" in r.stdout


def test_cli_outro_banco_sai_com_arquivo_sem_traceback(tmp_path):
    outro = tmp_path / "meu.duckdb"
    con = duckdb.connect(str(outro))
    con.execute("CREATE TABLE vendas (id INTEGER)")
    con.close()
    for args in (["procurar", "x"], ["info"], ["compactar"]):
        r = CliRunner().invoke(main, ["acervo", *args, "--acervo", str(outro)])
        assert (
            r.exit_code == _ui.EXIT_FILE
            and "RSP-F005" in r.stderr
            and r.exception is None
            or isinstance(r.exception, SystemExit)
        )


def test_importar_jsonl_do_tema(arq, tmp_path):
    jsonl = tmp_path / "r.jsonl"
    linhas = [
        {**LIDA, "consulta": "energia", "coletado_em": "2026-12-20T10:00:00+00:00"},
        {**NEGADA, "consulta": "energia", "coletado_em": "2026-12-20T10:00:00+00:00"},
        {"url": "https://c.com/r", "consulta": "outra", "coletado_em": "2026-12-21T10:00:00+00:00"},
    ]
    jsonl.write_text("\n".join(json.dumps(x) for x in linhas) + "\n\n", encoding="utf-8")
    r = CliRunner().invoke(main, ["acervo", "importar", str(jsonl), "--acervo", str(arq)])
    assert r.exit_code == 0, r.output
    assert "2 pesquisa(s) importada(s): 3 páginas novas" in r.stdout
    assert _linhas(arq, "SELECT consulta, provedor FROM pesquisas ORDER BY id") == [
        ("energia", "importado de r.jsonl"),
        ("outra", "importado de r.jsonl"),
    ]


@pytest.mark.parametrize("conteudo", ["isto não é json\n", "[1, 2]\n", ""])
def test_importar_arquivo_ruim_e_uso(arq, tmp_path, conteudo):
    jsonl = tmp_path / "r.jsonl"
    jsonl.write_text(conteudo, encoding="utf-8")
    r = CliRunner().invoke(main, ["acervo", "importar", str(jsonl), "--acervo", str(arq)])
    assert r.exit_code == _ui.EXIT_USAGE and "RSP-F005" in r.stderr
    assert not arq.exists()


# --- regressões da verificação independente --------------------------------------------------------------------------


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="permissão POSIX, sem root")
def test_leitura_em_pasta_sem_escrita_e_sem_lock(tmp_path):
    pasta = tmp_path / "ro"
    pasta.mkdir()
    arq = pasta / "a.duckdb"
    acervo.gravar("t", "p", [LIDA], None, arq)
    arq.with_name(arq.name + ".lock").unlink()
    pasta.chmod(0o555)
    try:
        assert acervo.procurar("solar", arq)
        assert acervo.info(arq)["paginas"] == 1
    finally:
        pasta.chmod(0o700)


@pytest.mark.skipif(os.name != "posix", reason="flock só em POSIX")
def test_sistema_de_arquivos_sem_flock_cai_para_a_trava_do_duckdb(arq, monkeypatch):
    import errno
    import fcntl

    def sem_flock(fd, modo):
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(fcntl, "flock", sem_flock)
    acervo.gravar("t", "p", [LIDA], None, arq)
    assert acervo.info(arq)["paginas"] == 1


@pytest.mark.parametrize(
    "ddl",
    [
        ["CREATE SCHEMA analise", "CREATE TABLE analise.dados (x INTEGER)"],
        ["CREATE MACRO soma(a) AS a + 1"],
        ["CREATE SEQUENCE s"],
        ["CREATE VIEW v AS SELECT 1 AS x"],
    ],
    ids=["schema", "macro", "sequencia", "view"],
)
def test_banco_com_objeto_alheio_fora_de_tabela_em_main_e_recusado(tmp_path, ddl):
    outro = tmp_path / "meu.duckdb"
    con = duckdb.connect(str(outro))
    for sql in ddl:
        con.execute(sql)
    con.close()
    antes = stat.S_IMODE(outro.stat().st_mode)
    with pytest.raises(acervo.ErroAcervo, match="não é um acervo do raspador"):
        acervo.gravar("t", "p", [LIDA], None, outro)
    with pytest.raises(acervo.ErroAcervo, match="não é um acervo do raspador"):
        acervo.verificar_gravavel(outro)
    con = duckdb.connect(str(outro), read_only=True)
    tabelas = {t for (t,) in con.execute("SELECT table_name FROM duckdb_tables()").fetchall()}
    con.close()
    assert not tabelas & {"paginas", "acervo_meta"}
    assert stat.S_IMODE(outro.stat().st_mode) == antes


def _acervo_v1(
    arq,
    colunas_pesquisas="id BIGINT PRIMARY KEY DEFAULT nextval('seq_pesquisas'), consulta VARCHAR, "
    "provedor VARCHAR, coletado_em TIMESTAMP, resultados INTEGER, lidas INTEGER",
):
    """Acervo do formato inicial (sem acervo_meta e sem tentado_em), como o gravado antes da revisão."""
    con = duckdb.connect(str(arq))
    con.execute(acervo._ESQUEMA[0].replace(",\n        tentado_em TIMESTAMP", ""))
    con.execute(acervo._ESQUEMA[1])
    con.execute(f"CREATE TABLE pesquisas ({colunas_pesquisas})")
    con.execute(acervo._ESQUEMA[3])
    con.execute(
        "INSERT INTO paginas (url, dominio, conteudo, ok, status, primeira_vez, atualizado_em, lido_em) "
        "VALUES ('https://a.com/p', 'a.com', 'texto velho', true, 200, '2026-01-01', '2026-01-01', '2026-01-01')"
    )
    con.close()


def test_acervo_v1_sem_marca_e_migrado_na_escrita(arq):
    arq.parent.mkdir(parents=True, exist_ok=True)
    _acervo_v1(arq)
    assert acervo.procurar("velho", arq)  # leitura não altera
    assert "tentado_em" not in {
        c for (c,) in _linhas(arq, "SELECT column_name FROM duckdb_columns() WHERE table_name = 'paginas'")
    }
    acervo.gravar("t", "p", [{**NEGADA, "url": "https://a.com/p"}], "2026-02-01T00:00:00+00:00", arq)
    assert _linhas(arq, "SELECT valor FROM acervo_meta WHERE chave = 'versao'") == [(str(acervo.VERSAO),)]
    ok, status, conteudo, tentado = _linhas(arq, "SELECT ok, status, conteudo, tentado_em FROM paginas")[0]
    assert (ok, status, conteudo) == (False, 403, "texto velho") and tentado.isoformat() == "2026-02-01T00:00:00"


def test_acervo_v1_com_colunas_alheias_e_recusado_sem_alterar(arq):
    arq.parent.mkdir(parents=True, exist_ok=True)
    _acervo_v1(arq, colunas_pesquisas="nome VARCHAR")
    arq.chmod(0o644)
    with pytest.raises(acervo.ErroAcervo, match="colunas de pesquisas diferentes"):
        acervo.gravar("t", "p", [LIDA], None, arq)
    tabelas = {t for (t,) in _linhas(arq, "SELECT table_name FROM duckdb_tables()")}
    assert "acervo_meta" not in tabelas
    assert stat.S_IMODE(arq.stat().st_mode) == 0o644


def test_falha_antiga_nao_vence_leitura_nova_depois_de_so_busca(arq):
    falha = {**LIDA, "ok": False, "status": 503, "erro": {"code": "RSP-H503", "message": "fora"}}
    acervo.gravar("A", "p", [falha], "2026-03-01T10:00:00+00:00", arq)
    acervo.gravar("C", "p", [{"url": LIDA["url"]}], "2026-03-01T11:00:00+00:00", arq)
    acervo.gravar("B", "p", [{**LIDA, "conteudo": "BOM"}], "2026-03-01T10:30:00+00:00", arq)
    ok, status, code, conteudo = _linhas(arq, "SELECT ok, status, erro_code, conteudo FROM paginas")[0]
    assert (ok, status, code, conteudo) == (True, 200, None, "BOM")
    # e uma falha mais nova que a leitura boa continua valendo, sem apagar o texto
    acervo.gravar("D", "p", [falha], "2026-03-01T12:00:00+00:00", arq)
    assert _linhas(arq, "SELECT ok, status, conteudo FROM paginas")[0] == (False, 503, "BOM")


def test_importar_e_atomico_e_idempotente(arq, tmp_path):
    jsonl = tmp_path / "r.jsonl"
    boa = {**LIDA, "consulta": "q1", "coletado_em": "2026-12-20T10:00:00+00:00"}
    ruim = {"url": "ftp://ruim", "consulta": "q2", "coletado_em": "2026-12-20T11:00:00+00:00"}
    jsonl.write_text(json.dumps(boa) + "\n" + json.dumps(ruim) + "\n", encoding="utf-8")
    with pytest.raises(acervo.ErroAcervo, match="URL inválida"):
        acervo.importar(jsonl, arq)
    assert not arq.exists()  # nada gravado
    jsonl.write_text(json.dumps(boa) + "\n" + json.dumps({**ruim, "url": "https://b.com/q"}) + "\n", encoding="utf-8")
    r = acervo.importar(jsonl, arq)
    assert (len(r.gravacoes), r.puladas) == (2, 0)
    r = acervo.importar(jsonl, arq)
    assert (len(r.gravacoes), r.puladas) == (0, 2)
    assert _linhas(arq, "SELECT count(*) FROM pesquisas") == [(2,)]


def test_importar_arquivo_que_nao_e_utf8(arq, tmp_path):
    jsonl = tmp_path / "bin.jsonl"
    jsonl.write_bytes(b'{"url": "https://a.com/", "coletado_em": "2026-01-01T00:00:00Z"}\n\xff\xfe\n')
    r = CliRunner().invoke(main, ["acervo", "importar", str(jsonl), "--acervo", str(arq)])
    assert r.exit_code == _ui.EXIT_USAGE and "linha 2: não é texto UTF-8" in r.stderr


def test_pre_checagem_aceita_duckdb_vazio(tmp_path):
    vazio = tmp_path / "novo.duckdb"
    duckdb.connect(str(vazio)).close()
    assert acervo.verificar_gravavel(vazio) == vazio.resolve()
    acervo.gravar("t", "p", [LIDA], None, vazio)
    assert acervo.info(vazio)["paginas"] == 1


@pytest.mark.skipif(os.name != "posix", reason="umask POSIX")
def test_umask_so_muda_na_criacao_do_arquivo(arq, monkeypatch):
    acervo.gravar("t", "p", [LIDA], None, arq)
    chamadas = []
    original = os.umask
    monkeypatch.setattr(acervo.os, "umask", lambda m: chamadas.append(m) or original(m))
    acervo.gravar("t", "p", [LIDA], None, arq)
    acervo.procurar("solar", arq)
    assert chamadas == []


def test_painel_nao_guarda_chromium_que_nao_abriu(painel, arq, monkeypatch):
    _api(painel, "/api/pesquisa", {"consulta": "energia solar"})
    ler = {"url": "https://a.com/p", "formato": "markdown", "max_chars": 20000, "terceiros": True, "pesquisa_id": 1}
    _api(painel, "/api/ler", ler)
    falha = {"ok": False, "erro": {"code": "RSP-B001", "message": "não foi possível abrir o Chromium"}}
    monkeypatch.setattr(Painel, "_buscar", lambda self, url, *a, **k: dict(falha, ms=1))
    _api(painel, "/api/ler", ler)
    _api(painel, "/api/acervo/salvar", {"pesquisa_id": 1})
    assert _linhas(arq)[0][1:5] == (True, 200, None, "texto A solar")


@pytest.mark.parametrize(
    "texto",
    ["한국어 문서", "हिंदी भाषा", "ΟΔΟΣ ΚΑΙ ΛΟΓΟΣ", "Straße İstanbul ǅ", "ﬁnal ＡＢＣ ª º ¹", "ação NFD"],
)
def test_normalizacao_igual_a_do_duckdb(texto):
    import unicodedata

    con = duckdb.connect()
    for t in (texto, unicodedata.normalize("NFD", texto)):
        nfc = unicodedata.normalize("NFC", t)  # o acervo grava o texto em NFC
        assert acervo._normalizar(t) == con.execute("SELECT strip_accents(lower(?))", [nfc]).fetchone()[0]
    con.close()


def test_procurar_hangul_e_devanagari(arq):
    acervo.gravar("t", "p", [{**LIDA, "conteudo": "relatório 한국어 e हिंदी"}], None, arq)
    assert acervo.procurar("한국어", arq) and acervo.procurar("हिंदी", arq)


# --- regressões da segunda verificação ------------------------------------------------------------------------------


@pytest.mark.skipif(os.name != "posix", reason="flock só em POSIX")
def test_compactar_recusa_sem_trava_exclusiva(arq, monkeypatch):
    import errno
    import fcntl

    acervo.gravar("t", "p", [LIDA], None, arq)
    antes = arq.read_bytes()

    def sem_flock(fd, modo):
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(fcntl, "flock", sem_flock)
    with pytest.raises(acervo.ErroAcervo, match="trava exclusiva"):
        acervo.compactar(arq)
    assert arq.read_bytes() == antes
    acervo.gravar("t", "p", [NEGADA], None, arq)  # gravar segue com a trava do DuckDB


def test_banco_so_com_tipo_do_usuario_e_recusado(tmp_path):
    outro = tmp_path / "t.duckdb"
    con = duckdb.connect(str(outro))
    con.execute("CREATE TYPE humor AS ENUM ('a', 'b')")
    con.close()
    with pytest.raises(acervo.ErroAcervo, match="tipo main.humor"):
        acervo.gravar("t", "p", [LIDA], None, outro)


def test_url_repetida_segue_a_tentativa_mais_nova_como_em_duas_gravacoes(tmp_path):
    a, b = tmp_path / "um.duckdb", tmp_path / "dois.duckdb"
    boa = {**LIDA, "conteudo": "A", "lido_em": "2026-01-01T10:00:00Z"}
    falha = {**LIDA, "ok": False, "status": 503, "erro": {"code": "RSP-H503"}, "lido_em": "2026-01-01T11:00:00Z"}
    g = acervo.gravar("q", "p", [boa, falha], "2026-01-01T12:00:00Z", a)
    acervo.gravar("q", "p", [boa], "2026-01-01T12:00:00Z", b)
    acervo.gravar("q", "p", [falha], "2026-01-01T12:00:00Z", b)
    sql = "SELECT ok, status, erro_code, conteudo, lido_em, tentado_em FROM paginas"
    assert _linhas(a, sql) == _linhas(b, sql)
    assert _linhas(a, sql)[0][:4] == (False, 503, "RSP-H503", "A")
    assert g.lidas == 1


def test_migracao_v1_estima_tentativa_pela_leitura_ok(arq):
    arq.parent.mkdir(parents=True, exist_ok=True)
    _acervo_v1(arq)
    con = duckdb.connect(str(arq))
    con.execute("UPDATE paginas SET lido_em = '2026-01-01 10:00', atualizado_em = '2026-01-01 11:00'")
    con.close()
    falha = {**LIDA, "ok": False, "status": 429, "erro": {"code": "RSP-H429"}, "lido_em": "2026-01-01T10:30:00Z"}
    acervo.gravar("t", "p", [falha], "2026-01-01T10:30:00Z", arq)
    assert _linhas(arq, "SELECT ok, status, conteudo FROM paginas")[0] == (False, 429, "texto velho")


def test_importar_agrupa_pela_chave_normalizada(arq, tmp_path):
    import unicodedata

    jsonl = tmp_path / "r.jsonl"
    linhas = [
        {"url": "https://d1.com/", "consulta": "ação", "coletado_em": "2026-02-01T10:00:00Z"},
        {"url": "https://d2.com/", "consulta": "ação", "coletado_em": "2026-02-01T07:00:00-03:00"},
        {
            "url": "https://d3.com/",
            "consulta": unicodedata.normalize("NFD", "ação"),
            "coletado_em": "2026-02-01T10:00:00.500+00:00",
        },
    ]
    jsonl.write_text("\n".join(json.dumps(x) for x in linhas), encoding="utf-8")
    r = acervo.importar(jsonl, arq)
    assert (len(r.gravacoes), r.puladas, r.gravacoes[0].resultados) == (1, 0, 3)
    assert _linhas(arq, "SELECT count(*) FROM paginas") == [(3,)]


@pytest.mark.parametrize(
    ("linha", "erro"),
    [
        ({"url": "https://a.com/"}, "linha 1: sem coletado_em"),
        ({"url": "https://a.com/", "coletado_em": "2026-01-01T00:00:00Z", "consulta": ["a"]}, "consulta precisa"),
        ({"url": "ftp://x", "coletado_em": "2026-01-01T00:00:00Z"}, "linha 1: URL inválida"),
        ({"url": "https://a.com/", "coletado_em": "0001-01-01T00:00:00+05:00"}, "fora do intervalo"),
    ],
    ids=["sem-data", "consulta-lista", "url", "data-extrema"],
)
def test_importar_recusa_linha_ruim_com_numero(arq, tmp_path, linha, erro):
    jsonl = tmp_path / "r.jsonl"
    jsonl.write_text(json.dumps(linha) + "\n", encoding="utf-8")
    with pytest.raises(acervo.ErroAcervo, match=erro) as e:
        acervo.importar(jsonl, arq)
    assert e.value.uso and not arq.exists()


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="permissão POSIX, sem root")
def test_pre_checagem_recusa_acervo_sem_escrita(arq):
    acervo.gravar("t", "p", [LIDA], None, arq)
    arq.chmod(0o444)
    try:
        with pytest.raises(acervo.ErroAcervo, match="sem permissão para gravar"):
            acervo.verificar_gravavel(arq)
    finally:
        arq.chmod(0o600)


@pytest.mark.parametrize("code", ["RSP-R002", "RSP-N001", "RSP-B002", "RSP-B003"])
def test_painel_nao_guarda_falha_que_pode_ser_de_quem_le(painel, arq, monkeypatch, code):
    _api(painel, "/api/pesquisa", {"consulta": "energia solar"})
    ler = {"url": "https://a.com/p", "formato": "markdown", "max_chars": 20000, "terceiros": True, "pesquisa_id": 1}
    _api(painel, "/api/ler", ler)
    falha = {"ok": False, "erro": {"code": code, "message": "x"}}
    monkeypatch.setattr(Painel, "_buscar", lambda self, url, *a, **k: dict(falha, ms=1))
    _api(painel, "/api/ler", ler)
    _api(painel, "/api/acervo/salvar", {"pesquisa_id": 1})
    assert _linhas(arq)[0][1:5] == (True, 200, None, "texto A solar")


def test_painel_corpo_binario_nao_muda_a_pagina(painel, arq, monkeypatch):
    _api(painel, "/api/pesquisa", {"consulta": "energia solar"})
    ler = {"url": "https://a.com/p", "formato": "markdown", "max_chars": 20000, "terceiros": True, "pesquisa_id": 1}
    _api(painel, "/api/ler", ler)
    pdf = {"ok": True, "status": 200, "conteudo": "", "aviso": "corpo application/pdf, que não é texto"}
    monkeypatch.setattr(Painel, "_buscar", lambda self, url, *a, **k: dict(pdf, ms=1))
    _api(painel, "/api/ler", ler)
    _api(painel, "/api/acervo/salvar", {"pesquisa_id": 1})
    assert _linhas(arq)[0][1:5] == (True, 200, None, "texto A solar")


def test_painel_salvar_de_novo_sem_mudanca_nao_duplica(painel, arq, monkeypatch):
    _api(painel, "/api/pesquisa", {"consulta": "energia solar"})
    _, g1 = _api(painel, "/api/acervo/salvar", {"pesquisa_id": 1})
    _, g2 = _api(painel, "/api/acervo/salvar", {"pesquisa_id": 1})
    assert (g1["ja_salva"], g2["ja_salva"], g2["pesquisa"]) == (False, True, g1["pesquisa"])
    assert _linhas(arq, "SELECT count(*) FROM pesquisas") == [(1,)]
    ler = {"url": "https://a.com/p", "formato": "markdown", "max_chars": 20000, "terceiros": True, "pesquisa_id": 1}
    _api(painel, "/api/ler", ler)  # leitura nova: salvar de novo grava outra versão
    _, g3 = _api(painel, "/api/acervo/salvar", {"pesquisa_id": 1})
    assert g3["ja_salva"] is False and _linhas(arq, "SELECT count(*) FROM pesquisas") == [(2,)]


def test_painel_salvar_em_paralelo_grava_uma_vez(painel, arq):
    import threading

    _api(painel, "/api/pesquisa", {"consulta": "energia solar"})
    respostas = []
    ts = [
        threading.Thread(target=lambda: respostas.append(_api(painel, "/api/acervo/salvar", {"pesquisa_id": 1})))
        for _ in range(4)
    ]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(r[1]["ja_salva"] for r in respostas) == [False, True, True, True]
    assert _linhas(arq, "SELECT count(*) FROM pesquisas") == [(1,)]


# --- regressões da terceira verificação ------------------------------------------------------------------------------


def test_surrogate_isolado_nao_derruba_a_gravacao(arq):
    titulo = json.loads('"Promo \\ud83d"')
    g = acervo.gravar(json.loads('"q\\ud800"'), "p", [{**LIDA, "titulo": titulo}], None, arq)
    assert g.pesquisa_id == 1
    assert _linhas(arq, "SELECT titulo FROM paginas")[0][0].startswith("Promo")


@pytest.mark.parametrize("valor", [12345, True, ["x"], {"a": 1}])
def test_data_que_nao_e_texto_e_recusada(arq, valor):
    with pytest.raises(acervo.ErroAcervo, match="ISO 8601") as e:
        acervo.gravar("t", "p", [{**LIDA, "lido_em": valor}], None, arq)
    assert e.value.uso
    with pytest.raises(acervo.ErroAcervo):
        acervo.gravar("t", "p", [LIDA], valor, arq)


def test_importar_coletado_em_que_nao_e_texto(arq, tmp_path):
    jsonl = tmp_path / "n.jsonl"
    jsonl.write_text(
        json.dumps({"consulta": "z", "url": "https://z.com/", "coletado_em": 1700000000}), encoding="utf-8"
    )
    with pytest.raises(acervo.ErroAcervo, match="sem coletado_em"):
        acervo.importar(jsonl, arq)


def test_empate_de_instante_a_linha_posterior_vence_como_em_duas_gravacoes(tmp_path):
    a, b = tmp_path / "um.duckdb", tmp_path / "dois.duckdb"
    x = {**LIDA, "conteudo": "A"}
    y = {**LIDA, "conteudo": "B"}
    acervo.gravar("q", "p", [x, y], "2026-01-01T09:00:00Z", a)
    acervo.gravar("q", "p", [x], "2026-01-01T09:00:00Z", b)
    acervo.gravar("q", "p", [y], "2026-01-01T09:00:00Z", b)
    sql = "SELECT ok, status, conteudo FROM paginas"
    assert _linhas(a, sql) == _linhas(b, sql) == [(True, 200, "B")]


def test_posicao_e_status_fora_da_faixa_nao_quebram(arq):
    acervo.gravar("t", "p", [{**LIDA, "posicao": 10**20, "status": 10**20}], None, arq)
    assert _linhas(arq, "SELECT posicao FROM aparicoes") == [(1,)]
    assert _linhas(arq, "SELECT status FROM paginas") == [(None,)]


@pytest.mark.parametrize(
    "binaria",
    [
        {"ok": True, "status": 200, "conteudo": "", "truncado": False},  # Baixar JSONL do painel
        {"ok": False, "status": 200, "erro": {"code": None, "message": "corpo application/pdf"}},  # tema
    ],
    ids=["painel", "tema"],
)
def test_corpo_binario_nao_apaga_texto_nem_muda_status(arq, binaria):
    acervo.gravar("t", "p", [LIDA], "2026-01-01T00:00:00Z", arq)
    g = acervo.gravar("t", "p", [{"url": LIDA["url"], **binaria}], "2026-02-01T00:00:00Z", arq)
    assert g.lidas == 0
    assert _linhas(arq, "SELECT ok, status, conteudo FROM paginas") == [(True, 200, LIDA["conteudo"])]


def test_pagina_lida_vazia_conta_como_tentativa_ok_sem_trocar_texto(arq, tmp_path):
    vazia = {"url": LIDA["url"], "ok": True, "status": 200, "conteudo": ""}
    novo = tmp_path / "novo.duckdb"
    acervo.gravar("t", "p", [vazia], "2026-02-01T00:00:00Z", novo)
    ok, status, conteudo, lido, tentado = _linhas(
        novo, "SELECT ok, status, conteudo, lido_em, tentado_em FROM paginas"
    )[0]
    assert (ok, status, conteudo, lido) == (True, 200, None, None) and tentado.isoformat() == "2026-02-01T00:00:00"
    acervo.gravar("t", "p", [LIDA], "2026-01-01T00:00:00Z", arq)
    acervo.gravar("t", "p", [vazia], "2026-02-01T00:00:00Z", arq)
    ok, conteudo, lido, tentado = _linhas(arq, "SELECT ok, conteudo, lido_em, tentado_em FROM paginas")[0]
    assert (ok, conteudo, lido.isoformat()) == (True, LIDA["conteudo"], "2026-01-01T00:00:00")
    assert tentado.isoformat() == "2026-02-01T00:00:00"
