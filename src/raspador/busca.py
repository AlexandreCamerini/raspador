"""Pesquisa por tema: uma API de busca descobre as URLs; o raspador lê cada uma com a política de sempre.

Duas etapas separadas de propósito:

1. `buscar`: uma consulta a uma API oficial de busca, não raspagem de buscador. Dois provedores:
   - `brave`: Brave Search API, com chave. A chave vem só do ambiente (`RASPADOR_SEARCH_KEY`): nunca de argumento
     de linha de comando (histórico do shell, `ps`), nunca de campo do painel ou do modelo.
   - `you`: o servidor MCP gratuito da You.com (`https://api.you.com/mcp/free`), sem conta, chave nem cartão. A cota
     grátis é pequena e sem garantia (pode esgotar em poucas consultas por dia); precisa do extra `[mcp]`.
   A escolha vem do argumento, depois de `RASPADOR_SEARCH_PROVIDER`; sem nenhum dos dois, `brave` se houver chave,
   senão `you`. Essas chamadas não passam pelo robots.txt (são APIs feitas para uso programático); em troca o host
   é fixo, não há redirect para outro host, saem com o User-Agent do raspador, sem proxy do ambiente e com o mesmo
   proxy fixo das leituras.
2. `ler`: cada resultado é lido por `http.get` (ou pelo navegador), com robots.txt, guarda de endereço interno,
   limite de tamanho e o sanitizador do MCP. Um site que nega ou bloqueia fica de fora; não há contorno.

Limites contra varredura em massa: no máximo `LIMITE[1]` resultados por consulta, `MAX_PAGINAS_API` chamadas
à API, um teto opcional de páginas por domínio e um intervalo entre leituras.
"""

from __future__ import annotations

import asyncio
import html
import importlib.util
import json
import os
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

from raspador import erros, http
from raspador._redact import redact
from raspador._render import render, strip_invisible
from raspador.policy import check_proxy, default_user_agent

CHAVE_ENV = "RASPADOR_SEARCH_KEY"
PROVEDOR_ENV = "RASPADOR_SEARCH_PROVIDER"
ENDPOINT = "https://api.search.brave.com/res/v1/web/search"
PROVEDOR = "Brave Search API"
ENDPOINT_YOU = "https://api.you.com/mcp/free"
PROVEDOR_YOU = "You.com (MCP gratuito)"
FERRAMENTA_YOU = "you-search"
NOMES = {"brave": PROVEDOR, "you": PROVEDOR_YOU}
ENDPOINTS = {"brave": ENDPOINT, "you": ENDPOINT_YOU}
MAX_COUNT_YOU = 100  # `count` máximo do you-search
RECENCIA_YOU = {"dia": "day", "semana": "week", "mes": "month", "ano": "year"}

LIMITE = (1, 50)  # resultados por consulta
POR_CHAMADA = 20  # máximo de `count` aceito pela API
MAX_PAGINAS_API = 10  # `offset` da API vai de 0 a 9
MAX_CONSULTA = 400  # caracteres; a API recusa acima disso
MAX_PALAVRAS = 50
INTERVALO_API = 1.1  # segundos entre chamadas: o plano gratuito aceita 1 por segundo
RECENCIA = {"dia": "pd", "semana": "pw", "mes": "pm", "ano": "py"}
SAFESEARCH = ("off", "moderate", "strict")

Recencia = Literal["dia", "semana", "mes", "ano"]
Provedor = Literal["brave", "you"]
Tipo = Literal["uso", "bloqueio", "rede"]

_PAIS = re.compile(r"^(?:[A-Za-z]{2}|ALL|all)$")
_IDIOMA = re.compile(r"^[a-z]{2,3}(?:-[a-z]{2,4})?$")
_TAG = re.compile(r"<[^>]{0,200}>")


class ErroBusca(Exception):
    """Falha da etapa de busca, com código, dica e tipo (para o código de saída da CLI)."""

    def __init__(self, code: str, mensagem: str, dica: str | None, tipo: Tipo) -> None:
        self.code, self.dica = code, dica
        self.tipo: Tipo = tipo
        super().__init__(f"{code}: {mensagem}")


