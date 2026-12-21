"""CLI `raspador`. Extração sem código, com a mesma política da API Python."""

from __future__ import annotations

import dataclasses
import json as jsonlib
import logging
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import click

from raspador import _ui, erros, http
from raspador._redact import mask_proxy, redact
from raspador._render import Format, check_selector, format_for_path, render
from raspador.policy import PolicyError

_SAIDA = {
    "uso": _ui.EXIT_USAGE,
    "politica": _ui.EXIT_POLICY,
    "rede": _ui.EXIT_NETWORK,
    "bloqueio": _ui.EXIT_BLOCKED,
}


def _parse_headers(values: tuple[str, ...]) -> dict[str, str]:
    headers = {}
    for raw in values:
        if ":" not in raw:
            raise click.BadParameter(f"header sem ':' -> {raw!r}; use 'Nome: valor'", param_hint="-H")
        k, v = raw.split(":", 1)
        headers[k.strip()] = v.strip()
    return headers


def _parse_pairs(values: tuple[str, ...], flag: str) -> dict[str, str]:
    out = {}
    for raw in values:
        if "=" not in raw:
            raise click.BadParameter(f"esperado chave=valor -> {raw!r}", param_hint=flag)
        k, v = raw.split("=", 1)
        out[k] = v
    return out


def _parse_cookies(raw: str | None) -> dict[str, str]:
    if not raw:
        return {}
    return dict(part.strip().split("=", 1) for part in raw.split(";") if "=" in part)


class _Ctx:
    def __init__(self, color: _ui.ColorMode, verbose: bool, report: str) -> None:
        self.color: _ui.ColorMode = color
        self.verbose = verbose
        self.report = report

    def emit_json(self, **data: Any) -> None:
        click.echo(jsonlib.dumps(data, ensure_ascii=False))

    def fail(
        self,
        exit_code: int,
        code: str,
        message: str,
        *,
        url: str,
        status: int | None = None,
        hint: str | None = None,
        detail: str | None = None,
        policy_err: PolicyError | None = None,
    ) -> None:
        message, hint, detail = redact(message), hint and redact(hint), detail and redact(detail)
        if self.report == "json":
            self.emit_json(
                ok=False,
                status=status,
                url=redact(url),
                output=None,
                bytes=0,
                elapsed_ms=None,
                error={"code": code, "message": message, "hint": hint},
            )
        elif policy_err is not None:
            _ui.policy_error(policy_err, mode=self.color)
        else:
            _ui.error(code, message, hint=hint, detail=detail, mode=self.color, verbose=self.verbose)
        sys.exit(exit_code)


def _run_fetch(
    ctx: _Ctx,
    url: str,
    output: str,
    css_selector: str | None,
    ai_targeted: bool,
    do_fetch: Callable[[], Any],
    stdout_format: Format = "text",
) -> None:
    """Busca, trata erros e grava a saída; comum a get/post/put/delete e fetch (navegador)."""
    started = time.monotonic()
    try:
        http.check_url(url)
        check_selector(css_selector)
        page = do_fetch()
    except Exception as e:  # o que `erros` não conhece é bug: sobe e sai com 1
        f = erros.descrever(e, "cli")
        if f is None:
            raise
        if f.policy is not None:  # o JSON de política leva o texto completo (motivo e alternativa), como sempre
            ctx.fail(_SAIDA[f.tipo], f.code, str(f.policy), url=url, policy_err=f.policy)
            return
        ctx.fail(_SAIDA[f.tipo], f.code, f.message, url=url, hint=f.hint, detail=f.detail)
        return
    elapsed = time.monotonic() - started
    if page.status >= 400:
        f = erros.falha_http(page.status, url)
        ctx.fail(_SAIDA[f.tipo], f.code, f.message, url=url, status=page.status, hint=f.hint)
        return
    fmt = stdout_format if output == "-" else format_for_path(output)
    content = render(page, fmt, css_selector, sanitize=ai_targeted)
    empty = bool(css_selector) and not content.strip()
    try:
        if output == "-":
            click.echo(content, nl=not content.endswith("\n"))
        else:
            Path(output).write_text(content, encoding="utf-8")
    except OSError as e:
        ctx.fail(_ui.EXIT_FILE, "RSP-F003", f"não foi possível gravar {output}: {e.strerror}.", url=url)
        return
    size = len(content.encode("utf-8"))
    if ctx.report == "json":
        ctx.emit_json(
            ok=not empty,
            status=page.status,
            url=redact(str(page.url)),
            output=None if output == "-" else output,
            bytes=size,
            elapsed_ms=int(elapsed * 1000),
            error=None,
        )
    elif output != "-":
        _ui.result_line(
            page.status, page.url, output, size, elapsed, empty_selector=css_selector if empty else None, mode=ctx.color
        )
    sys.exit(_ui.EXIT_EMPTY if empty else _ui.EXIT_OK)


