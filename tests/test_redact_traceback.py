"""Traceback e `%r` de exceção nos logs do painel e do crawl não vazam credencial de URL/proxy.

O `Formatter` do `logging` monta o traceback depois da criação do registro; a mensagem já passava por `redact`,
o `exc_info` não.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest

from raspador import webui_crawl as wc
from raspador.webui import Painel

SEGREDO = "segredo"
MSG = f"falha em https://u:{SEGREDO}@ex.com/ via http://u:{SEGREDO}@proxy:8080"
PORTA = 8765
TOKEN = "t" * 43


class ErroDoProxyXyz(RuntimeError):
    pass


def _boom(*_a, **_kw):
    raise ErroDoProxyXyz(MSG)


def _checar(caplog: pytest.LogCaptureFixture) -> None:
    texto = caplog.text
    assert SEGREDO not in texto
    assert "ErroDoProxyXyz" in texto
    assert "***@" in texto


def _formatado(caplog: pytest.LogCaptureFixture) -> str:
    # o formatter do caplog é o que monta o traceback a partir do exc_info
    return "\n".join(logging.Formatter().format(r) for r in caplog.records)


def test_painel_log_exception_sem_segredo(monkeypatch, caplog):
    monkeypatch.setattr(Painel, "_info", _boom)
    p = Painel(port=PORTA, token=TOKEN)
    headers = {"Host": f"127.0.0.1:{PORTA}", "Content-Type": "application/json", "X-Raspador-Token": TOKEN}
    with caplog.at_level(logging.ERROR, logger="raspador.webui"):
        r = p.handle("POST", "/api/info", headers, b"{}")
    assert r.status == 500
    assert SEGREDO not in r.body.decode()
    _checar(caplog)
    assert "Traceback" in caplog.text  # a pilha continua


def test_crawl_rodar_log_exception_sem_segredo(caplog):
    async def crawl(job):
        raise ErroDoProxyXyz(MSG)

    ger = SimpleNamespace(_crawl=crawl)
    job = SimpleNamespace(lock=__import__("threading").Lock(), status="rodando", terminado=None)
    with caplog.at_level(logging.ERROR, logger="raspador.webui"):
        wc.Gerente._rodar(ger, job)  # type: ignore[arg-type]
    assert job.status == "erro"
    _checar(caplog)


def test_crawl_excecao_inesperada_log_sem_segredo(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(wc, "_classe_spider", _boom)
    cfg = wc.validar_config({"url": "https://example.com/"})
    job = wc.Job(id="a" * 12, cfg=cfg, dir=tmp_path)
    ger = object.__new__(wc.Gerente)
    ger.contact, ger.allow_private, ger.proxy = None, True, None
    with caplog.at_level(logging.ERROR, logger="raspador.webui"):
        asyncio.run(wc.Gerente._crawl(ger, job))
    assert job.status == "erro"
    _checar(caplog)


def test_crawl_on_error_repr_sem_segredo(tmp_path, caplog):
    cfg = wc.validar_config({"url": "https://example.com/"})
    job = wc.Job(id="b" * 12, cfg=cfg, dir=tmp_path)
    classe = wc._classe_spider(job, None, True)
    erro = ErroDoProxyXyz(MSG)
    with caplog.at_level(logging.WARNING, logger="raspador.webui"):
        asyncio.run(classe.on_error(None, SimpleNamespace(url="https://example.com/"), erro))
    assert SEGREDO not in caplog.text
    assert "ErroDoProxyXyz" in caplog.text


def test_traceback_encadeado_e_cache_do_exc_text(caplog):
    log = logging.getLogger("raspador.teste")
    try:
        try:
            raise ErroDoProxyXyz(MSG)
        except ErroDoProxyXyz as e:
            raise ValueError("outra") from e
    except ValueError:
        with caplog.at_level(logging.ERROR, logger="raspador.teste"):
            log.exception("x")
    assert SEGREDO not in _formatado(caplog)
    assert "ErroDoProxyXyz" in _formatado(caplog)


def test_logger_de_fora_do_namespace_nao_e_tocado(caplog):
    log = logging.getLogger("outra.lib")
    try:
        raise ErroDoProxyXyz(MSG)
    except ErroDoProxyXyz:
        with caplog.at_level(logging.ERROR, logger="outra.lib"):
            log.exception("x")
    assert SEGREDO in _formatado(caplog)
