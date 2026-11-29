"""CLI `raspador`. Extração sem código, com a mesma política da API Python."""

from __future__ import annotations

import json as jsonlib
import logging
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import click
from curl_cffi import CurlError
from curl_cffi.requests.exceptions import RequestException
from playwright.sync_api import Error as PlaywrightError  # sempre presente via scrapling[fetchers]

from raspador import _ui, http
from raspador._redact import redact
from raspador._render import Format, InvalidSelector, check_selector, format_for_path, render
from raspador.browser import BrowserUnavailable
from raspador.policy import InvalidProxy, PolicyError
from raspador.robots import RobotsDenied, RobotsUnavailable

_BLOCK_STATUS = {401, 403, 407, 429}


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
    try:
        http.check_url(url)
        check_selector(css_selector)
    except (http.InvalidURL, InvalidSelector) as e:
        ctx.fail(_ui.EXIT_USAGE, e.code, str(e).split(": ", 1)[1], url=url)
        return
    started = time.monotonic()
    try:
        page = do_fetch()
    except InvalidProxy as e:
        ctx.fail(_ui.EXIT_USAGE, e.code, str(e).split(": ", 1)[1], url=url)
        return
    except PolicyError as e:
        ctx.fail(_ui.EXIT_POLICY, e.code, str(e), url=url, policy_err=e)
        return
    except RobotsUnavailable as e:
        ctx.fail(
            _ui.EXIT_NETWORK,
            e.code,
            str(e).split(": ", 1)[1],
            url=url,
            hint="confira a rede e o proxy (--proxy / RASPADOR_PROXY); o site não negou nada.",
        )
        return
    except RobotsDenied as e:
        ctx.fail(
            _ui.EXIT_BLOCKED,
            e.code,
            f"o robots.txt não permite {url} para o raspador.",
            url=url,
            hint="o raspador sempre respeita o robots.txt; peça acesso ao dono do site.",
        )
        return
    except (http.RedirectBlocked, http.ResponseTooLarge) as e:
        ctx.fail(_ui.EXIT_NETWORK, e.code, str(e).split(": ", 1)[1], url=url)
        return
    except BrowserUnavailable as e:
        ctx.fail(
            _ui.EXIT_NETWORK,
            e.code,
            "não foi possível abrir o Chromium.",
            url=url,
            hint="rode raspador install para baixar o Chromium.",
            detail=repr(e.__cause__),
        )
        return
    except PlaywrightError as e:
        ctx.fail(
            _ui.EXIT_NETWORK,
            "RSP-B002",
            "o navegador não conseguiu carregar a página (tempo esgotado ou erro de rede).",
            url=url,
            hint="se o conteúdo vem por JavaScript, aumente --timeout ou confira o --wait-selector.",
            detail=repr(e),
        )
        return
    except (CurlError, RequestException, OSError) as e:  # rede; bug do raspador cai fora e sai com 1
        ctx.fail(
            _ui.EXIT_NETWORK,
            "RSP-N001",
            "falha de rede ao acessar o endereço.",
            url=url,
            hint="confira o endereço e a conexão; use -v para ver a causa.",
            detail=repr(e),
        )
        return
    elapsed = time.monotonic() - started
    if page.status >= 400:
        blocked = page.status in _BLOCK_STATUS
        hint = (
            "o raspador não tenta contornar bloqueios. Peça acesso ou use a API oficial do site." if blocked else None
        )
        ctx.fail(
            _ui.EXIT_BLOCKED if blocked else _ui.EXIT_NETWORK,
            f"RSP-H{page.status}",
            f"o servidor respondeu HTTP {page.status} em {url}.",
            url=url,
            status=page.status,
            hint=hint,
        )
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
def mcp_cmd(contact: str | None, allow_private: bool, allow_write: bool) -> None:
    """Servidor MCP do raspador em stdio, para Claude Code, Claude Desktop e outros clientes MCP.

    Ferramentas sem evasão: requisições HTTP, navegador, histórico de rede e sessões.
    Requer raspador[mcp].
    """
    from raspador.mcp_server import build_server

    logging.getLogger("scrapling").setLevel(logging.WARNING)
    build_server(contact=contact, allow_private=allow_private, allow_write=allow_write).run("stdio")


@main.command(name="ui")
@click.option("--port", default=0, type=click.IntRange(0, 65535), help="Porta local (padrão: uma livre).")
@click.option("--contact", help="E-mail ou URL que vai no User-Agent de todas as requisições do painel.")
@click.option("--allow-private", is_flag=True, help="Permite URLs em localhost e rede privada (recusadas por padrão).")
@click.option("--no-browser", is_flag=True, help="Não abre o navegador; só mostra o endereço.")
def ui_cmd(port: int, contact: str | None, allow_private: bool, no_browser: bool) -> None:
    """Painel local no navegador para ler páginas e testar a configuração de um spider.

    Escuta só em 127.0.0.1, com um token por execução no endereço. Ctrl-C encerra.
    """
    import webbrowser

    from raspador import webui

    logging.getLogger("scrapling").setLevel(logging.WARNING)
    try:
        srv = webui.make_server(port=port, contact=contact, allow_private=allow_private)
    except OSError as e:
        click.echo(f"não foi possível abrir a porta {port} em 127.0.0.1 ({e.strerror or e}).", err=True)
        sys.exit(_ui.EXIT_NETWORK)
    url = webui.open_url(srv.painel)
    click.echo(f"Painel do raspador em {url}", err=True)
    click.echo("O endereço inclui um token: não compartilhe. Ctrl-C encerra.", err=True)
    if allow_private:
        click.echo("Aviso: --allow-private ligado; o painel aceita URLs em localhost e rede privada.", err=True)
    if not no_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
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