def _fetch_command(method: str):
    def command(
        *,
        url: str,
        output: str,
        css_selector: str | None,
        header: tuple[str, ...],
        cookies: str | None,
        timeout: int,
        proxy: str | None,
        param: tuple[str, ...],
        follow_redirects: bool,
        verify: bool,
        ai_targeted: bool,
        contact: str | None,
        color: _ui.ColorMode,
        verbose: bool,
        report: str,
        data: str | None = None,
        json_body: str | None = None,
    ) -> None:
        ctx = _Ctx(color, verbose, report)
        # O logger do upstream imprime "INFO: Fetched ..." no stderr; fora do formato da CLI.
        logging.getLogger("scrapling").setLevel(logging.DEBUG if verbose else logging.WARNING)
        if report == "json" and output == "-":
            raise click.UsageError("--report json precisa de um arquivo como OUTPUT; com '-' o stdout já é o conteúdo.")
        kwargs: dict[str, Any] = {"timeout": timeout, "follow_redirects": follow_redirects, "verify": verify}
        if header:
            kwargs["headers"] = _parse_headers(header)
        if cookies:
            kwargs["cookies"] = _parse_cookies(cookies)
        if param:
            kwargs["params"] = _parse_pairs(param, "-p")
        if proxy:
            kwargs["proxy"] = proxy
        if data:
            kwargs["data"] = data
        if json_body:
            try:
                kwargs["json"] = jsonlib.loads(json_body)
            except ValueError as e:
                raise click.BadParameter(f"JSON inválido: {e}", param_hint="-j") from e
        _run_fetch(
            ctx, url, output, css_selector, ai_targeted, lambda: getattr(http, method)(url, contact=contact, **kwargs)
        )

    command.__name__ = method
    return command


def _common_options(with_body: bool):
    def decorate(f):
        opts = [
            click.argument("url"),
            click.argument("output", required=False, default="-"),
            click.option("-s", "--css-selector", help="Extrai só o que casar com o seletor CSS (todos os matches)."),
            click.option("-H", "--header", multiple=True, help="Header 'Nome: valor' (pode repetir)."),
            click.option("--cookies", help="Cookies 'a=1; b=2'."),
            click.option("--timeout", default=30, show_default=True, help="Timeout em segundos."),
            click.option(
                "--proxy",
                envvar="RASPADOR_PROXY",
                help="Proxy fixo 'http://host:porta'. Com credencial, prefira a variável RASPADOR_PROXY "
                "(fora do histórico do shell e do ps).",
            ),
            click.option("-p", "--param", multiple=True, help="Query string chave=valor (pode repetir)."),
            click.option("--follow-redirects/--no-follow-redirects", default=True, show_default=True),
            click.option("--verify/--no-verify", default=True, show_default=True, help="Verificar o certificado TLS."),
            click.option("--ai-targeted", is_flag=True, help="Só o conteúdo principal, sem elementos ocultos."),
            click.option("--contact", help="E-mail ou URL que vai no User-Agent para o dono do site falar com você."),
            click.option("--color", type=click.Choice(["auto", "always", "never"]), default="auto", show_default=True),
            click.option("-v", "--verbose", is_flag=True, help="Mostra a causa técnica dos erros."),
            click.option(
                "--report",
                type=click.Choice(["text", "json"]),
                default="text",
                show_default=True,
                help="json: um objeto de resultado no stdout.",
            ),
        ]
        if with_body:
            opts += [
                click.option("-d", "--data", help="Corpo form-encoded 'a=1&b=2'."),
                click.option("-j", "--json", "json_body", help="Corpo JSON."),
            ]
        for opt in reversed(opts):
            f = opt(f)
        return f

    return decorate


@click.group(
    context_settings={"help_option_names": ["-h", "--help"], "max_content_width": 80}, invoke_without_command=True
)
@click.version_option(package_name="raspador-compliant")
@click.pass_context
def main(ctx: click.Context) -> None:
    """Raspagem web que respeita o site: robots.txt sempre, User-Agent identificado, sem evasão anti-bot.

    \b
    Exemplos:
      raspador ler https://quotes.toscrape.com/                 a página, legível, na tela
      raspador ler https://quotes.toscrape.com/ -o pagina.md    grava num arquivo
      raspador ler https://quotes.toscrape.com/ -s "span.text"  só o trecho que interessa
      raspador ler https://quotes.toscrape.com/js/ --js         páginas que só aparecem com JavaScript

    \b
    Para usar conversando com o Claude: raspador mcp (veja o README).
    Política: o raspador recusa opções de disfarce e explica o motivo (códigos RSP-P...).
    """
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())
        ctx.exit(0)


