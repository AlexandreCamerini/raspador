"""Storage do parsing adaptativo (contrato C1).

O padrão do upstream grava em `site-packages/scrapling/elements_storage.db`: some a cada reinstalação e é
compartilhado entre projetos. O raspador grava em `$RASPADOR_HOME/adaptive.db` (padrão `~/.raspador`).
Não usa `storage_args`: passado explicitamente, o upstream deixa de injetar a URL e todos os domínios
colidiriam na mesma chave.

Backend plugável: `configure(storage=Classe)` troca o SQLite por uma classe própria que herda `StorageSystemMixin`
do upstream. Ela recebe só a `url` da página e deve separar os dados por domínio (`self._get_base_url()`).
"""

from __future__ import annotations

import inspect
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from scrapling.core.storage import SQLiteStorageSystem, StorageSystemMixin
from scrapling.parser import Selector as _UpstreamSelector

_configured: Path | None = None
_backend: Any = None  # classe plugada, já embrulhada em lru_cache; None = SQLite do raspador


def home() -> Path:
    return Path(os.environ.get("RASPADOR_HOME") or Path.home() / ".raspador")


def path() -> Path:
    return _configured or home() / "adaptive.db"


def configure(db_path: str | Path | None = None, *, storage: type | None = None) -> Path | None:
    """Define onde o adaptativo grava. Vale para as próximas páginas parseadas.

    `db_path`: arquivo SQLite (padrão `$RASPADOR_HOME/adaptive.db`); volta ao SQLite se havia backend plugado.
    `storage`: classe própria que herda `scrapling.core.storage.StorageSystemMixin` e implementa `save`/`retrieve`.
    Recebe `url` no `__init__`; uma instância por URL. Thread-safety e isolamento por domínio são dela.
    Passe exatamente um dos dois.
    """
    global _configured, _backend
    if (db_path is None) == (storage is None):
        raise ValueError("passe db_path ou storage, um dos dois")
    if storage is not None:
        _backend = _wrap_backend(storage)
        RaspadorStorage.cache_clear()
        return None
    _configured = Path(db_path).expanduser().resolve()  # type: ignore[arg-type]
    _backend = None
    RaspadorStorage.cache_clear()
    return _configured


def reset() -> None:
    global _configured, _backend
    _configured = None
    _backend = None
    RaspadorStorage.cache_clear()


def _wrap_backend(cls: Any) -> Any:
    if not inspect.isclass(cls) or not issubclass(cls, StorageSystemMixin):
        raise TypeError("storage precisa ser uma classe que herda scrapling.core.storage.StorageSystemMixin")
    if inspect.isabstract(cls):
        raise TypeError(f"{cls.__name__} não implementa save/retrieve")

    # o upstream exige classe embrulhada em lru_cache e chama storage(storage_file=..., url=...)
    @lru_cache(64, typed=True)
    class Plugado(cls):  # type: ignore[misc, valid-type]
        def __init__(self, storage_file: str | None = None, url: str | None = None) -> None:
            cls.__init__(self, url=url)

    Plugado.__name__ = Plugado.__qualname__ = f"Plugado[{cls.__name__}]"
    return Plugado


def storage_class() -> Any:
    """Classe de storage em uso: a plugada por `configure(storage=...)` ou o SQLite do raspador."""
    return _backend or RaspadorStorage


def _ensure_parent(p: Path) -> None:
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)


@lru_cache(64, typed=True)
class RaspadorStorage(SQLiteStorageSystem.__wrapped__):  # type: ignore[name-defined, misc]
    """SQLite do upstream, no caminho do raspador. A chave continua (domínio, identifier)."""

    def __init__(self, storage_file: str | None = None, url: str | None = None) -> None:
        target = path()
        _ensure_parent(target)
        super().__init__(str(target), url)


def selector_config(adaptive: bool = True, **extra: Any) -> dict[str, Any]:
    """`selector_config` para sessões e requests: liga o adaptativo no storage do raspador."""
    return {"adaptive": adaptive, "storage": storage_class(), **extra}


class Selector(_UpstreamSelector):
    """`Selector` do Scrapling com o storage adaptativo do raspador por padrão."""

    def __init__(self, *args: Any, storage: Any = None, **kwargs: Any) -> None:
        super().__init__(*args, storage=storage or storage_class(), **kwargs)
