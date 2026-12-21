"""Painel local (`raspador ui`): ler uma página e validar a configuração de um spider pelo navegador.

Um servidor local que busca URLs é alvo de SSRF a partir de qualquer aba aberta (CSRF e DNS rebinding). Por isso
cada request passa, nesta ordem, por:

1. `Host` igual ao endereço do próprio painel (`127.0.0.1:<porta>` ou `localhost:<porta>`): barra DNS rebinding;
2. rota e método conhecidos (estático só GET, API só POST);
3. `Origin`, quando presente, igual ao do painel;
4. token aleatório por execução no header `X-Raspador-Token` (nunca cookie), comparado em tempo constante;
5. `Content-Type: application/json`, que um formulário entre origens não consegue mandar sem preflight;
6. corpo de no máximo `MAX_BODY` bytes, objeto JSON.

Nenhum header CORS é enviado. O servidor só faz bind em 127.0.0.1. O token vai no fragmento da URL de abertura,
que o navegador não manda ao servidor nem põe no Referer.

A API reaproveita as guardas da biblioteca: `check_url`, `check_selector`, `check_public_url` (a menos que o
painel suba com `--allow-private`, decisão de quem o inicia, nunca da página), robots.txt e `render(...,
sanitize=True)`. Por padrão só GET: POST e PUT (`/api/enviar`) só existem com o painel iniciado com
`--allow-write`, decisão de quem o inicia, como no MCP. A página nunca liga isso.

Rotas de v2: screenshot (`/api/captura`, JPEG em base64 que a página vira blob), crawl com checkpoint
(`raspador.webui_crawl`: spider genérico, um job por vez, diretório do job criado pelo servidor) e histórico em
memória desta execução (URL sem usuário e senha, sem corpo).
"""

from __future__ import annotations

import base64
import dataclasses
import hmac
import itertools
import json
import logging
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit, urlunsplit

from raspador import __version__, busca, erros, http
from raspador import webui_crawl as wc
from raspador._captura import JPEG_QUALITY, MAX_SCREENSHOT_BYTES, MAX_SCREENSHOT_HEIGHT
from raspador._redact import mask_proxy
from raspador._render import check_selector, render
from raspador.egress import UPSTREAM_SCHEMES
from raspador.policy import InvalidProxy, PolicyError, check_proxy, default_user_agent
from raspador.webui_crawl import EntradaInvalida, Gerente, Recusa, validar_config

log = logging.getLogger("raspador.webui")

MAX_BODY = 64 * 1024
MAX_CHARS = (1, 500_000)
TIMEOUT_S = (1, 120)
MAX_OVERRIDE_CHARS = 500
MAX_CORPO = 60_000  # corpo de POST/PUT: cabe no MAX_BODY com o resto do JSON
MAX_HISTORICO = 200
MAX_PESQUISAS_GUARDADAS = 20  # pesquisas que o botão Salvar no acervo ainda alcança
MAX_LEITURAS_GUARDADAS = 500  # leituras de resultado guardadas para o acervo
MAX_CHARS_GUARDADOS = 20_000_000  # teto do texto somado das leituras guardadas (as mais antigas saem antes)
# falhas que com certeza dizem algo da página: status HTTP do servidor, robots que nega, redirect para endereço
# interno, resposta grande demais. Rede (N001), robots inalcançável (R002) e erro do navegador (B002) podem ser do
# lado de quem lê (proxy caído, sem internet, Chromium que caiu) e ficam de fora.
_ERROS_DA_PAGINA = ("RSP-H", "RSP-R001", "RSP-N002", "RSP-N003")
TEXTO_ACERVO = 20_000  # caracteres por leitura guardada: o mesmo teto da leitura da tela Pesquisar tema
FORMATOS = ("markdown", "html", "text")
ALVOS_CAPTURA = ("janela", "pagina", "elemento")
TIPOS_CORPO = ("json", "form", "texto")
_TEXT_TYPES = ("html", "xml", "json", "javascript")

_ESTATICOS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
}
_SEGURANCA = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}

# Atributos que o painel deixa testar; nada fora daqui entra na classe montada
_POLITICA: dict[str, tuple[type | tuple[type, ...], Any]] = {
    "download_delay": ((int, float), 1.0),
    "concurrent_requests_per_domain": (int, 1),
    "crawl_strategy": (object, "bfs"),  # qualquer valor: quem recusa é a política (RSP-P011)
    "max_retry_after": ((int, float), 300.0),
    "robots_txt_obey": (bool, True),
    "policy_override": ((str, type(None)), None),
}


def _info_pesquisa(proxy: str | None = None) -> dict[str, Any]:
    """Provedor que a pesquisa usaria agora; sem chave da Brave, o Claude Code se instalado, senão a You.com grátis.
    Nunca expõe a chave."""
    base: dict[str, Any] = {
        "variavel": busca.CHAVE_ENV,
        "variavel_provedor": busca.PROVEDOR_ENV,
        "limite": list(busca.LIMITE),
        "origem": busca.origem_provedor(),  # o aviso do painel muda se a escolha veio da variável
    }
    try:
        escolhido = busca.escolher_provedor(proxy=proxy)
    except busca.ErroBusca as e:  # RASPADOR_SEARCH_PROVIDER inválida
        return {**base, "disponivel": False, "id": None, "provedor": None, "erro": erros.sem_codigo(e)}
    try:
        busca.preparar(escolhido, proxy)
    except Exception as e:  # brave sem chave; you sem cliente MCP; claude sem executável; proxy recusado
        return {
            **base,
            "disponivel": False,
            "id": escolhido,
            "provedor": busca.NOMES[escolhido],
            "erro": erros.sem_codigo(e),
        }
    return {**base, "disponivel": True, "id": escolhido, "provedor": busca.NOMES[escolhido]}