for _method in ("get", "post", "put", "delete"):
    main.command(
        name=_method,
        help=f"{_method.upper()} em URL e grava em OUTPUT (.md, .html ou texto; '-' ou vazio = tela).",
        hidden=_method != "get",  # continuam funcionando; saem da ajuda principal para não assustar
    )(_common_options(with_body=_method in {"post", "put"})(_fetch_command(_method)))


@main.command(name="ler")
@click.argument("url")
@click.option("-o", "--output", default="-", help="Grava num arquivo (.md, .html ou .txt) em vez de mostrar na tela.")
@click.option("-s", "--css-selector", help='Só o que casar com o seletor CSS, ex.: "article h2".')
@click.option("--js", is_flag=True, help="Abre num navegador, para páginas montadas por JavaScript.")
@click.option("--contact", help="E-mail ou URL que vai no User-Agent para o dono do site falar com você.")
@click.option("-v", "--verbose", is_flag=True, help="Mostra a causa técnica dos erros.")
def ler_cmd(url: str, output: str, css_selector: str | None, js: bool, contact: str | None, verbose: bool) -> None:
    """Lê uma página e mostra o conteúdo legível (Markdown) na tela, ou grava com -o."""
    ctx = _Ctx("auto", verbose, "text")
    logging.getLogger("scrapling").setLevel(logging.DEBUG if verbose else logging.WARNING)
    if js:
        from raspador import browser

        def do_fetch() -> Any:
            return browser.fetch(url, contact=contact)
    else:

        def do_fetch() -> Any:
            return http.get(url, contact=contact)

    _run_fetch(ctx, url, output, css_selector, False, do_fetch, stdout_format="markdown")


