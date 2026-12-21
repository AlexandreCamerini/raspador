"""Erro conhecido da biblioteca em código, mensagem e dica: a fonte única para CLI, MCP e painel.

Cada frente só decide a forma (código de saída, `ToolError`, JSON); o texto e a dica moram aqui, para uma
correção de mensagem valer nas três. Exceção que não está aqui é bug e sobe.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

from curl_cffi import CurlError
from curl_cffi.requests.exceptions import RequestException

from raspador import http
from raspador._redact import redact
from raspador._render import InvalidSelector
from raspador.browser import BrowserUnavailable
from raspador.policy import InvalidProxy, PolicyError
from raspador.robots import RobotsDenied, RobotsUnavailable

Canal = Literal["cli", "mcp", "ui"]
Tipo = Literal["uso", "politica", "rede", "bloqueio"]

STATUS_DE_BLOQUEIO = frozenset({401, 403, 407, 429})


@dataclass(frozen=True)
class Falha:
    code: str
    message: str
    hint: str | None
    tipo: Tipo
    detail: str | None = None  # causa técnica, só para modo verboso
    policy: PolicyError | None = None


def sem_codigo(e: BaseException) -> str:
    """Mensagem da exceção sem o prefixo `RSP-XXXX: `, que vai em `code`."""
    texto = str(e)
    return texto.split(": ", 1)[1] if texto.startswith("RSP-") and ": " in texto else texto


_PROXY = {
    "cli": "confira a rede e o proxy (--proxy / RASPADOR_PROXY); o site não negou nada.",
    "mcp": "confira a rede e o proxy do servidor MCP; o site não negou nada.",
    "ui": "confira a rede e o proxy; o site não negou nada.",
}
_LIBERAR_INTERNO = {
    "mcp": "endereço interno só com o servidor iniciado por `raspador mcp --allow-private`.",
    "ui": "endereço interno só com o painel iniciado por `raspador ui --allow-private`.",
}
_REDIRECT_INTERNO = (
    "redirect para endereço interno é sempre recusado, mesmo com a rede privada liberada; use a URL final."
)
_TIMEOUT = {
    "cli": "se o conteúdo vem por JavaScript, aumente --timeout ou confira o --wait-selector.",
    "mcp": "se o conteúdo vem por JavaScript, aumente o timeout ou confira o wait_selector.",
    "ui": "se o conteúdo vem por JavaScript, aumente o timeout.",
}


def descrever(e: BaseException, canal: Canal) -> Falha | None:
    """Erro conhecido em `Falha`; None para o que é bug (não mascarar).

    Mensagem e detalhe saem sem credencial: a URL da exceção pode trazer `usuário:senha@`, e MCP e painel não têm
    outra camada de redação (só a CLI tinha)."""
    f = _descrever(e, canal)
    if f is None:
        return None
    return replace(f, message=redact(f.message), detail=f.detail and redact(f.detail))


def _descrever(e: BaseException, canal: Canal) -> Falha | None:
    from raspador.busca import ErroBusca  # aqui dentro: busca importa este módulo

    if isinstance(e, ErroBusca):
        return Falha(e.code, sem_codigo(e), e.dica, e.tipo)
    if isinstance(e, PolicyError):
        return Falha(e.code, f"a opção {e.option} não é permitida.", e.alternative, "politica", policy=e)
    if isinstance(e, RobotsUnavailable):  # antes de RobotsDenied: é subclasse
        return Falha(e.code, sem_codigo(e), _PROXY[canal], "rede")
    if isinstance(e, RobotsDenied):
        dica = "o raspador sempre respeita o robots.txt; peça acesso ao dono do site."
        return Falha(e.code, sem_codigo(e), dica, "bloqueio")
    if isinstance(e, http.InternalAddressBlocked):  # antes de RedirectBlocked: é subclasse
        # URL inicial interna: só ocorre onde a checagem roda (MCP e painel sem --allow-private)
        return Falha(e.code, sem_codigo(e), _LIBERAR_INTERNO.get(canal, _REDIRECT_INTERNO), "rede")
    if isinstance(e, http.RedirectBlocked):
        return Falha(e.code, sem_codigo(e), _REDIRECT_INTERNO, "rede")
    if isinstance(e, http.InvalidURL | InvalidSelector | InvalidProxy):
        return Falha(e.code, sem_codigo(e), None, "uso")
    if isinstance(e, http.ResponseTooLarge):
        return Falha(e.code, sem_codigo(e), None, "rede")
    if isinstance(e, BrowserUnavailable):
        dica = "rode `raspador install` para baixar o Chromium."
        return Falha(e.code, "não foi possível abrir o Chromium.", dica, "rede", detail=repr(e.__cause__ or e))
    if _e_playwright(e):
        msg = f"o navegador não carregou a página ({type(e).__name__})."
        return Falha("RSP-B002", msg, _TIMEOUT[canal], "rede", detail=repr(e))
    if isinstance(e, CurlError | RequestException | OSError):
        msg = _frase_rede(e) or f"falha de rede ({type(e).__name__})."
        return Falha("RSP-N001", msg, "confira o endereço, a conexão e o proxy.", "rede", detail=repr(e))
    return None


# códigos do libcurl (curl_cffi): resolver nome, conectar, timeout, TLS
_CURL_FRASE = {6: "dns", 7: "recusou", 28: "demorou", 35: "tls", 60: "tls"}
_FRASES = {
    "dns": "não encontrei o endereço do site (DNS); confira se o nome está certo.",
    "recusou": "a conexão foi recusada (pelo site ou pelo proxy).",
    "caiu": "a conexão caiu no meio da resposta.",
    "demorou": "o site demorou demais para responder.",
    "tls": "a conexão segura (TLS) falhou.",
}


def _frase_rede(e: BaseException) -> str | None:
    """Frase humana para a falha de rede, olhando a exceção e a cadeia de causas; None se não houver."""
    import socket
    import ssl

    vistos: set[int] = set()
    atual: BaseException | None = e
    while atual is not None and id(atual) not in vistos:
        vistos.add(id(atual))
        chave = None
        if isinstance(atual, CurlError):
            chave = _CURL_FRASE.get(getattr(atual, "code", None) or 0)
        elif isinstance(atual, socket.gaierror):
            chave = "dns"
        elif isinstance(atual, ssl.SSLError):
            chave = "tls"
        elif isinstance(atual, ConnectionRefusedError):
            chave = "recusou"
        elif isinstance(atual, ConnectionResetError | ConnectionAbortedError):
            chave = "caiu"
        elif isinstance(atual, TimeoutError):
            chave = "demorou"
        if chave:
            return _FRASES[chave]
        atual = atual.__cause__ or atual.__context__
    return None


def falha_http(status: int, url: str) -> Falha:
    """Resposta HTTP de erro. O raspador não tenta de novo com outra identidade: 401/403/407/429 são bloqueio."""
    bloqueio = status in STATUS_DE_BLOQUEIO
    dica = "o raspador não tenta contornar bloqueios; peça acesso ou use a API oficial do site." if bloqueio else None
    msg = redact(f"o servidor respondeu HTTP {status} em {url}.")
    return Falha(f"RSP-H{status}", msg, dica, "bloqueio" if bloqueio else "rede")


def texto(f: Falha) -> str:
    """Uma linha `CÓDIGO: mensagem dica`, para quem só tem texto (MCP)."""
    if f.policy is not None:  # o PolicyError já redige o valor da opção (redact_option)
        return f"{f.policy}\n  não há contorno: esta opção não existe no raspador."
    return f"{f.code}: {f.message}" + (f" {f.hint[0].upper()}{f.hint[1:]}" if f.hint else "")


def _e_playwright(e: BaseException) -> bool:
    try:
        from playwright.sync_api import Error as PlaywrightError
    except ImportError:  # pragma: no cover - playwright vem com scrapling[fetchers]
        return False
    return isinstance(e, PlaywrightError)
