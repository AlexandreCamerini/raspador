"""Uma fonte só para erro conhecido -> {código, mensagem, dica}: CLI, MCP e painel não podem divergir."""

import re

import pytest
from curl_cffi import CurlError
from playwright.sync_api import Error as PlaywrightError

from raspador import erros, http
from raspador._render import InvalidSelector
from raspador.browser import BrowserUnavailable
from raspador.policy import InvalidProxy, PolicyError
from raspador.robots import RobotsDenied, RobotsUnavailable

CANAIS = ("cli", "mcp", "ui")

CASOS = [
    (http.InvalidURL("x", "sem host"), "RSP-U001", "uso"),
    (InvalidSelector("a[", ValueError("x")), "RSP-U002", "uso"),
    (PolicyError("RSP-P005", "download_delay", 0.1, "rápido demais.", "use 1.0."), "RSP-P005", "politica"),
    (RobotsDenied("https://ex.com/a"), "RSP-R001", "bloqueio"),
    (RobotsUnavailable("https://ex.com/a", "timeout"), "RSP-R002", "rede"),
    (http.RedirectBlocked("http://10.0.0.1/"), "RSP-N002", "rede"),
    (http.InternalAddressBlocked("http://10.0.0.1/"), "RSP-N002", "rede"),
    (http.ResponseTooLarge("https://ex.com/", 10, 5), "RSP-N003", "rede"),
    (BrowserUnavailable(RuntimeError("sem chromium")), "RSP-B001", "rede"),
    (PlaywrightError("timeout"), "RSP-B002", "rede"),
    (CurlError("x"), "RSP-N001", "rede"),
    (OSError("x"), "RSP-N001", "rede"),
]


def _invalid_proxy():
    try:
        from raspador.policy import check_proxy

        check_proxy("ftp://x")
    except InvalidProxy as e:
        return e
    pytest.skip("check_proxy aceitou ftp://")


@pytest.mark.parametrize("canal", CANAIS)
@pytest.mark.parametrize(("exc", "code", "tipo"), CASOS, ids=[c[1] + "-" + type(c[0]).__name__ for c in CASOS])
def test_mesmo_codigo_e_tipo_em_todo_canal(exc, code, tipo, canal):
    f = erros.descrever(exc, canal)
    assert f is not None
    assert (f.code, f.tipo) == (code, tipo)
    assert f.message and not f.message.startswith("RSP-")  # o código vai à parte, não repetido na mensagem


def test_proxy_invalido_e_erro_de_uso():
    f = erros.descrever(_invalid_proxy(), "cli")
    assert f is not None and (f.code, f.tipo) == ("RSP-U003", "uso")


def test_bug_nao_e_mascarado():
    assert erros.descrever(KeyError("x"), "cli") is None
    assert erros.descrever(ValueError("x"), "mcp") is None


@pytest.mark.parametrize("canal", CANAIS)
def test_redirect_interno_nunca_sugere_allow_private(canal):
    f = erros.descrever(http.RedirectBlocked("http://10.0.0.1/"), canal)
    assert f is not None and f.hint and "--allow-private" not in f.hint and "sempre" in f.hint


@pytest.mark.parametrize(("canal", "comando"), [("mcp", "raspador mcp --allow-private"), ("ui", "raspador ui")])
def test_url_inicial_interna_sugere_a_flag_do_proprio_canal(canal, comando):
    f = erros.descrever(http.InternalAddressBlocked("http://10.0.0.1/"), canal)
    assert f is not None and f.hint and comando in f.hint and "--allow-private" in f.hint


def test_politica_carrega_o_erro_original():
    e = PolicyError("RSP-P005", "download_delay", 0.1, "rápido demais.", "use 1.0.")
    f = erros.descrever(e, "ui")
    assert f is not None and f.policy is e and f.hint == "use 1.0."


@pytest.mark.parametrize("status", [401, 403, 407, 429])
def test_http_de_bloqueio(status):
    f = erros.falha_http(status, "https://ex.com/")
    assert (f.code, f.tipo) == (f"RSP-H{status}", "bloqueio")
    assert f.hint and "não tenta contornar" in f.hint


def test_http_comum():
    f = erros.falha_http(500, "https://ex.com/")
    assert (f.code, f.tipo, f.hint) == ("RSP-H500", "rede", None)


def test_texto_do_mcp_tem_codigo_e_dica():
    f = erros.descrever(RobotsDenied("https://ex.com/a"), "mcp")
    assert f is not None
    t = erros.texto(f)
    assert t.startswith("RSP-R001: ") and f.hint is not None and f.hint[1:] in t