@main.command(name="tema")
@click.argument("consulta")
@click.option(
    "-o",
    "--output",
    default="-",
    help="Grava num arquivo: .jsonl (um objeto por resultado) ou .md (relatório). Padrão: relatório na tela.",
)
@click.option(
    "-n",
    "--limite",
    default=10,
    show_default=True,
    type=click.IntRange(1, 50),
    help="Quantos resultados buscar (cada 20 gastam uma consulta da API).",
)
@click.option("--so-busca", is_flag=True, help="Só lista os resultados da busca, sem ler as páginas.")
@click.option("--pais", help="País dos resultados, código de duas letras (ex.: BR).")
@click.option("--idioma", help="Idioma dos resultados, ex.: pt-br, en.")
@click.option("--recencia", type=click.Choice(["dia", "semana", "mes", "ano"]), help="Só páginas recentes.")
@click.option(
    "--max-por-dominio",
    default=2,
    show_default=True,
    type=click.IntRange(0, 50),
    help="Teto de páginas do mesmo site (0 = sem teto). Espalha a leitura e poupa cada site.",
)
@click.option(
    "--intervalo",
    default=1.0,
    show_default=True,
    type=click.FloatRange(0.5, 60),
    help="Segundos entre a leitura de uma página e a próxima.",
)
@click.option(
    "--max-chars", default=20_000, show_default=True, type=click.IntRange(1, 500_000), help="Teto por página."
)
@click.option("--timeout", default=30, show_default=True, type=click.IntRange(1, 120), help="Timeout em segundos.")
@click.option("--js", is_flag=True, help="Lê as páginas num navegador (requer raspador install).")
@click.option(
    "--provedor",
    type=click.Choice(["brave", "you", "claude"], case_sensitive=False),
    help="De onde vêm as URLs. Sem a opção vale RASPADOR_SEARCH_PROVIDER; sem ela, brave se RASPADOR_SEARCH_KEY "
    "existir, senão claude se o Claude Code estiver instalado (busca da sua assinatura, sem custo extra), senão you "
    "(grátis, sem chave, cota pequena).",
)
@click.option(
    "--proxy",
    envvar="RASPADOR_PROXY",
    help="Proxy fixo para a busca e as leituras. Com credencial, prefira a variável RASPADOR_PROXY.",
)
@click.option("--contact", help="E-mail ou URL que vai no User-Agent para o dono do site falar com você.")
@click.option(
    "--salvar",
    is_flag=True,
    help="Grava também no acervo local (DuckDB): uma linha por URL, atualizada a cada pesquisa. Precisa do extra "
    "[acervo].",
)
@click.option(
    "--acervo",
    "acervo_arq",
    envvar="RASPADOR_ACERVO",
    type=click.Path(dir_okay=False),
    help="Arquivo DuckDB do acervo (padrão: ~/.raspador/acervo.duckdb, ou RASPADOR_ACERVO).",
)
@click.option("-v", "--verbose", is_flag=True, help="Mostra a causa técnica dos erros.")
def tema_cmd(
    consulta: str,
    output: str,
    limite: int,
    so_busca: bool,
    pais: str | None,
    idioma: str | None,
    recencia: str | None,
    max_por_dominio: int,
    intervalo: float,
    max_chars: int,
    timeout: int,
    js: bool,
    provedor: str | None,
    proxy: str | None,
    contact: str | None,
    salvar: bool,
    acervo_arq: str | None,
    verbose: bool,
) -> None:
    """Pesquisa um tema na web e lê as páginas encontradas.

    \b
    As URLs vêm de um provedor de busca: a Brave Search API (chave em
    RASPADOR_SEARCH_KEY); o Claude Code logado nesta máquina (claude -p só
    com WebSearch, pela assinatura, sem custo extra; leva de 15 a 60 s); ou
    o MCP gratuito da You.com (cota grátis pequena e sem garantia). Cada página é lida com a política
    de sempre: robots.txt, User-Agent identificado, sem contorno de
    bloqueio. Página negada fica de fora.

    \b
    Exemplos:
      raspador tema "energia solar no Brasil" --pais BR --idioma pt-br
      raspador tema "python asyncio" -n 20 -o asyncio.jsonl
      raspador tema "eleições 2026" --recencia semana --so-busca
      raspador tema "energia solar no Brasil" --salvar
    """
    from datetime import UTC, datetime

    from raspador import busca

    ctx = _Ctx("auto", verbose, "text")
    logging.getLogger("scrapling").setLevel(logging.DEBUG if verbose else logging.WARNING)
    if output != "-" and Path(output).suffix.lower() not in {".jsonl", ".md"}:
        raise click.BadParameter("use um arquivo .jsonl ou .md.", param_hint="-o")
    if proxy is not None and not proxy.strip():
        raise click.BadParameter("proxy vazio. Tire a variável RASPADOR_PROXY ou informe a URL.", param_hint="--proxy")
    if salvar:
        from raspador import acervo

        try:  # antes da busca: extra ausente ou caminho inválido não gasta consulta
            acervo.verificar_gravavel(acervo_arq)
        except acervo.ErroAcervo as e:
            ctx.fail(_ui.EXIT_USAGE if e.uso else _ui.EXIT_FILE, e.code, e.mensagem, url="", hint=e.dica)
            return
    agora = datetime.now(UTC).isoformat(timespec="seconds")
    alvo = busca.ENDPOINT
    try:
        alvo = busca.ENDPOINTS[busca.escolher_provedor(provedor, proxy=proxy)]
        pesquisa = busca.buscar(
            consulta,
            limite=limite,
            pais=pais,
            idioma=idioma,
            recencia=recencia,  # type: ignore[arg-type]
            max_por_dominio=max_por_dominio or None,
            contact=contact,
            proxy=proxy,
            timeout=timeout,
            provedor=provedor,  # type: ignore[arg-type]
        )
    except Exception as e:
        f = erros.descrever(e, "cli")
        if f is None:
            raise
        if f.policy is not None:
            ctx.fail(_SAIDA[f.tipo], f.code, str(f.policy), url=alvo, policy_err=f.policy)
            return
        ctx.fail(_SAIDA[f.tipo], f.code, f.message, url=alvo, hint=f.hint, detail=f.detail)
        return
    total = len(pesquisa.resultados)
    click.echo(f"{pesquisa.provedor}: {total} resultados para {pesquisa.consulta!r}.", err=True)
    leituras: list[busca.Leitura] | None = None
    if not so_busca and total:
        leituras = []
        opcoes = {"contact": contact, "proxy": proxy, "timeout": timeout, "js": js, "max_chars": max_chars}
        for leitura in busca.ler_todos(pesquisa, intervalo=intervalo, **opcoes):
            leituras.append(leitura)
            r = leitura.resultado
            if leitura.ok:
                estado = f"ok {leitura.status}"
            else:
                erro = leitura.erro or {}
                estado = f"{erro.get('code') or 'falhou'}"
            click.echo(f"[{r.posicao}/{total}] {busca.dominio(r.url)}: {estado}", err=True)
    por_posicao = {x.resultado.posicao: x for x in (leituras or [])}
    linhas: list[dict[str, Any]] = []
    for r in pesquisa.resultados:
        leitura = por_posicao.get(r.posicao)
        if leitura is None:
            linhas.append({"consulta": pesquisa.consulta, **dataclasses.asdict(r), "coletado_em": agora})
        else:
            linhas.append(leitura.como_dict(pesquisa.consulta, agora))
    try:
        if output != "-" and output.lower().endswith(".jsonl"):
            with open(output, "w", encoding="utf-8") as fh:
                for linha in linhas:
                    fh.write(jsonlib.dumps(linha, ensure_ascii=False) + "\n")
        else:
            relatorio = busca.markdown(pesquisa, leituras, agora)
            if output == "-":
                click.echo(relatorio, nl=False)
            else:
                Path(output).write_text(relatorio, encoding="utf-8")
    except OSError as e:
        ctx.fail(_ui.EXIT_FILE, "RSP-F003", f"não foi possível gravar {output}: {e.strerror}.", url=alvo)
        return
    # com 0 resultados o arquivo também é gravado (vazio ou só o cabeçalho): -o nunca fica com dado de outra execução
    lidas = sum(1 for x in leituras if x.ok) if leituras is not None else total
    if leituras is not None:
        click.echo(f"{lidas} de {total} páginas lidas.", err=True)
    if output != "-":
        click.echo(f"gravado em {output}", err=True)
    if salvar:
        from raspador import acervo

        try:
            g = acervo.gravar(pesquisa.consulta, pesquisa.provedor, linhas, agora, acervo_arq)
        except acervo.ErroAcervo as e:
            # a pesquisa já saiu na tela ou no -o; só o acervo falhou. Com JSONL dá para gravar depois sem nova busca.
            if output.lower().endswith(".jsonl"):
                import shlex

                dica = f"grave depois, sem nova busca: raspador acervo importar {shlex.quote(output)}"
            else:
                dica = "use também -o arquivo.jsonl: dá para gravar depois com raspador acervo importar."
            ctx.fail(_ui.EXIT_FILE, e.code, e.mensagem, url=alvo, hint=f"{e.dica + ' ' if e.dica else ''}{dica}")
            return
        click.echo(
            f"acervo {g.caminho}: {g.novas} páginas novas, {g.atualizadas} atualizadas (pesquisa #{g.pesquisa_id}).",
            err=True,
        )
    sys.exit(_ui.EXIT_OK if lidas else _ui.EXIT_EMPTY)


