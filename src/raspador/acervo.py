"""Acervo local em DuckDB: guarda as páginas lidas pela pesquisa por tema para consultar depois, sem rede.

Um arquivo só: `$RASPADOR_HOME/acervo.duckdb` (padrão `~/.raspador/acervo.duckdb`); troque com `RASPADOR_ACERVO`
ou `--acervo`. Precisa do extra `[acervo]` (`pip install "raspador-compliant[acervo]"`).

Tabelas:
- `paginas`: uma linha por URL (chave). Guarda o texto da leitura bem-sucedida mais recente: uma leitura que falhou
  depois atualiza status e erro, mas não apaga o texto bom; uma leitura mais antiga que a guardada não a substitui.
- `pesquisas`: uma linha por gravação (consulta, provedor, quando, contagens).
- `aparicoes`: em que pesquisa e em que posição cada URL apareceu.
- `acervo_meta`: marca de formato e versão. Arquivo DuckDB com qualquer objeto que não seja do acervo (tabela, view,
  macro, sequência ou schema) é recusado antes de qualquer alteração.

Segurança e disco:
- A conexão abre com `enable_external_access=false` e sem autoload de extensão: o SQL não lê nem grava outro
  arquivo e não baixa nada. Todo valor entra por parâmetro, nunca concatenado no SQL.
- Pasta criada com 0700; arquivo e trava nascem 0600 (umask 077 só no instante em que o arquivo é criado). O WAL
  é recriado pelo DuckDB a cada gravação e recebe chmod 0600 logo depois do COMMIT: numa pasta aberta a outros
  usuários ele fica legível por milissegundos. Mantenha o acervo numa pasta 0700, como a padrão.
- O DuckDB comprime colunas de texto sozinho. Atualizar páginas deixa blocos livres que ele reaproveita mas não
  devolve ao disco; `compactar` reescreve o arquivo só com o que está vivo.

Concorrência: uma trava de processo serializa as threads do painel; entre processos, `<acervo>.lock` (flock)
é exclusiva para gravar e compactar e compartilhada para procurar e info. Quem não consegue a trava tenta de novo
por até `ESPERA_TRAVA` segundos e então falha com RSP-F005. A trava do raspador não protege contra outro programa
que abra o arquivo por fora; a trava do próprio DuckDB, sim, durante a abertura. Onde o flock não existe ou não
funciona (Windows, SMB, NFS sem lockd) ou o `.lock` não pode ser criado numa leitura (pasta sem escrita), fica só a
trava do DuckDB.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ACERVO_ENV = "RASPADOR_ACERVO"
NOME_PADRAO = "acervo.duckdb"
CODIGO = "RSP-F005"
FORMATO = "raspador-acervo"
VERSAO = 2  # 2: paginas.tentado_em (hora da última tentativa de leitura)
MAX_LINHAS = 500  # por gravação: a pesquisa traz no máximo 50; o resto é entrada malformada
MAX_TEXTO = 500_000  # caracteres por página, o mesmo teto de leitura do painel
MAX_TERMO = 200
ESPERA_TRAVA = 5.0  # segundos tentando de novo quando outro processo está com o acervo
MAX_IMPORTAR = 50_000  # linhas de um JSONL importado

# Arquivo novo: formato v1.2 (comprime texto longo com zstd; o padrão do DuckDB guarda texto longo sem compressão)
# e bloco de 16 KB (o padrão, 256 KB, faz um acervo pequeno ocupar alguns MB). Medido com 50 páginas de ~21 KB:
# 2,1 MB no padrão, 225 KB assim. Só vale na criação; arquivo existente mantém o formato dele.
_FORMATO = {"storage_compatibility_version": "v1.2.0", "default_block_size": "16384"}
_CONFIG = {
    "enable_external_access": False,
    "autoinstall_known_extensions": False,
    "autoload_known_extensions": False,
    **_FORMATO,
}
_TRAVA = threading.RLock()  # threads do mesmo processo (painel) compartilham a instância do DuckDB

_TABELAS = {"paginas", "pesquisas", "aparicoes"}
_COLUNAS_V1 = {
    "url",
    "dominio",
    "titulo",
    "descricao",
    "conteudo",
    "truncado",
    "ok",
    "status",
    "url_final",
    "erro_code",
    "erro_msg",
    "primeira_vez",
    "atualizado_em",
    "lido_em",
}
_COLUNAS = {
    "paginas": _COLUNAS_V1 | {"tentado_em"},
    "pesquisas": {"id", "consulta", "provedor", "coletado_em", "resultados", "lidas"},
    "aparicoes": {"pesquisa_id", "url", "posicao"},
    "acervo_meta": {"chave", "valor"},
}
_ESQUEMA = (
    """CREATE TABLE paginas (
        url VARCHAR PRIMARY KEY,
        dominio VARCHAR,
        titulo VARCHAR,
        descricao VARCHAR,
        conteudo VARCHAR,
        truncado BOOLEAN,
        ok BOOLEAN,
        status INTEGER,
        url_final VARCHAR,
        erro_code VARCHAR,
        erro_msg VARCHAR,
        primeira_vez TIMESTAMP,
        atualizado_em TIMESTAMP,
        lido_em TIMESTAMP,
        tentado_em TIMESTAMP
    )""",
    "CREATE SEQUENCE seq_pesquisas START 1",
    """CREATE TABLE pesquisas (
        id BIGINT PRIMARY KEY DEFAULT nextval('seq_pesquisas'),
        consulta VARCHAR,
        provedor VARCHAR,
        coletado_em TIMESTAMP,
        resultados INTEGER,
        lidas INTEGER
    )""",
    """CREATE TABLE aparicoes (
        pesquisa_id BIGINT,
        url VARCHAR,
        posicao INTEGER
    )""",
)
_META = "CREATE TABLE acervo_meta (chave VARCHAR PRIMARY KEY, valor VARCHAR)"

# Regras, nesta ordem de prioridade:
# - texto (conteudo, truncado, lido_em) só muda com leitura ok (lido_em não nulo) e lido_em >= o guardado;
# - ok, status e erro só mudam com uma tentativa de leitura (ok não nulo) tão ou mais recente que a última
#   (tentado_em; resultado só de busca não conta como tentativa);
# - só-busca (ok nulo) não toca em texto nem status; título e descrição vazios não apagam os guardados.
_UPSERT = """
INSERT INTO paginas (url, dominio, titulo, descricao, conteudo, truncado, ok, status, url_final, erro_code, erro_msg,
                     primeira_vez, atualizado_em, lido_em, tentado_em)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (url) DO UPDATE SET
    dominio = excluded.dominio,
    titulo = coalesce(nullif(excluded.titulo, ''), paginas.titulo),
    descricao = coalesce(nullif(excluded.descricao, ''), paginas.descricao),
    conteudo = CASE WHEN LEITURA_NOVA
                    THEN excluded.conteudo ELSE paginas.conteudo END,
    truncado = CASE WHEN LEITURA_NOVA
                    THEN excluded.truncado ELSE paginas.truncado END,
    ok = CASE WHEN NOVA_TENTATIVA
              THEN excluded.ok ELSE paginas.ok END,
    status = CASE WHEN NOVA_TENTATIVA
                  THEN excluded.status ELSE paginas.status END,
    url_final = CASE WHEN NOVA_TENTATIVA
                     THEN excluded.url_final ELSE paginas.url_final END,
    erro_code = CASE WHEN NOVA_TENTATIVA
                     THEN excluded.erro_code ELSE paginas.erro_code END,
    erro_msg = CASE WHEN NOVA_TENTATIVA
                    THEN excluded.erro_msg ELSE paginas.erro_msg END,
    lido_em = CASE WHEN LEITURA_NOVA
                   THEN excluded.lido_em ELSE paginas.lido_em END,
    primeira_vez = least(paginas.primeira_vez, excluded.primeira_vez),
    atualizado_em = greatest(paginas.atualizado_em, excluded.atualizado_em),
    tentado_em = greatest(paginas.tentado_em, excluded.tentado_em)