def obter_chave(chave: str | None = None) -> str:
    valor = (chave if chave is not None else os.environ.get(CHAVE_ENV, "")).strip()
    if not valor:
        raise ErroBusca(
            "RSP-S001",
            f"a pesquisa por tema precisa de uma chave da {PROVEDOR}, e a variável {CHAVE_ENV} está vazia.",
            f"crie a chave em https://api-dashboard.search.brave.com e exporte {CHAVE_ENV} no ambiente de quem "
            "roda o raspador (CLI, `raspador ui` ou `raspador mcp`).",
            "uso",
        )
    if any(c.isspace() or not c.isprintable() for c in valor):
        raise ErroBusca("RSP-S001", f"a chave em {CHAVE_ENV} tem espaço ou caractere de controle.", None, "uso")
    return valor


def origem_provedor(provedor: Any = None) -> Literal["argumento", "variavel", "padrao"]:
    if provedor is not None:
        return "argumento"
    return "variavel" if os.environ.get(PROVEDOR_ENV, "").strip() else "padrao"


def escolher_provedor(provedor: Any = None, chave: str | None = None) -> Provedor:
    """Argumento, depois `RASPADOR_SEARCH_PROVIDER`; sem nenhum, `brave` se houver chave (passada ou no ambiente),
    senão `you` (grátis)."""
    if isinstance(provedor, str):
        provedor = provedor.strip().lower()
    valor = provedor if provedor is not None else (os.environ.get(PROVEDOR_ENV, "").strip().lower() or None)
    if valor is None:
        return "brave" if (chave or "").strip() or os.environ.get(CHAVE_ENV, "").strip() else "you"
    if valor == "brave":
        return "brave"
    if valor == "you":
        return "you"
    origem = "o provedor" if provedor is not None else f"a variável {PROVEDOR_ENV}"
    raise _invalida(f"{origem} precisa ser um de: {', '.join(NOMES)}.")


def _checar_cliente_you() -> None:
    """O cliente MCP vem do extra `[mcp]`; sem ele a falha seria um ImportError disfarçado de erro de rede."""
    if importlib.util.find_spec("mcp") is None or importlib.util.find_spec("httpx2") is None:
        raise ErroBusca(
            "RSP-S001",
            f"a pesquisa pela {PROVEDOR_YOU} precisa do cliente MCP, que não está instalado.",
            f'instale com `pip install "raspador-compliant[mcp]"`, ou use a Brave ({CHAVE_ENV}).',
            "uso",
        )


def _checar_proxy_you(proxy: str | None) -> None:
    """Mesma validação das leituras; SOCKS no cliente HTTP do MCP só socks5/socks5h e com `socksio` instalado."""
    check_proxy(proxy)  # InvalidProxy vira RSP-U003 com a senha mascarada, como no resto do raspador
    if not proxy:
        return
    esquema = urlsplit(proxy).scheme.lower()
    if esquema in ("socks4", "socks4a"):
        raise ErroBusca(
            "RSP-S002",
            f"a pesquisa pela {PROVEDOR_YOU} não aceita proxy {esquema}.",
            "use um proxy http(s), socks5 ou socks5h, ou a Brave.",
            "uso",
        )
    if esquema.startswith("socks") and importlib.util.find_spec("socksio") is None:
        raise ErroBusca(
            "RSP-S002",
            f"a pesquisa pela {PROVEDOR_YOU} por proxy SOCKS precisa do pacote socksio, que não está instalado.",
            "instale com `pip install socksio`, ou use um proxy http(s).",
            "uso",
        )


def preparar(provedor: Any = None, proxy: str | None = None) -> Provedor:
    """Escolhe o provedor e confere o que ele exige antes de qualquer chamada: a chave na Brave; o cliente MCP e um
    proxy que ele aceite na You.com."""
    escolhido = escolher_provedor(provedor)
    if escolhido == "brave":
        obter_chave()
    else:
        _checar_cliente_you()
        _checar_proxy_you(proxy)
    return escolhido