@main.group(name="acervo")
def acervo_grp() -> None:
    """Acervo local em DuckDB com as páginas gravadas por `raspador tema --salvar` e pelo painel.

    \b
    Exemplos:
      raspador acervo procurar "geração distribuída"
      raspador acervo info
      raspador acervo compactar
    """


def _acervo_falha(e: Exception) -> None:
    from raspador import acervo

    if not isinstance(e, acervo.ErroAcervo):
        raise e
    saida = _ui.EXIT_USAGE if e.uso else _ui.EXIT_FILE
    _Ctx("auto", False, "text").fail(saida, e.code, e.mensagem, url="", hint=e.dica)


@acervo_grp.command(name="procurar")
@click.argument("termo")
@click.option("-n", "--limite", default=20, show_default=True, type=click.IntRange(1, 200), help="Máximo de páginas.")
@click.option(
    "--acervo",
    "acervo_arq",
    envvar="RASPADOR_ACERVO",
    type=click.Path(dir_okay=False),
    help="Arquivo DuckDB do acervo (padrão: ~/.raspador/acervo.duckdb, ou RASPADOR_ACERVO).",
)
@click.option("--json", "como_json", is_flag=True, help="Uma linha JSON por página.")
def acervo_procurar(termo: str, limite: int, acervo_arq: str | None, como_json: bool) -> None:
    """Páginas com todas as palavras do TERMO (sem diferenciar acento nem maiúscula). Saída 4 se nada casar."""
    from raspador import acervo

    if not termo.split():
        raise click.BadParameter("informe pelo menos uma palavra.", param_hint="TERMO")

    try:
        achados = acervo.procurar(termo, acervo_arq, limite)
    except Exception as e:
        _acervo_falha(e)
        return
    for a in achados:
        if como_json:
            linha = {**dataclasses.asdict(a), "lido_em": a.lido_em.isoformat() if a.lido_em else None}
            click.echo(jsonlib.dumps(linha, ensure_ascii=False))
        else:
            click.echo(f"{a.titulo or a.url}\n  {a.url}\n  {a.trecho}\n")
    if not como_json:
        click.echo(f"{len(achados)} página(s).", err=True)
    sys.exit(_ui.EXIT_OK if achados else _ui.EXIT_EMPTY)


