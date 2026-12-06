"""Shell interativo (`raspador shell`): IPython com os atalhos do raspador.

Equivalente ao `scrapling shell`, sem os fetchers de stealth do upstream:

- `get`, `post`, `put`, `delete`: os do raspador (robots.txt, User-Agent identificado, guarda de rede); `fetch` abre
  o Chromium do raspador. Cada chamada guarda a resposta em `page`.
- `uncurl(cmd)`: lê um comando curl copiado do DevTools e devolve o pedido já limpo. Headers que a política recusa
  (`sec-ch-ua*`, `sec-fetch-*`, User-Agent de navegador, Referer de outro site, encaminhamento de IP) saem e ficam
  listados em `dropped`: o comando do DevTools sempre os traz, e recusar o pedido inteiro tornaria o atalho inútil.
- `curl2fetcher(cmd)`: o mesmo pedido, executado pelo raspador, com aviso do que saiu.
- `view(page)`: grava o HTML num arquivo temporário privado e o abre no navegador do sistema com uma CSP que não
  deixa a página rodar script nem buscar nada na rede (abrir HTML de terceiros por `file://` não executa nada dele).
"""

from __future__ import annotations

import logging
import os
import tempfile
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from raspador import http
from raspador.policy import PolicyError, check_headers

log = logging.getLogger("raspador")

__all__ = ["CurlRequest", "build_namespace", "curl2fetcher", "start", "uncurl", "view"]

METHODS = ("get", "post", "put", "delete")
# o HTML de terceiros abre como documento local: sem script, sem rede, sem formulário que envie
VIEW_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; form-action 'none'; "
    "base-uri 'none'; frame-src 'none'"
)


@dataclass(frozen=True)
class CurlRequest:
    method: str
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)
    cookies: dict[str, str] = field(default_factory=dict)
    data: Any = None
    json: Any = None
    proxy: str | None = None
    dropped: tuple[str, ...] = ()

    def kwargs(self) -> dict[str, Any]:
        kw: dict[str, Any] = {"headers": self.headers}
        if self.params:
            kw["params"] = self.params
        if self.cookies:
            kw["cookies"] = self.cookies
        if self.proxy:
            kw["proxy"] = self.proxy
        if self.method in ("post", "put", "delete"):
            if self.json is not None:
                kw["json"] = self.json
            elif self.data is not None:
                kw["data"] = self.data
        return kw


def _clean_headers(headers: dict[str, str], url: str) -> tuple[dict[str, str], tuple[str, ...]]:
    kept: dict[str, str] = {}
    dropped: list[str] = []
    for name, value in headers.items():
        try:
            check_headers({name: value}, url=url)
        except PolicyError:
            dropped.append(name)
        else:
            kept[name] = value
    return kept, tuple(dropped)


def uncurl(command: str) -> CurlRequest:
    """Comando curl (como o "Copy as cURL" do DevTools) → pedido limpo pela política do raspador."""
    if not isinstance(command, str) or not command.strip():
        raise ValueError("uncurl espera o comando curl como texto")
    from scrapling.core.shell import CurlParser

    try:
        parsed = CurlParser().parse(command)
    except ValueError as e:  # argparse do upstream: flag desconhecida, URL ausente
        raise ValueError(f"comando curl ilegível: {e}") from e
    if parsed is None:
        raise ValueError("comando curl ilegível")
    method = (parsed.method or "get").strip().lower()
    if method not in METHODS:
        raise ValueError(f"método {method.upper()} não suportado; use {', '.join(m.upper() for m in METHODS)}")
    http.check_url(parsed.url)
    headers, dropped = _clean_headers(dict(parsed.headers or {}), parsed.url)
    proxy = parsed.proxy.get("https") or parsed.proxy.get("http") if isinstance(parsed.proxy, dict) else parsed.proxy
    return CurlRequest(
        method=method,
        url=parsed.url,
        headers=headers,
        params=dict(parsed.params or {}),
        cookies=dict(parsed.cookies or {}),
        data=parsed.data,
        json=parsed.json_data,
        proxy=proxy,
        dropped=dropped,
    )


