// Painel do raspador. O conteúdo lido vem de sites de terceiros: tudo entra na página por textContent.
"use strict";

const $ = (id) => document.getElementById(id);

// --- token: vem no fragmento (#token=...), fica só nesta aba -------------------------------------------------
function lerToken() {
  const m = /(?:^|[#&])token=([A-Za-z0-9_-]+)/.exec(location.hash);
  if (m) {
    try { sessionStorage.setItem("raspador-token", m[1]); } catch (_) { /* sem storage: fica só em memória */ }
    history.replaceState(null, "", location.pathname);  // tira o token da barra de endereço
    return m[1];
  }
  try { return sessionStorage.getItem("raspador-token"); } catch (_) { return null; }
}
let TOKEN = lerToken();
// colar a URL nova (painel reiniciado) na mesma aba muda só o fragmento: a página não recarrega
window.addEventListener("hashchange", () => {
  const novo = lerToken();
  if (novo) {
    TOKEN = novo;
    $("sem-token").hidden = true;
  }
});

function guardar(chave, valor) {
  try { localStorage.setItem("raspador-ui:" + chave, valor); } catch (_) { /* preferência opcional */ }
}
// a URL lembrada fica no disco do navegador: sem usuário e senha, query nem fragmento
function semCredencial(url) {
  try {
    const u = new URL(url);
    return u.protocol === "http:" || u.protocol === "https:" ? u.origin + u.pathname : "";
  } catch (_) {
    return "";
  }
}
function lembrar(chave) {
  try { return localStorage.getItem("raspador-ui:" + chave); } catch (_) { return null; }
}

async function api(rota, dados) {
  let r;
  try {
    r = await fetch(rota, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Raspador-Token": TOKEN || "" },
      body: JSON.stringify(dados || {}),
      credentials: "omit",
      cache: "no-store",
    });
  } catch (_) {
    return { ok: false, erro: { code: null, message: "o painel não respondeu; o `raspador ui` ainda está rodando?" } };
  }
  try {
    return await r.json();
  } catch (_) {
    return { ok: false, erro: { code: null, message: `resposta inesperada do painel (HTTP ${r.status}).` } };
  }
}

// --- elementos -------------------------------------------------------------------------------------------------
function el(tag, attrs, ...filhos) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") e.className = v;
    else e.setAttribute(k, v);
  }
  for (const f of filhos) {
    if (f === null || f === undefined || f === false) continue;
    e.append(typeof f === "string" ? document.createTextNode(f) : f);
  }
  return e;
}