"""
_UPSERT = _UPSERT.replace(
    "LEITURA_NOVA", "excluded.lido_em IS NOT NULL AND (paginas.lido_em IS NULL OR excluded.lido_em >= paginas.lido_em)"
).replace(
    "NOVA_TENTATIVA",
    "excluded.ok IS NOT NULL AND (paginas.tentado_em IS NULL OR excluded.tentado_em >= paginas.tentado_em)",
)
_DICA_EM_USO = "outro processo está usando o acervo (painel, procurar, compactar ou outra gravação); tente de novo."


class ErroAcervo(Exception):
    """Falha conhecida do acervo: extra ausente, arquivo em uso, arquivo que não é acervo, entrada inválida.

    `uso` distingue erro de quem chamou (termo vazio, linha inválida) de problema com o arquivo."""

    code = CODIGO

    def __init__(self, mensagem: str, dica: str | None = None, *, uso: bool = False) -> None:
        self.mensagem, self.dica, self.uso = mensagem, dica, uso
        super().__init__(f"{CODIGO}: {mensagem}")


@dataclass(frozen=True)
class Gravacao:
    caminho: Path
    pesquisa_id: int
    resultados: int
    lidas: int
    novas: int
    atualizadas: int


@dataclass(frozen=True)
class Achado:
    url: str
    titulo: str
    dominio: str
    lido_em: datetime | None  # UTC, com fuso
    trecho: str


# --- arquivo, travas e conexão ------------------------------------------------------------------------------------


def caminho(valor: str | os.PathLike[str] | None = None) -> Path:
    """Arquivo do acervo: o informado, senão `RASPADOR_ACERVO`, senão `$RASPADOR_HOME/acervo.duckdb`."""
    from raspador.adaptive import home

    bruto = valor if valor not in (None, "") else os.environ.get(ACERVO_ENV) or home() / NOME_PADRAO
    p = Path(bruto).expanduser()  # type: ignore[arg-type]
    if p.exists() and p.is_dir():
        raise ErroAcervo(f"{p} é uma pasta; informe o arquivo, ex.: {p / NOME_PADRAO}.", uso=True)
    return p.resolve()


def _duckdb() -> Any:
    try:
        import duckdb
    except ImportError:
        raise ErroAcervo(
            "o acervo precisa do DuckDB, que não está instalado.",
            'instale com `pip install "raspador-compliant[acervo]"`.',
        ) from None
    return duckdb


def verificar_gravavel(arquivo: str | os.PathLike[str] | None = None) -> Path:
    """Checagem barata antes de um trabalho caro (a busca do `tema --salvar`): extra instalado, pasta gravável e,
    se o arquivo já existe, que ele é um acervo. Não cria nada."""
    _duckdb()
    p = caminho(arquivo)
    ancestral = p.parent
    while not ancestral.exists() and ancestral != ancestral.parent:
        ancestral = ancestral.parent
    if not ancestral.is_dir() or not os.access(ancestral, os.W_OK | os.X_OK):
        raise ErroAcervo(f"sem permissão para gravar o acervo em {p.parent}.", "use --acervo com outro caminho.")
    for f in (p, p.with_name(p.name + ".lock")):
        if f.exists() and not os.access(f, os.R_OK | os.W_OK):
            raise ErroAcervo(f"sem permissão para gravar em {f}.", "use --acervo com outro caminho.")
    if p.exists():
        with _conexao(p, so_leitura=True, vazio_ok=True):
            pass
    return p


def _primeira_linha(e: BaseException) -> str:
    return (str(e).strip().splitlines() or [type(e).__name__])[0][:200]


def _e_trava(e: BaseException) -> bool:
    return "lock" in str(e).lower()


@contextmanager
def _umask_privado() -> Iterator[None]:
    """Arquivo novo nasce 0600. O umask é do processo inteiro (outras threads do painel criando arquivo nesse
    instante também saem 0600), então só vale no connect que cria o arquivo."""
    if os.name != "posix":
        yield
        return
    antigo = os.umask(0o077)
    try:
        yield
    finally:
        os.umask(antigo)


def _privado(p: Path) -> None:
    for f in (p, p.with_name(p.name + ".wal")):
        try:
            if f.exists() and not f.is_symlink():
                f.chmod(0o600)
        except OSError:
            pass  # sistema de arquivos sem permissão POSIX: segue


@contextmanager
def _trava_arquivo(p: Path, exclusiva: bool) -> Iterator[bool]:
    """flock em `<acervo>.lock`, com novas tentativas por até ESPERA_TRAVA. Devolve se a trava foi obtida; sem fcntl
    (Windows), sem `.lock` acessível numa leitura ou com flock que não funciona, devolve False e fica só a do
    DuckDB."""
    try:
        import fcntl
    except ImportError:
        yield False
        return
    trava = p.with_name(p.name + ".lock")
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(trava, os.O_RDWR | os.O_CREAT | nofollow, 0o600)  # 0600: o umask só tira bits
    except OSError as e:
        fd = -1
        if not exclusiva:  # leitura numa pasta sem escrita: usa o .lock que existir, senão só a trava do DuckDB
            with contextlib.suppress(OSError):
                fd = os.open(trava, os.O_RDONLY | nofollow)
        if fd < 0 and exclusiva:
            raise ErroAcervo(f"não foi possível abrir a trava {trava}: {e.strerror or e}.") from None
    if fd < 0:
        yield False
        return
    try:
        modo = (fcntl.LOCK_EX if exclusiva else fcntl.LOCK_SH) | fcntl.LOCK_NB
        prazo = time.monotonic() + ESPERA_TRAVA
        espera = 0.05
        travado = True
        while True:
            try:
                fcntl.flock(fd, modo)
                break
            except BlockingIOError:
                if time.monotonic() >= prazo:
                    raise ErroAcervo(f"o acervo {p} está em uso por outro processo.", _DICA_EM_USO) from None
                time.sleep(espera)
                espera = min(espera * 2, 0.5)
            except OSError:  # sistema de arquivos sem flock (ENOLCK, ENOTSUP): fica a trava do DuckDB
                travado = False
                break
        try:
            yield travado
        finally:
            if travado:
                with contextlib.suppress(OSError):
                    fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _preparar_pasta(p: Path) -> None:
    pasta = p.parent
    if pasta.exists():
        return
    try:
        pasta.mkdir(parents=True, mode=0o700)
        pasta.chmod(0o700)
    except OSError as e:
        raise ErroAcervo(f"não foi possível criar a pasta {pasta}: {e.strerror or e}.") from None


def _abrir(duckdb: Any, p: Path, so_leitura: bool) -> Any:
    """duckdb.connect com novas tentativas enquanto outro programa segura a trava do DuckDB."""
    prazo = time.monotonic() + ESPERA_TRAVA
    espera = 0.05
    while True:
        try:
            if so_leitura or p.exists():
                return duckdb.connect(str(p), read_only=so_leitura, config=dict(_CONFIG))
            with _umask_privado():  # só na criação: o umask vale para o processo inteiro
                return duckdb.connect(str(p), read_only=so_leitura, config=dict(_CONFIG))
        except duckdb.IOException as e:
            if not _e_trava(e):
                raise ErroAcervo(f"não foi possível abrir o acervo {p}: {_primeira_linha(e)}.") from None
            if time.monotonic() >= prazo:
                raise ErroAcervo(f"o acervo {p} está em uso por outro processo.", _DICA_EM_USO) from None
            time.sleep(espera)
            espera = min(espera * 2, 0.5)
        except duckdb.Error as e:
            raise ErroAcervo(f"{p} não é um acervo DuckDB válido: {_primeira_linha(e)}.") from None


def _nao_e_acervo(p: Path, motivo: str) -> ErroAcervo:
    return ErroAcervo(
        f"{p} é um banco DuckDB, mas não é um acervo do raspador ({motivo}); nada foi alterado.",
        "aponte --acervo (ou RASPADOR_ACERVO) para outro arquivo.",
    )


_OBJETOS = """
SELECT 'tabela', schema_name, table_name FROM duckdb_tables() WHERE NOT internal AND database_name = current_database()
UNION ALL SELECT 'view', schema_name, view_name FROM duckdb_views()
    WHERE NOT internal AND database_name = current_database()