def curl2fetcher(command: str | CurlRequest, contact: str | None = None) -> Any:
    """Executa o comando curl pelo raspador (robots.txt, User-Agent identificado, guarda de rede)."""
    req = uncurl(command) if isinstance(command, str) else command
    if req.dropped:
        log.warning("headers removidos pela política do raspador: %s", ", ".join(req.dropped))
    return getattr(http, req.method)(req.url, contact=contact, **req.kwargs())


# a CSP cobre script, subrecurso e formulário, mas não navegação de topo nem dicas de DNS: isso sai do HTML
_LINK_DE_REDE = frozenset({"dns-prefetch", "preconnect", "prefetch", "prerender", "modulepreload", "preload"})


def _sem_rede(html: str) -> str:
    """Tira o que faz o navegador sair para a rede sem passar pela CSP: `meta http-equiv` (refresh, outra CSP),
    `link` de prefetch/preconnect e `base`."""
    from lxml import html as lxml_html

    doc = lxml_html.document_fromstring(html or "<html></html>")
    for el in doc.xpath("//meta[@http-equiv] | //base | //link[@rel]"):
        if el.tag == "link" and not _LINK_DE_REDE & set((el.get("rel") or "").lower().split()):
            continue
        el.drop_tree()
    out = lxml_html.tostring(doc, encoding="unicode")
    return out if isinstance(out, str) else bytes(out).decode("utf-8")  # str com encoding="unicode"; stubs dizem mais


def view(page: Any, opener: Callable[[str], Any] = webbrowser.open) -> Path:
    """Abre o HTML da página no navegador do sistema, sem script e sem rede. Devolve o caminho do arquivo."""
    html = getattr(page, "html_content", None)
    if not isinstance(html, str):
        raise TypeError("view espera uma resposta do raspador (com html_content)")
    fd, name = tempfile.mkstemp(prefix="raspador_view_", suffix=".html")  # 0600: só o dono lê
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(
            f'<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="{VIEW_CSP}">'
            f'<meta http-equiv="x-dns-prefetch-control" content="off">\n{_sem_rede(html)}'
        )
    path = Path(name)
    opener(path.as_uri())
    return path


def _browser_fetch(contact: str | None) -> Callable[..., Any]:
    def fetch(url: str, **kwargs: Any) -> Any:
        from raspador.browser import BrowserSession

        with BrowserSession(contact) as b:
            return b.fetch(url, **kwargs)

    fetch.__doc__ = "Página montada por JavaScript, pelo Chromium do raspador (precisa de `raspador install`)."
    return fetch


def build_namespace(contact: str | None = None) -> dict[str, Any]:
    """Nomes do shell. Toda chamada de rede guarda a resposta em `page`."""
    import raspador

    ns: dict[str, Any] = {"page": None, "raspador": raspador, "Selector": raspador.Selector}

    def keep(fn: Callable[..., Any]) -> Callable[..., Any]:
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            ns["page"] = fn(*args, **kwargs)
            return ns["page"]

        wrapper.__name__ = getattr(fn, "__name__", "fetch")
        wrapper.__doc__ = fn.__doc__
        return wrapper

    for method in METHODS:
        fn = getattr(http, method)
        ns[method] = keep(lambda url, _fn=fn, **kw: _fn(url, **{"contact": contact, **kw}))
        ns[method].__name__ = method
    ns["fetch"] = keep(_browser_fetch(contact))
    ns["uncurl"] = uncurl
    ns["curl2fetcher"] = keep(lambda command: curl2fetcher(command, contact=contact))
    ns["view"] = lambda page=None: view(page if page is not None else ns["page"])
    return ns


BANNER = """raspador shell: get/post/put/delete(url), fetch(url) com Chromium, uncurl(cmd), curl2fetcher(cmd),
view(page). A última resposta fica em `page`. robots.txt e a política valem aqui como em qualquer lugar."""


def start(contact: str | None = None) -> None:
    """Abre o IPython com o namespace do raspador."""
    try:
        from IPython.terminal.embed import InteractiveShellEmbed  # pyright: ignore[reportMissingImports]
    except ImportError as e:
        raise ModuleNotFoundError(
            'o shell precisa do IPython: pip install "raspador-compliant[shell]"', name="IPython"
        ) from e
    InteractiveShellEmbed(banner1=BANNER, user_ns=build_namespace(contact), exit_msg="")()
