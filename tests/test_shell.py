"""`raspador shell`: curl do DevTools passa pela política, a resposta fica em `page`, `view` abre sem script."""

import stat

import pytest
from click.testing import CliRunner

from raspador import shell
from raspador.cli import main

ROBOTS = (200, "User-agent: *\nAllow: /\n", {})
DEVTOOLS = """curl 'https://loja.exemplo.com/api/precos?pagina=2' \\
  -H 'accept: application/json' \\
  -H 'accept-language: pt-BR,pt;q=0.9' \\
  -b 'sessao=abc; tema=escuro' \\
  -H 'referer: https://www.google.com/' \\
  -H 'sec-ch-ua: "Chromium";v="142"' \\
  -H 'sec-ch-ua-platform: "macOS"' \\
  -H 'sec-fetch-mode: cors' \\
  -H 'user-agent: Mozilla/5.0 (Macintosh) Chrome/142.0' \\
  -H 'x-forwarded-for: 1.2.3.4'"""


def test_uncurl_tira_o_que_a_politica_recusa_e_lista():
    r = shell.uncurl(DEVTOOLS)
    assert r.method == "get" and r.url.startswith("https://loja.exemplo.com/api/precos")
    assert {k.lower() for k in r.headers} == {"accept", "accept-language"}
    assert {d.lower() for d in r.dropped} == {
        "referer",
        "sec-ch-ua",
        "sec-ch-ua-platform",
        "sec-fetch-mode",
        "user-agent",
        "x-forwarded-for",
    }
    assert r.cookies == {"sessao": "abc", "tema": "escuro"}


def test_uncurl_post_com_json_e_referer_do_proprio_site():
    r = shell.uncurl(
        "curl 'https://loja.exemplo.com/api' -X POST -H 'content-type: application/json' "
        "-H 'referer: https://loja.exemplo.com/carrinho' --data-raw '{\"q\": 1}'"
    )
    assert r.method == "post" and r.json == {"q": 1} and not r.dropped
    assert r.kwargs()["json"] == {"q": 1}


@pytest.mark.parametrize(
    "cmd",
    ["", "curl", "curl 'https://ex.com/' -X PATCH", "curl 'file:///etc/passwd'"],
)
def test_uncurl_recusa_entrada_invalida(cmd):
    with pytest.raises(ValueError):
        shell.uncurl(cmd)


def test_curl2fetcher_executa_pelo_raspador_e_avisa(site, caplog):
    fake = site(
        {
            "https://loja.exemplo.com/robots.txt": ROBOTS,
            "https://loja.exemplo.com/api/precos?pagina=2": (200, '{"preco": 1}', {"content-type": "application/json"}),
        }
    )
    ns = shell.build_namespace(contact="mailto:a@exemplo.com")
    with caplog.at_level("WARNING", logger="raspador"):
        page = ns["curl2fetcher"](DEVTOOLS)
    assert page.status == 200 and ns["page"] is page
    final = [r for r in fake.requests if "api/precos" in r["url"]][0]["final"]
    headers = {k.lower(): v for k, v in final["headers"].items()}
    assert headers["user-agent"].startswith("raspador/") and "a@exemplo.com" in headers["user-agent"]
    assert not any(k.startswith(("sec-ch-ua", "sec-fetch-")) for k in headers)
    assert "x-forwarded-for" not in headers and "referer" not in headers
    assert "sec-ch-ua" in caplog.text


def test_get_do_shell_guarda_page_e_respeita_robots(site):
    site({"https://ex.com/robots.txt": (200, "User-agent: *\nDisallow: /\n", {})})
    ns = shell.build_namespace()
    from raspador import RobotsDenied

    with pytest.raises(RobotsDenied):
        ns["get"]("https://ex.com/p")
    assert ns["page"] is None


def test_view_grava_privado_com_csp_e_abre(tmp_path):
    class P:
        html_content = "<html><body><script>alert(1)</script><h1>oi</h1></body></html>"

    abertos = []
    path = shell.view(P(), opener=abertos.append)
    try:
        conteudo = path.read_text()
        assert conteudo.startswith('<meta charset="utf-8"><meta http-equiv="Content-Security-Policy"')
        assert "default-src 'none'" in conteudo and "script-src" not in conteudo  # sem script-src: nenhum script
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert abertos == [path.as_uri()]
    finally:
        path.unlink()


def test_view_tira_o_que_sai_para_a_rede_sem_passar_pela_csp():
    class P:
        html_content = (
            '<html><head><meta http-equiv="Refresh" content="0;url=https://atacante.exemplo/?v=1">'
            "<meta http-equiv='content-security-policy' content=\"default-src *\">"
            '<base href="https://atacante.exemplo/">'
            '<link rel="DNS-Prefetch" href="//atacante.exemplo"><link rel="preconnect stylesheet" href="https://a.exemplo">'
            '<link rel="stylesheet" href="local.css"><meta name="description" content="ok"></head>'
            "<body><h1>oi</h1></body></html>"
        )

    path = shell.view(P(), opener=lambda u: None)
    try:
        t = path.read_text()
        assert "atacante" not in t and "a.exemplo" not in t and "<base" not in t
        assert t.lower().count("http-equiv") == 2  # só as duas do raspador: CSP e x-dns-prefetch-control off
        assert 'rel="stylesheet"' in t and 'name="description"' in t and "<h1>oi</h1>" in t
    finally:
        path.unlink()


def test_uncurl_delete_leva_o_corpo():
    r = shell.uncurl("curl 'https://ex.com/item/1' -X DELETE -d 'motivo=duplicado'")
    assert r.method == "delete" and r.kwargs()["data"] == "motivo=duplicado"


def test_view_recusa_o_que_nao_e_pagina():
    with pytest.raises(TypeError):
        shell.view("<h1>texto</h1>", opener=lambda u: None)


def test_cli_shell_sem_ipython_explica_o_extra(monkeypatch):
    import builtins

    real = builtins.__import__

    def sem_ipython(name, *a, **kw):
        if name.startswith("IPython"):
            raise ImportError(name)
        return real(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", sem_ipython)
    r = CliRunner().invoke(main, ["shell"])
    assert r.exit_code == 2 and "raspador-compliant[shell]" in r.output


def test_shell_ipython_recebe_o_namespace(monkeypatch):
    embed = pytest.importorskip("IPython.terminal.embed", reason="extra [shell] não instalado")
    vistos = {}

    def chamar(self, *a, **kw):
        vistos.update(self.user_ns)

    monkeypatch.setattr(embed.InteractiveShellEmbed, "__call__", chamar)
    shell.start(contact="mailto:a@exemplo.com")
    assert {"get", "fetch", "uncurl", "curl2fetcher", "view", "page"} <= set(vistos)