__all__ = ["EntradaInvalida", "Painel", "make_server", "open_url"]


@dataclass
class Resposta:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""


def checar_proxy(proxy: str) -> str:
    """Proxy fixo do painel: `esquema://[usuário:senha@]host:porta`, com esquema que o HTTP e o proxy de saída do
    navegador encadeiam. Fora disso, ValueError com a URL mascarada."""
    try:
        partes = urlsplit(proxy)
        porta = partes.port
    except ValueError:
        partes, porta = None, None
    if partes is None or partes.scheme.lower() not in UPSTREAM_SCHEMES or not partes.hostname or porta is None:
        raise ValueError(
            f"proxy inválido: {mask_proxy(proxy)}. Use http://, https://, socks5:// ou socks5h:// com host e porta, "
            "ex.: socks5h://proxy.exemplo:1080."
        )
    if partes.path not in ("", "/") or partes.query or partes.fragment:
        raise ValueError(f"proxy inválido: {mask_proxy(proxy)}. Sem caminho, query ou fragmento depois da porta.")
    if porta == 0:
        raise ValueError(f"proxy inválido: {mask_proxy(proxy)}. Porta de 1 a 65535.")
    try:
        check_proxy(proxy)  # a regra da biblioteca: sem espaço ou controle, usuário e senha em percent-encoding
    except InvalidProxy:
        raise ValueError(
            f"proxy inválido: {mask_proxy(proxy)}. Sem espaço nem quebra de linha; caracteres especiais no usuário "
            "ou na senha vão em percent-encoding (ex.: %40 para @)."
        ) from None
    return proxy


def _browser_session() -> Any:
    from raspador.browser import BrowserSession

    return BrowserSession


def _sem_constante(nome: str) -> Any:
    raise ValueError(f"{nome} não é JSON válido")


def _spider_base() -> type:
    from raspador.spiders import Spider

    return Spider


def _json(status: int, dados: dict[str, Any]) -> Resposta:
    corpo = json.dumps(dados, ensure_ascii=False).encode()
    return Resposta(status, {"Content-Type": "application/json; charset=utf-8", **_SEGURANCA}, corpo)


def _falha(status: int, mensagem: str) -> Resposta:
    return _json(status, {"ok": False, "erro": {"code": None, "message": mensagem, "hint": None}})


def _agora_iso() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat(timespec="seconds")


def _info_acervo(arquivo: str | Path | None) -> dict[str, Any]:
    """Onde o botão Salvar grava e se o DuckDB está instalado. Não abre o arquivo."""
    from raspador import acervo

    try:
        caminho = str(acervo.caminho(arquivo))
    except acervo.ErroAcervo as e:
        return {"disponivel": False, "caminho": None, "motivo": e.mensagem}
    try:
        acervo._duckdb()
    except acervo.ErroAcervo as e:
        return {"disponivel": False, "caminho": caminho, "motivo": f"{e.mensagem} {e.dica or ''}".strip()}
    return {"disponivel": True, "caminho": caminho, "motivo": None}


def _erro_rsp(code: str | None, mensagem: str, hint: str | None = None, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "erro": {"code": code, "message": mensagem, "hint": hint, **extra}}


def _descrever(e: Exception) -> dict[str, Any] | None:
    """Erro conhecido da biblioteca em {code, message, hint}; None para o que é bug."""
    f = erros.descrever(e, "ui")
    if f is None:
        return None
    if f.policy is not None:
        p = f.policy
        return _erro_rsp(f.code, f.message, f.hint, option=p.option, reason=p.reason, alternative=p.alternative)
    return _erro_rsp(f.code, f.message, f.hint)


def _ocupado() -> dict[str, Any]:
    return _erro_rsp("RSP-I001", "o navegador está ocupado com outra leitura.", "tente de novo em instantes.")


def _recusa(e: Recusa) -> Resposta:
    return _json(e.status, _erro_rsp(e.code, e.message, e.hint))


def _sem_credencial(url: str) -> str:
    """URL para o histórico: sem `usuário:senha@` (a query fica; o histórico não sai da memória do servidor)."""
    try:
        p = urlsplit(url)
    except ValueError:
        return ""
    return urlunsplit((p.scheme, p.netloc.rpartition("@")[2], p.path, p.query, ""))


class _SemElemento(Exception):
    pass


def _campo(dados: dict[str, Any], nome: str, tipo: type | tuple[type, ...], padrao: Any) -> Any:
    valor = dados.get(nome, padrao)
    tipos = tipo if isinstance(tipo, tuple) else (tipo,)
    if isinstance(valor, bool) and bool not in tipos:
        raise EntradaInvalida(f"{nome} precisa ser {'/'.join(t.__name__ for t in tipos)}, não booleano")
    if not isinstance(valor, tipos):
        raise EntradaInvalida(f"{nome} precisa ser {'/'.join(t.__name__ for t in tipos)}")
    return valor


def _faixa(nome: str, valor: int, faixa: tuple[int, int]) -> int:
    if not faixa[0] <= valor <= faixa[1]:
        raise EntradaInvalida(f"{nome} precisa estar entre {faixa[0]} e {faixa[1]}")
    return valor


def _py_str(s: str) -> str:
    r = repr(s)
    if r.startswith("'") and '"' not in s and "'" not in s:
        r = '"' + r[1:-1] + '"'
    return r


def _codigo_spider(efetivo: dict[str, Any]) -> str:
    linhas = [
        "from raspador import Spider",
        "",
        "",
        "class MeuSpider(Spider):",
        '    name = "meu_spider"',
        '    start_urls = ["https://exemplo.com.br/"]',
        '    allowed_domains = {"exemplo.com.br"}',
    ]
    for nome in _POLITICA:
        valor = efetivo[nome]
        if nome == "policy_override" and valor is None:
            continue
        literal = _py_str(valor) if isinstance(valor, str) else repr(valor)
        linhas.append(f"    {nome} = {literal}")
    linhas += [
        "",
        "    async def parse(self, response):",
        '        yield {"titulo": response.css("title::text").get()}',
    ]
    return "\n".join(linhas) + "\n"


