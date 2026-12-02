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
sanitize=True)`. Só GET: o painel não envia formulário nem escreve em site nenhum.
"""

from __future__ import annotations

import hmac
import json
import logging
import secrets
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Any, cast

from curl_cffi import CurlError
from curl_cffi.requests.exceptions import RequestException

from raspador import __version__, http
from raspador._render import InvalidSelector, check_selector, render
from raspador.browser import BrowserUnavailable
from raspador.policy import InvalidProxy, PolicyError, default_user_agent
from raspador.robots import RobotsDenied, RobotsUnavailable

log = logging.getLogger("raspador.webui")

MAX_BODY = 64 * 1024
MAX_CHARS = (1, 500_000)
TIMEOUT_S = (1, 120)
MAX_OVERRIDE_CHARS = 500
FORMATOS = ("markdown", "html", "text")
_TEXT_TYPES = ("html", "xml", "json", "javascript")

_ESTATICOS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
}
_SEGURANCA = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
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


class EntradaInvalida(ValueError):
    """Corpo da API fora do formato: erro do chamador, HTTP 400."""


@dataclass
class Resposta:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""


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


def _erro_rsp(code: str | None, mensagem: str, hint: str | None = None, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "erro": {"code": code, "message": mensagem, "hint": hint, **extra}}


def _sem_codigo(e: Exception) -> str:
    texto = str(e)
    return texto.split(": ", 1)[1] if texto.startswith("RSP-") and ": " in texto else texto


def _descrever(e: Exception) -> dict[str, Any] | None:
    """Erro conhecido da biblioteca em {code, message, hint}; None para o que é bug."""
    if isinstance(e, PolicyError):
        return _erro_rsp(
            e.code,
            f"a opção {e.option} não é permitida.",
            e.alternative,
            option=e.option,
            reason=e.reason,
            alternative=e.alternative,
        )
    if isinstance(e, RobotsUnavailable):
        return _erro_rsp(e.code, _sem_codigo(e), "confira a rede e o proxy; o site não negou nada.")
    if isinstance(e, RobotsDenied):
        dica = "o raspador sempre respeita o robots.txt; peça acesso ao dono do site."
        return _erro_rsp(e.code, _sem_codigo(e), dica)
    if isinstance(e, http.InternalAddressBlocked):
        # URL inicial interna: só cai aqui sem --allow-private (com a flag a checagem nem roda)
        dica = "endereço interno só com o painel iniciado por `raspador ui --allow-private`."
        return _erro_rsp(e.code, _sem_codigo(e), dica)
    if isinstance(e, http.RedirectBlocked):
        dica = "redirect para endereço interno é sempre recusado, mesmo com a rede privada liberada; use a URL final."
        return _erro_rsp(e.code, _sem_codigo(e), dica)
    if isinstance(e, http.InvalidURL | InvalidSelector | InvalidProxy | http.ResponseTooLarge | BrowserUnavailable):
        return _erro_rsp(getattr(e, "code", None), _sem_codigo(e))
    if isinstance(e, CurlError | RequestException | OSError):
        return _erro_rsp("RSP-N001", f"falha de rede ({type(e).__name__}).", "confira a conexão e o proxy.")
    try:
        from playwright.sync_api import Error as PlaywrightError
    except ImportError:  # pragma: no cover - playwright vem com scrapling[fetchers]
        return None
    if isinstance(e, PlaywrightError):
        return _erro_rsp("RSP-B002", f"o navegador não carregou a página ({type(e).__name__}).")
    return None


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


class Painel:
    """Handler puro: `handle(método, caminho, headers, corpo) -> Resposta`. O servidor só faz o transporte."""

    def __init__(
        self, port: int, token: str | None = None, contact: str | None = None, allow_private: bool = False
    ) -> None:
        self.port = port
        self.token = token or secrets.token_urlsafe(32)
        self.contact = contact
        self.allow_private = allow_private
        self._hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if port == 80:  # o navegador omite a porta padrão no Host e no Origin
            self._hosts |= {"127.0.0.1", "localhost"}
        self._origins = {f"http://{h}" for h in self._hosts}
        self._navegador = threading.Lock()  # Playwright síncrono: um navegador por vez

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
        rotas = {"/api/info": self._info, "/api/ler": self._ler, "/api/politica": self._politica}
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
            "allow_private": self.allow_private,
            "limites": {"max_chars": list(MAX_CHARS), "timeout": list(TIMEOUT_S)},
        }

    def _ler(self, dados: dict[str, Any]) -> dict[str, Any]:
        desconhecidos = set(dados) - {"url", "css_selector", "js", "pierce_shadow", "formato", "max_chars", "timeout"}
        if desconhecidos:
            raise EntradaInvalida(f"campos desconhecidos: {', '.join(sorted(desconhecidos))}")
        if "url" not in dados:
            raise EntradaInvalida("url é obrigatória")
        url = _campo(dados, "url", str, "")
        selector = _campo(dados, "css_selector", (str, type(None)), None) or None
        js = _campo(dados, "js", bool, False)
        pierce = _campo(dados, "pierce_shadow", bool, False)
        formato = _campo(dados, "formato", str, "markdown")
        max_chars = _faixa("max_chars", _campo(dados, "max_chars", int, 20_000), MAX_CHARS)
        timeout = _faixa("timeout", _campo(dados, "timeout", int, 30), TIMEOUT_S)
        if formato not in FORMATOS:
            raise EntradaInvalida(f"formato precisa ser um de {', '.join(FORMATOS)}")
        if pierce and not js:
            raise EntradaInvalida("pierce_shadow só vale com js=true (navegador)")

        inicio = time.monotonic()
        try:
            http.check_url(url)
            check_selector(selector)
            if not self.allow_private:
                http.check_public_url(url)
            if js:
                # um navegador por vez, sem fila: uma página que prende o navegador não trava os próximos pedidos
                if not self._navegador.acquire(blocking=False):
                    return _erro_rsp(None, "o navegador está ocupado com outra leitura.", "tente de novo em instantes.")
                try:
                    # public_target: o alvo é conferido de novo no IP que o proxy de saída vai usar (rebinding)
                    with _browser_session()(self.contact, allow_private=self.allow_private, public_target=True) as b:
                        page = b.fetch(url, timeout=timeout * 1000, pierce_shadow=pierce)
                finally:
                    self._navegador.release()
            else:
                page = http.get(url, contact=self.contact, timeout=timeout)
        except Exception as e:
            descrito = _descrever(e)
            if descrito is None:
                raise
            return descrito
        ms = round((time.monotonic() - inicio) * 1000)
        status = int(getattr(page, "status", 0) or 0)
        final = str(getattr(page, "url", url) or url)
        if status >= 400:
            hint = "o raspador não contorna bloqueios." if status in {401, 403, 407, 429} else None
            return _erro_rsp(f"RSP-H{status}", f"o servidor respondeu HTTP {status} em {final}.", hint)
        base = {"ok": True, "status": status, "url_final": final, "ms": ms}
        headers = getattr(page, "headers", None) or {}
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


def make_server(port: int = 0, contact: str | None = None, allow_private: bool = False) -> _Servidor:
    """Servidor no loopback. Porta 0 escolhe uma livre; o painel é montado com a porta real."""
    srv = _Servidor(("127.0.0.1", port), _Handler)
    srv.painel = Painel(port=srv.server_address[1], contact=contact, allow_private=allow_private)
    return srv


def open_url(painel: Painel) -> str:
    return f"http://127.0.0.1:{painel.port}/#token={painel.token}"