UNION ALL SELECT 'sequencia', schema_name, sequence_name FROM duckdb_sequences()
    WHERE database_name = current_database()
UNION ALL SELECT 'funcao', schema_name, function_name FROM duckdb_functions()
    WHERE NOT internal AND database_name = current_database()
UNION ALL SELECT 'tipo', schema_name, type_name FROM duckdb_types()
    WHERE NOT internal AND database_name = current_database()
UNION ALL SELECT 'schema', schema_name, '' FROM duckdb_schemas()
    WHERE NOT internal AND database_name = current_database() AND schema_name <> 'main'
"""


def _marcar(con: Any) -> None:
    con.execute(
        "INSERT INTO acervo_meta VALUES ('formato', ?), ('versao', ?) ON CONFLICT (chave) DO UPDATE SET valor = "
        "excluded.valor",
        [FORMATO, str(VERSAO)],
    )


def _transacao(con: Any, *sqls: str) -> None:
    con.execute("BEGIN TRANSACTION")
    try:
        for sql in sqls:
            con.execute(sql)
        _marcar(con)
        con.execute("COMMIT")
    except BaseException:
        _desfazer(con)
        raise


def _conferir_esquema(con: Any, p: Path, so_leitura: bool, vazio_ok: bool = False) -> None:
    """Arquivo vazio vira acervo; acervo (versão atual, anterior ou o formato inicial sem marca) segue, e na escrita é
    atualizado numa transação; qualquer outro conteúdo é recusado antes de qualquer DDL ou chmod."""
    objetos = {(tipo, esquema, nome) for tipo, esquema, nome in con.execute(_OBJETOS).fetchall()}
    if not objetos:
        if vazio_ok:
            return
        if so_leitura:
            raise ErroAcervo(f"o acervo {p} está vazio.", "grave uma pesquisa antes (raspador tema ... --salvar).")
        _transacao(con, *_ESQUEMA, _META)
        _privado(p)
        return
    esperados = {("tabela", "main", t) for t in _TABELAS} | {("sequencia", "main", "seq_pesquisas")}
    marcado = ("tabela", "main", "acervo_meta") in objetos
    estranhos = objetos - esperados - {("tabela", "main", "acervo_meta")}
    if estranhos:
        tipo, esquema, nome = sorted(estranhos)[0]
        raise _nao_e_acervo(p, f"tem {tipo} {esquema}.{nome}" if nome else f"tem o schema {esquema}")
    if not esperados <= objetos:
        raise _nao_e_acervo(p, "faltam tabelas do acervo")
    colunas: dict[str, set[str]] = {}
    for tabela, coluna in con.execute(
        "SELECT table_name, column_name FROM duckdb_columns() WHERE database_name = current_database() "
        "AND schema_name = 'main'"
    ).fetchall():
        colunas.setdefault(tabela, set()).add(coluna)
    versao = 1
    if marcado:
        if colunas.get("acervo_meta") != _COLUNAS["acervo_meta"]:
            raise _nao_e_acervo(p, "acervo_meta diferente")
        meta = dict(con.execute("SELECT chave, valor FROM acervo_meta").fetchall())
        if meta.get("formato") != FORMATO:
            raise _nao_e_acervo(p, "marca de formato diferente")
        try:
            versao = int(meta.get("versao") or 0)
        except ValueError:
            raise _nao_e_acervo(p, "versão ilegível") from None
        if versao > VERSAO:
            raise ErroAcervo(f"o acervo {p} é de uma versão mais nova do raspador (formato {versao}).")
        if versao < 1:
            raise _nao_e_acervo(p, "versão ilegível")
    for tabela in ("pesquisas", "aparicoes"):
        if colunas.get(tabela) != _COLUNAS[tabela]:
            raise _nao_e_acervo(p, f"colunas de {tabela} diferentes")
    pag = colunas.get("paginas")
    if pag == _COLUNAS_V1:
        versao = 1
    elif pag != _COLUNAS["paginas"]:
        raise _nao_e_acervo(p, "colunas de paginas diferentes")
    if so_leitura or (marcado and versao == VERSAO and pag == _COLUNAS["paginas"]):
        return
    # acervo de versão anterior: atualiza numa transação só, com a marca
    sqls: list[str] = [] if marcado else [_META]
    if pag == _COLUNAS_V1:
        sqls += [
            "ALTER TABLE paginas ADD COLUMN tentado_em TIMESTAMP",
            # no formato 1 a só-busca também avançava atualizado_em: para leitura ok, a melhor estimativa da última
            # tentativa é lido_em
            "UPDATE paginas SET tentado_em = CASE WHEN ok THEN coalesce(lido_em, atualizado_em) ELSE atualizado_em "
            "END WHERE ok IS NOT NULL",
        ]
    _transacao(con, *sqls)


def _desfazer(con: Any) -> None:
    """ROLLBACK que não esconde o erro original quando o DuckDB já abortou a transação."""
    with contextlib.suppress(Exception):
        con.execute("ROLLBACK")


@contextmanager
def _conexao(p: Path, *, so_leitura: bool = False, vazio_ok: bool = False) -> Iterator[Any]:
    """Conexão com o acervo, sob a trava de processo e a de arquivo. Todo erro do DuckDB ou de disco vira
    ErroAcervo; o que vem de fora (KeyboardInterrupt, bug) sobe."""
    duckdb = _duckdb()
    with _TRAVA:
        if so_leitura and not p.exists():
            dica = "grave uma pesquisa antes (raspador tema ... --salvar)."
            raise ErroAcervo(f"o acervo {p} ainda não existe.", dica)
        if not so_leitura:
            _preparar_pasta(p)
        with _trava_arquivo(p, exclusiva=not so_leitura):
            con = _abrir(duckdb, p, so_leitura)
            aceito = False  # arquivo de outro uso não leva chmod
            try:
                try:
                    _conferir_esquema(con, p, so_leitura, vazio_ok)
                    aceito = True
                    if not so_leitura:
                        _privado(p)  # acervo de versão anterior, criado 0644
                    yield con
                except duckdb.Error as e:
                    raise ErroAcervo(f"falha no acervo {p}: {_primeira_linha(e)}.") from None
                except OSError as e:
                    raise ErroAcervo(f"falha de disco no acervo {p}: {e.strerror or e}.") from None
                if not so_leitura:
                    with contextlib.suppress(duckdb.Error):  # o COMMIT já valeu; o checkpoint fica para o close
                        con.execute("CHECKPOINT")
            finally:
                with contextlib.suppress(Exception):
                    con.close()
                if aceito and not so_leitura:
                    _privado(p)


# --- normalização -------------------------------------------------------------------------------------------------


_MARCAS = frozenset(("Mn", "Mc", "Me"))


def _normalizar(texto: str) -> str:
    """A regra do SQL, `strip_accents(lower(x))` do DuckDB (utf8proc): minúscula caractere a caractere (sem a regra
    do sigma final do Python), decomposição, remoção de toda marca (Mn, Mc, Me) e recomposição (o hangul volta a
    sílaba). Não expande compatibilidade (ligadura, largura total), como o DuckDB. Conferido contra o DuckDB 1.5 em
    todos os code points de U+0020 a U+2FFFF: nenhuma diferença."""
    minusc = "".join(c.lower() for c in texto)
    sem = "".join(x for x in unicodedata.normalize("NFD", minusc) if unicodedata.category(x) not in _MARCAS)
    return unicodedata.normalize("NFC", sem)


def _norm_char(c: str) -> str:
    return _normalizar(c)


def _nfc(texto: str) -> str:
    return unicodedata.normalize("NFC", texto)


# --- entrada ------------------------------------------------------------------------------------------------------


def _texto(valor: Any, nome: str, teto: int) -> str:
    if valor is None:
        return ""
    if not isinstance(valor, str):
        raise ErroAcervo(f"campo {nome} precisa ser texto.", uso=True)
    # surrogate isolado (emoji cortado ao meio, válido no json do Python) não é UTF-8: o DuckDB recusaria a linha
    return _nfc(valor[:teto].encode("utf-8", "replace").decode("utf-8"))


def _quando(valor: Any, nome: str = "data") -> datetime:
    """ISO 8601 (com fuso) para UTC sem fuso, que é como o acervo guarda. Sem fuso, vale como UTC."""
    if isinstance(valor, datetime):
        d = valor
    elif valor is not None and valor != "" and not isinstance(valor, str):
        raise ErroAcervo(f"{nome} precisa ser data ISO 8601 em texto.", uso=True)
    elif isinstance(valor, str) and valor:
        try:
            d = datetime.fromisoformat(valor.replace("Z", "+00:00"))
        except ValueError:
            raise ErroAcervo(f"{nome} inválida: {valor[:40]!r}.", uso=True) from None
    else:
        d = datetime.now(UTC)
    try:
        if d.tzinfo is not None:
            d = d.astimezone(UTC)
    except (OverflowError, ValueError):
        raise ErroAcervo(f"{nome} fora do intervalo de datas: {str(valor)[:40]!r}.", uso=True) from None
    return d.replace(tzinfo=None, microsecond=0)


def _utc(d: datetime | None) -> datetime | None:
    return d.replace(tzinfo=UTC) if d is not None else None


def _url(valor: Any) -> str:
    url = _texto(valor, "url", 4096).strip()
    partes = urlsplit(url)
    try:
        host = partes.hostname
    except ValueError:
        host = None
    if partes.scheme.lower() not in ("http", "https") or not host:
        raise ErroAcervo(f"URL inválida no resultado: {url[:80]!r}.", uso=True)
    return url


def _linha(linha: Any, n: int, quando: datetime) -> tuple[str, int, dict[str, Any]]:
    if not isinstance(linha, Mapping):
        raise ErroAcervo("cada resultado precisa ser um objeto.", uso=True)
    url = _url(linha.get("url"))
    posicao = linha.get("posicao")
    posicao = posicao if isinstance(posicao, int) and not isinstance(posicao, bool) and 0 < posicao < 2**31 else n + 1
    ok = linha.get("ok")
    if ok is not None and not isinstance(ok, bool):
        raise ErroAcervo("campo ok precisa ser verdadeiro ou falso.", uso=True)
    bruto = linha.get("erro")
    erro: Mapping[str, Any] = bruto if isinstance(bruto, Mapping) else {}
    status = linha.get("status")
    status = status if isinstance(status, int) and not isinstance(status, bool) and 100 <= status <= 999 else None
    # corpo binário (PDF, imagem) no `tema`: falha sem código (o único caso em busca.py). Não é falha da página:
    # vale como resultado só de busca. Leitura ok sem texto (página vazia, ou binário exportado pelo painel) conta
    # como tentativa ok, mas não troca o texto guardado.
    if ok is False and not erro.get("code"):
        ok = None
    tem_texto = bool(ok and linha.get("conteudo"))
    # instante da leitura, se veio (painel); senão o da gravação
    lido = _quando(linha.get("lido_em"), "lido_em") if ok is not None and linha.get("lido_em") else quando
    return (
        url,
        posicao,
        {
            "titulo": _texto(linha.get("titulo"), "titulo", 1000),
            "descricao": _texto(linha.get("descricao"), "descricao", 5000),
            "conteudo": _texto(linha.get("conteudo"), "conteudo", MAX_TEXTO) if tem_texto else None,
            "truncado": bool(linha.get("truncado")) if tem_texto else None,
            "ok": ok,
            "status": status if ok is not None else None,
            "url_final": (_texto(linha.get("url_final"), "url_final", 4096) or None) if ok is not None else None,
            "erro_code": (_texto(erro.get("code"), "erro.code", 40) or None) if ok is False else None,
            "erro_msg": (_texto(erro.get("message"), "erro.message", 1000) or None) if ok is False else None,
            "lido": lido if tem_texto else None,  # instante do texto
            "tentado": lido if ok is not None else None,  # instante da tentativa de leitura
        },
    )


def _combinar(velho: dict[str, Any], novo: dict[str, Any]) -> dict[str, Any]:
    """Mesma URL duas vezes numa gravação: as regras do upsert entre as duas linhas. Texto da leitura ok mais nova;
    ok, status e erro da tentativa mais nova; título e descrição não vazios prevalecem."""

    def mais_nova(chave: str) -> dict[str, Any] | None:
        if novo[chave] is not None and (velho[chave] is None or novo[chave] >= velho[chave]):
            return novo  # empate: a linha posterior vence, como no upsert (>=)
        return velho if velho[chave] is not None else None

    tentativa = mais_nova("tentado")
    texto = mais_nova("lido")
    junto = dict(tentativa or novo)
    junto["titulo"] = novo["titulo"] or velho["titulo"]
    junto["descricao"] = novo["descricao"] or velho["descricao"]
    junto["conteudo"] = texto["conteudo"] if texto else None
    junto["truncado"] = texto["truncado"] if texto else None
    junto["lido"] = texto["lido"] if texto else None
    return junto


# --- operações ----------------------------------------------------------------------------------------------------


@dataclass
class _Preparo:
    consulta: str
    provedor: str
    quando: datetime
    urls: list[str]
    valores: list[tuple[Any, ...]]
    aparicoes: list[tuple[str, int]]
    lidas: int


def _preparar(
    consulta: str, provedor: str, linhas: Iterable[Mapping[str, Any]], coletado_em: str | datetime | None
) -> _Preparo:
    quando = _quando(coletado_em, "coletado_em")
    consulta = _texto(consulta, "consulta", 1000)
    provedor = _texto(provedor, "provedor", 200)
    vistos: dict[str, dict[str, Any]] = {}
    aparicoes: list[tuple[str, int]] = []
    for n, bruta in enumerate(linhas):
        if n >= MAX_LINHAS:
            raise ErroAcervo(f"mais de {MAX_LINHAS} resultados numa gravação.", uso=True)
        url, posicao, dados = _linha(bruta, n, quando)
        vistos[url] = _combinar(vistos[url], dados) if url in vistos else dados
        aparicoes.append((url, posicao))
    valores = [
        (
            url,
            (urlsplit(url).hostname or "").lower(),
            d["titulo"],
            d["descricao"],
            d["conteudo"],
            d["truncado"],
            d["ok"],
            d["status"],
            d["url_final"],
            d["erro_code"],
            d["erro_msg"],
            quando,
            d["tentado"] or quando,
            d["lido"],
            d["tentado"],
        )
        for url, d in vistos.items()
    ]
    lidas = sum(1 for d in vistos.values() if d["lido"] is not None)
    return _Preparo(consulta, provedor, quando, list(vistos), valores, aparicoes, lidas)


def _inserir(con: Any, prep: _Preparo) -> tuple[int, int]:
    """Dentro de uma transação aberta: grava a pesquisa e devolve (id, páginas que já existiam)."""
    existentes = 0
    if prep.urls:
        marcas = ",".join("?" * len(prep.urls))
        existentes = con.execute(f"SELECT count(*) FROM paginas WHERE url IN ({marcas})", prep.urls).fetchone()[0]
    pid = con.execute(
        "INSERT INTO pesquisas (consulta, provedor, coletado_em, resultados, lidas) VALUES (?, ?, ?, ?, ?) "
        "RETURNING id",
        [prep.consulta, prep.provedor, prep.quando, len(prep.aparicoes), prep.lidas],
    ).fetchone()[0]
    if prep.valores:
        con.executemany(_UPSERT, prep.valores)
        con.executemany("INSERT INTO aparicoes VALUES (?, ?, ?)", [(pid, u, pos) for u, pos in prep.aparicoes])
    return int(pid), int(existentes)


def _gravacao(p: Path, prep: _Preparo, pid: int, existentes: int) -> Gravacao:
    return Gravacao(p, pid, len(prep.aparicoes), prep.lidas, len(prep.urls) - existentes, existentes)


def gravar(
    consulta: str,
    provedor: str,
    linhas: Iterable[Mapping[str, Any]],
    coletado_em: str | datetime | None = None,
    arquivo: str | os.PathLike[str] | None = None,
) -> Gravacao:
    """Grava uma pesquisa. Cada linha tem o formato do JSONL do `raspador tema`: `url`, `posicao`, `titulo`,
    `descricao` e, se a página foi lida, `ok`, `status`, `url_final`, `erro`, `conteudo`, `truncado` e,
    opcionalmente, `lido_em` (instante da leitura; sem ele vale `coletado_em`).

    Linha sem `ok` é resultado só de busca (não lido): entra no acervo sem texto, e não apaga o texto de antes.
    Tudo é validado antes de abrir o arquivo: entrada inválida não grava nada."""
    prep = _preparar(consulta, provedor, linhas, coletado_em)
    p = caminho(arquivo)
    with _conexao(p) as con:
        con.execute("BEGIN TRANSACTION")
        try:
            pid, existentes = _inserir(con, prep)
            con.execute("COMMIT")
        except BaseException:
            _desfazer(con)
            raise
        _privado(p)  # o DuckDB recria o WAL no COMMIT com o umask do processo
    return _gravacao(p, prep, pid, existentes)


@dataclass(frozen=True)
class Importacao:
    gravacoes: list[Gravacao]
    puladas: int  # pesquisas (consulta, coletado_em) que já estavam no acervo


def importar(jsonl: str | os.PathLike[str], arquivo: str | os.PathLike[str] | None = None) -> Importacao:
    """Grava no acervo um JSONL do `raspador tema -o arquivo.jsonl`: uma pesquisa por (consulta, coletado_em).

    Serve para recuperar uma gravação que falhou (acervo em uso, disco cheio) sem refazer a busca. Valida o arquivo
    inteiro antes e grava tudo numa transação: ou entra tudo, ou nada. Pesquisa que já está no acervo (mesma consulta
    e mesmo coletado_em) é pulada, então importar de novo não duplica."""
    origem = Path(jsonl).expanduser()
    # agrupa pela chave já normalizada (consulta em NFC, data em UTC ao segundo), a mesma da deduplicação
    grupos: dict[tuple[str, datetime], list[dict[str, Any]]] = {}
    try:
        with origem.open("rb") as fh:
            for n, bruto in enumerate(fh, 1):
                if n > MAX_IMPORTAR:
                    raise ErroAcervo(f"{origem} tem mais de {MAX_IMPORTAR} linhas.", uso=True)
                onde = f"{origem}, linha {n}"
                try:
                    texto = bruto.decode("utf-8")
                except UnicodeDecodeError:
                    raise ErroAcervo(f"{onde}: não é texto UTF-8.", uso=True) from None
                if not texto.strip():
                    continue
                try:
                    linha = json.loads(texto)
                except ValueError:
                    raise ErroAcervo(f"{onde}: não é JSON.", uso=True) from None
                if not isinstance(linha, dict):
                    raise ErroAcervo(f"{onde}: não é um objeto.", uso=True)
                if not isinstance(linha.get("coletado_em"), str) or not linha["coletado_em"]:
                    raise ErroAcervo(
                        f"{onde}: sem coletado_em; sem ele não dá para saber se a pesquisa já está no acervo.",
                        uso=True,
                    )
                try:
                    chave = (_texto(linha.get("consulta"), "consulta", 1000), _quando(linha["coletado_em"]))
                    _linha(linha, 0, chave[1])  # valida já, com o número da linha na mensagem
                except ErroAcervo as e:
                    raise ErroAcervo(f"{onde}: {e.mensagem}", e.dica, uso=True) from None
                grupos.setdefault(chave, []).append(linha)
    except OSError as e:
        raise ErroAcervo(f"não foi possível ler {origem}: {e.strerror or e}.", uso=True) from None
    if not grupos:
        raise ErroAcervo(f"{origem} não tem resultados.", uso=True)
    provedor = f"importado de {origem.name}"
    preparos = [_preparar(consulta, provedor, linhas, quando) for (consulta, quando), linhas in grupos.items()]
    p = caminho(arquivo)
    gravacoes: list[Gravacao] = []
    puladas = 0
    with _conexao(p) as con:
        con.execute("BEGIN TRANSACTION")
        try:
            for prep in preparos:
                sql = "SELECT count(*) FROM pesquisas WHERE consulta = ? AND coletado_em = ?"
                ja = con.execute(sql, [prep.consulta, prep.quando]).fetchone()[0]
                if ja:
                    puladas += 1
                    continue
                gravacoes.append(_gravacao(p, prep, *_inserir(con, prep)))
            con.execute("COMMIT")
        except BaseException:
            _desfazer(con)
            raise
        _privado(p)
    return Importacao(gravacoes, puladas)


def procurar(termo: str, arquivo: str | os.PathLike[str] | None = None, limite: int = 20) -> list[Achado]:
    """Páginas do acervo que têm todas as palavras do termo, no título, na descrição ou no texto, sem diferenciar
    acento nem maiúscula. Título que casa vem antes; depois as lidas mais recentes."""
    termo = _texto(termo, "termo", MAX_TERMO)
    palavras = [w for w in _normalizar(termo).split() if w][:10]
    if not palavras:
        raise ErroAcervo("informe pelo menos uma palavra para procurar.", uso=True)
    limite = max(1, min(int(limite), 200))
    alvo = (
        "strip_accents(lower(coalesce(titulo, '') || ' ' || coalesce(descricao, '') || ' ' || coalesce(conteudo, '')))"
    )
    filtro = " AND ".join(f"contains({alvo}, ?)" for _ in palavras)
    titulo = "strip_accents(lower(coalesce(titulo, '')))"
    ordem = " + ".join(f"CASE WHEN contains({titulo}, ?) THEN 1 ELSE 0 END" for _ in palavras)
    sql = (
        f"SELECT url, titulo, dominio, lido_em, conteudo, descricao FROM paginas WHERE {filtro} "
        f"ORDER BY ({ordem}) DESC, lido_em DESC NULLS LAST, url LIMIT ?"
    )
    with _conexao(caminho(arquivo), so_leitura=True) as con:
        linhas = con.execute(sql, [*palavras, *palavras, limite]).fetchall()
    return [
        Achado(u, t or "", d or "", _utc(lido), _trecho(c or desc or "", palavras)) for u, t, d, lido, c, desc in linhas
    ]


_IMAGEM_MD = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK_MD = re.compile(r"\[([^\]]*)\]\([^)]*\)")


def _trecho(texto: str, palavras: list[str], largura: int = 160) -> str:
    # sem imagem e sem a URL dos links: senão o trecho cai no menu do site, cujo endereço repete o termo
    plano = " ".join(_LINK_MD.sub(r"\1", _IMAGEM_MD.sub("", _nfc(texto))).split())
    # texto normalizado com o índice de origem de cada caractere, para recortar no lugar certo do original
    norm: list[str] = []
    origem: list[int] = []
    for i, c in enumerate(plano):
        for x in _norm_char(c):
            norm.append(x)
            origem.append(i)
    junto = "".join(norm)
    achados = [junto.find(w) for w in palavras]
    posicoes = [origem[k] for k in achados if k >= 0]
    i = min(posicoes, default=0)
    inicio = max(0, i - largura // 3)
    pedaco = plano[inicio : inicio + largura]
    return ("…" if inicio else "") + pedaco + ("…" if inicio + largura < len(plano) else "")


def info(arquivo: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    p = caminho(arquivo)
    with _conexao(p, so_leitura=True) as con:
        paginas, lidas, chars = con.execute(
            "SELECT count(*), count(*) FILTER (WHERE lido_em IS NOT NULL), coalesce(sum(length(conteudo)), 0) "
            "FROM paginas"
        ).fetchone()
        pesquisas, ultima = con.execute("SELECT count(*), max(coletado_em) FROM pesquisas").fetchone()
    bytes_ = sum(f.stat().st_size for f in (p, p.with_name(p.name + ".wal")) if f.exists())
    ultima_utc = _utc(ultima)
    return {
        "caminho": str(p),
        "paginas": int(paginas),
        "paginas_com_texto": int(lidas),
        "caracteres": int(chars),
        "pesquisas": int(pesquisas),
        "ultima_pesquisa": ultima_utc.isoformat() if ultima_utc else None,
        "bytes": bytes_,
    }


def compactar(arquivo: str | os.PathLike[str] | None = None) -> tuple[int, int]:
    """Reescreve o acervo só com os dados vivos (o DuckDB não devolve ao disco o espaço de linhas atualizadas).

    Copia para um arquivo novo ao lado e troca no fim. A trava exclusiva do acervo fica presa da cópia até a troca,
    então nenhuma gravação do raspador entra no meio e se perde. Se algo falhar, o original fica intacto. Devolve o
    tamanho antes e depois, em bytes."""
    duckdb = _duckdb()
    p = caminho(arquivo)
    if not p.exists():
        raise ErroAcervo(f"o acervo {p} ainda não existe.", uso=True)
    novo = p.with_name(p.name + ".compactando")
    with _TRAVA, _trava_arquivo(p, exclusiva=True) as travado:
        if not travado:
            # a cópia e a troca ficam fora da trava do DuckDB: sem a do raspador, uma gravação de outro processo no
            # meio seria perdida em silêncio
            raise ErroAcervo(
                f"não foi possível obter a trava exclusiva de {p} (sistema sem flock, como SMB ou NFS sem lockd, ou "
                "Windows); compactar não roda sem ela.",
                "copie o acervo para um disco local, compacte lá e traga de volta com o painel fechado.",
            )
        con = _abrir(duckdb, p, False)
        try:
            _conferir_esquema(con, p, False)
            con.execute("CHECKPOINT")  # WAL aplicado antes de copiar
        except duckdb.Error as e:
            raise ErroAcervo(f"falha no acervo {p}: {_primeira_linha(e)}.") from None
        finally:
            with contextlib.suppress(Exception):
                con.close()
        if novo.is_dir() and not novo.is_symlink():
            raise ErroAcervo(f"existe uma pasta {novo}; remova-a antes de compactar.", uso=True)
        try:
            antes = p.stat().st_size
            if novo.exists() or novo.is_symlink():
                novo.unlink()  # sobra de uma compactação interrompida
            # ATTACH precisa de acesso a arquivo; os dois caminhos são do raspador, nenhum vem do conteúdo do acervo
            config = {"autoinstall_known_extensions": False, "autoload_known_extensions": False, **_FORMATO}
            with _umask_privado():
                con = duckdb.connect(str(novo), config=config)
            try:
                literal = str(p).replace("'", "''")  # ATTACH não aceita parâmetro
                con.execute(f"ATTACH '{literal}' AS velho (READ_ONLY)")
                con.execute(f'COPY FROM DATABASE velho TO "{_nome_db(con)}"')
                _privado(novo)  # WAL do arquivo novo, criado durante a cópia
                con.execute("DETACH velho")
                con.execute("CHECKPOINT")
            finally:
                con.close()
            _privado(novo)
            os.replace(novo, p)
        except duckdb.Error as e:
            _remover(novo)
            mensagem = f"o acervo {p} está em uso por outro processo." if _e_trava(e) else None
            raise ErroAcervo(mensagem or f"não foi possível compactar {p}: {_primeira_linha(e)}.") from None
        except OSError as e:
            _remover(novo)
            raise ErroAcervo(f"não foi possível compactar {p}: {e.strerror or e}.") from None
        except BaseException:
            _remover(novo)
            raise
        _privado(p)
        try:
            depois = p.stat().st_size
        except OSError:
            depois = 0
        return antes, depois


def _remover(f: Path) -> None:
    for x in (f, f.with_name(f.name + ".wal")):
        with contextlib.suppress(OSError):
            if x.is_file() or x.is_symlink():
                x.unlink()


def _nome_db(con: Any) -> str:
    nome = con.execute("SELECT current_database()").fetchone()[0]
    if not isinstance(nome, str) or '"' in nome:
        raise ErroAcervo("nome de banco inesperado ao compactar.")
    return nome