@acervo_grp.command(name="info")
@click.option(
    "--acervo",
    "acervo_arq",
    envvar="RASPADOR_ACERVO",
    type=click.Path(dir_okay=False),
    help="Arquivo DuckDB do acervo (padrão: ~/.raspador/acervo.duckdb, ou RASPADOR_ACERVO).",
)
def acervo_info(acervo_arq: str | None) -> None:
    """Quantas páginas e pesquisas o acervo tem e quanto ocupa no disco."""
    from raspador import acervo

    try:
        d = acervo.info(acervo_arq)
    except Exception as e:
        _acervo_falha(e)
        return
    click.echo(
        f"{d['caminho']}\n{d['paginas']} páginas ({d['paginas_com_texto']} com texto, {d['caracteres']} caracteres), "
        f"{d['pesquisas']} pesquisas, última em {_hora_local(d['ultima_pesquisa'])}.\n"
        f"{d['bytes'] / 1024:.0f} KB no disco."
    )


def _hora_local(iso: str | None) -> str:
    from datetime import datetime

    if not iso:
        return "-"
    return datetime.fromisoformat(iso).astimezone().strftime("%Y-%m-%d %H:%M (horário local)")


@acervo_grp.command(name="importar")
@click.argument("jsonl", type=click.Path(dir_okay=False))
@click.option(
    "--acervo",
    "acervo_arq",
    envvar="RASPADOR_ACERVO",
    type=click.Path(dir_okay=False),
    help="Arquivo DuckDB do acervo (padrão: ~/.raspador/acervo.duckdb, ou RASPADOR_ACERVO).",
)
def acervo_importar(jsonl: str, acervo_arq: str | None) -> None:
    """Grava no acervo um JSONL do `raspador tema -o arquivo.jsonl`, sem refazer a busca."""
    from raspador import acervo

    try:
        r = acervo.importar(jsonl, acervo_arq)
    except Exception as e:
        _acervo_falha(e)
        return
    novas = sum(g.novas for g in r.gravacoes)
    atualizadas = sum(g.atualizadas for g in r.gravacoes)
    pulo = f" {r.puladas} já estava(m) no acervo e foi(ram) pulada(s)." if r.puladas else ""
    click.echo(f"{len(r.gravacoes)} pesquisa(s) importada(s): {novas} páginas novas, {atualizadas} atualizadas.{pulo}")


@acervo_grp.command(name="compactar")
@click.option(
    "--acervo",
    "acervo_arq",
    envvar="RASPADOR_ACERVO",
    type=click.Path(dir_okay=False),
    help="Arquivo DuckDB do acervo (padrão: ~/.raspador/acervo.duckdb, ou RASPADOR_ACERVO).",
)
def acervo_compactar(acervo_arq: str | None) -> None:
    """Reescreve o arquivo só com os dados vivos, devolvendo ao disco o espaço de páginas atualizadas."""
    from raspador import acervo

    try:
        antes, depois = acervo.compactar(acervo_arq)
    except Exception as e:
        _acervo_falha(e)
        return
    click.echo(f"{antes / 1024:.0f} KB -> {depois / 1024:.0f} KB.")


@main.command(name="fetch")
@click.argument("url")
@click.argument("output", required=False, default="-")
@click.option("-s", "--css-selector", help="Extrai só o que casar com o seletor CSS (todos os matches).")
@click.option("--wait-selector", help="Espera este seletor aparecer antes de ler a página.")
@click.option("--network-idle", is_flag=True, help="Espera a rede ficar ociosa.")
@click.option("--disable-resources", is_flag=True, help="Não carrega imagens, fontes, mídia e CSS.")
@click.option("--pierce-shadow", is_flag=True, help="Inclui o conteúdo de Shadow DOM aberto (web components).")
@click.option("--timeout", default=30, show_default=True, help="Timeout em segundos.")
@click.option("--locale", help="Locale do navegador, ex.: pt-BR.")
@click.option(
    "--proxy",
    envvar="RASPADOR_PROXY",
    help="Proxy fixo 'http://host:porta'. Com credencial, prefira a variável RASPADOR_PROXY.",
)
@click.option("--ai-targeted", is_flag=True, help="Só o conteúdo principal, sem elementos ocultos.")
@click.option("--contact", help="E-mail ou URL que vai no User-Agent para o dono do site falar com você.")
@click.option("--color", type=click.Choice(["auto", "always", "never"]), default="auto", show_default=True)
@click.option("-v", "--verbose", is_flag=True, help="Mostra a causa técnica dos erros.")
@click.option("--report", type=click.Choice(["text", "json"]), default="text", show_default=True)
def fetch_cmd(
    url: str,
    output: str,
    css_selector: str | None,
    wait_selector: str | None,
    network_idle: bool,
    disable_resources: bool,
    pierce_shadow: bool,
    timeout: int,
    locale: str | None,
    proxy: str | None,
    ai_targeted: bool,
    contact: str | None,
    color: _ui.ColorMode,
    verbose: bool,
    report: str,
) -> None:
    """Abre URL num Chromium (JavaScript renderizado) e grava em OUTPUT. Requer o Chromium (raspador install)."""
    from raspador import browser

    ctx = _Ctx(color, verbose, report)
    logging.getLogger("scrapling").setLevel(logging.DEBUG if verbose else logging.WARNING)
    if report == "json" and output == "-":
        raise click.UsageError("--report json precisa de um arquivo como OUTPUT; com '-' o stdout já é o conteúdo.")
    kwargs: dict[str, Any] = {
        "timeout": timeout * 1000,
        "network_idle": network_idle,
        "disable_resources": disable_resources,
        "pierce_shadow": pierce_shadow,
    }
    if wait_selector:
        kwargs["wait_selector"] = wait_selector
    session_kw = {k: v for k, v in {"locale": locale, "proxy": proxy}.items() if v}
    _run_fetch(
        ctx, url, output, css_selector, ai_targeted, lambda: browser.fetch(url, contact=contact, **session_kw, **kwargs)
    )