def _invalida(mensagem: str) -> ErroBusca:
    return ErroBusca("RSP-S002", mensagem, None, "uso")


def checar_consulta(consulta: Any) -> str:
    if not isinstance(consulta, str) or not consulta.strip():
        raise _invalida("a consulta está vazia.")
    texto = " ".join(consulta.split())
    if len(texto) > MAX_CONSULTA:
        raise _invalida(f"a consulta tem {len(texto)} caracteres; o limite da API é {MAX_CONSULTA}.")
    if len(texto.split(" ")) > MAX_PALAVRAS:
        raise _invalida(f"a consulta passa de {MAX_PALAVRAS} palavras, o limite da API.")
    return texto


def checar_parametros(
    limite: Any = 10,
    pais: Any = None,
    idioma: Any = None,
    recencia: Any = None,
    safesearch: Any = "moderate",
    max_por_dominio: Any = None,
) -> dict[str, Any]:
    """Valida o que vem da CLI, do painel ou do modelo. Devolve os parâmetros normalizados."""
    if isinstance(limite, bool) or not isinstance(limite, int) or not LIMITE[0] <= limite <= LIMITE[1]:
        raise _invalida(f"o limite precisa ser um inteiro de {LIMITE[0]} a {LIMITE[1]}.")
    if pais is not None and (not isinstance(pais, str) or not _PAIS.match(pais)):
        raise _invalida("o país precisa ser um código de duas letras (ex.: BR) ou ALL.")
    if idioma is not None and (not isinstance(idioma, str) or not _IDIOMA.match(idioma.lower())):
        raise _invalida("o idioma precisa ser um código como pt-br, pt-pt ou en.")
    if recencia is not None and recencia not in RECENCIA:
        raise _invalida(f"a recência precisa ser uma de: {', '.join(RECENCIA)}.")
    if safesearch not in SAFESEARCH:
        raise _invalida(f"o safesearch precisa ser um de: {', '.join(SAFESEARCH)}.")
    if max_por_dominio is not None and (
        isinstance(max_por_dominio, bool) or not isinstance(max_por_dominio, int) or max_por_dominio < 1
    ):
        raise _invalida("o máximo por domínio precisa ser um inteiro a partir de 1.")
    return {
        "limite": limite,
        "pais": pais.upper() if pais else None,
        "idioma": idioma.lower() if idioma else None,
        "recencia": recencia,
        "safesearch": safesearch,
        "max_por_dominio": max_por_dominio,
    }


@dataclass(frozen=True)
class Resultado:
    posicao: int
    url: str
    titulo: str
    descricao: str
    idade: str | None = None


@dataclass
class Pesquisa:
    consulta: str
    resultados: list[Resultado]
    chamadas_api: int
    provedor: str = PROVEDOR
    id_provedor: Provedor = "brave"
    parametros: dict[str, Any] = field(default_factory=dict)


def _limpo(valor: Any, limite: int = 1000) -> str:
    """Título e descrição da API vêm com <strong> e entidades; viram texto puro, sem caractere invisível."""
    if not isinstance(valor, str):
        return ""
    texto = strip_invisible(html.unescape(_TAG.sub("", valor)))
    return " ".join(texto.split())[:limite]


def _chave_url(url: str) -> str:
    """Mesma página com outro fragmento ou barra final conta uma vez só."""
    p = urlsplit(url)
    caminho = p.path.rstrip("/") or "/"
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), caminho, p.query, ""))