def _cabecalhos(headers: Any) -> list[list[str]]:
    """Cabeçalhos da resposta para exibir: Set-Cookie omitido, valores com teto."""
    saida: list[list[str]] = []
    for k, v in list(headers.items())[:100]:
        nome = str(k)
        valor = "«omitido»" if nome.lower() in ("set-cookie", "set-cookie2") else str(v)[:1000]
        saida.append([nome, valor])
    return saida


class Painel:
    """Handler puro: `handle(método, caminho, headers, corpo) -> Resposta`. O servidor só faz o transporte."""

    def __init__(
        self,
        port: int,
        token: str | None = None,
        contact: str | None = None,
        allow_private: bool = False,
        allow_write: bool = False,
        crawl_dir: str | Path | None = None,
        proxy: str | None = None,
        acervo: str | Path | None = None,
    ) -> None:
        self.port = port
        self.token = token or secrets.token_urlsafe(32)
        self.contact = contact
        self.allow_private = allow_private
        self.allow_write = allow_write
        self._crawl_dir = crawl_dir
        # fixo da execução: a página não escolhe nem troca de proxy (trocar depois de um bloqueio seria evasão)
        self.proxy = checar_proxy(proxy) if proxy else None
        self._saida: dict[str, Any] = {"proxy": self.proxy} if self.proxy else {}
        self._gerente: Gerente | None = None
        self._gerente_lock = threading.Lock()
        self._historico: list[dict[str, Any]] = []
        self._historico_lock = threading.Lock()
        self._ids = itertools.count(1)
        self._hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if port == 80:  # o navegador omite a porta padrão no Host e no Origin
            self._hosts |= {"127.0.0.1", "localhost"}
        self._origins = {f"http://{h}" for h in self._hosts}
        self._navegador = threading.Lock()  # Playwright síncrono: um navegador por vez
        # acervo: o painel grava o que ELE buscou e leu (guardado aqui), nunca conteúdo mandado pela página
        self._acervo_arq = acervo
        self._pesquisas: OrderedDict[int, dict[str, Any]] = OrderedDict()
        self._lidas: OrderedDict[tuple[int, str], dict[str, Any]] = OrderedDict()  # (pesquisa_id, url)
        self._chars_lidas = 0
        self._versao_lidas: dict[int, int] = {}  # pesquisa_id -> quantas leituras guardadas mudaram
        self._salvas: dict[int, tuple[int, dict[str, Any]]] = {}  # pesquisa_id -> (versão salva, resposta)
        self._salvar_lock = threading.Lock()
        self._cache_lock = threading.Lock()
        self._ids_pesquisa = itertools.count(1)

    # --- portões ---------------------------------------------------------------------------------------------

    def handle(self, method: str, path: str, headers: dict[str, str], body: bytes) -> Resposta:
        h = {k.lower(): v for k, v in headers.items()}
        if (h.get("host") or "").lower() not in self._hosts:
            return _falha(403, "host não permitido: abra o painel pelo endereço que o `raspador ui` mostrou.")
        path = path.split("?", 1)[0].split("#", 1)[0]
        if path in _ESTATICOS:
            if method != "GET":
                return _falha(405, "método não permitido")
            return self._estatico(path)
        rotas = {
            "/api/info": self._info,
            "/api/ler": self._ler,
            "/api/pesquisa": self._pesquisa,
            "/api/acervo/salvar": self._acervo_salvar,
            "/api/enviar": self._enviar,
            "/api/captura": self._captura,
            "/api/politica": self._politica,
            "/api/crawl/validar": self._crawl_validar,
            "/api/crawl/iniciar": self._crawl_iniciar,
            "/api/crawl/lista": self._crawl_lista,
            "/api/crawl/estado": self._crawl_estado,
            "/api/crawl/pausar": self._crawl_pausar,
            "/api/crawl/retomar": self._crawl_retomar,
            "/api/crawl/cancelar": self._crawl_cancelar,
            "/api/historico": self._hist_listar,
            "/api/historico/limpar": self._hist_limpar,
        }
        if path not in rotas:
            return _falha(404, "rota inexistente")
        if method != "POST":
            return _falha(405, "a API só aceita POST")
        origin = h.get("origin")
        if origin is not None and origin.lower() not in self._origins:
            return _falha(403, "origem não permitida")
        token = h.get("x-raspador-token") or ""
        if not hmac.compare_digest(token.encode(), self.token.encode()):
            return _falha(401, "token ausente ou inválido: abra o painel pelo endereço que o `raspador ui` mostrou.")
        if (h.get("content-type") or "").split(";", 1)[0].strip().lower() != "application/json":
            return _falha(415, "a API só aceita application/json")
        if len(body) > MAX_BODY:
            return _falha(413, f"corpo acima de {MAX_BODY} bytes")
        try:
            dados = json.loads(body.decode("utf-8") or "{}", parse_constant=_sem_constante)
        except (ValueError, RecursionError):  # JSON inválido, NaN/Infinity, inteiro gigante, aninhamento fundo
            return _falha(400, "corpo não é JSON válido")
        if not isinstance(dados, dict):
            return _falha(400, "corpo precisa ser um objeto JSON")
        try:
            return _json(200, rotas[path](dados))
        except EntradaInvalida as e:
            return _falha(400, str(e))
        except Recusa as e:
            return _recusa(e)
        except Exception:
            log.exception("erro inesperado no painel")
            return _falha(500, "erro inesperado no raspador (bug); veja o terminal onde o painel roda.")

    def _estatico(self, path: str) -> Resposta:
        nome, tipo = _ESTATICOS[path]
        corpo = resources.files("raspador").joinpath("webui_static", nome).read_bytes()
        return Resposta(200, {"Content-Type": tipo, **_SEGURANCA}, corpo)

    # --- API -------------------------------------------------------------------------------------------------

    def _info(self, dados: dict[str, Any]) -> dict[str, Any]:
        return {
            "ok": True,
            "versao": __version__,
            "user_agent": default_user_agent(self.contact),
            "contact": self.contact,
            "proxy": mask_proxy(self.proxy) if self.proxy else None,
            "allow_private": self.allow_private,
            "allow_write": self.allow_write,
            "crawl_base": str(self._crawl_dir) if self._crawl_dir else "diretório temporário desta execução",
            "crawl_persistente": self._crawl_dir is not None,
            "limites": {
                "max_chars": list(MAX_CHARS),
                "timeout": list(TIMEOUT_S),
                "max_paginas": list(wc.MAX_PAGINAS),
                "max_campos": wc.MAX_CAMPOS,
                "max_itens": wc.MAX_ITENS,
                "max_corpo": MAX_CORPO,
            },
            "formatos": list(FORMATOS),
            # nunca a chave: só qual provedor vale no ambiente de quem iniciou o painel
            "pesquisa": _info_pesquisa(self.proxy),
            "acervo": _info_acervo(self._acervo_arq),
        }

    # --- histórico ---------------------------------------------------------------------------------------------

    def _registrar(self, tipo: str, url: Any, params: dict[str, Any], r: dict[str, Any], ms: int | None) -> None:
        erro = r.get("erro") or {}
        entrada = {
            "id": next(self._ids),
            "tipo": tipo,
            "quando": time.time(),
            "url": _sem_credencial(url) if isinstance(url, str) else "",
            "ok": bool(r.get("ok")),
            "status": r.get("status"),
            "code": erro.get("code"),
            "ms": ms,
            "params": params,
        }
        with self._historico_lock:
            self._historico.append(entrada)
            del self._historico[:-MAX_HISTORICO]

    def _hist_listar(self, dados: dict[str, Any]) -> dict[str, Any]:
        if dados:
            raise EntradaInvalida("esta rota não recebe campos")
        with self._historico_lock:
            return {"ok": True, "entradas": list(reversed(self._historico))}

    def _hist_limpar(self, dados: dict[str, Any]) -> dict[str, Any]:
        if dados:
            raise EntradaInvalida("esta rota não recebe campos")
        with self._historico_lock:
            self._historico.clear()
        return {"ok": True}

    # --- leitura -----------------------------------------------------------------------------------------------

    def _ler(self, dados: dict[str, Any]) -> dict[str, Any]:
        navegador = {"pierce_shadow", "wait_selector", "network_idle", "disable_resources"}
        desconhecidos = set(dados) - {
            "url",
            "css_selector",
            "js",
            "formato",
            "max_chars",
            "timeout",
            "terceiros",
            "pesquisa_id",
            *navegador,
        }
        if desconhecidos:
            raise EntradaInvalida(f"campos desconhecidos: {', '.join(sorted(desconhecidos))}")
        url, selector, formato, max_chars, timeout = self._comuns(dados)
        js = _campo(dados, "js", bool, False)
        # URL vinda de terceiros (resultado de pesquisa): a guarda de endereço interno vale mesmo com --allow-private
        terceiros = _campo(dados, "terceiros", bool, False)
        # leitura de um resultado de pesquisa: fica guardada para o botão Salvar no acervo daquela pesquisa
        pid = _campo(dados, "pesquisa_id", (int, type(None)), None)
        if pid is not None and not terceiros:
            raise EntradaInvalida("pesquisa_id só vale com terceiros=true (resultado de pesquisa)")
        opcoes: dict[str, Any] = {}
        for nome in ("pierce_shadow", "network_idle", "disable_resources"):
            if _campo(dados, nome, bool, False):
                opcoes[nome] = True
        wait = _campo(dados, "wait_selector", (str, type(None)), None) or None
        if wait is not None:
            if len(wait) > wc.MAX_SELETOR:
                raise EntradaInvalida(f"wait_selector acima de {wc.MAX_SELETOR} caracteres")
            opcoes["wait_selector"] = wait
        if opcoes and not js:
            raise EntradaInvalida(f"{', '.join(sorted(opcoes))} só vale com js=true (navegador)")
        params = {"css_selector": selector, "formato": formato, "js": js, **opcoes}
        inicio = time.monotonic()
        r = self._buscar(url, selector, formato, max_chars, timeout, js, opcoes, None, so_publico=terceiros)
        self._registrar("ler", url, params, r, r.get("ms") or round((time.monotonic() - inicio) * 1000))
        if pid is not None and formato == "markdown" and not selector:
            self._guardar_leitura(pid, url, max_chars, r)
        return r

    def _pesquisa(self, dados: dict[str, Any]) -> dict[str, Any]:
        """Só a busca (Brave ou You.com, conforme o ambiente). Cada resultado é lido depois por `/api/ler`."""
        permitidos = {"consulta", "limite", "pais", "idioma", "recencia", "max_por_dominio"}
        desconhecidos = set(dados) - permitidos
        if desconhecidos:
            raise EntradaInvalida(f"campos desconhecidos: {', '.join(sorted(desconhecidos))}")
        consulta = _campo(dados, "consulta", str, "")
        limite = _campo(dados, "limite", int, 10)
        pais = _campo(dados, "pais", (str, type(None)), None) or None
        idioma = _campo(dados, "idioma", (str, type(None)), None) or None
        recencia = _campo(dados, "recencia", (str, type(None)), None) or None
        max_dom = _campo(dados, "max_por_dominio", (int, type(None)), 2) or None
        params = {
            "consulta": consulta[: busca.MAX_CONSULTA],
            "limite": limite,
            "pais": pais,
            "idioma": idioma,
            "recencia": recencia,
            "max_por_dominio": max_dom,
        }
        inicio = time.monotonic()
        try:
            pesquisa = busca.buscar(
                consulta,
                limite=limite,
                pais=pais,
                idioma=idioma,
                recencia=recencia,  # type: ignore[arg-type]
                max_por_dominio=max_dom,
                contact=self.contact,
                proxy=self.proxy,
            )
        except Exception as e:
            descrito = _descrever(e)
            if descrito is None:
                raise
            ms = round((time.monotonic() - inicio) * 1000)
            self._registrar("pesquisa", "", params, descrito, ms)
            return descrito
        ms = round((time.monotonic() - inicio) * 1000)
        resultados = [dataclasses.asdict(x) for x in pesquisa.resultados]
        with self._cache_lock:
            pid = next(self._ids_pesquisa)
            self._pesquisas[pid] = {
                "consulta": pesquisa.consulta,
                "provedor": pesquisa.provedor,
                "resultados": resultados,
                "quando": _agora_iso(),
            }
            while len(self._pesquisas) > MAX_PESQUISAS_GUARDADAS:
                self._pesquisas.popitem(last=False)
        r = {
            "ok": True,
            "pesquisa_id": pid,
            "consulta": pesquisa.consulta,
            "provedor": pesquisa.provedor,
            "chamadas_api": pesquisa.chamadas_api,
            "ms": ms,
            "resultados": resultados,
        }
        self._registrar("pesquisa", "", params, r, ms)
        return r

    # --- acervo ------------------------------------------------------------------------------------------------

    def _guardar_leitura(self, pid: int, url: str, max_chars: int, r: dict[str, Any]) -> None:
        """Guarda a leitura de um resultado para o acervo, ligada à pesquisa e com a hora em que aconteceu.

        Falha só entra quando diz algo da página (HTTP, rede, robots, página que não carregou); recusa do painel
        (navegador ocupado), Chromium que não abriu, erro de uso ou de política ficam de fora. Leitura cortada abaixo
        do teto da pesquisa também fica de fora, para não trocar um texto bom do acervo por um pedaço."""
        with self._cache_lock:
            if pid not in self._pesquisas:
                return
        erro = r.get("erro") if isinstance(r.get("erro"), dict) else None
        code = str((erro or {}).get("code") or "")
        if r.get("ok") and r.get("aviso"):
            return  # corpo binário (PDF, imagem): nem texto nem falha da página
        ok = bool(r.get("ok"))
        if not ok and not code.startswith(_ERROS_DA_PAGINA):
            return
        conteudo = str(r.get("conteudo") or "") if ok else ""
        truncado = bool(r.get("truncado")) if ok else False
        if ok and truncado and max_chars < TEXTO_ACERVO:
            return
        if len(conteudo) > TEXTO_ACERVO:
            conteudo, truncado = conteudo[:TEXTO_ACERVO], True
        leitura = {
            "ok": ok,
            "status": r.get("status"),
            "url_final": r.get("url_final"),
            "conteudo": conteudo,
            "truncado": truncado,
            "lido_em": _agora_iso(),
            "erro": None if ok else erro,
        }
        chave = (pid, url)
        with self._cache_lock:
            velha = self._lidas.pop(chave, None)
            if velha is not None:
                self._chars_lidas -= len(velha["conteudo"])
            self._lidas[chave] = leitura
            self._chars_lidas += len(conteudo)
            self._versao_lidas[pid] = self._versao_lidas.get(pid, 0) + 1
            while len(self._lidas) > MAX_LEITURAS_GUARDADAS or self._chars_lidas > MAX_CHARS_GUARDADOS:
                _, saiu = self._lidas.popitem(last=False)
                self._chars_lidas -= len(saiu["conteudo"])

    def _acervo_salvar(self, dados: dict[str, Any]) -> dict[str, Any]:
        desconhecidos = set(dados) - {"pesquisa_id"}
        if desconhecidos:
            raise EntradaInvalida(f"campos desconhecidos: {', '.join(sorted(desconhecidos))}")
        pid = _campo(dados, "pesquisa_id", int, 0)
        # um salvar por vez: dois cliques (ou duas abas) não gravam a mesma pesquisa duas vezes
        with self._salvar_lock:
            with self._cache_lock:
                pesquisa = self._pesquisas.get(pid)
                if pesquisa is None:
                    raise EntradaInvalida("pesquisa não encontrada nesta execução do painel; pesquise de novo.")
                if not pesquisa["resultados"]:
                    raise EntradaInvalida("a pesquisa não trouxe resultados; não há o que salvar.")
                versao = self._versao_lidas.get(pid, 0)
                salva = self._salvas.get(pid)
                if salva is not None and salva[0] == versao:
                    return {**salva[1], "ja_salva": True}
                linhas = []
                for x in pesquisa["resultados"]:
                    linha = {"consulta": pesquisa["consulta"], **x}
                    leitura = self._lidas.get((pid, x["url"]))
                    if leitura is not None:
                        linha.update(leitura)
                    linhas.append(linha)
            from raspador import acervo

            try:
                g = acervo.gravar(
                    pesquisa["consulta"], pesquisa["provedor"], linhas, pesquisa["quando"], self._acervo_arq
                )
            except acervo.ErroAcervo as e:
                return _erro_rsp(e.code, e.mensagem, e.dica)
            resposta = {
                "ok": True,
                "caminho": str(g.caminho),
                "pesquisa": g.pesquisa_id,
                "resultados": g.resultados,
                "lidas": g.lidas,
                "novas": g.novas,
                "atualizadas": g.atualizadas,
                "ja_salva": False,
            }
            with self._cache_lock:
                self._salvas[pid] = (versao, resposta)
                while len(self._salvas) > MAX_PESQUISAS_GUARDADAS:
                    self._salvas.pop(next(iter(self._salvas)))
            return resposta

    def _enviar(self, dados: dict[str, Any]) -> dict[str, Any]:
        if not self.allow_write:
            raise Recusa(
                "RSP-I003",
                "a escrita (POST/PUT) está desligada neste painel; só GET é permitido.",
                "quem decide é quem inicia o painel: `raspador ui --allow-write`.",
                403,
            )
        permitidos = {"url", "metodo", "tipo_corpo", "corpo", "css_selector", "formato", "max_chars", "timeout"}
        desconhecidos = set(dados) - permitidos
        if desconhecidos:
            raise EntradaInvalida(f"campos desconhecidos: {', '.join(sorted(desconhecidos))}")
        url, selector, formato, max_chars, timeout = self._comuns(dados)
        metodo = _campo(dados, "metodo", str, "POST")
        if metodo not in ("POST", "PUT"):
            raise EntradaInvalida("metodo precisa ser POST ou PUT")
        tipo = _campo(dados, "tipo_corpo", str, "json")
        if tipo not in TIPOS_CORPO:
            raise EntradaInvalida(f"tipo_corpo precisa ser um de {', '.join(TIPOS_CORPO)}")
        corpo = _campo(dados, "corpo", str, "")
        if len(corpo) > MAX_CORPO:
            raise EntradaInvalida(f"corpo acima de {MAX_CORPO} caracteres")
        envio: dict[str, Any]
        if tipo == "json":
            try:
                envio = {"json": json.loads(corpo or "null", parse_constant=_sem_constante)}
            except (ValueError, RecursionError) as e:
                raise EntradaInvalida("corpo não é JSON válido") from e
        elif tipo == "form":
            envio = {"data": corpo}
        else:
            envio = {"data": corpo.encode(), "headers": {"Content-Type": "text/plain; charset=utf-8"}}
        params = {"metodo": metodo, "tipo_corpo": tipo, "css_selector": selector, "formato": formato}
        r = self._buscar(url, selector, formato, max_chars, timeout, False, {}, (metodo, envio))
        self._registrar("enviar", url, params, r, r.get("ms"))
        return r

    def _comuns(self, dados: dict[str, Any]) -> tuple[str, str | None, str, int, int]:
        if "url" not in dados:
            raise EntradaInvalida("url é obrigatória")
        url = _campo(dados, "url", str, "")
        selector = _campo(dados, "css_selector", (str, type(None)), None) or None
        formato = _campo(dados, "formato", str, "markdown")
        max_chars = _faixa("max_chars", _campo(dados, "max_chars", int, 20_000), MAX_CHARS)
        timeout = _faixa("timeout", _campo(dados, "timeout", int, 30), TIMEOUT_S)
        if formato not in FORMATOS:
            raise EntradaInvalida(f"formato precisa ser um de {', '.join(FORMATOS)}")
        return url, selector, formato, max_chars, timeout

    def _guardas(self, url: str, *seletores: str | None, so_publico: bool = False) -> None:
        http.check_url(url)
        for s in seletores:
            check_selector(s)
        if so_publico or not self.allow_private:
            http.check_public_url(url)

    def _buscar(
        self,
        url: str,
        selector: str | None,
        formato: Any,
        max_chars: int,
        timeout: int,
        js: bool,
        opcoes: dict[str, Any],
        escrita: tuple[str, dict[str, Any]] | None,
        so_publico: bool = False,
    ) -> dict[str, Any]:
        inicio = time.monotonic()
        privado = self.allow_private and not so_publico
        try:
            self._guardas(url, selector, opcoes.get("wait_selector"), so_publico=so_publico)
            if js:
                # um navegador por vez, sem fila: uma página que prende o navegador não trava os próximos pedidos
                if not self._navegador.acquire(blocking=False):
                    return _ocupado()
                try:
                    # public_target: o alvo é conferido de novo no IP que o proxy de saída vai usar (rebinding)
                    with _browser_session()(
                        self.contact, allow_private=privado, public_target=True, **self._saida
                    ) as b:
                        page = b.fetch(url, timeout=timeout * 1000, **opcoes)
                finally:
                    self._navegador.release()
            elif escrita is not None:
                metodo, envio = escrita
                enviar = http.post if metodo == "POST" else http.put
                page = enviar(url, contact=self.contact, timeout=timeout, **self._saida, **envio)
            else:
                page = http.get(url, contact=self.contact, timeout=timeout, **self._saida)
        except Exception as e:
            descrito = _descrever(e)
            if descrito is None:
                raise
            return descrito
        ms = round((time.monotonic() - inicio) * 1000)
        status = int(getattr(page, "status", 0) or 0)
        final = str(getattr(page, "url", url) or url)
        if status >= 400:
            f = erros.falha_http(status, final)
            return {**_erro_rsp(f.code, f.message, f.hint), "status": status}
        headers = getattr(page, "headers", None) or {}
        base = {
            "ok": True,
            "status": status,
            "url_final": final,
            "ms": ms,
            "motor": "navegador" if js else "http",
            "headers": _cabecalhos(headers),
        }
        ctype = next((str(v) for k, v in headers.items() if k.lower() == "content-type"), "").lower()
        if ctype and not ctype.startswith("text/") and not any(t in ctype for t in _TEXT_TYPES):
            tipo = ctype.split(";")[0].strip()
            return {
                **base,
                "conteudo": "",
                "truncado": False,
                "tamanho": 0,
                "aviso": f"corpo {tipo}, que não é texto; o painel não converte arquivo binário.",
            }
        try:
            texto = render(page, formato, selector, sanitize=True)
        except Exception as e:
            descrito = _descrever(e)
            if descrito is None:
                raise
            return descrito
        aviso = f"o seletor '{selector}' não encontrou nada." if selector and not texto.strip() else None
        return {
            **base,
            "conteudo": texto[:max_chars],
            "truncado": len(texto) > max_chars,
            "tamanho": len(texto),
            "aviso": aviso,
        }

    # --- screenshot --------------------------------------------------------------------------------------------

    def _captura(self, dados: dict[str, Any]) -> dict[str, Any]:
        permitidos = {"url", "alvo", "css_selector", "wait_selector", "network_idle", "timeout"}
        desconhecidos = set(dados) - permitidos
        if desconhecidos:
            raise EntradaInvalida(f"campos desconhecidos: {', '.join(sorted(desconhecidos))}")
        if "url" not in dados:
            raise EntradaInvalida("url é obrigatória")
        url = _campo(dados, "url", str, "")
        alvo = _campo(dados, "alvo", str, "janela")
        if alvo not in ALVOS_CAPTURA:
            raise EntradaInvalida(f"alvo precisa ser um de {', '.join(ALVOS_CAPTURA)}")
        selector = _campo(dados, "css_selector", (str, type(None)), None) or None
        if alvo == "elemento" and not selector:
            raise EntradaInvalida("alvo elemento precisa de css_selector")
        if alvo != "elemento":
            selector = None
        wait = _campo(dados, "wait_selector", (str, type(None)), None) or None
        idle = _campo(dados, "network_idle", bool, False)
        timeout = _faixa("timeout", _campo(dados, "timeout", int, 30), TIMEOUT_S)
        params = {"alvo": alvo, "css_selector": selector, "wait_selector": wait, "network_idle": idle}
        r = self._capturar(url, alvo, selector, wait, idle, timeout)
        self._registrar("captura", url, params, r, r.get("ms"))
        return r

    def _capturar(
        self, url: str, alvo: str, selector: str | None, wait: str | None, idle: bool, timeout: int
    ) -> dict[str, Any]:
        inicio = time.monotonic()
        shot: dict[str, Any] = {}

        def capture(page: Any) -> None:
            opts: dict[str, Any] = {"type": "jpeg", "quality": JPEG_QUALITY, "timeout": timeout * 1000}
            if alvo == "elemento":
                element = page.locator(selector).first
                if element.count() == 0:
                    raise _SemElemento
                shot["data"] = element.screenshot(**opts)
            elif alvo == "pagina":
                # script fixo do raspador, nunca escolhido pela página do painel
                altura = int(page.evaluate("() => document.documentElement.scrollHeight") or 0)
                largura = (page.viewport_size or {}).get("width") or 1280
                shot["altura"] = altura
                shot["cortada"] = altura > MAX_SCREENSHOT_HEIGHT
                clip = {"x": 0, "y": 0, "width": largura, "height": max(1, min(altura, MAX_SCREENSHOT_HEIGHT))}
                shot["data"] = page.screenshot(full_page=True, clip=clip, **opts)
            else:
                shot["data"] = page.screenshot(**opts)

        kw: dict[str, Any] = {"timeout": timeout * 1000, "page_action": capture}
        if idle:
            kw["network_idle"] = True
        if wait:
            kw["wait_selector"] = wait
        try:
            self._guardas(url, selector, wait)
            if not self._navegador.acquire(blocking=False):
                return _ocupado()
            try:
                with _browser_session()(
                    self.contact, allow_private=self.allow_private, public_target=True, **self._saida
                ) as b:
                    page = b.fetch(url, **kw)
            finally:
                self._navegador.release()
        except _SemElemento:
            return _erro_rsp(
                "RSP-I007", f"o seletor '{selector}' não encontrou elemento em {http.mask_userinfo(url)}.", None
            )
        except Exception as e:
            descrito = _descrever(e)
            if descrito is None:
                raise
            return descrito
        status = int(getattr(page, "status", 0) or 0)
        final = str(getattr(page, "url", url) or url)
        if status >= 400:
            f = erros.falha_http(status, final)
            return {**_erro_rsp(f.code, f.message, f.hint), "status": status}
        data: bytes = shot.get("data") or b""
        if len(data) > MAX_SCREENSHOT_BYTES:
            return _erro_rsp(
                "RSP-I008",
                f"a imagem tem {len(data)} bytes, acima do teto de {MAX_SCREENSHOT_BYTES}.",
                "use a janela visível ou um elemento.",
            )
        return {
            "ok": True,
            "status": status,
            "url_final": final,
            "ms": round((time.monotonic() - inicio) * 1000),
            "mime": "image/jpeg",
            "imagem_b64": base64.b64encode(data).decode("ascii"),
            "bytes": len(data),
            "cortada": bool(shot.get("cortada")),
            "altura_pagina": shot.get("altura"),
        }

    # --- crawl -------------------------------------------------------------------------------------------------

    @property
    def gerente(self) -> Gerente:
        """Criado no primeiro uso: abrir o painel não cria diretório."""
        with self._gerente_lock:
            if self._gerente is None:
                self._gerente = Gerente(self.contact, self.allow_private, self._crawl_dir, proxy=self.proxy)
            return self._gerente

    def _politica_crawl(self, cfg: wc.ConfigCrawl) -> dict[str, Any] | None:
        try:
            wc.checar_politica(cfg)
        except PolicyError as e:
            return _descrever(e)
        return None

    def _crawl_validar(self, dados: dict[str, Any]) -> dict[str, Any]:
        cfg = validar_config(dados)
        try:
            http.check_url(cfg.url)
            for seletor in cfg.seletores():
                check_selector(seletor)
        except Exception as e:
            descrito = _descrever(e)
            if descrito is None:
                raise
            return descrito
        recusa = self._politica_crawl(cfg)
        if recusa is not None:
            return recusa
        return {"ok": True, "efetivo": {**cfg.para_json(), "robots_txt_obey": True}}

    def _crawl_iniciar(self, dados: dict[str, Any]) -> dict[str, Any]:
        cfg = validar_config(dados)
        params = {k: v for k, v in cfg.para_json().items() if k != "url"}
        try:
            # guardas de URL e seletor, política da classe e slot livre: tudo antes de criar o diretório do job
            job = self.gerente.iniciar(cfg)
        except Exception as e:
            descrito = _descrever(e)
            if descrito is None:
                raise
            self._registrar("crawl", cfg.url, params, descrito, None)
            return descrito
        self._registrar("crawl", cfg.url, {**params, "job": job["id"]}, {"ok": True}, None)
        return {"ok": True, "job": job}

    def _so(self, dados: dict[str, Any], *campos: str) -> None:
        desconhecidos = set(dados) - set(campos)
        if desconhecidos:
            raise EntradaInvalida(f"campos desconhecidos: {', '.join(sorted(desconhecidos))}")

    def _crawl_lista(self, dados: dict[str, Any]) -> dict[str, Any]:
        self._so(dados)
        jobs = self.gerente.lista()
        ativo = next((j["id"] for j in jobs if j["status"] in wc.ATIVOS), None)
        return {"ok": True, "jobs": jobs, "ativo": ativo}

    def _crawl_estado(self, dados: dict[str, Any]) -> dict[str, Any]:
        self._so(dados, "id", "desde")
        wc.validar_id(dados.get("id"))  # antes de criar a base do crawl
        return {"ok": True, "job": self.gerente.estado(dados.get("id"), dados.get("desde", 0))}

    def _crawl_pausar(self, dados: dict[str, Any]) -> dict[str, Any]:
        self._so(dados, "id")
        wc.validar_id(dados.get("id"))  # antes de criar a base do crawl
        return {"ok": True, "job": self.gerente.pausar(dados.get("id"))}

    def _crawl_retomar(self, dados: dict[str, Any]) -> dict[str, Any]:
        self._so(dados, "id")
        wc.validar_id(dados.get("id"))  # antes de criar a base do crawl
        try:
            return {"ok": True, "job": self.gerente.retomar(dados.get("id"))}
        except Exception as e:  # a URL inicial é conferida de novo: rede interna, URL ou seletor viram RSP
            descrito = _descrever(e)
            if descrito is None:
                raise
            return descrito

    def _crawl_cancelar(self, dados: dict[str, Any]) -> dict[str, Any]:
        self._so(dados, "id")
        wc.validar_id(dados.get("id"))  # antes de criar a base do crawl
        return {"ok": True, "job": self.gerente.cancelar(dados.get("id"))}

    def encerrar(self) -> None:
        """Ctrl-C: o crawl ativo pausa com checkpoint antes de o processo sair."""
        if self._gerente is not None:
            self._gerente.encerrar()

    def _politica(self, dados: dict[str, Any]) -> dict[str, Any]:
        desconhecidos = set(dados) - set(_POLITICA)
        if desconhecidos:
            raise EntradaInvalida(f"atributos fora da lista: {', '.join(sorted(desconhecidos))}")
        efetivo = {nome: _campo(dados, nome, tipo, padrao) for nome, (tipo, padrao) in _POLITICA.items()}
        override = efetivo["policy_override"]
        if isinstance(override, str) and len(override) > MAX_OVERRIDE_CHARS:
            raise EntradaInvalida(f"policy_override acima de {MAX_OVERRIDE_CHARS} caracteres")
        attrs = {"name": "painel", **{k: v for k, v in efetivo.items() if k in dados}}
        try:
            # subclasse real: o __init_subclass__ do Spider roda a mesma checagem que um spider do usuário
            type("PainelSpider", (_spider_base(),), attrs)
        except PolicyError as e:
            descrito = _descrever(e)
            assert descrito is not None
            return descrito
        return {"ok": True, "efetivo": efetivo, "codigo": _codigo_spider(efetivo)}