function limpar(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

function mostrarErro(caixa, erro) {
  limpar(caixa);
  const titulo = el("div", {});
  if (erro.code) titulo.append(el("span", { class: "codigo" }, erro.code));
  titulo.append(erro.message || "erro");
  caixa.append(titulo);
  if (erro.reason) caixa.append(el("p", {}, el("span", { class: "rotulo" }, "Motivo: "), erro.reason));
  if (erro.hint) caixa.append(el("p", {}, el("span", { class: "rotulo" }, "Em vez disso: "), erro.hint));
  caixa.hidden = false;
}

async function copiar(texto, botao) {
  try {
    await navigator.clipboard.writeText(texto);
    const antes = botao.textContent;
    botao.textContent = "Copiado";
    setTimeout(() => { botao.textContent = antes; }, 1500);
  } catch (_) {
    botao.textContent = "Selecione e copie";
  }
}

// --- abas ------------------------------------------------------------------------------------------------------
const abas = ["ler", "politica", "ambiente"];
function abrirAba(nome, focar) {
  for (const a of abas) {
    const botao = $("aba-" + a);
    const ativa = a === nome;
    botao.setAttribute("aria-selected", String(ativa));
    botao.tabIndex = ativa ? 0 : -1;
    $("painel-" + a).hidden = !ativa;
    if (ativa && focar) botao.focus();
  }
  guardar("aba", nome);
  if (nome === "ambiente") carregarAmbiente();
}
for (const a of abas) {
  $("aba-" + a).addEventListener("click", () => abrirAba(a, false));
  $("aba-" + a).addEventListener("keydown", (ev) => {
    const i = abas.indexOf(a);
    if (ev.key === "ArrowRight") abrirAba(abas[(i + 1) % abas.length], true);
    else if (ev.key === "ArrowLeft") abrirAba(abas[(i + abas.length - 1) % abas.length], true);
    else return;
    ev.preventDefault();
  });
}

// --- Ler página ------------------------------------------------------------------------------------------------
const fLer = {
  url: $("ler-url"), seletor: $("ler-seletor"), formato: $("ler-formato"), max: $("ler-max"),
  timeout: $("ler-timeout"), js: $("ler-js"), shadow: $("ler-shadow"),
};
fLer.url.value = lembrar("url") || "";
fLer.formato.value = lembrar("formato") || "markdown";
fLer.js.addEventListener("change", () => {
  fLer.shadow.disabled = !fLer.js.checked;
  if (!fLer.js.checked) fLer.shadow.checked = false;
});

function inteiro(input, min, max) {
  const v = Number(input.value);
  const ok = Number.isInteger(v) && v >= min && v <= max;
  input.setAttribute("aria-invalid", String(!ok));
  return ok ? v : null;
}

$("form-ler").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const url = fLer.url.value.trim();
  fLer.url.setAttribute("aria-invalid", String(!url));
  const maxChars = inteiro(fLer.max, 1, 500000);
  const timeout = inteiro(fLer.timeout, 1, 120);
  if (!url || maxChars === null || timeout === null) {
    $("ler-estado").textContent = "Confira os campos marcados.";
    return;
  }
  const lembrada = semCredencial(url);
  if (lembrada) guardar("url", lembrada);  // URL inválida não apaga a última boa
  guardar("formato", fLer.formato.value);
  const dados = { url, formato: fLer.formato.value, max_chars: maxChars, timeout, js: fLer.js.checked };
  if (fLer.seletor.value.trim()) dados.css_selector = fLer.seletor.value.trim();
  if (fLer.js.checked) dados.pierce_shadow = fLer.shadow.checked;

  const botao = $("ler-enviar");
  botao.disabled = true;
  $("ler-estado").textContent = fLer.js.checked ? "Abrindo o navegador…" : "Buscando…";
  const r = await api("/api/ler", dados);
  botao.disabled = false;
  $("ler-estado").textContent = "";
  mostrarLeitura(r);
});

function mostrarLeitura(r) {
  $("ler-resultado").hidden = false;
  const resumo = $("ler-resumo");
  limpar(resumo);
  $("ler-erro").hidden = true;
  $("ler-aviso").hidden = true;
  $("ler-barra").hidden = true;
  $("ler-conteudo").hidden = true;
  if (!r.ok) {
    resumo.append(el("span", { class: "selo erro" }, "recusado"));
    mostrarErro($("ler-erro"), r.erro || {});
    return;
  }
  resumo.append(
    el("span", { class: "selo ok" }, "HTTP " + r.status),
    el("span", {}, "URL final ", el("strong", {}, r.url_final)),
    el("span", {}, el("strong", {}, String(r.ms)), " ms"),
  );
  if (r.aviso) {
    $("ler-aviso").textContent = r.aviso;
    $("ler-aviso").hidden = false;
  }
  if (r.conteudo) {
    const pre = $("ler-conteudo");
    pre.textContent = r.conteudo;
    pre.hidden = false;
    $("ler-tamanho").textContent = r.truncado
      ? `${r.conteudo.length.toLocaleString("pt-BR")} de ${r.tamanho.toLocaleString("pt-BR")} caracteres (truncado)`
      : `${r.tamanho.toLocaleString("pt-BR")} caracteres`;
    $("ler-barra").hidden = false;
  }
}
$("ler-copiar").addEventListener("click", (ev) => copiar($("ler-conteudo").textContent, ev.currentTarget));