def test_cada_codigo_rsp_da_tabela_do_readme_existe_no_codigo():
    """Todo código que este módulo emite está na tabela do README (o test_readme cobre o caminho inverso)."""
    from pathlib import Path

    readme = Path(__file__).resolve().parents[1].joinpath("README.md").read_text()
    for _exc, code, _ in CASOS:
        sufixo = code.removeprefix("RSP-")
        assert re.search(rf"^\| RSP-[^|]*\b{sufixo}\b", readme, re.M), code


def test_as_tres_frentes_usam_o_modulo():
    """Sem quarta cópia: CLI, MCP e painel delegam a `erros.descrever`."""
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src" / "raspador"
    for nome in ("cli.py", "mcp_server.py", "webui.py"):
        corpo = (src / nome).read_text()
        assert "erros.descrever(" in corpo, nome
        assert "except RobotsDenied" not in corpo and "isinstance(e, RobotsDenied)" not in corpo, nome


# --- revisão: forma e credencial nas frentes ------------------------------------------------------------------


@pytest.mark.parametrize("canal", CANAIS)
def test_url_com_credencial_sai_redigida_em_todo_canal(canal):
    url = "https://fulano:segredo@ex.com/a"
    for exc in (RobotsDenied(url), http.RedirectBlocked(url), http.InvalidURL(url, "x")):
        f = erros.descrever(exc, canal)
        assert f is not None and "segredo" not in f.message and "segredo" not in erros.texto(f)
    assert "segredo" not in erros.falha_http(403, url).message


def test_cli_json_de_politica_mantem_o_texto_completo(site, tmp_path):
    import json

    from click.testing import CliRunner

    from raspador.cli import main

    site({"https://ex.com/robots.txt": (200, "User-agent: *\nAllow: /", {}), "https://ex.com/p": (200, "<p>x</p>", {})})
    args = ["get", "https://ex.com/p", str(tmp_path / "x.md"), "-H", "User-Agent: Mozilla/5.0", "--report", "json"]
    r = CliRunner(env={"NO_COLOR": None}).invoke(main, args)
    assert r.exit_code == 3
    erro = json.loads(r.stdout)["error"]
    assert erro["code"] == "RSP-P003" and erro["hint"] is None
    assert erro["message"].startswith("RSP-P003") and "em vez disso" in erro["message"].lower()


def test_mcp_relanca_bug():
    import asyncio

    from raspador.mcp_server import _guarded

    async def bug():
        raise KeyError("x")

    with pytest.raises(KeyError):
        asyncio.run(_guarded(bug))


def test_mcp_converte_erro_conhecido_em_tool_error():
    import asyncio

    from mcp.server.mcpserver.exceptions import ToolError

    from raspador.mcp_server import _guarded

    async def negado():
        raise RobotsDenied("https://u:p@ex.com/a")

    with pytest.raises(ToolError) as e:
        asyncio.run(_guarded(negado))
    assert str(e.value).startswith("RSP-R001: ") and "u:p@" not in str(e.value)


# --- RSP-N001: frase humana em vez do nome da exceção -------------------------------------------------------------


def _encadeada(externa: BaseException, causa: BaseException) -> BaseException:
    externa.__cause__ = causa
    return externa


FRASES_REDE = [
    (__import__("socket").gaierror(8, "nodename nor servname provided"), "não encontrei o endereço do site"),
    (ConnectionRefusedError(61, "refused"), "a conexão foi recusada"),
    (ConnectionResetError(54, "reset"), "a conexão caiu no meio da resposta"),
    (TimeoutError("timed out"), "o site demorou demais para responder"),
    (__import__("ssl").SSLError(1, "bad cert"), "a conexão segura (TLS) falhou"),
    (_encadeada(OSError("x"), __import__("socket").gaierror(8, "x")), "não encontrei o endereço do site"),
    (CurlError("Failed to resolve host", code=6), "não encontrei o endereço do site"),
    (CurlError("Failed to connect", code=7), "a conexão foi recusada"),
    (CurlError("Operation timed out", code=28), "o site demorou demais para responder"),
    (CurlError("SSL connect error", code=35), "a conexão segura (TLS) falhou"),
]


def _id(x):
    return type(x).__name__ if isinstance(x, BaseException) else ""


@pytest.mark.parametrize(("exc", "frase"), FRASES_REDE, ids=_id)
def test_rede_tem_frase_humana(exc, frase):
    f = erros.descrever(exc, "ui")
    assert f is not None and f.code == "RSP-N001"
    assert frase in f.message
    assert type(exc).__name__ not in f.message  # nome de exceção Python fica só no detalhe


def test_rede_desconhecida_mantem_tipo_no_texto():
    f = erros.descrever(OSError("x"), "ui")
    assert f is not None and f.message == "falha de rede (OSError)."
