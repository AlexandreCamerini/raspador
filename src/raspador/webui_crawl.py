"""Crawl do painel (`raspador ui`): um spider genérico embutido, um job por vez, com checkpoint para pausar e retomar.

A página nunca manda código, caminho de módulo nem caminho de crawldir. O checkpoint do upstream é pickle: um caminho
escolhido pela página viraria execução de código. Por isso:

- o spider é uma classe montada aqui, com uma lista branca de campos (URL inicial, seletores, limite de páginas e
  ritmo), e passa pela mesma checagem de política de um spider do usuário (`__init_subclass__`). Sem
  `policy_override`: o crawl do painel nunca anda abaixo do ritmo mínimo;
- o domínio fica travado no host da URL inicial (`allowed_domains`) e o robots.txt vale sempre: a página não tem campo
  para desligá-lo;
- cada link a seguir passa por `check_public_url` antes de entrar na fila, a menos que o painel tenha subido com
  `--allow-private`; redirect para endereço interno é recusado pela biblioteca em qualquer caso;
- o diretório de cada job é criado pelo servidor (`<base>/<id>`, id hexadecimal gerado aqui, 0700 via
  `secure_crawldir`). A base é um diretório temporário da execução, ou o `--crawl-dir` de quem iniciou o painel;
- um job roda numa thread própria com o seu event loop. Pausar e cancelar entram no loop por
  `call_soon_threadsafe`; o estado que a API lê é copiado sob lock.

Só HTTP (sem navegador) no crawl: o painel testa extração, não substitui um spider de produção.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urldefrag, urljoin, urlsplit

from raspador import erros, http
from raspador._render import check_selector
from raspador.crawldir import secure_crawldir
from raspador.robots import RobotsUnavailable

log = logging.getLogger("raspador.webui")

MAX_PAGINAS = (1, 500)
MAX_CAMPOS = 20
MAX_SELETOR = 500
MAX_ITENS = 5000  # por job, em memória e em disco
MAX_ITENS_POR_PAGINA = 500
MAX_VALOR = 2000  # caracteres por campo extraído
MAX_ERROS = 200
MAX_LOTE = 500  # itens por resposta de estado
MAX_LOTE_BYTES = 1_000_000  # e no máximo ~1 MB de itens por resposta
MAX_BYTES_ITENS = 20_000_000  # itens por job (JSON), em memória e em disco
CHECKPOINT_S = 30.0
_NOME_CAMPO = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,39}$")
_ID = re.compile(r"^[0-9a-f]{12}$")
CAMPOS = frozenset(
    {
        "url",
        "seguir",
        "item",
        "campos",
        "max_paginas",
        "download_delay",
        "concurrent_requests_per_domain",
        "crawl_strategy",
    }
)

Status = Literal["rodando", "pausando", "pausado", "concluido", "cancelado", "erro"]
ATIVOS = frozenset({"rodando", "pausando"})


class EntradaInvalida(ValueError):
    """Corpo da API fora do formato: erro do chamador, HTTP 400."""


class Recusa(Exception):
    """Pedido válido que o estado atual não deixa atender (job ocupado, inexistente, já terminado)."""

    def __init__(self, code: str, message: str, hint: str | None = None, status: int = 409) -> None:
        super().__init__(message)
        self.code, self.message, self.hint, self.status = code, message, hint, status


# --- configuração ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ConfigCrawl:
    url: str
    seguir: str | None = None
    item: str | None = None
    campos: tuple[tuple[str, str], ...] = ()
    max_paginas: int = 50
    download_delay: float = 1.0
    concurrent_requests_per_domain: int = 1
    crawl_strategy: str = "bfs"

    def seletores(self) -> list[str]:
        return [s for s in (self.seguir, self.item, *(x for _, x in self.campos)) if s]

    def para_json(self) -> dict[str, Any]:
        d = asdict(self)
        d["campos"] = [{"nome": n, "seletor": s} for n, s in self.campos]
        return d


def _texto_opcional(dados: dict[str, Any], nome: str) -> str | None:
    valor = dados.get(nome)
    if valor is None:
        return None
    if not isinstance(valor, str):
        raise EntradaInvalida(f"{nome} precisa ser texto")
    valor = valor.strip()
    if len(valor) > MAX_SELETOR:
        raise EntradaInvalida(f"{nome} acima de {MAX_SELETOR} caracteres")
    return valor or None


def _numero(dados: dict[str, Any], nome: str, tipos: tuple[type, ...], padrao: Any) -> Any:
    valor = dados.get(nome, padrao)
    if isinstance(valor, bool) or not isinstance(valor, tipos):
        raise EntradaInvalida(f"{nome} precisa ser número")
    return valor


def validar_config(dados: dict[str, Any]) -> ConfigCrawl:
    """Só forma e limites; a política (ritmo, estratégia) é checada pela classe do spider, com código RSP."""
    desconhecidos = set(dados) - CAMPOS
    if desconhecidos:
        raise EntradaInvalida(f"campos desconhecidos: {', '.join(sorted(desconhecidos))}")
    url = dados.get("url")
    if not isinstance(url, str) or not url.strip():
        raise EntradaInvalida("url é obrigatória")
    try:
        netloc = urlsplit(url.strip()).netloc
    except ValueError:
        netloc = ""
    if "@" in netloc:
        # a URL vai para job.json, checkpoint, itens e API: credencial nela vazaria em todos
        raise EntradaInvalida("a URL do crawl não pode ter usuário ou senha")
    seguir = _texto_opcional(dados, "seguir")
    item = _texto_opcional(dados, "item")
    brutos = dados.get("campos", [])
    if not isinstance(brutos, list) or len(brutos) > MAX_CAMPOS:
        raise EntradaInvalida(f"campos precisa ser uma lista de até {MAX_CAMPOS} itens")
    campos: list[tuple[str, str]] = []
    for c in brutos:
        if not isinstance(c, dict) or set(c) != {"nome", "seletor"}:
            raise EntradaInvalida("cada campo precisa ser {nome, seletor}")
        nome, seletor = c["nome"], c["seletor"]
        if not isinstance(nome, str) or not _NOME_CAMPO.match(nome) or nome.startswith("_"):
            raise EntradaInvalida("nome de campo: letras, números, _ e -, até 40, sem começar com _")
        if not isinstance(seletor, str) or not seletor.strip() or len(seletor) > MAX_SELETOR:
            raise EntradaInvalida(f"seletor do campo {nome} vazio ou acima de {MAX_SELETOR} caracteres")
        if any(nome == n for n, _ in campos):
            raise EntradaInvalida(f"campo repetido: {nome}")
        campos.append((nome, seletor.strip()))
    max_paginas = _numero(dados, "max_paginas", (int,), 50)
    if not MAX_PAGINAS[0] <= max_paginas <= MAX_PAGINAS[1]:
        raise EntradaInvalida(f"max_paginas precisa estar entre {MAX_PAGINAS[0]} e {MAX_PAGINAS[1]}")
    delay = _numero(dados, "download_delay", (int, float), 1.0)
    slots = _numero(dados, "concurrent_requests_per_domain", (int,), 1)
    estrategia = dados.get("crawl_strategy", "bfs")
    if not isinstance(estrategia, str):
        raise EntradaInvalida("crawl_strategy precisa ser texto")
    return ConfigCrawl(
        url=url.strip(),
        seguir=seguir,
        item=item,
        campos=tuple(campos),
        max_paginas=max_paginas,
        download_delay=float(delay),
        concurrent_requests_per_domain=slots,
        crawl_strategy=estrategia,
    )


def validar_id(job_id: Any) -> str:
    """Id opaco gerado pelo servidor: 12 hexadecimais minúsculos, nunca caminho."""
    if not isinstance(job_id, str) or not _ID.fullmatch(job_id):
        raise EntradaInvalida("id de job inválido")
    return job_id


def checar_alvo(cfg: ConfigCrawl, allow_private: bool) -> None:
    """Guardas de URL e seletor antes de criar job ou diretório: erro de uso sai na hora, sem thread."""
    http.check_url(cfg.url)
    for seletor in cfg.seletores():
        check_selector(seletor)
    if not allow_private:
        http.check_public_url(cfg.url)


# --- extração --------------------------------------------------------------------------------------------------


def _texto(el: Any) -> str:
    return " ".join(str(el.get_all_text(strip=True)).split())


_ATTR_URL = re.compile(r"::attr\((?:href|src)\)\s*$")


def _valor(bloco: Any, seletor: str, base: str = "") -> str | None:
    achados = bloco.css(seletor)
    if not achados:
        return None
    # `::text` e `::attr(x)` devolvem texto; seletor de elemento devolve o texto visível dele, não o HTML
    valor = achados.get() if "::" in seletor else _texto(achados[0])
    if valor is None:
        return None
    valor = str(valor)
    if base and _ATTR_URL.search(seletor):
        valor = urljoin(base, valor.strip())  # link relativo vira endereço completo, utilizável fora do site
    return valor[:MAX_VALOR]


def extrair(response: Any, cfg: ConfigCrawl) -> list[dict[str, Any]]:
    blocos = list(response.css(cfg.item))[:MAX_ITENS_POR_PAGINA] if cfg.item else [response]
    itens: list[dict[str, Any]] = []
    for bloco in blocos:
        if cfg.campos:
            item: dict[str, Any] = {nome: _valor(bloco, sel, str(response.url)) for nome, sel in cfg.campos}
        elif cfg.item:
            item = {"texto": _texto(bloco)[:MAX_VALOR]}
        else:
            titulo = response.css("title::text").get()
            item = {"titulo": None if titulo is None else str(titulo).strip()[:MAX_VALOR]}
        item["_url"] = str(response.url)
        itens.append(item)
    return itens


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


# --- job -------------------------------------------------------------------------------------------------------


@dataclass
class Job:
    id: str
    cfg: ConfigCrawl
    dir: Path
    status: Status = "rodando"
    criado: float = field(default_factory=time.time)
    terminado: float | None = None
    paginas: int = 0
    agendadas: int = 1
    vistos: set[str] = field(default_factory=set)
    itens: list[dict[str, Any]] = field(default_factory=list)
    itens_descartados: int = 0
    bytes_itens: int = 0
    allow_private: bool = False  # com que liberação o job foi criado (o checkpoint guarda requests já checados)
    egress: str = "direto"  # impressão da saída de rede (proxy sem senha, em hash) com que o job começou
    erros: list[dict[str, Any]] = field(default_factory=list)
    recusados: int = 0
    robots_inacessiveis: int = 0  # robots.txt não lido (rede, proxy, 5xx): site fechado, mas o site não negou nada
    ultima_url: str | None = None
    stats: dict[str, int] = field(default_factory=dict)
    pedido: Literal["pausar", "cancelar"] | None = None
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    loop: asyncio.AbstractEventLoop | None = field(default=None, repr=False)
    tarefa: asyncio.Task[Any] | None = field(default=None, repr=False)
    spider: Any = field(default=None, repr=False)
    thread: threading.Thread | None = field(default=None, repr=False)

    def erro(self, f: erros.Falha, url: str | None = None) -> None:
        with self.lock:
            novo = {"code": f.code, "message": f.message, "hint": f.hint, "url": url}
            if len(self.erros) < MAX_ERROS and novo not in self.erros:
                self.erros.append(novo)

    def resumo(self) -> dict[str, Any]:
        with self.lock:
            return self._resumo()

    def _resumo(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "status": self.status,
            "url": self.cfg.url,
            "criado": self.criado,
            "terminado": self.terminado,
            "paginas": self.paginas,
            "max_paginas": self.cfg.max_paginas,
            "itens": len(self.itens),
            "erros": len(self.erros),
            "retomavel": self.status == "pausado",
        }

    def estado(self, desde: int) -> dict[str, Any]:
        with self.lock:
            return {
                **self._resumo(),
                "config": self.cfg.para_json(),
                "agendadas": self.agendadas,
                "recusados": self.recusados,
                "ultima_url": self.ultima_url,
                "stats": dict(self.stats),
                "itens_descartados": self.itens_descartados,
                "lista_erros": list(self.erros),
                "desde": desde,
                "lote": _lote(self.itens, desde),
            }

    def _salvar_meta(self) -> None:
        """job.json: o suficiente para listar e retomar depois de reiniciar o painel (com --crawl-dir)."""
        with self.lock:
            meta = {
                "id": self.id,
                "config": self.cfg.para_json(),
                "status": self.status,
                "criado": self.criado,
                "terminado": self.terminado,
                "paginas": self.paginas,
                "agendadas": self.agendadas,
                "vistos": sorted(self.vistos),
                "recusados": self.recusados,
                "allow_private": self.allow_private,
                "egress": self.egress,
            }
        tmp = self.dir / "job.json.tmp"
        with _abrir_privado(tmp, "w") as f:
            f.write(json.dumps(meta, ensure_ascii=False))
        tmp.replace(self.dir / "job.json")

    def _anexar_itens(self, itens: list[dict[str, Any]]) -> None:
        linhas: list[str] = []
        with self.lock:
            for it in itens:
                linha = json.dumps(it, ensure_ascii=False)
                if len(self.itens) >= MAX_ITENS or self.bytes_itens + len(linha) > MAX_BYTES_ITENS:
                    self.itens_descartados += 1
                    continue
                self.itens.append(it)
                self.bytes_itens += len(linha)
                linhas.append(linha)
        if linhas:
            with _abrir_privado(self.dir / "items.jsonl", "a") as f:
                for linha in linhas:
                    f.write(linha + "\n")


def impressao_egress(proxy: str | None) -> str:
    """Identidade da saída de rede sem a senha: "direto" ou hash de esquema, usuário, host e porta do proxy (a mesma
    normalização do egress por domínio do spider). Vai para o job.json; a URL do proxy não vai."""
    if not proxy:
        return "direto"
    p = urlsplit(proxy)
    chave = f"{p.scheme.lower()}://{p.username or ''}@{(p.hostname or '').lower()}:{p.port or ''}"
    return "proxy:" + hashlib.sha256(chave.encode()).hexdigest()[:16]


def _classe_spider(job: Job, contact: str | None, allow_private: bool, proxy: str | None = None) -> type:
    from raspador.spiders import Spider

    cfg = job.cfg
    host = _host(cfg.url)

    async def parse(self: Any, response: Any) -> Any:
        url = str(response.url)
        with job.lock:
            job.paginas += 1
            job.ultima_url = url
        _copiar_stats(job, self)
        for item in extrair(response, cfg):
            yield item
        if not cfg.seguir:
            return
        for el in list(response.css(cfg.seguir)):
            href = el.attrib.get("href") if hasattr(el, "attrib") else None
            if not href:
                continue
            alvo = urldefrag(urljoin(url, str(href)))[0]
            if urlsplit(alvo).scheme not in ("http", "https") or _host(alvo) != host:
                continue
            with job.lock:
                if alvo in job.vistos:
                    continue
                if job.agendadas >= cfg.max_paginas:
                    return
                job.vistos.add(alvo)
                job.agendadas += 1
            if not allow_private:
                try:
                    await asyncio.to_thread(http.check_public_url, alvo)
                except Exception as e:
                    f = erros.descrever(e, "ui")
                    if f is None:
                        raise
                    with job.lock:
                        job.recusados += 1
                        job.agendadas -= 1
                    job.erro(f, alvo)
                    continue
            yield response.follow(alvo)

    async def on_error(self: Any, request: Any, error: Exception) -> None:
        f = erros.descrever(error, "ui")
        if f is not None:
            job.erro(f, getattr(request, "url", None))
        else:
            log.warning("erro inesperado no crawl do painel: %r", error)

    def on_robots_unavailable(self: Any, url: str, reason: str) -> None:
        with job.lock:
            job.robots_inacessiveis += 1
        f = erros.descrever(RobotsUnavailable(url, reason), "ui")
        if f is not None:
            job.erro(f, url)

    async def on_start(self: Any, resuming: bool = False) -> None:
        await Spider.on_start(self, resuming=resuming)
        # o engine zera o pedido de pausa no começo do crawl(): uma pausa pedida antes disso se perderia
        with job.lock:
            pausar = job.pedido == "pausar"
        if pausar:
            self.pause()

    async def on_close(self: Any) -> None:
        _copiar_stats(job, self)  # o engine ainda existe aqui; depois do stream, não
        await Spider.on_close(self)

    attrs: dict[str, Any] = {
        "name": "painel",
        "start_urls": [cfg.url],
        "allowed_domains": {host},
        "contact": contact,
        "download_delay": cfg.download_delay,
        "concurrent_requests_per_domain": cfg.concurrent_requests_per_domain,
        "crawl_strategy": cfg.crawl_strategy,
        "parse": parse,
        "on_error": on_error,
        "on_robots_unavailable": on_robots_unavailable,
        "on_start": on_start,
        "on_close": on_close,
    }
    if proxy:

        def configure_sessions(self: Any, manager: Any) -> None:
            # proxy fixo da sessão: robots.txt e páginas saem pelo mesmo egress; o spider recusa proxy por request
            manager.add("default", http.spider_session(contact=contact, proxy=proxy))

        attrs["configure_sessions"] = configure_sessions
    # a classe passa pelo __init_subclass__ do Spider: ritmo e estratégia fora da política viram PolicyError
    return type("PainelCrawl", (Spider,), attrs)


def checar_politica(cfg: ConfigCrawl) -> None:
    """Monta a classe sem rodar: ritmo e estratégia fora da política sobem como PolicyError, sem rede."""
    _classe_spider(Job(id="0" * 12, cfg=cfg, dir=Path()), None, False)


_STATS = (
    "requests_count",
    "failed_requests_count",
    "offsite_requests_count",
    "robots_disallowed_count",
    "blocked_requests_count",
    "items_scraped",
    "response_bytes",
)


def _copiar_stats(job: Job, spider: Any) -> None:
    with contextlib.suppress(RuntimeError):  # sem engine ativo (antes de começar ou já fechado)
        s = spider.stats
        with job.lock:
            job.stats = {k: int(getattr(s, k, 0) or 0) for k in _STATS}
            # o engine conta robots ilegível como negado; aqui os dois ficam separados (um é do site, o outro é rede)
            inacessiveis = min(job.robots_inacessiveis, job.stats["robots_disallowed_count"])
            job.stats["robots_disallowed_count"] -= inacessiveis
            job.stats["robots_unavailable_count"] = inacessiveis


class Gerente:
    """Jobs de crawl da execução do painel. Um ativo por vez."""

    def __init__(
        self,
        contact: str | None = None,
        allow_private: bool = False,
        base: str | Path | None = None,
        proxy: str | None = None,
    ) -> None:
        self.contact = contact
        self.proxy = proxy
        self.allow_private = allow_private
        self.persistente = base is not None
        if base is None:
            base = tempfile.mkdtemp(prefix="raspador-painel-")  # 0700 por construção
        self.base = secure_crawldir(base)
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        if self.persistente:
            self._carregar()

    # --- leitura ---

    def lista(self) -> list[dict[str, Any]]:
        with self._lock:
            jobs = sorted(self.jobs.values(), key=lambda j: j.criado, reverse=True)
        return [j.resumo() for j in jobs]

    def estado(self, job_id: Any, desde: Any = 0) -> dict[str, Any]:
        if isinstance(desde, bool) or not isinstance(desde, int) or desde < 0:
            raise EntradaInvalida("desde precisa ser inteiro >= 0")
        return self._job(job_id).estado(desde)

    def _job(self, job_id: Any) -> Job:
        validar_id(job_id)
        with self._lock:
            job = self.jobs.get(job_id)
        if job is None:
            raise Recusa("RSP-I004", f"não há job de crawl {job_id} nesta execução do painel.", None, 404)
        return job

    def _ativo(self) -> Job | None:
        with self._lock:
            return next((j for j in self.jobs.values() if j.status in ATIVOS), None)

    # --- comandos ---

    def iniciar(self, cfg: ConfigCrawl) -> dict[str, Any]:
        checar_alvo(cfg, self.allow_private)
        job_id = secrets.token_hex(6)
        job = Job(
            id=job_id,
            cfg=cfg,
            dir=self.base / job_id,
            vistos={urldefrag(cfg.url)[0]},
            allow_private=self.allow_private,
            egress=impressao_egress(self.proxy),
        )
        _classe_spider(job, self.contact, self.allow_private, self.proxy)  # política antes de reservar o slot
        with self._lock:
            if any(j.status in ATIVOS for j in self.jobs.values()):
                raise Recusa("RSP-I002", "já há um crawl rodando.", "pause ou cancele o atual antes de iniciar outro.")
            self.jobs[job_id] = job
        secure_crawldir(job.dir)
        job._salvar_meta()
        self._disparar(job)
        return job.resumo()

    def retomar(self, job_id: Any) -> dict[str, Any]:
        job = self._job(job_id)
        if job.allow_private and not self.allow_private:
            # o checkpoint guarda requests checados sob --allow-private; reproduzi-los aqui furaria a guarda
            raise Recusa(
                "RSP-I005",
                f"o job {job.id} foi criado com --allow-private e este painel não tem a flag.",
                "retome num painel iniciado com `raspador ui --allow-private`, ou inicie outro crawl.",
            )
        if job.egress != impressao_egress(self.proxy):
            # o spider garante um egress por domínio só dentro de um run: retomar por outra saída seria trocar de
            # proxy depois de um bloqueio (o mesmo que o RSP-P006 recusa dentro do run)
            raise Recusa(
                "RSP-I005",
                f"o job {job.id} começou por outra saída de rede (proxy ou conexão direta) e não pode mudar no meio.",
                "retome num painel iniciado com o mesmo --proxy (ou sem, se começou sem), ou inicie outro crawl.",
            )
        checar_alvo(job.cfg, self.allow_private)
        with self._lock, job.lock:  # sempre nesta ordem: gerente, depois job
            if any(j.status in ATIVOS for j in self.jobs.values()):
                raise Recusa("RSP-I002", "já há um crawl rodando.", "pause ou cancele o atual antes de retomar outro.")
            if job.status != "pausado":
                raise Recusa("RSP-I005", f"o job {job.id} está {job.status}, não pausado.", None)
            job.status, job.pedido, job.terminado = "rodando", None, None
        self._disparar(job)
        return job.resumo()

    def pausar(self, job_id: Any) -> dict[str, Any]:
        return self._parar(job_id, "pausar")

    def cancelar(self, job_id: Any) -> dict[str, Any]:
        job = self._job(job_id)
        with self._lock, job.lock:
            if job.status == "pausado":  # parado com checkpoint: cancelar só descarta a retomada
                job.status, job.terminado = "cancelado", time.time()
                pausado = True
            else:
                pausado = False
        if pausado:
            _descartar_checkpoint(job.dir)
            job._salvar_meta()
            return job.resumo()
        return self._parar(job_id, "cancelar")

    def _parar(self, job_id: Any, pedido: Literal["pausar", "cancelar"]) -> dict[str, Any]:
        job = self._job(job_id)
        with job.lock:
            if job.status not in ATIVOS:
                raise Recusa("RSP-I005", f"o job {job.id} está {job.status}, não rodando.", None)
            if pedido == "cancelar" or job.pedido != "cancelar":
                job.pedido = pedido
            if pedido == "pausar":
                job.status = "pausando"
            loop, tarefa, spider = job.loop, job.tarefa, job.spider
        if loop is not None:
            if pedido == "cancelar" and tarefa is not None:
                loop.call_soon_threadsafe(tarefa.cancel)
            elif spider is not None:
                loop.call_soon_threadsafe(_pedir_pausa, spider)
        return job.resumo()

    def encerrar(self, espera: float = 5.0) -> None:
        """Ctrl-C do painel: pausa o job ativo (checkpoint) e espera a thread um pouco. Sem --crawl-dir, a base é
        temporária desta execução e sai junto (checkpoint, itens e auditoria têm headers e dados do site)."""
        job = self._ativo()
        if job is not None:
            with contextlib.suppress(Recusa):
                self.pausar(job.id)
            if job.thread is not None:
                job.thread.join(espera)
        if not self.persistente and (job is None or job.thread is None or not job.thread.is_alive()):
            shutil.rmtree(self.base, ignore_errors=True)

    # --- execução ---

    def _disparar(self, job: Job) -> None:
        t = threading.Thread(target=self._rodar, args=(job,), name=f"crawl-{job.id}", daemon=True)
        job.thread = t
        t.start()

    def _rodar(self, job: Job) -> None:
        try:
            asyncio.run(self._crawl(job))
        except Exception:  # pragma: no cover - _crawl já trata; isto só evita thread morta sem rastro
            log.exception("erro inesperado no crawl do painel")
            with job.lock:
                job.status, job.terminado = "erro", time.time()

    async def _crawl(self, job: Job) -> None:
        job.loop = asyncio.get_running_loop()
        job.tarefa = asyncio.current_task()
        final: Status = "concluido"
        spider = None
        try:
            classe = _classe_spider(job, self.contact, self.allow_private, self.proxy)
            spider = classe(crawldir=job.dir, interval=CHECKPOINT_S)
            with job.lock:
                job.spider = spider
                pedido = job.pedido
            if pedido == "pausar":  # pausa pedida antes de o engine existir
                job.loop.call_soon(_pedir_pausa, spider)
            async for item in spider.stream():
                job._anexar_itens([item])
                _copiar_stats(job, spider)
            with job.lock:
                pedido = job.pedido
            if pedido == "pausar" and (job.dir / "checkpoint.pkl").exists():
                final = "pausado"
            elif pedido == "cancelar":
                final = "cancelado"
            else:
                with job.lock:
                    sem_robots = job.paginas == 0 and job.robots_inacessiveis > 0
                if sem_robots:
                    # nada foi buscado porque o robots.txt não veio: é falha de rede, não crawl concluído
                    final = "erro"
        except asyncio.CancelledError:
            final = "cancelado"
            with job.lock:
                job.pedido = "cancelar"
        except Exception as e:
            f = erros.descrever(e, "ui")
            if f is None:
                log.exception("erro inesperado no crawl do painel")
                f = erros.Falha("RSP-I006", "erro inesperado no crawl (bug); veja o terminal do painel.", None, "rede")
            job.erro(f, job.cfg.url)
            final = "erro"
        finally:
            if final != "pausado":
                # cancelado, concluído ou com erro não se retoma: o checkpoint periódico não pode ressuscitar o job
                _descartar_checkpoint(job.dir)
            with job.lock:
                job.status = final
                job.terminado = None if final == "pausado" else time.time()
                job.loop = job.tarefa = job.spider = None
            with contextlib.suppress(OSError):
                job._salvar_meta()

    def _carregar(self) -> None:
        """Jobs de execuções anteriores no --crawl-dir. Só diretórios com id do painel e job.json válido."""
        for d in sorted(self.base.iterdir()):
            if not _ID.fullmatch(d.name) or not d.is_dir() or d.is_symlink():
                continue
            try:
                secure_crawldir(d)
                meta = json.loads((d / "job.json").read_text())
                cfg_bruta = dict(meta["config"])
                cfg_bruta["campos"] = list(cfg_bruta.get("campos") or [])
                cfg = validar_config(cfg_bruta)
                job = Job(
                    id=d.name,
                    cfg=cfg,
                    dir=d,
                    criado=float(meta.get("criado") or 0),
                    terminado=meta.get("terminado"),
                    paginas=int(meta.get("paginas") or 0),
                    agendadas=int(meta.get("agendadas") or 1),
                    vistos={str(u) for u in meta.get("vistos") or []},
                    recusados=int(meta.get("recusados") or 0),
                )
                if meta.get("id") != d.name:
                    raise ValueError("id do job.json não confere com o diretório")
                salvo = meta.get("status")
                terminal = salvo in ("concluido", "cancelado", "erro")
                tem_ckpt = (d / "checkpoint.pkl").exists()
                job.status = "pausado" if tem_ckpt and not terminal else _status_salvo(salvo)
                job.allow_private = meta.get("allow_private") is True
                egress = meta.get("egress", "direto")  # job.json de antes do --proxy: só existia saída direta
                if not isinstance(egress, str):
                    raise ValueError("egress do job.json inválido")
                job.egress = egress
                job.itens, job.bytes_itens = _ler_itens(d / "items.jsonl")
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
                log.warning("job %s ignorado: %s", d.name, e)
                continue
            self.jobs[job.id] = job


def _abrir_privado(path: Path, modo: Literal["w", "a"]) -> Any:
    """0600 na criação, sem seguir link simbólico: itens e config ficam só para o dono, como o checkpoint."""
    flags = os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if modo == "w" else os.O_APPEND) | getattr(os, "O_NOFOLLOW", 0)
    return os.fdopen(os.open(path, flags, 0o600), modo, encoding="utf-8")


def _descartar_checkpoint(d: Path) -> None:
    for nome in ("checkpoint.pkl", "checkpoint.tmp"):
        with contextlib.suppress(FileNotFoundError):
            (d / nome).unlink()


def _lote(itens: list[dict[str, Any]], desde: int) -> list[dict[str, Any]]:
    lote: list[dict[str, Any]] = []
    total = 0
    for it in itens[desde : desde + MAX_LOTE]:
        total += len(json.dumps(it, ensure_ascii=False))
        if lote and total > MAX_LOTE_BYTES:
            break
        lote.append(it)
    return lote


def _pedir_pausa(spider: Any) -> None:
    with contextlib.suppress(RuntimeError):  # o engine pode ter acabado entre o pedido e a execução
        spider.pause()


def _status_salvo(valor: Any) -> Status:
    if valor in ("concluido", "cancelado", "erro"):
        return valor
    return "cancelado"  # rodando ou pausando sem checkpoint: a execução anterior caiu no meio


def _ler_itens(path: Path) -> tuple[list[dict[str, Any]], int]:
    itens: list[dict[str, Any]] = []
    total = 0
    if not path.exists():
        return itens, total
    with path.open(encoding="utf-8") as f:
        for linha in f:
            if len(itens) >= MAX_ITENS or total + len(linha) > MAX_BYTES_ITENS:
                break
            with contextlib.suppress(ValueError):
                item = json.loads(linha)
                if isinstance(item, dict):
                    itens.append(item)
                    total += len(linha)
    return itens, total