@main.command(name="mcp")
@click.option("--contact", help="E-mail ou URL que vai no User-Agent de todas as requisições do servidor.")
@click.option("--allow-private", is_flag=True, help="Permite URLs em localhost e rede privada (recusadas por padrão).")
@click.option(
    "--allow-write", is_flag=True, help="Permite POST, PUT e DELETE pedidos pelo modelo (por padrão, só GET)."
)
@click.option(
    "--transport",
    type=click.Choice(["stdio", "http"]),
    default="stdio",
    show_default=True,
    help="http: streamable HTTP em /mcp, com token bearer de RASPADOR_MCP_TOKEN (ou gerado na hora).",
)
@click.option("--host", default="127.0.0.1", show_default=True, help="Endereço do transporte http.")
@click.option(
    "--port", default=8000, show_default=True, type=click.IntRange(1, 65535), help="Porta do transporte http."
)
@click.option(
    "--allowed-host",
    multiple=True,
    help="Host:porta aceito no header Host (obrigatório fora do loopback, ex.: mcp.exemplo.com:8000).",
)
def mcp_cmd(
    contact: str | None,
    allow_private: bool,
    allow_write: bool,
    transport: str,
    host: str,
    port: int,
    allowed_host: tuple[str, ...],
) -> None:
    """Servidor MCP do raspador, para Claude Code, Claude Desktop e outros clientes MCP.

    Ferramentas sem evasão: requisições HTTP, navegador, histórico de rede e sessões.
    Por padrão em stdio; --transport http abre /mcp com token obrigatório. Requer raspador[mcp].
    """
    from raspador.mcp_server import build_server

    logging.getLogger("scrapling").setLevel(logging.WARNING)
    server = build_server(contact=contact, allow_private=allow_private, allow_write=allow_write)
    if transport == "stdio":
        server.run("stdio")
        return
    from raspador import mcp_http

    host = mcp_http.normalize_host(host)
    try:
        token, gerado = mcp_http.resolve_token()
        if gerado and not (mcp_http.is_loopback(host) and mcp_http.stderr_is_tty()):
            # fora do loopback, ou com stderr indo para log (contêiner, CI), o token não pode nascer na saída
            raise ValueError(f"defina {mcp_http.TOKEN_ENV}: fora do loopback ou sem terminal o token não é gerado")
        app = mcp_http.build_http_app(server, token, host, port, allowed_host)
    except ValueError as e:
        click.echo(str(e), err=True)
        sys.exit(_ui.EXIT_USAGE)
    click.echo(f"MCP do raspador em http://{host}:{port}/mcp (token bearer obrigatório).", err=True)
    if gerado:
        click.echo(f"Token desta execução (defina {mcp_http.TOKEN_ENV} para fixar): {token}", err=True)
    if not mcp_http.is_loopback(host):
        click.echo(f"Aviso: escutando em {host}, fora do loopback; use TLS na frente (proxy reverso).", err=True)
    mcp_http.serve(app, host, port)