// --- Política do spider ----------------------------------------------------------------------------------------
const fPol = {
  delay: $("pol-delay"), slots: $("pol-slots"), estrategia: $("pol-estrategia"),
  outro: $("pol-estrategia-outro"), retry: $("pol-retry"), override: $("pol-override"), robots: $("pol-robots"),
};
fPol.estrategia.addEventListener("change", () => {
  fPol.outro.hidden = fPol.estrategia.value !== "__outro";
  if (!fPol.outro.hidden) fPol.outro.focus();
});
$("pol-padrao").addEventListener("click", () => {
  fPol.delay.value = "1.0";
  fPol.slots.value = "1";
  fPol.estrategia.value = "bfs";
  fPol.outro.hidden = true;
  fPol.outro.value = "";
  fPol.retry.value = "300";
  fPol.override.value = "";
  fPol.robots.checked = true;
  $("pol-resultado").hidden = true;
});

function numero(input) {
  const v = Number(input.value);
  const ok = input.value.trim() !== "" && Number.isFinite(v);
  input.setAttribute("aria-invalid", String(!ok));
  return ok ? v : null;
}

$("form-politica").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const delay = numero(fPol.delay);
  const slots = numero(fPol.slots);
  const retry = numero(fPol.retry);
  const slotsOk = slots !== null && Number.isInteger(slots);
  fPol.slots.setAttribute("aria-invalid", String(!slotsOk));
  if (delay === null || !slotsOk || retry === null) {
    $("pol-estado").textContent = "Confira os campos marcados.";
    return;
  }
  $("pol-estado").textContent = "";
  const dados = {
    download_delay: delay,
    concurrent_requests_per_domain: slots,
    crawl_strategy: fPol.estrategia.value === "__outro" ? fPol.outro.value : fPol.estrategia.value,
    max_retry_after: retry,
    robots_txt_obey: fPol.robots.checked,
  };
  if (fPol.override.value.trim()) dados.policy_override = fPol.override.value.trim();
  const r = await api("/api/politica", dados);
  mostrarPolitica(r);
});

function mostrarPolitica(r) {
  $("pol-resultado").hidden = false;
  const v = $("pol-veredito");
  limpar(v);
  $("pol-barra").hidden = true;
  $("pol-codigo").hidden = true;
  if (!r.ok) {
    const caixa = el("div", { class: "alerta erro" });
    mostrarErro(caixa, r.erro || {});
    v.append(caixa);
    return;
  }
  v.append(el("div", { class: "alerta ok" }, "Configuração aceita pela política do raspador."));
  $("pol-codigo").textContent = r.codigo;
  $("pol-codigo").hidden = false;
  $("pol-barra").hidden = false;
}
$("pol-copiar").addEventListener("click", (ev) => copiar($("pol-codigo").textContent, ev.currentTarget));

// --- Ambiente --------------------------------------------------------------------------------------------------
async function carregarAmbiente() {
  const lista = $("amb-lista");
  const r = await api("/api/info", {});
  limpar(lista);
  if (!r.ok) {
    const caixa = el("div", { class: "alerta erro" });
    mostrarErro(caixa, r.erro || {});
    lista.append(caixa);
    return;
  }
  const linhas = [
    ["Versão", r.versao],
    ["User-Agent", r.user_agent],
    ["Contato", r.contact || "não definido (use --contact)"],
    ["Rede privada", r.allow_private ? "permitida (--allow-private)" : "recusada"],
    ["Máximo de caracteres", r.limites.max_chars.join(" a ")],
    ["Timeout (s)", r.limites.timeout.join(" a ")],
  ];
  for (const [k, val] of linhas) lista.append(el("dt", {}, k), el("dd", {}, String(val)));
}

// --- início ----------------------------------------------------------------------------------------------------
if (!TOKEN) $("sem-token").hidden = false;
abrirAba(abas.includes(lembrar("aba")) ? lembrar("aba") : "ler", false);