def dominio(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _espera(reset: str | None, restante: str | None) -> str | None:
    """`X-RateLimit-Reset: 1, 1419704` e `X-RateLimit-Remaining: 1, 0`: uma janela por segundo e outra por mês. O
    tempo que vale é o da janela esgotada (restante 0). Sem saber qual, melhor nenhum tempo que um errado."""
    resets = [x.strip() for x in (reset or "").split(",")]
    restantes = [x.strip() for x in (restante or "").split(",")]
    if not resets or len(resets) != len(restantes):
        return None
    esgotadas = [r for r, q in zip(resets, restantes, strict=True) if q == "0" and r.isdigit()]
    return max(esgotadas, key=int) if esgotadas else None


def _erro_http(status: int, corpo: bytes, chave: str, reset: str | None, restante: str | None = None) -> ErroBusca:
    if status in (401, 403):
        return ErroBusca(
            "RSP-S003",
            f"a {PROVEDOR} recusou a chave (HTTP {status}).",
            f"confira a chave em {CHAVE_ENV} e o plano em https://api-dashboard.search.brave.com.",
            "bloqueio",
        )
    if status == 429:
        segundos = _espera(reset, restante)
        espera = f" A cota volta em {segundos} s." if segundos else ""
        return ErroBusca(
            "RSP-S004",
            f"a {PROVEDOR} respondeu HTTP 429: limite de consultas do plano atingido.{espera}",
            "aguarde e tente depois; o raspador não repete a consulta sozinho nem troca de chave.",
            "bloqueio",
        )
    detalhe = ""
    try:
        dados = json.loads(corpo)
        erro = dados.get("error") if isinstance(dados, dict) else None
        if isinstance(erro, dict) and isinstance(erro.get("detail"), str):
            detalhe = " " + _limpo(erro["detail"], 200)
    except (ValueError, UnicodeDecodeError):
        pass
    detalhe = redact(detalhe.replace(chave, "***"))
    return ErroBusca("RSP-S005", f"a {PROVEDOR} respondeu HTTP {status}.{detalhe}", None, "rede")


def _sessao(chave: str, contact: str | None, proxy: str | None, timeout: int) -> Any:
    kwargs: dict[str, Any] = {
        "timeout": timeout,
        "retries": 1,  # cada tentativa gasta cota: falha de rede não vira três consultas cobradas
        "headers": {"Accept": "application/json", "X-Subscription-Token": chave},
    }
    if proxy:
        kwargs["proxy"] = proxy
    config = http._session_config(contact, kwargs)
    config["follow_redirects"] = False  # host fixo: um redirect da API não leva a chave a outro lugar
    return http._PinnedFetcherSession(**config)


class _Coletor:
    """Filtra os itens da API: URL http/https válida, sem repetir página, com teto por domínio e por consulta."""

    def __init__(self, limite: int, max_por_dominio: int | None) -> None:
        self.limite, self.max_por_dominio = limite, max_por_dominio
        self.resultados: list[Resultado] = []
        self._vistos: set[str] = set()
        self._por_dominio: dict[str, int] = {}

    @property
    def cheio(self) -> bool:
        return len(self.resultados) >= self.limite

    def adicionar(self, url: Any, titulo: Any, descricao: Any, idade: Any) -> None:
        if self.cheio or not isinstance(url, str):
            return
        url = url.strip()
        try:
            http.check_url(url)
        except http.InvalidURL:
            return
        k = _chave_url(url)
        if k in self._vistos:
            return
        d = dominio(url)
        if self.max_por_dominio and self._por_dominio.get(d, 0) >= self.max_por_dominio:
            return
        self._vistos.add(k)
        self._por_dominio[d] = self._por_dominio.get(d, 0) + 1
        self.resultados.append(
            Resultado(
                posicao=len(self.resultados) + 1,
                url=url,
                titulo=_limpo(titulo, 300) or url,
                descricao=_limpo(descricao),
                idade=_limpo(idade, 60) or None if isinstance(idade, str) else None,
            )
        )


def buscar(
    consulta: str,
    *,
    limite: int = 10,
    pais: str | None = None,
    idioma: str | None = None,
    recencia: Recencia | None = None,
    safesearch: str = "moderate",
    max_por_dominio: int | None = None,
    chave: str | None = None,
    contact: str | None = None,
    proxy: str | None = None,
    timeout: int = 30,
    max_chamadas: int = MAX_PAGINAS_API,
    dormir: Callable[[float], None] | None = None,
    provedor: Provedor | None = None,
) -> Pesquisa:
    """Consulta o provedor de busca e devolve até `limite` resultados únicos (URL http/https, sem repetir página)."""
    texto = checar_consulta(consulta)
    p = checar_parametros(limite, pais, idioma, recencia, safesearch, max_por_dominio)
    escolhido = escolher_provedor(provedor, chave)
    coletor = _Coletor(p["limite"], p["max_por_dominio"])
    if escolhido == "you":
        chamadas = _buscar_you(texto, p, coletor, contact=contact, proxy=proxy, timeout=timeout)
    else:
        chamadas = _buscar_brave(
            texto,
            p,
            coletor,
            chave=chave,
            contact=contact,
            proxy=proxy,
            timeout=timeout,
            max_chamadas=max_chamadas,
            dormir=dormir or time.sleep,
        )
    return Pesquisa(
        texto,
        coletor.resultados,
        chamadas,
        provedor=NOMES[escolhido],
        id_provedor=escolhido,
        parametros={k: v for k, v in p.items() if v is not None},
    )


def _buscar_brave(
    texto: str,
    p: dict[str, Any],
    coletor: _Coletor,
    *,
    chave: str | None,
    contact: str | None,
    proxy: str | None,
    timeout: int,
    max_chamadas: int,
    dormir: Callable[[float], None],
) -> int:
    segredo = obter_chave(chave)
    chamadas = 0
    # fixo na execução inteira: a API conta o `offset` em páginas de `count`
    por_chamada = POR_CHAMADA if p["max_por_dominio"] else min(POR_CHAMADA, p["limite"])
    with _sessao(segredo, contact, proxy, timeout) as s:
        for pagina in range(max(1, min(max_chamadas, MAX_PAGINAS_API))):
            if coletor.cheio:
                break
            if pagina:
                dormir(INTERVALO_API)
            params: dict[str, Any] = {
                "q": texto,
                "count": por_chamada,
                "offset": pagina,
                "safesearch": p["safesearch"],
                "result_filter": "web",
                "text_decorations": "false",
            }
            if p["pais"]:
                params["country"] = p["pais"]
            if p["idioma"]:
                params["search_lang"] = p["idioma"]
            if p["recencia"]:
                params["freshness"] = RECENCIA[p["recencia"]]
            resposta = s.get(ENDPOINT, params=params)
            chamadas += 1
            status = int(getattr(resposta, "status", 0) or 0)
            if status != 200:
                headers = getattr(resposta, "headers", None) or {}
                h = {str(k).lower(): str(v) for k, v in headers.items()}
                corpo = bytes(resposta.body or b"")
                raise _erro_http(status, corpo, segredo, h.get("x-ratelimit-reset"), h.get("x-ratelimit-remaining"))
            try:
                dados = json.loads(resposta.body)
            except (ValueError, UnicodeDecodeError) as e:
                raise ErroBusca("RSP-S005", f"a {PROVEDOR} devolveu algo que não é JSON.", None, "rede") from e
            web = dados.get("web") if isinstance(dados, dict) else None
            itens = web.get("results") if isinstance(web, dict) else None
            if not isinstance(itens, list) or not itens:
                break
            for item in itens:
                if isinstance(item, dict):
                    coletor.adicionar(item.get("url"), item.get("title"), item.get("description"), item.get("age"))
            consulta_info = dados.get("query") if isinstance(dados, dict) else None
            mais = consulta_info.get("more_results_available") if isinstance(consulta_info, dict) else None
            # `count` é um máximo: a API pode mandar menos e ainda ter próxima página. O sinal é o campo; sem ele,
            # página incompleta encerra (cada chamada gasta cota)
            if mais is False or (mais is None and len(itens) < por_chamada):
                break
    return chamadas


# --- You.com: servidor MCP gratuito -----------------------------------------------------------------------------


def _consulta_you(texto: str, p: dict[str, Any]) -> str:
    """O you-search mapeia `loc:` e `lang:` escritos na própria consulta; o limite de 400 vale depois disso."""
    partes = [texto]
    if p["pais"] and p["pais"] != "ALL":
        partes.append(f"loc:{p['pais']}")
    if p["idioma"]:
        partes.append(f"lang:{p['idioma'].split('-')[0]}")
    consulta = " ".join(partes)
    if len(consulta) > MAX_CONSULTA:
        raise _invalida(f"com país e idioma a consulta passa de {MAX_CONSULTA} caracteres, o limite da API.")
    return consulta


def _causas(e: BaseException) -> Iterator[BaseException]:
    """Percorre grupos de exceção (anyio) e a cadeia de causas, sem repetir."""
    pilha, vistas = [e], set()
    while pilha:
        atual = pilha.pop()
        if id(atual) in vistas:
            continue
        vistas.add(id(atual))
        yield atual
        if isinstance(atual, BaseExceptionGroup):
            pilha.extend(atual.exceptions)
        for prox in (atual.__cause__, atual.__context__):
            if prox is not None:
                pilha.append(prox)


def _mensagem_erro(e: BaseException) -> str:
    """Texto de um erro JSON-RPC (MCPError.error.message) ou da própria exceção, para achar recusa por limite."""
    erro = getattr(e, "error", None)
    mensagem = getattr(erro, "message", None)
    return mensagem if isinstance(mensagem, str) else str(e)


def _eh_timeout(e: BaseException) -> bool:
    # httpx2.TimeoutException não herda de TimeoutError
    return isinstance(e, TimeoutError) or any(k.__name__ == "TimeoutException" for k in type(e).__mro__)


def _status_http(e: BaseException) -> int | None:
    for c in _causas(e):
        resposta = getattr(c, "response", None)
        status = getattr(resposta, "status_code", None)
        if isinstance(status, int):
            return status
    return None


# "Rate limited by You.com API", "Free tier limit exceeded. Please upgrade", HTTP 429, quota
_LIMITE_YOU = re.compile(r"rate.?limit|limit exceeded|quota|too many requests|\b429\b", re.IGNORECASE)


def _limite_you() -> ErroBusca:
    return ErroBusca(
        "RSP-S004",
        f"a {PROVEDOR_YOU} recusou por limite de uso do plano grátis (a cota é pequena e sem garantia).",
        "aguarde e tente depois; o raspador não repete a consulta sozinho. Para volume maior, use a Brave "
        f"({PROVEDOR_ENV}=brave e {CHAVE_ENV}).",
        "bloqueio",
    )


def _config_http(contact: str | None, proxy: str | None, timeout: int) -> dict[str, Any]:
    """Cliente HTTP do MCP da You.com: UA do raspador, sem proxy do ambiente, sem redirect para outro host."""
    import httpx2

    config: dict[str, Any] = {
        "headers": {"User-Agent": default_user_agent(contact)},
        "timeout": httpx2.Timeout(timeout),
        "trust_env": False,  # nada de HTTPS_PROXY/NO_PROXY do ambiente: o egress é o mesmo das leituras
        "follow_redirects": False,
    }
    if proxy:
        config["proxy"] = proxy
    return config


async def _chamar_you_async(
    argumentos: dict[str, Any], contact: str | None, proxy: str | None, timeout: int, status: list[int] | None = None
) -> Any:
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    async def anotar(resposta: Any) -> None:
        # o cliente MCP transforma HTTP de erro em erro JSON-RPC genérico; o status real fica anotado aqui
        if status is not None and resposta.status_code >= 300:  # redirect para outro host não é seguido
            status.append(resposta.status_code)

    config = _config_http(contact, proxy, timeout)
    config["event_hooks"] = {"response": [anotar]}
    async with httpx2.AsyncClient(**config) as cliente:
        transporte = streamable_http_client(ENDPOINT_YOU, http_client=cliente)
        async with Client(transporte, read_timeout_seconds=timeout) as c:
            return await c.call_tool(FERRAMENTA_YOU, argumentos)


def _chamar_you(argumentos: dict[str, Any], *, contact: str | None, proxy: str | None, timeout: int) -> dict[str, Any]:
    """Uma chamada `tools/call` ao you-search. Devolve o JSON da resposta; falha vira `ErroBusca`."""
    vistos: list[int] = []
    try:
        r = asyncio.run(asyncio.wait_for(_chamar_you_async(argumentos, contact, proxy, timeout, vistos), timeout + 10))
    except Exception as e:
        status = vistos[-1] if vistos else _status_http(e)
        mensagens = " ".join(_mensagem_erro(c) for c in _causas(e))
        if status == 429 or _LIMITE_YOU.search(mensagens):
            raise _limite_you() from e
        tipo = type(e).__name__
        if status is not None:
            raise ErroBusca("RSP-S005", f"a {PROVEDOR_YOU} respondeu HTTP {status}.", None, "rede") from e
        if any(_eh_timeout(c) for c in _causas(e)):
            raise ErroBusca("RSP-S005", f"a {PROVEDOR_YOU} não respondeu em {timeout} s.", None, "rede") from e
        raise ErroBusca(
            "RSP-S005",
            f"não foi possível falar com a {PROVEDOR_YOU} ({tipo}).",
            "confira a rede e o proxy de quem roda o raspador.",
            "rede",
        ) from e
    textos = [
        getattr(b, "text", "") for b in (getattr(r, "content", None) or []) if isinstance(getattr(b, "text", None), str)
    ]
    if getattr(r, "is_error", False):
        mensagem = _limpo(" ".join(textos), 200)
        if _LIMITE_YOU.search(mensagem):
            raise _limite_you()
        raise ErroBusca(
            "RSP-S005", f"a {PROVEDOR_YOU} respondeu com erro: {redact(mensagem) or 'sem detalhe'}.", None, "rede"
        )
    dados = getattr(r, "structured_content", None)
    if not isinstance(dados, dict):
        try:
            dados = json.loads(textos[0]) if textos else None
        except ValueError:
            dados = None
    if not isinstance(dados, dict):
        raise ErroBusca("RSP-S005", f"a {PROVEDOR_YOU} devolveu algo que não é o JSON esperado.", None, "rede")
    return dados


def _buscar_you(
    texto: str, p: dict[str, Any], coletor: _Coletor, *, contact: str | None, proxy: str | None, timeout: int
) -> int:
    """Uma chamada só: o you-search devolve até 100 por seção, e a cota é por consulta, não por resultado."""
    _checar_cliente_you()
    _checar_proxy_you(proxy)
    argumentos: dict[str, Any] = {
        "query": _consulta_you(texto, p),
        # com teto por domínio, pede folga para sobrar resultado depois do filtro
        "count": MAX_COUNT_YOU if p["max_por_dominio"] else p["limite"],
    }
    if p["recencia"]:
        argumentos["freshness"] = RECENCIA_YOU[p["recencia"]]
    dados = _chamar_you(argumentos, contact=contact, proxy=proxy, timeout=timeout)
    secoes = dados.get("results")
    itens = secoes.get("web") if isinstance(secoes, dict) else None
    for item in itens if isinstance(itens, list) else []:
        if not isinstance(item, dict):
            continue
        descricao = item.get("description")
        if not (isinstance(descricao, str) and descricao.strip()):
            trechos = item.get("snippets")
            descricao = trechos[0] if isinstance(trechos, list) and trechos else ""
        coletor.adicionar(item.get("url"), item.get("title"), descricao, item.get("page_age"))
    return 1


# --- leitura dos resultados --------------------------------------------------------------------------------------

_TEXT_TYPES = ("html", "xml", "json", "javascript")


@dataclass
class Leitura:
    resultado: Resultado
    ok: bool
    status: int | None = None
    url_final: str | None = None
    conteudo: str = ""
    truncado: bool = False
    erro: dict[str, Any] | None = None

    def como_dict(self, consulta: str, coletado_em: str) -> dict[str, Any]:
        return {
            "consulta": consulta,
            **asdict(self.resultado),
            "ok": self.ok,
            "status": self.status,
            "url_final": self.url_final,
            "erro": self.erro,
            "conteudo": self.conteudo,
            "truncado": self.truncado,
            "coletado_em": coletado_em,
        }


def ler(
    resultado: Resultado,
    *,
    contact: str | None = None,
    proxy: str | None = None,
    timeout: int = 30,
    js: bool = False,
    max_chars: int = 20_000,
    allow_private: bool = False,
    canal: erros.Canal = "cli",
) -> Leitura:
    """Lê uma página de resultado com a política de sempre. Erro conhecido vira `Leitura(ok=False)`; bug sobe.

    A URL veio de terceiros (o índice de busca): por padrão passa também pela guarda de endereço interno."""
    url = resultado.url
    saida: dict[str, Any] = {"proxy": proxy} if proxy else {}
    try:
        http.check_url(url)
        if not allow_private:
            http.check_public_url(url)
        if js:
            from raspador import browser

            with browser.BrowserSession(contact, allow_private=allow_private, public_target=True, **saida) as b:
                page = b.fetch(url, timeout=timeout * 1000)
        else:
            page = http.get(url, contact=contact, timeout=timeout, **saida)
    except Exception as e:
        f = erros.descrever(e, canal)
        if f is None:
            raise
        return Leitura(resultado, False, erro={"code": f.code, "message": f.message, "hint": f.hint})
    status = int(getattr(page, "status", 0) or 0)
    final = redact(str(getattr(page, "url", url) or url))
    if status >= 400:
        f = erros.falha_http(status, final)
        return Leitura(resultado, False, status, final, erro={"code": f.code, "message": f.message, "hint": f.hint})
    headers = getattr(page, "headers", None) or {}
    ctype = next((str(v) for k, v in headers.items() if k.lower() == "content-type"), "").lower()
    if ctype and not ctype.startswith("text/") and not any(t in ctype for t in _TEXT_TYPES):
        tipo = ctype.split(";")[0].strip()
        erro = {"code": None, "message": f"corpo {tipo}, que não é texto; não convertido.", "hint": None}
        return Leitura(resultado, False, status, final, erro=erro)
    texto = render(page, "markdown", None, sanitize=True)
    return Leitura(resultado, True, status, final, texto[:max_chars], len(texto) > max_chars)


def ler_todos(
    pesquisa: Pesquisa,
    *,
    intervalo: float = 1.0,
    dormir: Callable[[float], None] | None = None,
    **opcoes: Any,
) -> Iterator[Leitura]:
    """Lê os resultados em ordem, um por vez, com `intervalo` segundos entre leituras."""
    dormir = dormir or time.sleep
    for i, r in enumerate(pesquisa.resultados):
        if i and intervalo > 0:
            dormir(intervalo)
        yield ler(r, **opcoes)


# --- saída -----------------------------------------------------------------------------------------------------


def markdown(pesquisa: Pesquisa, leituras: list[Leitura] | None, coletado_em: str) -> str:
    """Relatório consolidado: cabeçalho com a origem das URLs e, por resultado, fonte, descrição e conteúdo."""
    linhas = [f"# Pesquisa: {pesquisa.consulta}", ""]
    if leituras is None:
        resumo = f"{len(pesquisa.resultados)} resultados (só a busca, páginas não lidas)"
    else:
        lidas = sum(1 for leitura in leituras if leitura.ok)
        resumo = f"{len(pesquisa.resultados)} resultados, {lidas} lidos"
    linhas += [f"URLs: {pesquisa.provedor} · {coletado_em} · {resumo}", ""]
    por_posicao = {leitura.resultado.posicao: leitura for leitura in (leituras or [])}
    for r in pesquisa.resultados:
        linhas += [f"## {r.posicao}. {r.titulo}", "", f"<{r.url}>", ""]
        if r.descricao:
            linhas += [f"> {r.descricao}", ""]
        leitura = por_posicao.get(r.posicao)
        if leitura is None:
            continue
        if not leitura.ok:
            erro = leitura.erro or {}
            codigo = f"{erro.get('code')}: " if erro.get("code") else ""
            linhas += [f"*Não lido: {codigo}{erro.get('message', '')}*", ""]
            continue
        linhas += [leitura.conteudo.strip(), ""]
        if leitura.truncado:
            linhas += ["*[conteúdo truncado]*", ""]
    return "\n".join(linhas).rstrip() + "\n"