@main.command(name="shell")
@click.option("--contact", help="E-mail ou URL que vai no User-Agent das requisições do shell.")
def shell_cmd(contact: str | None) -> None:
    """Shell IPython com get/post/fetch do raspador, uncurl/curl2fetcher (curl do DevTools) e view(page).

    Requer raspador[shell].
    """
    from raspador import shell

    try:
        shell.start(contact=contact)
    except ModuleNotFoundError as e:
        if e.name != "IPython":
            raise
        click.echo(str(e), err=True)
        sys.exit(_ui.EXIT_USAGE)


@main.command(name="ui")
@click.option("--port", default=0, type=click.IntRange(0, 65535), help="Porta local (padrão: uma livre).")
@click.option("--contact", help="E-mail ou URL que vai no User-Agent de todas as requisições do painel.")
@click.option("--allow-private", is_flag=True, help="Permite URLs em localhost e rede privada (recusadas por padrão).")
@click.option("--allow-write", is_flag=True, help="Libera POST e PUT pelo painel (desligados por padrão).")
@click.option(
    "--crawl-dir",
    type=click.Path(file_okay=False),
    help="Diretório para os checkpoints e itens dos crawls (padrão: temporário, apagado ao encerrar).",
)
@click.option(
    "--proxy",
    envvar="RASPADOR_PROXY",
    help="Proxy fixo para todas as requisições do painel (leitura, screenshot e crawl): 'socks5h://host:porta' ou "
    "'http://host:porta'. Esconde o seu IP, não a identidade do raspador. Com credencial, prefira a variável "
    "RASPADOR_PROXY.",
)
@click.option(
    "--acervo",
    "acervo_arq",
    envvar="RASPADOR_ACERVO",
    type=click.Path(dir_okay=False),
    help="Arquivo DuckDB onde o botão Salvar no acervo grava (padrão: ~/.raspador/acervo.duckdb).",
)
@click.option("--no-browser", is_flag=True, help="Não abre o navegador; só mostra o endereço.")
def ui_cmd(
    port: int,
    contact: str | None,
    allow_private: bool,
    allow_write: bool,
    crawl_dir: str | None,
    proxy: str | None,
    acervo_arq: str | None,
    no_browser: bool,
) -> None:
    """Painel local no navegador: ler páginas, screenshot, crawl com checkpoint, histórico e política do spider.

    Escuta só em 127.0.0.1, com um token por execução no endereço. Ctrl-C encerra.
    """
    import webbrowser

    from raspador import webui

    logging.getLogger("scrapling").setLevel(logging.WARNING)
    if (proxy if proxy is not None else os.environ.get("RASPADOR_PROXY", "x")).strip() == "":
        # RASPADOR_PROXY="" sairia direto sem aviso para quem espera o proxy: falha fechada
        raise click.BadParameter("proxy vazio. Tire a variável RASPADOR_PROXY ou informe a URL.", param_hint="--proxy")
    if proxy:
        try:
            webui.checar_proxy(proxy)
        except ValueError as e:
            raise click.BadParameter(str(e), param_hint="--proxy") from None
    try:
        srv = webui.make_server(
            port=port,
            contact=contact,
            allow_private=allow_private,
            allow_write=allow_write,
            crawl_dir=crawl_dir,
            proxy=proxy,
            acervo=acervo_arq,
        )
    except OSError as e:
        click.echo(f"não foi possível abrir a porta {port} em 127.0.0.1 ({e.strerror or e}).", err=True)
        sys.exit(_ui.EXIT_NETWORK)
    url = webui.open_url(srv.painel)
    click.echo(f"Painel do raspador em {url}", err=True)
    click.echo("O endereço inclui um token: não compartilhe. Ctrl-C encerra.", err=True)
    if allow_private:
        click.echo("Aviso: --allow-private ligado; o painel aceita URLs em localhost e rede privada.", err=True)
    if allow_write:
        click.echo("Aviso: --allow-write ligado; o painel pode enviar POST e PUT a sites.", err=True)
    if srv.painel.proxy:
        click.echo(
            f"Saída pelo proxy {mask_proxy(srv.painel.proxy)}: o site vê o IP do proxy e o User-Agent do raspador.",
            err=True,
        )
    if not no_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.painel.encerrar()
        click.echo("\npainel encerrado.", err=True)
    finally:
        srv.server_close()


@main.command()
@click.option("--force", is_flag=True, help="Reinstala mesmo se já existir.")
def install(force: bool) -> None:
    """Instala o Chromium do Playwright (só necessário para o navegador, M3).

    Não roda `scrapling install`, que baixa as ferramentas de impressão digital do modo stealth.
    """
    args = [sys.executable, "-m", "playwright", "install", *(["--force"] if force else []), "chromium"]
    sys.exit(subprocess.run(args, check=False).returncode)