# --- transporte ------------------------------------------------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    server_version = "raspador-ui"
    timeout = 30  # socket: um Content-Length maior que o corpo não prende a thread para sempre
    sys_version = ""

    def _atender(self) -> None:
        try:
            tamanho = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            tamanho = -1
        if tamanho < 0 or tamanho > MAX_BODY:
            r = _falha(413, f"corpo acima de {MAX_BODY} bytes")
            self.close_connection = True
        else:
            body = self.rfile.read(tamanho) if tamanho else b""
            painel = cast(_Servidor, self.server).painel
            r = painel.handle(self.command, self.path, dict(self.headers.items()), body)
        self.send_response(r.status)
        for k, v in r.headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(r.body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(r.body)

    do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _atender

    def log_message(self, format: str, *args: Any) -> None:  # sem log de cada request no terminal
        return


class _Servidor(ThreadingHTTPServer):
    daemon_threads = True
    painel: Painel


def make_server(
    port: int = 0,
    contact: str | None = None,
    allow_private: bool = False,
    allow_write: bool = False,
    crawl_dir: str | Path | None = None,
    proxy: str | None = None,
    acervo: str | Path | None = None,
) -> _Servidor:
    """Servidor no loopback. Porta 0 escolhe uma livre; o painel é montado com a porta real."""
    srv = _Servidor(("127.0.0.1", port), _Handler)
    srv.painel = Painel(
        port=srv.server_address[1],
        contact=contact,
        allow_private=allow_private,
        allow_write=allow_write,
        crawl_dir=crawl_dir,
        proxy=proxy,
        acervo=acervo,
    )
    return srv


def open_url(painel: Painel) -> str:
    return f"http://127.0.0.1:{painel.port}/#token={painel.token}"
