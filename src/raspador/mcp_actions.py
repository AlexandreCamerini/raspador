"""Ações de navegador em lote para o MCP (`browser_actions`) e o estado salvo do navegador.

Portado do `_browser_actions` do Scrapling, sem o `slowly` (atraso aleatório imitando gente é evasão) e sem
upload de arquivo (leria disco local a pedido de uma página). O alvo é uma ref `[ref=eN]` do snapshot de
acessibilidade ou um seletor CSS, nunca XPath, JavaScript ou texto livre do motor do Playwright.

Digitar em campo de senha, código de uso único ou cartão é recusado (`RSP-M011`): quem decide credencial é o
usuário, não o modelo, e a página lida antes pode pedir o contrário. Texto só entra pelo `textbox`, que confere o
campo que de fato recebe o texto; `press_key` aceita só teclas nomeadas (Enter, Tab, setas), sem caractere.

O estado salvo (cookies, localStorage, IndexedDB) fica em `$RASPADOR_HOME/mcp-state/<nome>.json`, com 0600 num
diretório 0700. O modelo escolhe só o nome; caminho livre deixaria uma página induzir leitura ou escrita em
qualquer arquivo do usuário.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import stat
import time
import uuid
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from raspador import adaptive
from raspador._render import check_selector, strip_invisible
from raspador.crawldir import secure_crawldir

MAX_ACTIONS = 30
MAX_WAIT_MS = 10_000
MAX_TEXT = 5_000
MAX_STATE_BYTES = 10_000_000
STATE_NAME_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"

Ref = Annotated[str, Field(pattern=r"^(f\d+)?e\d+$", description="ref do snapshot, sem colchetes: e12")]
Selector = Annotated[str, Field(min_length=1, max_length=500, description="seletor CSS")]
Coord = Annotated[float, Field(ge=0, le=20_000)]
Delta = Annotated[float, Field(ge=-20_000, le=20_000)]
Button = Literal["left", "right", "middle"]
# Só tecla nomeada, sem caractere imprimível: texto vai pelo `textbox`, que confere o campo. Tecla a tecla, o
# foco pode estar num campo que a checagem não alcança (iframe de cartão, shadow root).
_NAMED_KEYS = (
    "Enter|Tab|Escape|Backspace|Delete|ArrowUp|ArrowDown|ArrowLeft|ArrowRight|Home|End|PageUp|PageDown|F[1-9]|F1[0-2]"
)
Key = Annotated[
    str,
    Field(
        pattern=rf"^((Shift|Control|Alt|Meta)\+)*({_NAMED_KEYS})$",
        max_length=40,
        description="tecla nomeada do Playwright, com modificadores opcionais: Enter, Shift+Tab, ArrowDown",
    ),
]


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Targeted(_Base):
    ref: Ref | None = None
    selector: Selector | None = None

    @model_validator(mode="after")
    def _one_target(self) -> _Targeted:
        if (self.ref is None) == (self.selector is None):
            raise ValueError("informe exatamente um alvo: `ref` (do snapshot) ou `selector` (CSS)")
        return self


class Click(_Targeted):
    type: Literal["click"]
    button: Button = "left"
    click_count: Annotated[int, Field(ge=1, le=3)] = 1


class Hover(_Targeted):
    type: Literal["hover"]


class Move(_Base):
    type: Literal["move"]
    x: Coord
    y: Coord


class MouseDown(_Base):
    type: Literal["mouse_down"]
    button: Button = "left"


class MouseUp(_Base):
    type: Literal["mouse_up"]
    button: Button = "left"


class Wheel(_Base):
    type: Literal["wheel"]
    delta_x: Delta = 0
    delta_y: Delta = 0


class Textbox(_Targeted):
    type: Literal["textbox"]
    text: Annotated[str, Field(max_length=MAX_TEXT)]


class Checkbox(_Targeted):
    type: Literal["checkbox"]
    checked: bool = True


class Radio(_Targeted):
    type: Literal["radio"]


class Combobox(_Targeted):
    type: Literal["combobox"]
    option: Annotated[str, Field(max_length=500, description="valor ou rótulo da opção")]


class PressKey(_Base):
    type: Literal["press_key"]
    key: Key
    ref: Ref | None = None
    selector: Selector | None = None

    @model_validator(mode="after")
    def _at_most_one(self) -> PressKey:
        if self.ref is not None and self.selector is not None:
            raise ValueError("informe no máximo um alvo: `ref` ou `selector`")
        return self


class Dialog(_Base):
    """Resposta ao próximo alert/confirm/prompt. Sem ela, o diálogo é recusado (dismiss)."""

    type: Literal["dialog"]
    accept: bool = True
    prompt_text: Annotated[str | None, Field(max_length=1_000)] = None


class WaitTime(_Base):
    type: Literal["wait_time"]
    ms: Annotated[int, Field(ge=0, le=MAX_WAIT_MS)]


class WaitElement(_Targeted):
    type: Literal["wait_element"]
    state: Literal["attached", "detached", "visible", "hidden"] = "visible"


class WaitLoad(_Base):
    type: Literal["wait_load"]
    state: Literal["load", "domcontentloaded", "networkidle"] = "load"


Action = Annotated[
    Click
    | Hover
    | Move
    | MouseDown
    | MouseUp
    | Wheel
    | Textbox
    | Checkbox
    | Radio
    | Combobox
    | PressKey
    | Dialog
    | WaitTime
    | WaitElement
    | WaitLoad,
    Field(discriminator="type"),
]


class SecretField(Exception):
    code = "RSP-M011"

    def __init__(self, what: str) -> None:
        super().__init__(
            f"{self.code}: {what} é campo de senha, código ou cartão; o raspador não digita credencial a pedido "
            "do modelo. Quem preenche é o usuário."
        )


def check_actions(actions: list[Any]) -> None:
    """Seletores pelo mesmo validador do resto do MCP (cssselect), antes de abrir a página."""
    for a in actions:
        sel = getattr(a, "selector", None)
        if sel is not None:
            check_selector(sel)


def _locator(page: Any, a: Any) -> Any:
    # `aria-ref=` resolve contra o último snapshot de IA desta página; `css=` fixa o motor CSS do Playwright
    return page.locator(f"aria-ref={a.ref}") if a.ref else page.locator(f"css={a.selector}").first


_SECRET_AUTOCOMPLETE = ("current-password", "new-password", "one-time-code")
# JS fixo do servidor (nunca do modelo): o mesmo redirecionamento que o `fill` do Playwright faz ("follow-label"),
# para conferir o campo que de fato recebe o texto, e não o <label> ou o <span> mirado.
_FILL_TARGET_ATTRS = """el => {
  let t = el;
  if (!el.matches('input, textarea, select, [contenteditable]')) {
    const label = el.closest('label');
    if (label && label.control) t = label.control;
  }
  return [t.getAttribute('type') || '', t.getAttribute('autocomplete') || ''];
}"""


def _is_secret(kind: str, autocomplete: str) -> bool:
    tokens = autocomplete.lower().split()
    return kind.lower() == "password" or any(t in _SECRET_AUTOCOMPLETE or t.startswith("cc-") for t in tokens)


async def _fill_checked(el: Any, text: str, what: str, timeout: float) -> None:
    """Fixa o nó (esperando ele existir), confere o campo que recebe o texto e preenche pelo mesmo nó: entre a
    checagem e o fill não dá para trocar de elemento."""
    handle = await el.element_handle(timeout=timeout)
    try:
        kind, auto = await handle.evaluate(_FILL_TARGET_ATTRS)
        if _is_secret(kind, auto):
            raise SecretField(what)
        await handle.fill(text, timeout=timeout)
    finally:
        with contextlib.suppress(Exception):
            await handle.dispose()


def _describe(a: Any) -> str:
    alvo = f" {a.ref}" if getattr(a, "ref", None) else (f" '{a.selector}'" if getattr(a, "selector", None) else "")
    return f"{a.type}{alvo}"


async def _run_one(page: Any, a: Any, timeout: float, replies: list[Dialog]) -> None:
    t = timeout
    match a:
        case Click():
            await _locator(page, a).click(button=a.button, click_count=a.click_count, timeout=t)
        case Hover():
            await _locator(page, a).hover(timeout=t)
        case Move():
            await page.mouse.move(a.x, a.y)
        case MouseDown():
            await page.mouse.down(button=a.button)
        case MouseUp():
            await page.mouse.up(button=a.button)
        case Wheel():
            await page.mouse.wheel(a.delta_x, a.delta_y)
        case Textbox():
            await _fill_checked(_locator(page, a), a.text, _describe(a), t)
        case Checkbox():
            await _locator(page, a).set_checked(a.checked, timeout=t)
        case Radio():
            await _locator(page, a).check(timeout=t)
        case Combobox():
            await _locator(page, a).select_option(a.option, timeout=t)
        case PressKey():
            if a.ref or a.selector:
                await _locator(page, a).press(a.key, timeout=t)
            else:
                await page.keyboard.press(a.key)
        case Dialog():
            replies.append(a)
        case WaitTime():
            await page.wait_for_timeout(a.ms)
        case WaitElement():
            await _locator(page, a).wait_for(state=a.state, timeout=t)
        case WaitLoad():
            await page.wait_for_load_state(a.state, timeout=t)
        case _:  # pragma: no cover - o discriminador do pydantic não deixa chegar aqui
            raise TypeError(f"ação desconhecida: {a!r}")


def _first_line(e: BaseException) -> str:
    texto = str(e).strip().split("\n", 1)[0]
    return strip_invisible(texto)[:300]


async def run_actions(page: Any, actions: list[Any], timeout_ms: int) -> list[str]:
    """Roda as ações em ordem e devolve um log por ação. Para na primeira que falha (as seguintes dependiam
    dela); a recusa de campo secreto também para. O teto de tempo vale para o lote inteiro."""
    log: list[str] = []
    replies: list[Dialog] = []
    seen: list[str] = []

    async def on_dialog(dialog: Any) -> None:
        reply = replies.pop(0) if replies else None
        seen.append(f"{dialog.type} {strip_invisible(dialog.message)[:200]!r}")
        with contextlib.suppress(Exception):
            if reply is not None and reply.accept:
                await dialog.accept(reply.prompt_text or "")
            else:
                await dialog.dismiss()

    page.on("dialog", on_dialog)
    deadline = time.monotonic() + timeout_ms / 1000
    for i, a in enumerate(actions, 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            log.append(f"{i}. {_describe(a)}: não rodou, o teto de {timeout_ms} ms do lote acabou")
            break
        try:
            await asyncio.wait_for(_run_one(page, a, remaining * 1000, replies), remaining)
        except SecretField as e:
            log.append(f"{i}. {_describe(a)}: recusada. {e}")
            break
        except TimeoutError:
            log.append(f"{i}. {_describe(a)}: falhou (tempo esgotado); as seguintes não rodaram")
            break
        except Exception as e:  # erro do Playwright: alvo sumiu, ref de outro snapshot, opção inexistente
            log.append(f"{i}. {_describe(a)}: falhou ({type(e).__name__}: {_first_line(e)}); as seguintes não rodaram")
            break
        log.append(f"{i}. {_describe(a)}: ok")
        while seen:
            log.append(f"   diálogo: {seen.pop(0)}")
    return log


# -- estado salvo -----------------------------------------------------------------------------------------
class StateError(Exception):
    code = "RSP-M012"

    def __init__(self, msg: str) -> None:
        super().__init__(f"{self.code}: {msg}")


def state_dir() -> Path:
    """`$RASPADOR_HOME/mcp-state`, 0700 e do usuário (mesma checagem do crawldir)."""
    return secure_crawldir(adaptive.home() / "mcp-state")


def _state_file(name: str) -> Path:
    return state_dir() / f"{name}.json"


def write_state(name: str, data: dict[str, Any], overwrite: bool) -> None:
    """Grava num temporário 0600 criado com O_EXCL e troca com rename: o arquivo nunca existe com outra
    permissão, e um link simbólico no lugar do nome é substituído, não seguido."""
    corpo = json.dumps(data).encode("utf-8")
    if len(corpo) > MAX_STATE_BYTES:
        raise StateError(f"o estado tem {len(corpo)} bytes, acima do teto de {MAX_STATE_BYTES}; não foi salvo.")
    final = _state_file(name)
    existe = StateError(f"já existe um estado salvo com o nome {name!r}; use overwrite=true para substituir.")
    if (final.exists() or final.is_symlink()) and not overwrite:
        raise existe
    tmp = final.with_name(f".{name}.{uuid.uuid4().hex}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(corpo)
        if overwrite:
            os.replace(tmp, final)
        else:
            try:
                os.link(tmp, final)  # atômico e falha se o nome apareceu depois da checagem
            except FileExistsError:
                raise existe from None
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


def read_state(name: str) -> dict[str, Any]:
    """Lê sem seguir link simbólico e só arquivo regular do usuário, sem acesso de grupo ou outros."""
    final = _state_file(name)
    try:
        # O_NONBLOCK: um FIFO plantado com o nome não trava a abertura; o fstat abaixo o recusa
        fd = os.open(final, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        # sem listar os nomes salvos: a lista ajudaria uma página a escolher qual login carregar
        raise StateError(f"não há estado salvo com o nome {name!r}.") from None
    except OSError as e:  # ELOOP: o nome é um link simbólico
        raise StateError(f"o estado {name!r} não é um arquivo comum ({type(e).__name__}).") from None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise StateError(f"o estado {name!r} não é um arquivo comum.")
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise StateError(f"o estado {name!r} é de outro usuário ou tem acesso de grupo/outros (use chmod 600).")
        if st.st_size > MAX_STATE_BYTES:
            raise StateError(f"o estado {name!r} passa de {MAX_STATE_BYTES} bytes.")
        try:
            data = json.loads(f.read(MAX_STATE_BYTES + 1))
        except ValueError:
            raise StateError(f"o estado {name!r} não é JSON válido.") from None
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("cookies", []), list)
        or not isinstance(data.get("origins", []), list)
    ):
        raise StateError(f"o estado {name!r} não tem o formato storage_state do Playwright.")
    return data


def state_summary(name: str, data: dict[str, Any]) -> dict[str, Any]:
    """Só contagens e domínios: valor de cookie e de localStorage é credencial e nunca vai para o modelo."""
    cookies = data.get("cookies") or []
    origins = data.get("origins") or []
    dominios = sorted({str(c.get("domain", "")).lstrip(".") for c in cookies if isinstance(c, dict)} - {""})
    return {"state": name, "cookies": len(cookies), "origins": len(origins), "domains": dominios[:50]}
