// Painel do raspador. O conteúdo lido vem de sites de terceiros: tudo entra na página por textContent/createElement.
"use strict";
(function () {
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

  // --- preferências opcionais (nunca guardam token, corpo nem conteúdo) -------------------------------------------
  function guardar(chave, valor) {
    try { localStorage.setItem("raspador-ui:" + chave, valor); } catch (_) { /* preferência opcional */ }
  }
  function lembrar(chave) {
    try { return localStorage.getItem("raspador-ui:" + chave); } catch (_) { return null; }
  }
  function esquecer(chave) {
    try { localStorage.removeItem("raspador-ui:" + chave); } catch (_) { /* nada a apagar */ }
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

  // --- estado ------------------------------------------------------------------------------------------------------
  const LIM = { max_chars: [1, 500000], timeout: [1, 120], max_paginas: [1, 500], max_campos: 20, max_itens: 5000, max_corpo: 60000 };
  const S = {
    info: null, rota: null, atalhos: true, g: 0,
    ler: { ocupado: false, ctl: null, tick: 0, shotUrl: null, bruto: "", formato: "markdown", host: "", seletor: "", aba: "previa", ext: "txt", shotBlob: null },
    crawl: null,
    hist: { lista: [], sel: null },
  };
  function novoCrawl() {
    return { id: null, job: null, itens: [], fase: null, gen: 0, timer: 0, falhas: 0, filtro: "", ordem: null, dir: 1, pag: 0, sel: -1, sujo: true, ultimoEstado: "", lista: [], ativo: null };
  }
  S.crawl = novoCrawl();

  // --- helpers de DOM ------------------------------------------------------------------------------------------------
  function el(tag, attrs, ...filhos) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === false || v === null || v === undefined) continue;
      if (k === "class") e.className = v;
      else e.setAttribute(k, v === true ? "" : v);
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
  const fmt = (n) => Number(n || 0).toLocaleString("pt-BR");
  // "1 página" / "3 páginas": o painel não usa "(s)"
  const plural = (n, um, varios) => `${fmt(n)} ${Number(n) === 1 ? um : varios}`;
  function truncarMeio(s, n) {
    s = String(s || "");
    if (s.length <= n) return s;
    const a = Math.ceil((n - 1) / 2), b = Math.floor((n - 1) / 2);
    return s.slice(0, a) + "…" + s.slice(s.length - b);
  }
  function hostDe(url) {
    try { return new URL(url).host; } catch (_) { return ""; }
  }
  function hostSeguro(url) {
    const h = hostDe(url).toLowerCase().replace(/[^a-z0-9.-]/g, "-");
    return h || "pagina";
  }
  function carimbo() {
    const d = new Date(), p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`;
  }
  function httpOuNada(s) {
    try {
      const u = new URL(String(s));
      return u.protocol === "http:" || u.protocol === "https:" ? u : null;
    } catch (_) {
      return null;
    }
  }
  function hora(epoch) {
    if (!epoch) return "";
    return new Date(epoch * 1000).toLocaleString("pt-BR", { dateStyle: "short", timeStyle: "medium" });
  }
  function soTexto(v) {
    if (v === null || v === undefined) return "";
    return typeof v === "string" ? v : JSON.stringify(v);
  }

  // --- avisos: toast, live region, diálogo ------------------------------------------------------------------------
  function toast(msg, tipo) {
    const raiz = $("toasts");
    while (raiz.children.length >= 3) raiz.removeChild(raiz.firstChild);
    const t = el("div", { class: "toast " + (tipo || "info") }, el("span", {}, msg));
    const fechar = el("button", { type: "button", "aria-label": "Fechar aviso" }, "×");
    fechar.addEventListener("click", () => t.remove());
    t.append(fechar);
    raiz.append(t);
    setTimeout(() => t.remove(), tipo === "erro" ? 8000 : 4000);
  }
  let ultimoAnuncio = "";
  function anunciar(msg) {
    if (msg === ultimoAnuncio) return;
    ultimoAnuncio = msg;
    $("live-prog").textContent = msg;
  }
  function confirmar(titulo, texto, rotuloOk) {
    return new Promise((resolve) => {
      const d = $("dlg");
      $("dlg-t").textContent = titulo;
      $("dlg-d").textContent = texto;
      $("dlg-sim").textContent = rotuloOk || "Confirmar";
      const fim = (v) => {
        $("dlg-sim").onclick = null;
        $("dlg-nao").onclick = null;
        d.onclose = null;
        if (d.open) d.close();
        resolve(v);
      };
      $("dlg-sim").onclick = () => fim(true);
      $("dlg-nao").onclick = () => fim(false);
      d.onclose = () => fim(false);
      d.showModal();
      $("dlg-nao").focus();  // o botão seguro é o padrão
    });
  }
  async function copiar(texto, botao) {
    try {
      await navigator.clipboard.writeText(texto);
      toast("Copiado.", "ok");
      if (botao) {
        const antes = botao.dataset.rot || botao.textContent;
        botao.dataset.rot = antes;
        botao.textContent = "Copiado";
        setTimeout(() => { botao.textContent = antes; }, 2000);
      }
    } catch (_) {
      toast("Não foi possível copiar; selecione o texto e copie.", "erro");
    }
  }
  function baixar(blob, nome) {
    const url = URL.createObjectURL(blob);
    const a = el("a", { href: url, download: nome });
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    toast("Baixado: " + nome, "ok");
  }

  // --- cliente da API: lista branca de campos por rota --------------------------------------------------------------
  const ROTAS = {
    "/api/info": [],
    "/api/pesquisa": ["consulta", "limite", "pais", "idioma", "recencia", "max_por_dominio"],
    "/api/acervo/salvar": ["pesquisa_id"],
    "/api/ler": ["url", "css_selector", "formato", "max_chars", "timeout", "js", "terceiros", "pesquisa_id", "pierce_shadow", "wait_selector", "network_idle", "disable_resources"],
    "/api/enviar": ["url", "metodo", "tipo_corpo", "corpo", "css_selector", "formato", "max_chars", "timeout"],
    "/api/captura": ["url", "alvo", "css_selector", "wait_selector", "network_idle", "timeout"],
    "/api/politica": ["download_delay", "concurrent_requests_per_domain", "crawl_strategy", "max_retry_after", "robots_txt_obey", "policy_override"],
    "/api/crawl/validar": ["url", "seguir", "item", "campos", "max_paginas", "download_delay", "concurrent_requests_per_domain", "crawl_strategy"],
    "/api/crawl/iniciar": ["url", "seguir", "item", "campos", "max_paginas", "download_delay", "concurrent_requests_per_domain", "crawl_strategy"],
    "/api/crawl/lista": [],
    "/api/crawl/estado": ["id", "desde"],
    "/api/crawl/pausar": ["id"],
    "/api/crawl/retomar": ["id"],
    "/api/crawl/cancelar": ["id"],
    "/api/historico": [],
    "/api/historico/limpar": [],
  };
  const MSG_SEM_TOKEN = "Sem token ou painel reiniciado. Abra o endereço completo do terminal.";
  function marcarSemToken() {
    $("sem-token").hidden = false;
    for (const b of document.querySelectorAll(".acao")) {
      b.setAttribute("aria-disabled", "true");
      b.title = "Sem token: abra o endereço completo do terminal.";
    }
  }
  function liberarToken() {
    $("sem-token").hidden = true;
    for (const b of document.querySelectorAll(".acao")) {
      if (b.title.startsWith("Sem token")) { b.removeAttribute("aria-disabled"); b.title = ""; }
    }
  }
  async function api(rota, dados, sinal) {
    const permitidos = ROTAS[rota];
    const corpo = dados || {};
    if (!permitidos) throw new Error("rota fora da lista: " + rota);
    for (const k of Object.keys(corpo)) if (!permitidos.includes(k)) throw new Error("campo fora da lista: " + k);
    if (!TOKEN) {
      marcarSemToken();
      return { ok: false, erro: { code: null, message: MSG_SEM_TOKEN } };
    }
    let r;
    try {
      r = await fetch(rota, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Raspador-Token": TOKEN },
        body: JSON.stringify(corpo),
        credentials: "omit",
        cache: "no-store",
        signal: sinal,
      });
    } catch (e) {
      if (e && e.name === "AbortError") return { ok: false, abortado: true, erro: { code: null, message: "Espera cancelada. O servidor pode ter terminado o pedido." } };
      return { ok: false, rede: true, erro: { code: null, message: "O painel não respondeu; o `raspador ui` ainda está rodando?" } };
    }
    if (r.status === 401) {
      marcarSemToken();
      return { ok: false, erro: { code: null, message: MSG_SEM_TOKEN } };
    }
    try {
      return await r.json();
    } catch (_) {
      return { ok: false, erro: { code: null, message: `Resposta inesperada do painel (HTTP ${r.status}).` } };
    }
  }

  // --- renderizadores seguros ----------------------------------------------------------------------------------------
  const BLOQUEIO = /^RSP-(P\d+|R\d+|H(401|403|407|429)|N002|I003|M006|S004)$/;
  const CATEGORIAS = { P: "política", R: "robots.txt", N: "rede", B: "navegador", H: "HTTP", M: "MCP", F: "arquivos", I: "painel", S: "pesquisa" };
  function chip(code, tipo) {
    const m = /^RSP-([A-Z])/.exec(code || "");
    const e = el("span", { class: "chip " + (tipo || "erro"), title: "Categoria: " + ((m && CATEGORIAS[m[1]]) || "desconhecida") }, code);
    return e;
  }
  function caixa(tipo, titulo, ...corpo) {
    // U+FE0E força a forma de texto: o glifo herda a cor do estado em vez de virar emoji colorido
    const icone = { aviso: "⚠\uFE0E", ok: "✓", erro: "✕", bloqueio: "⛔\uFE0E", info: "ℹ\uFE0E" }[tipo];
    const raiz = el("div", { class: "caixa " + tipo, role: tipo === "erro" || tipo === "bloqueio" ? "alert" : "status" });
    raiz.append(el("p", { class: "caixa-t", tabindex: "-1" }, el("span", { class: "icone", "aria-hidden": "true" }, icone), titulo));
    for (const c of corpo) raiz.append(typeof c === "string" ? el("p", {}, c) : c);
    return raiz;
  }
  function caixaErro(erro) {
    erro = erro || {};
    const code = erro.code || null;
    const bloq = !!code && BLOQUEIO.test(code);
    const raiz = caixa(bloq ? "bloqueio" : "erro", bloq ? "Bloqueado por política" : "Erro");
    if (code) raiz.firstChild.append(" ", chip(code, bloq ? "bloqueio" : "erro"));
    raiz.append(el("p", {}, erro.message || "Erro sem mensagem."));
    if (erro.reason) raiz.append(el("p", {}, "Motivo: " + erro.reason));
    if (bloq) raiz.append(el("p", { class: "forte" }, "Não há contorno nesta ferramenta."));
    if (code === "RSP-N002") raiz.append(el("p", {}, "Quem libera rede privada é o comando que iniciou o painel; esta tela não tem controle para isso."));
    if (erro.hint) raiz.append(el("p", {}, "O que fazer: " + erro.hint));
    if (erro.alternative && erro.alternative !== erro.hint) raiz.append(el("p", {}, "Alternativa: " + erro.alternative));
    const b = el("button", { type: "button" }, "Copiar erro");
    b.addEventListener("click", () => copiar(`${code || "erro"}: ${erro.message || ""}`, b));
    raiz.append(b);
    return raiz;
  }
  function mostrarCaixa(host, erro) {
    limpar(host);
    const c = caixaErro(erro);
    host.append(c);
    host.hidden = false;
    c.firstChild.focus();
  }
  function badge(status) {
    const s = Number(status);
    let cls = "s5", rot = "erro do servidor";
    if (s >= 200 && s < 300) { cls = "s2"; rot = "OK"; }
    else if (s >= 300 && s < 400) { cls = "s3"; rot = "redireciona"; }
    else if ([401, 403, 407, 429].includes(s)) { cls = "bl"; rot = "bloqueio"; }
    else if (s >= 400 && s < 500) { cls = "s4"; rot = "erro do cliente"; }
    return el("span", { class: "badge " + cls }, `${s} ${rot}`);
  }
  function tabelaKV(pares) {
    const t = el("table", { class: "kv" });
    const tb = el("tbody");
    for (const [k, v] of pares) tb.append(el("tr", {}, el("th", { scope: "row" }, k), el("td", { class: "quebra-td" }, soTexto(v))));
    t.append(tb);
    return t;
  }

  // markdown seguro: nada do site vira HTML; links só http/https
  function inlineMd(texto, pai) {
    const re = /(!?)\[([^\]]*)\]\(([^)\s]+)(?:\s+"[^"]*")?\)|`([^`]+)`|\*\*([^*]+)\*\*/g;
    let i = 0, m;
    while ((m = re.exec(texto)) !== null) {
      if (m.index > i) pai.append(texto.slice(i, m.index));
      if (m[3] !== undefined) {
        const u = m[1] ? null : httpOuNada(m[3]);
        if (u) pai.append(el("a", { href: u.href, target: "_blank", rel: "noopener noreferrer" }, m[2] || u.href));
        else pai.append(m[2] || m[3]);
      } else if (m[4] !== undefined) pai.append(el("code", {}, m[4]));
      else pai.append(el("strong", {}, m[5]));
      i = m.index + m[0].length;
    }
    if (i < texto.length) pai.append(texto.slice(i));
  }
  function renderMd(texto) {
    const raiz = document.createDocumentFragment();
    const linhas = texto.split("\n");
    let par = [], lista = null, fence = null, tabela = null;
    const celulas = (ln) => ln.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
    const fechaTabela = () => {
      if (!tabela) return;
      const t = el("table", { class: "md-tab" });
      const corpo = el("tbody");
      for (const cs of tabela) {
        if (cs.every((c) => /^:?-{3,}:?$/.test(c) || c === "")) continue;  // separador ou linha vazia
        const tr = el("tr");
        for (const c of cs) { const td = el("td"); inlineMd(c, td); tr.append(td); }
        corpo.append(tr);
      }
      t.append(corpo);
      raiz.append(el("div", { class: "rola" }, t));
      tabela = null;
    };
    const fechaPar = () => {
      if (par.length) { const p = el("p"); inlineMd(par.join(" "), p); raiz.append(p); par = []; }
    };
    const fechaLista = () => { lista = null; };
    for (const bruta of linhas) {
      const ln = bruta.replace(/\s+$/, "");
      if (fence !== null) {
        if (/^\s*```/.test(ln)) { raiz.append(el("pre", {}, fence.join("\n"))); fence = null; } else fence.push(bruta);
        continue;
      }
      if (/^\s*\|.*\|\s*$/.test(ln)) { fechaPar(); fechaLista(); (tabela = tabela || []).push(celulas(ln)); continue; }
      fechaTabela();
      if (/^\s*```/.test(ln)) { fechaPar(); fechaLista(); fence = []; continue; }
      let m = /^(#{1,6})\s+(.*)$/.exec(ln);
      if (m) { fechaPar(); fechaLista(); const h = el("p", { class: "md-h" }); inlineMd(m[2], h); raiz.append(h); continue; }
      m = /^\s*([-*+]|\d+[.)])\s+(.*)$/.exec(ln);
      if (m) {
        fechaPar();
        const ordenada = /\d/.test(m[1]);
        if (!lista || lista.ordenada !== ordenada) {
          lista = { ordenada, no: el(ordenada ? "ol" : "ul") };
          raiz.append(lista.no);
        }
        const li = el("li");
        inlineMd(m[2], li);
        lista.no.append(li);
        continue;
      }
      m = /^>\s?(.*)$/.exec(ln);
      if (m) { fechaPar(); fechaLista(); const q = el("blockquote"); inlineMd(m[1], q); raiz.append(q); continue; }
      // título setext ("Título" seguido de ==== ou ----), que o conversor de markdown usa
      if (par.length && /^\s*(=+|-+)\s*$/.test(ln)) {
        const h = el("p", { class: "md-h" });
        inlineMd(par.join(" "), h);
        par = [];
        raiz.append(h);
        continue;
      }
      m = /^(.*\S)\s+(=+|-+)$/.exec(ln);
      if (m && m[2].length >= 3 && !par.length) { fechaLista(); const h = el("p", { class: "md-h" }); inlineMd(m[1], h); raiz.append(h); continue; }
      if (ln.trim() === "") { fechaPar(); fechaLista(); continue; }
      if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(ln)) { fechaPar(); fechaLista(); raiz.append(el("hr")); continue; }
      fechaLista();
      par.push(ln.trim());
    }
    if (fence !== null) raiz.append(el("pre", {}, fence.join("\n")));
    fechaTabela();
    fechaPar();
    return raiz;
  }

  // --- exportação (puro, sem rede) -----------------------------------------------------------------------------------
  // <csv>
  function celulaCsv(v) {
    let s = soTexto(v);
    if (/^[=+\-@\t\r]/.test(s)) s = "'" + s;  // neutraliza fórmula
    if (/[",\n\r]/.test(s)) s = '"' + s.replace(/"/g, '""') + '"';
    return s;
  }
  function montarCsv(colunas, itens) {
    const linhas = [colunas.map(celulaCsv).join(",")];
    for (const it of itens) linhas.push(colunas.map((c) => celulaCsv(it[c])).join(","));
    return "﻿" + linhas.join("\r\n") + "\r\n";
  }
  // </csv>

  // --- roteador ----------------------------------------------------------------------------------------------------
  const TELAS = ["ler", "pesquisa", "crawl", "historico", "politica", "ambiente"];
  const TITULOS = { ler: "Ler página", pesquisa: "Pesquisar tema", crawl: "Crawl", historico: "Histórico", politica: "Política do spider", ambiente: "Ambiente" };
  function ir(nome) {
    if (location.hash !== "#/" + nome) location.hash = "#/" + nome;
    else rotear(true);
  }
  function rotear(focar) {
    const m = /^#\/([a-z]+)$/.exec(location.hash);
    let nome = m && TELAS.includes(m[1]) ? m[1] : null;
    if (!nome) {
      if (location.hash && location.hash !== "#") return;  // âncora que não é rota (ex.: "pular"): não mexe
      nome = S.rota || "ler";
      history.replaceState(null, "", "#/" + nome);
    }
    S.rota = nome;
    for (const t of TELAS) {
      $("tela-" + t).hidden = t !== nome;
      const a = $("nav-" + t);
      if (t === nome) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
    }
    document.title = TITULOS[nome] + " · raspador";
    if (focar) $({ ler: "h-ler", pesquisa: "h-pesq", crawl: "h-crawl", historico: "h-hist", politica: "h-pol", ambiente: "h-amb" }[nome]).focus();
    if (nome === "crawl") entrarCrawl();
    else if (nome === "historico") carregarHist();
    else if (nome === "pesquisa") avisoChave();
    else if (nome === "ambiente") carregarAmbiente();
  }
  window.addEventListener("hashchange", () => {
    // colar a URL nova (painel reiniciado) na mesma aba muda só o fragmento: a página não recarrega
    const novo = lerToken();
    if (novo) {
      TOKEN = novo;
      liberarToken();
      iniciar();
    }
    rotear(true);
  });
  $("pular").addEventListener("click", (ev) => {
    ev.preventDefault();
    $("principal").focus();
  });

  // --- preferências: tema e atalhos ------------------------------------------------------------------------------
  function aplicarTema(v) {
    if (v === "claro" || v === "escuro") document.documentElement.dataset.tema = v;
    else delete document.documentElement.dataset.tema;
  }
  $("tema").value = ["claro", "escuro"].includes(lembrar("tema")) ? lembrar("tema") : "auto";
  aplicarTema($("tema").value);
  $("tema").addEventListener("change", () => { aplicarTema($("tema").value); guardar("tema", $("tema").value); });
  S.atalhos = lembrar("atalhos") !== "0";
  $("atalhos").checked = S.atalhos;
  $("atalhos").addEventListener("change", () => { S.atalhos = $("atalhos").checked; guardar("atalhos", S.atalhos ? "1" : "0"); });
  document.addEventListener("keydown", (ev) => {
    if (!S.atalhos || ev.ctrlKey || ev.metaKey || ev.altKey) return;
    const t = ev.target;
    if (t && (/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) || t.isContentEditable)) return;
    if (ev.key === "/" && S.rota === "crawl" && !$("itens-cartao").hidden) {
      ev.preventDefault();
      $("it-filtro").focus();
      return;
    }
    if (S.g && Date.now() - S.g < 1500) {
      const alvo = { l: "ler", t: "pesquisa", c: "crawl", h: "historico", p: "politica", a: "ambiente" }[ev.key];
      S.g = 0;
      if (alvo) { ev.preventDefault(); ir(alvo); }
    } else if (ev.key === "g") S.g = Date.now();
  });

  // --- erros de campo --------------------------------------------------------------------------------------------
  function marcar(input, ok) {
    input.setAttribute("aria-invalid", String(!ok));
    return ok;
  }
  function inteiroEm(input, min, max) {
    const v = Number(input.value);
    const ok = input.value.trim() !== "" && Number.isInteger(v) && v >= min && v <= max;
    marcar(input, ok);
    return ok ? v : null;
  }

  // --- Ler página ----------------------------------------------------------------------------------------------------
  const F = {
    url: $("ler-url"), seletor: $("ler-seletor"), formato: $("ler-formato"), max: $("ler-max"), timeout: $("ler-timeout"),
    wait: $("ler-wait"), idle: $("ler-idle"), shadow: $("ler-shadow"), recursos: $("ler-recursos"), alvo: $("ler-alvo"),
    metodo: $("ler-metodo"), tipo: $("ler-tipo"), corpo: $("ler-corpo"),
  };
  const radio = (nome) => document.querySelector(`input[name="${nome}"]:checked`).value;
  function ajustarLer() {
    const captura = radio("ler-modo") === "captura";
    const radiosMotor = document.querySelectorAll('input[name="ler-motor"]');
    if (captura) radiosMotor[1].checked = true;
    radiosMotor[0].disabled = captura;
    $("ler-motor-nota").hidden = !captura;
    const nav = radio("ler-motor") === "navegador";
    const escrita = !!(S.info && S.info.allow_write) && !captura && !nav;
    $("g-nav").hidden = !nav;
    $("g-shadow").hidden = captura;
    $("g-recursos").hidden = captura;
    $("g-formato").hidden = captura;
    $("g-max").hidden = captura;
    $("g-alvo").hidden = !captura;
    $("g-escrita").hidden = !escrita;
    $("nota-escrita").hidden = !(S.info && !S.info.allow_write) || captura || nav;
    $("ler-seletor-op").textContent = captura && F.alvo.value === "elemento" ? "obrigatório" : "opcional";
    const post = escrita && F.metodo.value !== "GET";
    $("g-corpo").hidden = !post;
    $("ler-enviar").textContent = captura ? "Capturar" : post ? "Enviar " + F.metodo.value : "Ler";
  }
  for (const r of document.querySelectorAll('input[name="ler-modo"], input[name="ler-motor"]')) r.addEventListener("change", ajustarLer);
  F.alvo.addEventListener("change", ajustarLer);
  F.metodo.addEventListener("change", ajustarLer);
  F.url.value = lembrar("url") || "";
  F.formato.value = ["markdown", "text", "html"].includes(lembrar("formato")) ? lembrar("formato") : "markdown";

  function validarUrl(input, msg) {
    const v = input.value.trim();
    const u = httpOuNada(v);
    const ok = !!u;
    marcar(input, ok);
    msg.textContent = !v ? "Informe uma URL http ou https." : !ok ? "Use uma URL http ou https." : (u.username || u.password) ? "Credenciais na URL não são salvas no histórico." : "";
    return ok ? v : null;
  }
  F.url.addEventListener("blur", () => { if (F.url.value.trim()) validarUrl(F.url, $("ler-url-msg")); });

  function estadoLer(qual) {
    $("ler-vazio").hidden = qual !== "vazio";
    $("ler-carregando").hidden = qual !== "carregando";
    $("ler-erro").hidden = qual !== "erro";
    $("ler-ok").hidden = qual !== "ok";
    $("ler-res").setAttribute("aria-busy", String(qual === "carregando"));
  }
  function ocupadoLer(on, rotulo) {
    S.ler.ocupado = on;
    const b = $("ler-enviar");
    if (on) {
      const t0 = Date.now();
      // o botão mantém a largura com o rótulo curto; o cronômetro fica no cartão de carregamento
      b.textContent = `${rotulo}…`;
      const atualizar = () => { $("ler-carregando-t").textContent = `${rotulo}… ${Math.round((Date.now() - t0) / 1000)} s (Esc cancela)`; };
      atualizar();
      S.ler.tick = setInterval(atualizar, 1000);
      b.setAttribute("aria-disabled", "true");
    } else {
      clearInterval(S.ler.tick);
      b.removeAttribute("aria-disabled");
      ajustarLer();
    }
  }
  async function enviarLer(ev) {
    if (ev) ev.preventDefault();
    if (S.ler.ocupado || $("ler-enviar").getAttribute("aria-disabled") === "true") return;
    const modo = radio("ler-modo"), nav = radio("ler-motor") === "navegador";
    const url = validarUrl(F.url, $("ler-url-msg"));
    const timeout = inteiroEm(F.timeout, LIM.timeout[0], LIM.timeout[1]);
    const seletor = F.seletor.value.trim();
    let ok = url !== null && timeout !== null;
    let maxChars = 0;
    if (modo === "texto") {
      maxChars = inteiroEm(F.max, LIM.max_chars[0], LIM.max_chars[1]);
      ok = ok && maxChars !== null;
    } else if (F.alvo.value === "elemento" && !seletor) {
      marcar(F.seletor, false);
      ok = false;
    } else marcar(F.seletor, true);
    const escrita = !!(S.info && S.info.allow_write) && modo === "texto" && !nav && F.metodo.value !== "GET";
    if (escrita && F.corpo.value.length > LIM.max_corpo) { marcar(F.corpo, false); ok = false; }
    if (!ok) {
      toast("Confira os campos marcados.", "erro");
      return;
    }
    const lembrada = semCredencial(url);
    if (lembrada) guardar("url", lembrada);  // URL inválida não apaga a última boa
    if (modo === "texto") guardar("formato", F.formato.value);

    let rota, corpo;
    if (modo === "captura") {
      rota = "/api/captura";
      corpo = { url, alvo: F.alvo.value, timeout };
      if (F.alvo.value === "elemento") corpo.css_selector = seletor;
      if (F.wait.value.trim()) corpo.wait_selector = F.wait.value.trim();
      if (F.idle.checked) corpo.network_idle = true;
    } else if (escrita) {
      rota = "/api/enviar";
      corpo = { url, metodo: F.metodo.value, tipo_corpo: F.tipo.value, corpo: F.corpo.value, formato: F.formato.value, max_chars: maxChars, timeout };
      if (seletor) corpo.css_selector = seletor;
      const u = new URL(url);
      const sim = await confirmar(`Enviar ${corpo.metodo} para ${u.host}${u.pathname}?`, "Isto altera dados no servidor remoto.", "Enviar " + corpo.metodo);
      if (!sim) return;
    } else {
      rota = "/api/ler";
      corpo = { url, formato: F.formato.value, max_chars: maxChars, timeout, js: nav };
      if (seletor) corpo.css_selector = seletor;
      if (nav) {
        if (F.wait.value.trim()) corpo.wait_selector = F.wait.value.trim();
        if (F.idle.checked) corpo.network_idle = true;
        if (F.shadow.checked) corpo.pierce_shadow = true;
        if (F.recursos.checked) corpo.disable_resources = true;
      }
    }
    const ctl = new AbortController();
    S.ler.ctl = ctl;
    estadoLer("carregando");
    ocupadoLer(true, modo === "captura" ? "Capturando" : "Lendo");
    const r = await api(rota, corpo, ctl.signal);
    ocupadoLer(false);
    S.ler.ctl = null;
    if (r.abortado) {
      estadoLer(S.ler.tem ? "ok" : "vazio");
      toast("Espera cancelada.", "info");
      return;
    }
    if (!r.ok) {
      estadoLer("erro");
      mostrarCaixa($("ler-erro"), r.erro);
      return;
    }
    S.ler.tem = true;
    S.ler.host = hostSeguro(r.url_final || url);
    S.ler.seletor = seletor;
    if (modo === "captura") { if (!(await renderCaptura(r, url))) return; }
    else renderLeitura(r, seletor);
    estadoLer("ok");
    $("ler-cab-t").focus();
    if (lembrarHist()) sincronizarLocal();
  }
  $("form-ler").addEventListener("submit", enviarLer);
  $("form-ler").addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) { ev.preventDefault(); enviarLer(); }
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && S.ler.ctl && !$("dlg").open) S.ler.ctl.abort();
  });
  $("ler-limpar").addEventListener("click", () => {
    $("form-ler").reset();
    F.url.value = "";
    for (const i of document.querySelectorAll("#form-ler [aria-invalid]")) i.removeAttribute("aria-invalid");
    $("ler-url-msg").textContent = "";
    ajustarLer();
    estadoLer("vazio");
    S.ler.tem = false;
    F.url.focus();
  });

  function sentidoStatus(st) {
    if (st >= 200 && st < 300) return "o site respondeu normalmente";
    if (st >= 300 && st < 400) return `o site redirecionou (HTTP ${st})`;
    if (st === 404) return "o site disse que a página não existe (HTTP 404)";
    if (st >= 400 && st < 500) return `o site recusou o pedido (HTTP ${st})`;
    if (st >= 500) return `o site está com erro (HTTP ${st})`;
    return `HTTP ${st}`;
  }
  const segundos = (ms) => (Number(ms || 0) / 1000).toLocaleString("pt-BR", { maximumFractionDigits: 1, minimumFractionDigits: 1 });
  function fraseLer(r, seletor) {
    const host = hostDe(r.url_final) || "o site";
    const como = r.motor === "http" ? "por HTTP" : "com o navegador";
    if (r.imagem_b64 !== undefined) {
      return `Imagem de ${host} capturada em ${segundos(r.ms)} s ${como}; ${sentidoStatus(r.status)}.`;
    }
    const trecho = seletor ? `o trecho "${seletor}"` : "a página";
    const qtd = r.tamanho ? `${fmt(r.tamanho)} caracteres de conteúdo` : "nenhum conteúdo";
    return `Li ${trecho} de ${host} em ${segundos(r.ms)} s ${como}: ${qtd}; ${sentidoStatus(r.status)}.`;
  }
  // Exemplos de um clique (sites de treino feitos para raspagem: toscrape.com)
  const EXEMPLOS_LER = {
    citacoes: { url: "https://quotes.toscrape.com/", modo: "texto", motor: "http", seletor: ".quote .text", formato: "text" },
    livro: { url: "https://books.toscrape.com/catalogue/a-light-in-the-attic_1000/index.html", modo: "texto", motor: "http", seletor: ".product_page", formato: "markdown" },
    vitrine: { url: "https://books.toscrape.com/", modo: "captura", motor: "navegador", seletor: "", alvo: "janela" },
  };
  for (const b of document.querySelectorAll("[data-exemplo]")) {
    b.addEventListener("click", () => {
      const ex = EXEMPLOS_LER[b.dataset.exemplo];
      if (!ex) return;
      document.querySelector(`input[name="ler-modo"][value="${ex.modo}"]`).checked = true;
      document.querySelector(`input[name="ler-motor"][value="${ex.motor}"]`).checked = true;
      F.url.value = ex.url;
      F.seletor.value = ex.seletor;
      if (ex.formato) F.formato.value = ex.formato;
      if (ex.alvo) F.alvo.value = ex.alvo;
      if (F.metodo) F.metodo.value = "GET";
      ajustarLer();
      $("form-ler").requestSubmit();
    });
  }
  function resumoLer(r, extra, seletor) {
    $("ler-frase").textContent = fraseLer(r, seletor);
    const cab = $("ler-cab");
    limpar(cab);
    // tempo e tamanho já estão na frase; o ms exato fica no title do selo
    const selo = badge(r.status);
    selo.title = `${fmt(r.ms)} ms`;
    cab.append(
      selo,
      el("span", { class: "mono quebra", title: r.url_final }, truncarMeio(r.url_final, 70)),
      el("span", { class: "tag" }, r.motor || "navegador"),
    );
    for (const x of extra) if (x) cab.append(x);
  }
  function avisosLer(lista) {
    const raiz = $("ler-avisos");
    limpar(raiz);
    for (const a of lista) raiz.append(caixa("aviso", a));
  }
  function abaLer(nome, focar) {
    S.ler.aba = nome;
    for (const b of document.querySelectorAll("#ler-abas button")) {
      const on = b.dataset.aba === nome;
      b.setAttribute("aria-selected", String(on));
      b.tabIndex = on ? 0 : -1;
      if (on && focar) b.focus();
    }
    const shot = S.ler.modo === "captura";
    $("ler-p-previa").hidden = nome !== "previa";
    $("ler-p-bruto").hidden = nome !== "bruto" || shot;
    $("ler-p-cab").hidden = nome !== "cab";
  }
  for (const b of document.querySelectorAll("#ler-abas button")) {
    b.addEventListener("click", () => abaLer(b.dataset.aba, false));
    b.addEventListener("keydown", (ev) => {
      const nomes = [...document.querySelectorAll("#ler-abas button:not([hidden])")].map((x) => x.dataset.aba);
      const i = nomes.indexOf(b.dataset.aba);
      if (ev.key === "ArrowRight") abaLer(nomes[(i + 1) % nomes.length], true);
      else if (ev.key === "ArrowLeft") abaLer(nomes[(i + nomes.length - 1) % nomes.length], true);
      else return;
      ev.preventDefault();
    });
  }
  function tabelaCab(headers) {
    const raiz = $("ler-p-cab");
    limpar(raiz);
    const t = el("table", {}, el("caption", {}, "Cabeçalhos de resposta (somente leitura; Set-Cookie fica omitido)"));
    const tb = el("tbody");
    for (const [k, v] of headers || []) tb.append(el("tr", {}, el("th", { scope: "row" }, k), el("td", { class: "quebra-td" }, v)));
    t.append(tb);
    raiz.append(t);
  }
  function renderLeitura(r, seletor) {
    S.ler.modo = "texto";
    if (S.ler.shotUrl) { URL.revokeObjectURL(S.ler.shotUrl); S.ler.shotUrl = null; }
    const formato = F.formato.value;
    S.ler.formato = formato;
    S.ler.bruto = r.conteudo || "";
    S.ler.ext = { markdown: "md", text: "txt", html: "html" }[formato] || "txt";
    $("ler-cab-t").textContent = "Resultado da leitura";
    resumoLer(r, [r.truncado ? el("span", { class: "tag" }, "truncado") : null], seletor);
    const av = [];
    if (r.aviso) av.push(r.aviso);
    if (r.truncado) av.push(`Conteúdo truncado em ${fmt(S.ler.bruto.length)} de ${fmt(r.tamanho)} caracteres. Aumente o máximo para ler mais.`);
    if (!S.ler.bruto && seletor) av.push(`0 elementos para ${seletor}. Teste sem seletor ou confira o seletor.`);
    else if (!S.ler.bruto) av.push("A página não devolveu conteúdo.");
    if (r.status >= 400) av.push(`A página respondeu HTTP ${r.status}.`);
    avisosLer(av);
    const previa = $("ler-p-previa");
    limpar(previa);
    previa.className = "painel previa";
    const LIMITE = 100000;
    if (formato === "markdown") {
      previa.append(renderMd(S.ler.bruto.slice(0, LIMITE)));
      if (S.ler.bruto.length > LIMITE) previa.append(el("p", { class: "dica" }, `Prévia limitada a ${fmt(LIMITE)} caracteres; use Bruto ou Baixar.`));
    } else {
      previa.className = "painel codigo";
      previa.textContent = S.ler.bruto.slice(0, LIMITE);
    }
    $("ler-p-bruto").textContent = S.ler.bruto;
    tabelaCab(r.headers);
    $("aba-bruto").hidden = false;
    $("aba-cab").hidden = false;
    $("ler-baixar").textContent = "Baixar ." + S.ler.ext;
    $("ler-copiar").hidden = false;
    $("ler-usar").hidden = !seletor;
    $("ler-ajuste").hidden = true;
    abaLer("previa", false);
  }
  function b64Blob(b64, mime) {
    const bin = atob(b64);
    const u = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i);
    return new Blob([u], { type: mime });
  }
  async function renderCaptura(r, urlPedida) {
    S.ler.modo = "captura";
    if (S.ler.shotUrl) URL.revokeObjectURL(S.ler.shotUrl);
    let blob;
    try { blob = b64Blob(r.imagem_b64, "image/jpeg"); } catch (_) {
      estadoLer("erro");
      mostrarCaixa($("ler-erro"), { code: null, message: "A imagem recebida está corrompida." });
      return false;
    }
    S.ler.shotBlob = blob;
    S.ler.shotUrl = URL.createObjectURL(blob);
    S.ler.ext = "jpg";
    const host = hostDe(r.url_final || urlPedida);
    $("ler-cab-t").textContent = "Resultado da captura";
    const dim = el("span", { id: "shot-dim" }, "");
    resumoLer(r, [dim, el("span", {}, `${fmt(r.bytes)} bytes`), el("span", { class: "tag" }, "JPEG")]);
    const av = [];
    if (r.cortada) av.push(`Captura cortada em 8000 px${r.altura_pagina ? ` de ${fmt(r.altura_pagina)} px` : ""}.`);
    if (r.status >= 400) av.push(`A página respondeu HTTP ${r.status}.`);
    avisosLer(av);
    const img = el("img", { src: S.ler.shotUrl, alt: `Captura de ${host}` });
    const caixaImg = el("div", { class: "shot", tabindex: "0" }, img);
    img.addEventListener("load", () => {
      img.alt = `Captura de ${host}, ${img.naturalWidth}x${img.naturalHeight}`;
      dim.textContent = `${img.naturalWidth}x${img.naturalHeight} px`;
    });
    const previa = $("ler-p-previa");
    limpar(previa);
    previa.className = "painel";
    previa.append(el("figure", {}, caixaImg));
    $("ler-p-bruto").textContent = "";
    tabelaCab([]);
    $("ler-baixar").textContent = "Baixar .jpg";
    $("ler-copiar").hidden = true;
    $("ler-usar").hidden = true;
    const aj = $("ler-ajuste");
    aj.hidden = false;
    aj.textContent = "Tamanho real";
    aj.onclick = () => {
      const cheia = caixaImg.classList.toggle("cheia");
      aj.textContent = cheia ? "Ajustar à largura" : "Tamanho real";
    };
    $("aba-bruto").hidden = true;
    $("aba-cab").hidden = true;
    abaLer("previa", false);
    return true;
  }
  $("ler-copiar").addEventListener("click", (ev) => copiar(S.ler.bruto, ev.currentTarget));
  $("ler-baixar").addEventListener("click", () => {
    const nome = `raspador-${S.ler.host || "pagina"}-${carimbo()}.${S.ler.ext}`;
    if (S.ler.modo === "captura") { if (S.ler.shotBlob) baixar(S.ler.shotBlob, nome); return; }
    const tipos = { md: "text/markdown", txt: "text/plain", html: "text/html" };
    baixar(new Blob([S.ler.bruto], { type: (tipos[S.ler.ext] || "text/plain") + ";charset=utf-8" }), nome);
  });
  $("ler-usar").addEventListener("click", () => {
    $("c-item").value = S.ler.seletor;
    toast("Seletor copiado para o Crawl.", "ok");
    ir("crawl");
  });

  // --- Crawl --------------------------------------------------------------------------------------------------------
  const ROTULOS = { rodando: "rodando", pausando: "pausando", pausado: "pausado", concluido: "concluído", cancelado: "cancelado", erro: "falhou", iniciando: "iniciando", cancelando: "cancelando" };
  const VIVOS = ["rodando", "pausando", "pausado"];
  const TERMINAIS = ["concluido", "cancelado", "erro"];
  const RE_NOME = /^[A-Za-z][A-Za-z0-9_-]{0,39}$/;
  const RE_ATTR = /^[A-Za-z][A-Za-z0-9_:-]{0,39}$/;

  function addCampo(nome, seletor, extrair, attr) {
    const lista = $("c-campos");
    if (lista.children.length >= LIM.max_campos) { toast(`No máximo ${LIM.max_campos} campos.`, "erro"); return; }
    const n = lista.children.length + 1;
    const i_nome = el("input", { type: "text", "aria-label": `Campo ${n}: nome`, placeholder: "nome", spellcheck: "false", autocomplete: "off", maxlength: "40", class: "mono" });
    const i_sel = el("input", { type: "text", "aria-label": `Campo ${n}: seletor`, placeholder: ".text", spellcheck: "false", autocomplete: "off", class: "mono" });
    const i_ext = el("select", { "aria-label": `Campo ${n}: extrair` }, el("option", { value: "texto" }, "texto"), el("option", { value: "atributo" }, "atributo"));
    const i_attr = el("input", { type: "text", "aria-label": `Campo ${n}: nome do atributo`, placeholder: "href", list: "lista-attrs", spellcheck: "false", autocomplete: "off", class: "mono", hidden: true });
    const rem = el("button", { type: "button", class: "rem" }, "Remover campo");
    i_nome.value = nome || ""; i_sel.value = seletor || ""; i_ext.value = extrair || "texto"; i_attr.value = attr || "";
    i_attr.hidden = i_ext.value !== "atributo";
    i_ext.addEventListener("change", () => { i_attr.hidden = i_ext.value !== "atributo"; });
    const linha = el("div", { class: "campo-linha" }, i_nome, i_sel, i_ext, i_attr, rem);
    rem.addEventListener("click", () => { linha.remove(); contarCampos(); $("c-add").focus(); });
    lista.append(linha);
    contarCampos();
  }
  function contarCampos() {
    const n = $("c-campos").children.length;
    $("c-campos-n").textContent = `(${n} de ${LIM.max_campos})`;
  }
  const EXEMPLOS_CRAWL = {
    citacoes: {
      url: "https://quotes.toscrape.com/", seguir: "li.next a", item: "div.quote", max: 3,
      campos: [["texto", "span.text"], ["autor", "small.author"], ["tags", "meta.keywords", "atributo", "content"]],
    },
    livros: {
      url: "https://books.toscrape.com/", seguir: "li.next a", item: "article.product_pod", max: 2,
      campos: [["titulo", "h3 a", "atributo", "title"], ["preco", ".price_color"], ["estoque", ".availability"], ["link", "h3 a", "atributo", "href"]],
    },
  };
  for (const b of document.querySelectorAll("[data-exemplo-crawl]")) {
    b.addEventListener("click", () => {
      const ex = EXEMPLOS_CRAWL[b.dataset.exemploCrawl];
      if (!ex) return;
      if ($("crawl-cfg").disabled) { toast("Há um crawl em andamento: pause, cancele ou espere terminar.", "erro"); return; }
      $("c-url").value = ex.url;
      $("c-url").dispatchEvent(new Event("input"));
      $("c-seguir").value = ex.seguir;
      $("c-item").value = ex.item;
      $("c-max").value = String(ex.max);
      $("c-delay").value = "1.0";
      $("c-slots").value = "1";
      $("c-estrategia").value = "bfs";
      limpar($("c-campos"));
      for (const [nome, sel, extrair, attr] of ex.campos) addCampo(nome, sel, extrair, attr);
      toast("Exemplo preenchido. Pressione Iniciar crawl para rodar.", "ok");
      $("c-iniciar").focus();
    });
  }
  $("c-add").addEventListener("click", () => { addCampo(); $("c-campos").lastChild.firstChild.focus(); });
  $("c-url").addEventListener("input", () => {
    const u = httpOuNada($("c-url").value.trim());
    $("c-dominio").textContent = u ? `Só segue links de ${u.host}.` : "Só segue links do host da URL inicial.";
  });

  function lerConfigCrawl() {
    const erros = [];
    const cfg = {};
    const url = $("c-url").value.trim();
    if (!httpOuNada(url)) { marcar($("c-url"), false); erros.push("URL inicial: use http ou https."); } else { marcar($("c-url"), true); cfg.url = url; }
    const seguir = $("c-seguir").value.trim(), item = $("c-item").value.trim();
    if (seguir) cfg.seguir = seguir;
    if (item) cfg.item = item;
    const campos = [], nomes = new Set();
    let i = 0;
    for (const linha of $("c-campos").children) {
      i++;
      const [n, s, e, a] = linha.querySelectorAll("input, select");
      const nome = n.value.trim(), sel = s.value.trim();
      let ok = true;
      if (!RE_NOME.test(nome) || nome.startsWith("_")) { ok = false; erros.push(`Campo ${i}: nome deve começar com letra e ter até 40 letras, números, _ ou -.`); }
      else if (nomes.has(nome)) { ok = false; erros.push(`Campo ${i}: nome repetido.`); }
      marcar(n, ok);
      nomes.add(nome);
      let seletor = sel;
      if (!sel) { marcar(s, false); erros.push(`Campo ${i}: informe o seletor.`); }
      else marcar(s, true);
      if (e.value === "atributo") {
        const at = a.value.trim();
        if (!RE_ATTR.test(at) || /^(style|on)/i.test(at)) { marcar(a, false); erros.push(`Campo ${i}: atributo inválido.`); }
        else { marcar(a, true); seletor = `${sel}::attr(${at})`; }
      }
      campos.push({ nome, seletor });
    }
    if (campos.length) cfg.campos = campos;
    const max = inteiroEm($("c-max"), LIM.max_paginas[0], LIM.max_paginas[1]);
    if (max === null) erros.push(`Máx. de páginas: de ${LIM.max_paginas[0]} a ${LIM.max_paginas[1]}.`); else cfg.max_paginas = max;
    const delay = Number($("c-delay").value);
    if ($("c-delay").value.trim() === "" || !Number.isFinite(delay) || delay < 0) { marcar($("c-delay"), false); erros.push("download_delay: número maior ou igual a 0."); }
    else { marcar($("c-delay"), true); cfg.download_delay = delay; }
    const slots = inteiroEm($("c-slots"), 1, 4);
    if (slots === null) erros.push("Concorrência por domínio: de 1 a 4."); else cfg.concurrent_requests_per_domain = slots;
    cfg.crawl_strategy = $("c-estrategia").value;
    return { cfg, erros };
  }
  function msgsCrawl(erros, ...extras) {
    const raiz = $("c-msgs");
    limpar(raiz);
    if (erros && erros.length) {
      const c = caixa("erro", "Confira a configuração");
      const ul = el("ul");
      for (const e of erros) ul.append(el("li", {}, e));
      c.append(ul);
      raiz.append(c);
      c.firstChild.focus();
    }
    for (const x of extras) if (x) raiz.append(x);
  }
  function jobVivo() {
    const c = S.crawl;
    return !!(c.fase || c.ativo || (c.job && VIVOS.includes(c.job.status)));
  }
  $("c-validar").addEventListener("click", async () => {
    if ($("c-validar").getAttribute("aria-disabled") === "true") return;
    const { cfg, erros } = lerConfigCrawl();
    if (erros.length) { msgsCrawl(erros); return; }
    const r = await api("/api/crawl/validar", cfg);
    if (!r.ok) { const c = caixaErro(r.erro); msgsCrawl(null, c); c.firstChild.focus(); return; }
    const c = caixa("ok", "Configuração válida");
    c.append(tabelaKV(Object.entries(r.efetivo || {}).map(([k, v]) => [k, soTexto(v)])));
    msgsCrawl(null, c);
  });
  $("form-crawl").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if ($("c-iniciar").getAttribute("aria-disabled") === "true") return;
    const { cfg, erros } = lerConfigCrawl();
    if (erros.length) { msgsCrawl(erros); return; }
    const host = hostDe(cfg.url);
    const sim = await confirmar("Iniciar crawl?", `Rodar até ${cfg.max_paginas} páginas em ${host}, 1 requisição a cada ${cfg.download_delay} s ou mais (concorrência ${cfg.concurrent_requests_per_domain}). O robots.txt é sempre respeitado.`, "Iniciar");
    if (!sim) return;
    msgsCrawl(null);
    const c = S.crawl;
    c.fase = "iniciando";
    desenharJob();
    const r = await api("/api/crawl/iniciar", cfg);
    if (!r.ok) {
      c.fase = null;
      desenharJob();
      const b = caixaErro(r.erro);
      msgsCrawl(null, b);
      b.firstChild.focus();
      return;
    }
    c.fase = null;
    seguir(r.job, true);
    toast("Crawl iniciado.", "ok");
    $("job-t").focus();
  });
  $("c-delay").addEventListener("blur", () => {
    const v = Number($("c-delay").value);
    if (Number.isFinite(v) && v < 0.5 && $("c-delay").value.trim() !== "") {
      msgsCrawl(null, caixa("aviso", "download_delay abaixo de 0,5 s", "Provavelmente será recusado pela política (RSP-P005) ao validar."));
    }
  });

  // job: seguir, polling, desenho
  function seguir(resumo, zerar) {
    const c = S.crawl;
    clearTimeout(c.timer);
    if (zerar || c.id !== resumo.id) {
      c.gen++;
      c.id = resumo.id;
      c.itens = [];
      c.sel = -1;
      c.pag = 0;
      c.filtro = "";
      c.ordem = null;
      c.ultimoEstado = "";
      $("it-filtro").value = "";
    }
    c.job = resumo;
    c.falhas = 0;
    c.sujo = true;
    desenharJob();
    agendar(0);
  }
  function agendar(ms) {
    const c = S.crawl;
    clearTimeout(c.timer);
    const gen = c.gen;
    c.timer = setTimeout(() => poll(gen), ms);
  }
  function intervalo() {
    const c = S.crawl;
    if (c.falhas > 0) return Math.min(10000, 2000 * 2 ** (c.falhas - 1));
    if (document.hidden) return 5000;
    return c.job && c.job.status === "pausado" ? 3000 : 1000;
  }
  async function poll(gen) {
    const c = S.crawl;
    if (!c.id || gen !== c.gen) return;
    const r = await api("/api/crawl/estado", { id: c.id, desde: c.itens.length });
    if (gen !== c.gen) return;
    if (!r.ok) {
      const code = r.erro && r.erro.code;
      if (code === "RSP-I004") { c.job = null; c.id = null; desenharJob(); toast("O job não existe mais (painel reiniciado?).", "erro"); return; }
      c.falhas++;
      agendar(intervalo());
      return;
    }
    c.falhas = 0;
    const job = r.job;
    const lote = job.lote || [];
    if (lote.length) { for (const it of lote) c.itens.push(it); c.sujo = true; }
    c.job = job;
    desenharJob();
    if (TERMINAIS.includes(job.status) && lote.length < 500) {  // terminal e sem itens a buscar: para
      if (c.ativo === job.id) c.ativo = null;
      atualizarLista();
      return;
    }
    agendar(lote.length >= 500 ? 50 : intervalo());
  }
  document.addEventListener("visibilitychange", () => {
    const c = S.crawl;
    if (!document.hidden && c.id && c.job && !TERMINAIS.includes(c.job.status) && c.falhas === 0) agendar(0);
  });
  async function entrarCrawl() {
    await atualizarLista();
    const c = S.crawl;
    if (!c.id && c.ativo) {
      const j = c.lista.find((x) => x.id === c.ativo);
      if (j) seguir(j, true);
    }
    desenharJob();
  }
  async function atualizarLista() {
    const r = await api("/api/crawl/lista", {});
    if (!r.ok) return;
    S.crawl.lista = r.jobs || [];
    S.crawl.ativo = r.ativo || null;
    desenharLista();
    const c = S.crawl;
    if (!c.id && c.ativo) {
      const j = c.lista.find((x) => x.id === c.ativo);
      if (j) seguir(j, true);
    }
    desenharJob();
  }
  function desenharLista() {
    const c = S.crawl;
    $("jobs-cartao").hidden = !c.lista.length;
    const raiz = $("jobs-lista");
    limpar(raiz);
    if (!c.lista.length) return;
    const t = el("table", {}, el("caption", {}, `${plural(c.lista.length, "job", "jobs")} desta execução`));
    t.append(el("thead", {}, el("tr", {}, ...["Job", "Estado", "URL", "Páginas", "Itens", "Ações"].map((h) => el("th", { scope: "col" }, h)))));
    const tb = el("tbody");
    for (const j of c.lista) {
      const ver = el("button", { type: "button" }, "Abrir");
      ver.setAttribute("aria-label", `Abrir job ${j.id}`);
      ver.addEventListener("click", () => { seguir(j, true); $("job-t").focus(); });
      const acoes = el("td", {}, ver);
      if (j.retomavel && !VIVOS.includes(j.status) && !c.ativo) {
        const ret = el("button", { type: "button", class: "acao" }, "Retomar");
        ret.setAttribute("aria-label", `Retomar job ${j.id}`);
        ret.addEventListener("click", () => retomar(j.id));
        acoes.append(" ", ret);
      }
      tb.append(el("tr", {}, el("td", { class: "mono" }, j.id), el("td", {}, ROTULOS[j.status] || j.status), el("td", { class: "mono", title: j.url }, truncarMeio(j.url, 40)), el("td", {}, `${j.paginas}/${j.max_paginas}`), el("td", {}, fmt(j.itens)), acoes));
    }
    t.append(tb);
    raiz.append(t);
  }
  async function retomar(id) {
    const r = await api("/api/crawl/retomar", { id });
    if (!r.ok) { const b = caixaErro(r.erro); msgsCrawl(null, b); return; }
    seguir(r.job, S.crawl.id !== id);
    toast("Crawl retomado.", "ok");
  }
  function tempoJob(j) {
    const fim = j.terminado || Date.now() / 1000;
    return Math.max(0, Math.round(fim - j.criado));
  }
  function mmss(s) {
    const p = (n) => String(n).padStart(2, "0");
    return s >= 3600 ? `${Math.floor(s / 3600)}:${p(Math.floor((s % 3600) / 60))}:${p(s % 60)}` : `${p(Math.floor(s / 60))}:${p(s % 60)}`;
  }
  function fraseJob(estado, j) {
    if (!j) return estado === "iniciando" ? "Conferindo robots.txt e a política antes de começar…" : "";
    const pg = `${fmt(j.paginas)} de no máximo ${fmt(j.max_paginas)} páginas`;
    const it = `${fmt(j.itens)} ${j.itens === 1 ? "item extraído" : "itens extraídos"}`;
    const err = j.erros ? `, ${fmt(j.erros)} com erro` : "";
    switch (estado) {
      case "rodando": return `Visitando o site: ${pg} lidas até agora, ${it}${err}. A tabela abaixo cresce ao vivo.`;
      case "pausando": return "Pausando: terminando as requisições que já saíram e gravando o ponto de retomada…";
      case "pausado": return `Pausado com ${pg} lidas e ${it}. O ponto de retomada está gravado: Retomar continua de onde parou, sem repetir páginas.`;
      case "concluido": return `Pronto: ${pg} lidas, ${it}${err}. Exporte a tabela em JSON ou CSV.`;
      case "cancelado": return `Cancelado com ${pg} lidas e ${it}. Os itens já extraídos continuam na tabela.`;
      case "erro": return `O crawl parou por um erro depois de ${pg} lidas. Veja o motivo abaixo.`;
      default: return "";
    }
  }
  function desenharJob() {
    const c = S.crawl, j = c.job;
    const estado = c.fase || (j && j.status) || "";
    const vazio = !j && !c.fase;
    $("job-vazio").hidden = !vazio;
    // vazio com jobs na lista: o texto aponta para a lista em vez de dizer que nada rodou
    const temLista = !!(c.lista && c.lista.length);
    $("job-vazio-novo").hidden = temLista;
    $("job-vazio-lista").hidden = !temLista;
    $("job-corpo").hidden = vazio;
    // trava a configuração enquanto o job está vivo
    const trava = !!(c.fase || (j && VIVOS.includes(j.status)));
    $("crawl-cfg").disabled = trava;
    for (const b of [$("c-iniciar"), $("c-validar")]) {
      if (jobVivo()) { b.setAttribute("aria-disabled", "true"); b.title = "Já existe um job em andamento."; }
      else if (!TOKEN) { b.setAttribute("aria-disabled", "true"); }
      else { b.removeAttribute("aria-disabled"); b.title = ""; }
    }
    // faixa e navegação
    const rotulo = ROTULOS[estado] || "parado";
    const prog = j ? ` ${j.paginas}/${j.max_paginas}` : "";
    $("f-job").textContent = estado ? `job: ${rotulo}${VIVOS.includes(estado) || estado === "iniciando" ? prog : ""}` : "job: parado";
    const badgeNav = $("nav-crawl-badge");
    badgeNav.hidden = !(trava);
    badgeNav.textContent = trava ? `● ${rotulo}` : "";
    if (vazio) { desenharItens(); return; }
    const pg = j ? j.paginas : 0, max = j ? j.max_paginas : 0;
    $("job-estado").textContent = rotulo;
    $("job-estado").className = "estado-job " + (estado || "");
    $("job-url").textContent = j ? j.url : "";
    $("job-frase").textContent = fraseJob(estado, j);
    const barra = $("job-barra");
    barra.className = "barra-prog " + (estado === "pausado" ? "pausado" : estado === "concluido" ? "concluido" : estado === "erro" ? "erro" : "") + (estado === "iniciando" || estado === "pausando" || estado === "cancelando" ? " indet" : "");
    barra.setAttribute("aria-valuemax", String(max || 1));
    barra.setAttribute("aria-valuenow", String(pg));
    barra.setAttribute("aria-valuetext", `${pg} de ${max} páginas, ${j ? j.itens : 0} itens, ${rotulo}`);
    $("job-preench").style.width = max ? Math.min(100, (pg / max) * 100) + "%" : "0%";
    $("c-paginas").textContent = `${fmt(pg)} / ${fmt(max)}`;
    $("c-itens").textContent = fmt(j ? j.itens : 0);
    const st = (j && j.stats) || {};
    // terminado, a fila não anda mais: mostra o que ficou de fora em vez de "agendadas"
    const fim = TERMINAIS.includes(estado);
    $("c-fila").textContent = fim ? "—" : fmt(j && j.agendadas);
    $("c-fila").title = fim && j && j.agendadas ? `${fmt(j.agendadas)} links ficaram sem visitar (limite de páginas ou fim do job).` : "";
    $("c-erros").textContent = fmt(j ? j.erros : 0);
    $("c-robots").textContent = fmt(st.robots_disallowed_count);
    $("c-recusados").textContent = fmt(j && j.recusados);
    const dur = j ? tempoJob(j) : 0;
    $("c-ritmo").textContent = `${dur > 5 && st.requests_count ? Math.round((st.requests_count * 60) / dur) : 0} req/min`;
    $("c-tempo").textContent = mmss(dur);
    $("c-ultima").textContent = (j && j.ultima_url) || "nenhuma";
    // botões por estado
    const pausando = estado === "pausando" || estado === "cancelando" || estado === "iniciando";
    $("bt-pausar").hidden = estado !== "rodando" && estado !== "pausando";
    $("bt-retomar").hidden = estado !== "pausado";
    $("bt-cancelar").hidden = !(estado === "rodando" || estado === "pausando" || estado === "pausado");
    $("bt-novo").hidden = !TERMINAIS.includes(estado);
    // Cancelar continua disponível em "pausando": a pausa espera requisições em voo e o job pode demorar a parar
    const travados = { "bt-pausar": pausando, "bt-cancelar": estado === "cancelando" || estado === "iniciando" };
    for (const [id, trava] of Object.entries(travados)) { const b = $(id); if (trava) b.setAttribute("aria-disabled", "true"); else b.removeAttribute("aria-disabled"); }
    $("bt-pausar").textContent = estado === "pausando" ? "Aguardando requisições em voo…" : "Pausar";
    // avisos
    const av = $("job-avisos");
    limpar(av);
    if (j && j.itens_descartados > 0) av.append(caixa("aviso", "Limite de itens atingido", `${fmt(j.itens_descartados)} itens novos foram descartados (máximo ${fmt(LIM.max_itens)} guardados).`));
    if (estado === "concluido") av.append(caixa("ok", "Crawl concluído", `${fmt(pg)} páginas, ${fmt(j.itens)} itens.`));
    if (estado === "cancelado") av.append(caixa("aviso", "Crawl cancelado", "Os itens já coletados continuam disponíveis para exportar."));
    if (estado === "erro") {
      const e = (j.lista_erros || [])[0];
      av.append(caixa("erro", "Crawl falhou", e ? `${e.code || ""} ${e.message || ""}${e.hint ? " " + e.hint : ""}`.trim() : "Veja os eventos."));
    }
    // eventos: últimos 50
    const evs = ((j && j.lista_erros) || []).slice(-50).reverse();
    $("ev-n").textContent = evs.length ? `(${evs.length})` : "";
    const ul = $("ev-lista");
    limpar(ul);
    if (!evs.length) ul.append(el("li", { class: "muted" }, "Nenhum evento."));
    for (const e of evs) {
      const info = /^RSP-R/.test(e.code || "");
      const li = el("li");
      if (e.code) li.append(chip(e.code, info ? "info" : BLOQUEIO.test(e.code) ? "bloqueio" : "erro"), " ");
      li.append(`${e.message || ""} `, el("span", { class: "mono" }, e.url || ""));
      if (e.hint) li.append(el("span", { class: "muted" }, ` · ${e.hint}`));
      ul.append(li);
    }
    // anúncio só em mudança de estado
    if (estado !== c.ultimoEstado) {
      c.ultimoEstado = estado;
      anunciar(`Crawl ${rotulo}: ${pg} de ${max} páginas, ${j ? j.itens : 0} itens.`);
    }
    desenharItens();
  }

  async function acaoJob(rota, tituloConfirma, textoConfirma, rotuloOk, faseCliente, msgOk) {
    const c = S.crawl;
    if (!c.id) return;
    if (tituloConfirma && !(await confirmar(tituloConfirma, textoConfirma, rotuloOk))) return;
    if (faseCliente) { c.fase = faseCliente; desenharJob(); }
    const r = await api(rota, { id: c.id });
    c.fase = null;
    if (!r.ok) {
      desenharJob();
      msgsCrawl(null, caixaErro(r.erro));
      return;
    }
    c.job = { ...c.job, ...r.job };
    desenharJob();
    agendar(0);
    if (msgOk) toast(msgOk, "ok");
  }
  $("bt-pausar").addEventListener("click", () => { if ($("bt-pausar").getAttribute("aria-disabled") !== "true") acaoJob("/api/crawl/pausar", null, null, null, null, "Pausando: aguardando requisições em voo."); });
  $("bt-retomar").addEventListener("click", () => acaoJob("/api/crawl/retomar", null, null, null, null, "Crawl retomado."));
  $("bt-cancelar").addEventListener("click", () => {
    if ($("bt-cancelar").getAttribute("aria-disabled") === "true") return;
    acaoJob("/api/crawl/cancelar", "Cancelar o crawl?", "Descarta a fila; os itens já coletados ficam disponíveis.", "Cancelar crawl", "cancelando", "Crawl cancelado.");
  });
  $("bt-novo").addEventListener("click", () => {
    clearTimeout(S.crawl.timer);
    const lista = S.crawl.lista;
    S.crawl = novoCrawl();
    S.crawl.lista = lista;
    msgsCrawl(null);
    desenharJob();
    atualizarLista();
    $("c-url").focus();
  });

  // tabela de itens
  function colunas() {
    const c = S.crawl;
    const cols = [];
    const cfg = c.job && c.job.config;
    for (const f of (cfg && cfg.campos) || []) if (!cols.includes(f.nome)) cols.push(f.nome);
    for (const it of c.itens) for (const k of Object.keys(it)) if (k !== "_url" && !cols.includes(k)) cols.push(k);
    cols.push("_url");
    return cols;
  }
  function itensVisiveis(cols) {
    const c = S.crawl;
    let v = c.itens.map((it, i) => ({ it, i }));
    if (c.filtro) {
      const q = c.filtro.toLowerCase();
      v = v.filter(({ it }) => cols.some((k) => soTexto(it[k]).toLowerCase().includes(q)));
    }
    if (c.ordem) {
      v.sort((a, b) => soTexto(a.it[c.ordem]).localeCompare(soTexto(b.it[c.ordem]), "pt-BR", { numeric: true }) * c.dir);
    }
    return v;
  }
  function desenharItens() {
    const c = S.crawl;
    const tem = c.itens.length > 0;
    $("itens-cartao").hidden = !tem && !(c.job && TERMINAIS.includes(c.job.status));
    if ($("itens-cartao").hidden || !c.sujo) return;
    c.sujo = false;
    const cols = colunas();
    const vis = itensVisiveis(cols);
    const POR = 50;
    const paginas = Math.max(1, Math.ceil(vis.length / POR));
    if (c.pag >= paginas) c.pag = paginas - 1;
    const t = el("table", {});
    t.append(el("caption", {}, `${fmt(vis.length)} itens${c.filtro ? ` de ${fmt(c.itens.length)}` : ""}`));
    const trh = el("tr");
    for (const k of cols) {
      const th = el("th", { scope: "col", "aria-sort": c.ordem === k ? (c.dir === 1 ? "ascending" : "descending") : "none" });
      const b = el("button", { type: "button" }, k === "_url" ? "url" : k, c.ordem === k ? (c.dir === 1 ? " ▲" : " ▼") : "");
      b.addEventListener("click", () => {
        if (c.ordem === k) c.dir = -c.dir; else { c.ordem = k; c.dir = 1; }
        c.sujo = true;
        desenharItens();
      });
      th.append(b);
      trh.append(th);
    }
    t.append(el("thead", {}, trh));
    const tb = el("tbody");
    for (const { it, i } of vis.slice(c.pag * POR, (c.pag + 1) * POR)) {
      const tr = el("tr", { class: "clica" + (i === c.sel ? " sel" : ""), tabindex: "0" });
      for (const k of cols) tr.append(el("td", { title: soTexto(it[k]), class: k === "_url" ? "mono" : "" }, soTexto(it[k])));
      const abrir = () => { c.sel = i; $("it-det-pre").textContent = JSON.stringify(it, null, 2); $("it-detalhe").hidden = false; $("it-det-t").textContent = `Item ${i + 1}`; $("it-det-t").focus(); c.sujo = true; desenharItens(); };
      tr.addEventListener("click", abrir);
      tr.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); abrir(); } });
      tb.append(tr);
    }
    t.append(tb);
    limpar($("it-tabela"));
    $("it-tabela").append(t);
    const pag = $("it-pag");
    limpar(pag);
    const ant = el("button", { type: "button" }, "Anterior"), prox = el("button", { type: "button" }, "Próxima");
    if (c.pag === 0) ant.disabled = true;
    if (c.pag >= paginas - 1) prox.disabled = true;
    ant.addEventListener("click", () => { c.pag--; c.sujo = true; desenharItens(); });
    prox.addEventListener("click", () => { c.pag++; c.sujo = true; desenharItens(); });
    pag.append(ant, el("span", {}, `Página ${c.pag + 1} de ${paginas}`), prox);
    const av = $("it-aviso");
    limpar(av);
    if (c.itens.length >= LIM.max_itens) av.append(caixa("aviso", "Limite de itens", `Guardados ${fmt(LIM.max_itens)} itens; os novos são descartados.`));
  }
  $("it-filtro").addEventListener("input", () => { S.crawl.filtro = $("it-filtro").value.trim(); S.crawl.pag = 0; S.crawl.sujo = true; desenharItens(); });
  $("it-det-fechar").addEventListener("click", () => { $("it-detalhe").hidden = true; S.crawl.sel = -1; S.crawl.sujo = true; desenharItens(); });
  function nomeExport(ext) {
    const j = S.crawl.job;
    return `raspador-crawl-${hostSeguro(j && j.url)}-${carimbo()}.${ext}`;
  }
  $("bt-json").addEventListener("click", () => {
    baixar(new Blob([JSON.stringify(S.crawl.itens, null, 2)], { type: "application/json;charset=utf-8" }), nomeExport("json"));
  });
  $("bt-csv").addEventListener("click", () => {
    baixar(new Blob([montarCsv(colunas(), S.crawl.itens)], { type: "text/csv;charset=utf-8" }), nomeExport("csv"));
  });

  // --- Pesquisar tema ------------------------------------------------------------------------------------------------
  // a busca vem de /api/pesquisa; cada página é lida por /api/ler, com as mesmas guardas da tela Ler página
  const Q = {
    consulta: $("pq-consulta"), limite: $("pq-limite"), dominio: $("pq-dominio"), pais: $("pq-pais"), idioma: $("pq-idioma"),
    recencia: $("pq-recencia"), motor: $("pq-motor"),
  };
  S.pesq = { ocupado: false, lendo: false, salvando: false, parar: false, dados: null, leituras: {}, quando: "" };
  function avisoChave() {
    const host = $("pq-sem-chave");
    limpar(host);
    const p = S.info && S.info.pesquisa;
    if (!p) { host.hidden = true; return; }
    if (p.disponivel) {
      if (p.id === "claude") {
        host.append(caixa(
          "ok", "Pesquisa pelo Claude Code",
          (p.origem === "variavel" ? `${p.variavel_provedor}=claude: ` : "Sem chave da Brave e com o Claude Code instalado: ") +
            "as URLs vêm do WebSearch da sua assinatura, sem custo extra e sem chave. Cada pesquisa leva de 15 a 60 s e conta no limite de uso do seu plano; só entram links que a busca devolveu de fato. " +
            (p.origem === "variavel" ? "Sem login na assinatura, a pesquisa recusa com RSP-S001." : "Sem login na assinatura, a pesquisa cai na You.com grátis."),
        ));
        host.hidden = false;
        return;
      }
      if (p.id !== "you") { host.hidden = true; return; }
      const porVariavel = p.origem === "variavel";
      host.append(caixa(
        "info", "Pesquisa grátis pela You.com",
        (porVariavel ? `${p.variavel_provedor}=you: ` : "Sem chave da Brave: ") +
          "as URLs vêm do MCP gratuito da You.com, sem cadastro. A cota grátis é pequena e sem garantia; se ela recusar por limite (RSP-S004), espere e tente depois.",
        el("p", {}, "Para mais volume, encerre o painel (Ctrl-C) e abra de novo com a Brave:"),
        el("pre", { class: "codigo" }, (porVariavel ? `unset ${p.variavel_provedor}\n` : "") + `export ${p.variavel}=sua-chave\nraspador ui`),
      ));
      host.hidden = false;
      return;
    }
    if (p.id !== "brave") { host.append(caixa("aviso", "Pesquisa indisponível", p.erro)); host.hidden = false; return; }
    const link = el("a", { href: "https://api-dashboard.search.brave.com", target: "_blank", rel: "noopener noreferrer" }, "api-dashboard.search.brave.com");
    host.append(caixa(
      "aviso", "Pesquisa sem chave configurada",
      `${p.variavel_provedor}=brave pede a ${p.provedor}, que precisa de uma chave na variável ${p.variavel}. Sem essa escolha, a pesquisa usa o Claude Code (se instalado) ou a You.com grátis.`,
      el("p", {}, "Crie a chave em ", link, ", encerre o painel (Ctrl-C) e abra de novo com a variável definida no mesmo terminal:"),
      el("pre", { class: "codigo" }, `export ${p.variavel}=sua-chave\nraspador ui`),
      "Esta tela não recebe a chave: ela fica só no ambiente de quem inicia o painel.",
    ));
    host.hidden = false;
  }
  function estadoLeitura(l) {
    const e = el("span", { class: "pq-estado" });
    if (!l) return e;
    if (l.ok) e.append(badge(l.status));
    else if (l.erro && l.erro.code) e.append(chip(l.erro.code, BLOQUEIO.test(l.erro.code) ? "bloqueio" : "erro"));
    else e.append("não lida");
    return e;
  }
  function desenharPesquisa() {
    const r = S.pesq.dados;
    if (!r) return;
    const lista = $("pq-lista");
    limpar(lista);
    const lidas = Object.values(S.pesq.leituras).filter((x) => x.ok).length;
    $("pq-frase").textContent = r.resultados.length
      ? `${plural(r.resultados.length, "página", "páginas")} para “${r.consulta}” (${r.provedor}, ${plural(r.chamadas_api, "consulta", "consultas")} da API). ${plural(lidas, "lida", "lidas")}.`
      : `Nenhum resultado para “${r.consulta}”.`;
    for (const b of ["pq-ler", "pq-md", "pq-jsonl"]) $(b).disabled = !r.resultados.length;
    // motivo visível e ligado ao botão: title some no toque e no leitor de tela, e botão desabilitado não tem foco
    const acv = S.info && S.info.acervo;
    const disponivel = !!(acv && acv.disponivel);
    $("pq-acervo").disabled = !r.resultados.length || !disponivel || !r.pesquisa_id || !!S.pesq.salvando;
    $("pq-acervo-motivo").textContent = disponivel
      ? "Salvar no acervo grava em " + acv.caminho + "."
      : "Salvar no acervo indisponível: " + ((acv && acv.motivo) || "acervo não configurado.");
    for (const x of r.resultados) {
      const l = S.pesq.leituras[x.posicao];
      const marca = el("input", { type: "checkbox" });
      marca.setAttribute("aria-label", "Marcar para ler: " + x.titulo);
      marca.checked = x.marcado !== false;
      marca.addEventListener("change", () => { x.marcado = marca.checked; });
      const u = httpOuNada(x.url);
      const titulo = u ? el("a", { href: u.href, target: "_blank", rel: "noopener noreferrer" }, x.titulo) : el("span", {}, x.titulo);
      const abrir = el("button", { type: "button", class: "link mini" }, "Abrir em Ler página");
      abrir.addEventListener("click", () => {
        F.url.value = x.url;
        F.seletor.value = "";
        ajustarLer();
        ir("ler");
        F.url.focus();
        toast("URL levada para Ler página. Nada foi enviado.", "ok");
      });
      const li = el("li", { class: "pq-item" },
        el("div", { class: "pq-topo" }, marca,
          el("div", { class: "pq-tit" }, el("span", { class: "pq-pos" }, `${x.posicao}.`), " ", titulo, el("div", { class: "mono dica quebra" }, x.url)),
          estadoLeitura(l)),
        x.descricao ? el("p", { class: "dica" }, x.descricao + (x.idade ? ` · ${x.idade}` : "")) : null,
        el("div", { class: "barra-acoes" }, abrir));
      if (l && l.ok) {
        const det = el("details", {}, el("summary", {}, `Conteúdo lido (${fmt(l.tamanho)} caracteres${l.truncado ? ", truncado" : ""})`));
        const prev = el("div", { class: "painel previa" });
        prev.append(renderMd(l.conteudo || ""));
        det.append(prev);
        li.append(det);
      } else if (l) {
        const e = l.erro || {};
        li.append(el("p", { class: "dica" }, (e.message || "Não lida.") + (e.hint ? " O que fazer: " + e.hint : "")));
      }
      lista.append(li);
    }
  }
  $("form-pesquisa").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if ($("pq-enviar").getAttribute("aria-disabled") === "true" || S.pesq.ocupado || S.pesq.lendo) return;
    const consulta = Q.consulta.value.trim();
    const okC = marcar(Q.consulta, consulta.length > 0 && consulta.length <= 400);
    const limite = inteiroEm(Q.limite, 1, 50);
    const dom = inteiroEm(Q.dominio, 0, 50);
    const pais = Q.pais.value.trim(), idioma = Q.idioma.value.trim().toLowerCase();
    const okP = marcar(Q.pais, !pais || /^([A-Za-z]{2}|ALL|all)$/.test(pais));
    const okI = marcar(Q.idioma, !idioma || /^[a-z]{2,3}(-[a-z]{2,4})?$/.test(idioma));
    if (!okC || limite === null || dom === null || !okP || !okI) { toast("Confira os campos marcados.", "erro"); return; }
    const dados = { consulta, limite, max_por_dominio: dom };
    if (pais) dados.pais = pais.toUpperCase();
    if (idioma) dados.idioma = idioma;
    if (Q.recencia.value) dados.recencia = Q.recencia.value;
    S.pesq.ocupado = true;
    $("pq-vazio").hidden = true;
    $("pq-erro").hidden = true;
    $("pq-ok").hidden = true;
    $("pq-carregando").hidden = false;
    $("pq-enviar").setAttribute("aria-busy", "true");
    const r = await api("/api/pesquisa", dados);
    S.pesq.ocupado = false;
    $("pq-enviar").removeAttribute("aria-busy");
    $("pq-carregando").hidden = true;
    if (!r.ok) { mostrarCaixa($("pq-erro"), r.erro); return; }
    S.pesq.dados = r;
    S.pesq.leituras = {};
    S.pesq.quando = new Date().toISOString();
    limpar($("pq-acervo-msg"));
    $("pq-todas").checked = true;
    $("pq-prog").textContent = "";
    desenharPesquisa();
    $("pq-ok").hidden = false;
    $("pq-cab-t").focus();
  });
  $("pq-limpar").addEventListener("click", () => {
    $("form-pesquisa").reset();
    for (const i of Object.values(Q)) i.removeAttribute("aria-invalid");
    Q.consulta.focus();
  });
  $("pq-todas").addEventListener("change", () => {
    if (!S.pesq.dados) return;
    for (const x of S.pesq.dados.resultados) x.marcado = $("pq-todas").checked;
    desenharPesquisa();
  });
  $("pq-parar").addEventListener("click", () => { S.pesq.parar = true; $("pq-prog").textContent = "Parando depois da página atual…"; });
  $("pq-ler").addEventListener("click", async () => {
    if ($("pq-ler").getAttribute("aria-disabled") === "true" || S.pesq.lendo || !S.pesq.dados) return;
    const alvos = S.pesq.dados.resultados.filter((x) => x.marcado !== false && !(S.pesq.leituras[x.posicao] || {}).ok);
    if (!alvos.length) { toast("Nada marcado para ler (ou tudo já foi lido).", "info"); return; }
    S.pesq.lendo = true;
    S.pesq.parar = false;
    $("pq-parar").hidden = false;
    $("pq-ler").setAttribute("aria-disabled", "true");
    $("pq-enviar").setAttribute("aria-disabled", "true");
    const js = Q.motor.value === "navegador";
    let feitas = 0, interrompida = "";
    for (const x of alvos) {
      if (S.pesq.parar) break;
      $("pq-prog").textContent = `Lendo ${feitas + 1} de ${alvos.length}: ${hostDe(x.url)}…`;
      anunciar(`Lendo ${feitas + 1} de ${alvos.length}`);
      // terceiros: a URL veio do índice de busca, então a guarda de endereço interno vale mesmo com --allow-private
      const r = await api("/api/ler", { url: x.url, formato: "markdown", max_chars: 20000, timeout: 30, js, terceiros: true, pesquisa_id: S.pesq.dados.pesquisa_id });
      const codigo = r.erro && r.erro.code;
      if (codigo === "RSP-I001") {  // navegador ocupado em outra leitura: para sem marcar esta nem as próximas
        interrompida = "o navegador está ocupado com outra leitura; tente de novo em instantes";
        break;
      }
      if (r.rede || (!r.ok && r.erro && r.erro.message === MSG_SEM_TOKEN)) {  // painel fora do ar: não insiste
        interrompida = r.erro.message;
        break;
      }
      S.pesq.leituras[x.posicao] = r;
      feitas++;
      desenharPesquisa();
      if (feitas < alvos.length && !S.pesq.parar) await new Promise((ok) => setTimeout(ok, 1000));  // educado com os sites
    }
    S.pesq.lendo = false;
    $("pq-parar").hidden = true;
    if (TOKEN && $("sem-token").hidden) {  // com o token caído, marcarSemToken() manda: os botões ficam travados
      $("pq-ler").removeAttribute("aria-disabled");
      $("pq-enviar").removeAttribute("aria-disabled");
    }
    const ok = alvos.filter((x) => (S.pesq.leituras[x.posicao] || {}).ok).length;
    $("pq-prog").textContent = `${ok} de ${plural(feitas, "página lida", "páginas lidas")}${S.pesq.parar ? " (parado)" : ""}.`
      + (interrompida ? ` Interrompido: ${interrompida}.` : "");
    if (interrompida) toast("Leitura interrompida: " + interrompida, "erro");
    anunciar($("pq-prog").textContent);
  });
  function pesqMarkdown() {
    const r = S.pesq.dados;
    const lidas = Object.values(S.pesq.leituras).filter((l) => l.ok).length;
    const linhas = [`# Pesquisa: ${r.consulta}`, "", `URLs: ${r.provedor} · ${S.pesq.quando} · ${r.resultados.length} resultados, ${lidas} lidos`, ""];
    for (const x of r.resultados) {
      linhas.push(`## ${x.posicao}. ${x.titulo}`, "", `<${x.url}>`, "");
      if (x.descricao) linhas.push(`> ${x.descricao}`, "");
      const l = S.pesq.leituras[x.posicao];
      if (!l) continue;
      if (!l.ok) { const e = l.erro || {}; linhas.push(`*Não lido: ${e.code ? e.code + ": " : ""}${e.message || ""}*`, ""); continue; }
      linhas.push((l.conteudo || "").trim(), "");
      if (l.truncado) linhas.push("*[conteúdo truncado]*", "");
    }
    return linhas.join("\n").trimEnd() + "\n";
  }
  function pesqJsonl() {
    const r = S.pesq.dados;
    return r.resultados.map((x) => {
      const l = S.pesq.leituras[x.posicao];
      const linha = { consulta: r.consulta, posicao: x.posicao, url: x.url, titulo: x.titulo, descricao: x.descricao, idade: x.idade || null };
      if (l) {
        Object.assign(linha, {
          ok: !!l.ok, status: l.status ?? null, url_final: l.url_final ?? null, erro: l.ok ? null : (l.erro || null),
          conteudo: l.ok ? l.conteudo || "" : "", truncado: !!l.truncado,
        });
      }
      linha.coletado_em = S.pesq.quando;
      return JSON.stringify(linha);
    }).join("\n") + "\n";
  }
  $("pq-md").addEventListener("click", () => {
    if (!S.pesq.dados) return;
    baixar(new Blob([pesqMarkdown()], { type: "text/markdown;charset=utf-8" }), `pesquisa-${carimbo()}.md`);
  });
  // o servidor grava o que ele mesmo buscou e leu nesta execução; a página só diz qual pesquisa
  $("pq-acervo").addEventListener("click", async () => {
    const r = S.pesq.dados;
    if (!r || !r.pesquisa_id || S.pesq.lendo || S.pesq.salvando || $("pq-acervo").disabled) return;
    const b = $("pq-acervo");
    S.pesq.salvando = true;  // desenharPesquisa não reabilita o botão enquanto a gravação espera a trava
    b.disabled = true;
    b.setAttribute("aria-busy", "true");
    let g;
    try {
      g = await api("/api/acervo/salvar", { pesquisa_id: r.pesquisa_id });
    } finally {
      S.pesq.salvando = false;
      b.removeAttribute("aria-busy");
      if (S.pesq.dados) desenharPesquisa();
    }
    if (S.pesq.dados !== r) return;  // outra pesquisa já está na tela
    const alvo = $("pq-acervo-msg");
    limpar(alvo);
    if (!g.ok) { alvo.append(caixaErro(g.erro)); return; }
    const titulo = g.ja_salva ? "Já estava salva" : "Salvo no acervo";
    const texto = g.ja_salva
      ? `Nada mudou desde a última gravação desta pesquisa (pesquisa #${g.pesquisa}).`
      : `${g.novas} página(s) nova(s), ${g.atualizadas} atualizada(s), ${g.lidas} com texto (pesquisa #${g.pesquisa}).`;
    alvo.append(caixa("ok", titulo, texto, el("p", { class: "dica" }, g.caminho)));
  });
  $("pq-jsonl").addEventListener("click", () => {
    if (!S.pesq.dados) return;
    baixar(new Blob([pesqJsonl()], { type: "application/x-ndjson;charset=utf-8" }), `pesquisa-${carimbo()}.jsonl`);
  });

  // --- Histórico ---------------------------------------------------------------------------------------------------
  const lembrarHist = () => lembrar("hist-on") === "1";
  function entradaLocal(e) {
    const p = e.params || {};
    return {
      tipo: e.tipo, url: semCredencial(e.url), seletor: p.css_selector || "", formato: p.formato || "",
      motor: p.js ? "navegador" : e.tipo === "captura" ? "navegador" : "http", code: e.code || "", status: e.status || null, quando: e.quando,
    };
  }
  async function sincronizarLocal() {
    const r = await api("/api/historico", {});
    if (!r.ok) return;
    let locais = [];
    try { locais = JSON.parse(lembrar("hist") || "[]"); } catch (_) { locais = []; }
    const novos = r.entradas.map(entradaLocal);
    const chaves = new Set(locais.map((x) => x.quando + x.tipo + x.url));
    for (const n of novos) if (!chaves.has(n.quando + n.tipo + n.url)) locais.unshift(n);
    guardar("hist", JSON.stringify(locais.slice(0, 200)));
  }
  async function carregarHist() {
    const r = await api("/api/historico", {});
    const msg = $("h-msg");
    limpar(msg);
    if (!r.ok) { msg.append(caixaErro(r.erro)); return; }
    S.hist.lista = r.entradas || [];
    $("h-lembrar").checked = lembrarHist();
    if (lembrarHist()) await sincronizarLocal();
    desenharHist();
  }
  function desenharHist() {
    const tipo = $("h-tipo").value, so = $("h-erros").checked;
    const lista = S.hist.lista.filter((e) => (!tipo || e.tipo === tipo) && (!so || !e.ok));
    const raiz = $("h-tabela");
    limpar(raiz);
    if (!lista.length) {
      raiz.append(el("div", { class: "vazio" }, el("p", {}, "Nada aqui ainda. As leituras e crawls desta execução aparecem aqui.")));
    } else {
      const t = el("table", {}, el("caption", {}, `${plural(lista.length, "entrada", "entradas")}, mais recente primeiro`));
      t.append(el("thead", {}, el("tr", {}, ...["Tipo", "Alvo", "Resultado", "Tempo", "Quando", ""].map((h) => el("th", { scope: "col" }, h)))));
      const tb = el("tbody");
      for (const e of lista) {
        const u = httpOuNada(e.url);
        const resultado = el("td", {}, e.status ? badge(e.status) : null, e.code ? chip(e.code, BLOQUEIO.test(e.code) ? "bloqueio" : "erro") : null, !e.status && !e.code ? (e.ok ? "ok" : "falhou") : null);
        const bt = el("button", { type: "button" }, "Detalhes");
        bt.setAttribute("aria-label", `Detalhes da entrada ${e.id}`);
        bt.addEventListener("click", () => {
          S.hist.sel = e;
          $("h-det-pre").textContent = JSON.stringify({ tipo: e.tipo, url: e.url, ok: e.ok, status: e.status, code: e.code, params: e.params }, null, 2);
          $("h-detalhe").hidden = false;
          $("h-det-t").focus();
        });
        const alvoTxt = e.tipo === "pesquisa" ? `“${(e.params || {}).consulta || ""}”` : u ? u.host + u.pathname : e.url;
        tb.append(el("tr", {}, el("td", {}, e.tipo), el("td", { class: e.tipo === "pesquisa" ? "" : "mono", title: e.tipo === "pesquisa" ? alvoTxt : e.url }, alvoTxt), resultado, el("td", {}, e.ms == null ? "" : `${fmt(e.ms)} ms`), el("td", {}, hora(e.quando)), el("td", {}, bt)));
      }
      t.append(tb);
      raiz.append(t);
    }
    // lembradas neste navegador
    const loc = $("h-locais");
    limpar(loc);
    if (lembrarHist()) {
      let locais = [];
      try { locais = JSON.parse(lembrar("hist") || "[]"); } catch (_) { locais = []; }
      loc.append(el("h2", { class: "h-sec" }, `Lembradas neste navegador (${locais.length})`));
      const ul = el("ul", { class: "lista-ev" });
      for (const x of locais.slice(0, 50)) ul.append(el("li", {}, `${hora(x.quando)} · ${x.tipo} · ${x.url}${x.seletor ? " · " + x.seletor : ""}${x.code ? " · " + x.code : x.status ? " · " + x.status : ""}`));
      loc.append(ul);
    }
  }
  $("h-tipo").addEventListener("change", desenharHist);
  $("h-erros").addEventListener("change", desenharHist);
  $("h-atualizar").addEventListener("click", carregarHist);
  $("h-det-fechar").addEventListener("click", () => { $("h-detalhe").hidden = true; });
  $("h-limpar").addEventListener("click", async () => {
    if ($("h-limpar").getAttribute("aria-disabled") === "true") return;
    if (!(await confirmar("Limpar o histórico?", "Apaga o histórico desta execução no servidor e o que foi lembrado neste navegador.", "Limpar tudo"))) return;
    const r = await api("/api/historico/limpar", {});
    esquecer("hist");
    if (!r.ok) { limpar($("h-msg")); $("h-msg").append(caixaErro(r.erro)); return; }
    S.hist.lista = [];
    $("h-detalhe").hidden = true;
    desenharHist();
    toast("Histórico limpo.", "ok");
  });
  $("h-lembrar").addEventListener("change", () => {
    if ($("h-lembrar").checked) { guardar("hist-on", "1"); sincronizarLocal().then(desenharHist); }
    else { guardar("hist-on", "0"); esquecer("hist"); desenharHist(); toast("O que foi lembrado foi apagado deste navegador.", "ok"); }
  });
  $("h-repetir").addEventListener("click", () => {
    const e = S.hist.sel;
    if (!e) return;
    const p = e.params || {};
    if (e.tipo === "pesquisa") {
      Q.consulta.value = p.consulta || "";
      Q.limite.value = String(p.limite || 10);
      Q.dominio.value = String(p.max_por_dominio || 0);
      Q.pais.value = p.pais || "";
      Q.idioma.value = p.idioma || "";
      Q.recencia.value = p.recencia || "";
      ir("pesquisa");
      Q.consulta.focus();
    } else if (e.tipo === "crawl") {
      $("c-url").value = e.url;
      ir("crawl");
    } else {
      F.url.value = e.url;
      F.seletor.value = p.css_selector || "";
      if (e.tipo === "captura") {
        document.querySelector('input[name="ler-modo"][value="captura"]').checked = true;
        if (p.alvo) F.alvo.value = p.alvo;
      } else {
        document.querySelector('input[name="ler-modo"][value="texto"]').checked = true;
        document.querySelector(`input[name="ler-motor"][value="${p.js ? "navegador" : "http"}"]`).checked = true;
        if (["markdown", "text", "html"].includes(p.formato)) F.formato.value = p.formato;
        F.wait.value = p.wait_selector || "";
        F.idle.checked = !!p.network_idle;
        F.shadow.checked = !!p.pierce_shadow;
        F.recursos.checked = !!p.disable_resources;
        if (e.tipo === "enviar" && S.info && S.info.allow_write) { F.metodo.value = p.metodo || "POST"; F.tipo.value = p.tipo_corpo || "json"; }
      }
      ajustarLer();
      ir("ler");
      F.url.focus();
    }
    toast("Formulário preenchido. Nada foi enviado.", "ok");
  });

  // --- Política do spider ------------------------------------------------------------------------------------------
  const P = {
    delay: $("pol-delay"), slots: $("pol-slots"), estrategia: $("pol-estrategia"), outro: $("pol-estrategia-outro"),
    retry: $("pol-retry"), override: $("pol-override"), robots: $("pol-robots"),
  };
  P.estrategia.addEventListener("change", () => {
    P.outro.hidden = P.estrategia.value !== "__outro";
    if (!P.outro.hidden) P.outro.focus();
  });
  $("pol-padrao").addEventListener("click", () => {
    P.delay.value = "1.0"; P.slots.value = "1"; P.estrategia.value = "bfs"; P.outro.hidden = true; P.outro.value = "";
    P.retry.value = "300"; P.override.value = ""; P.robots.checked = true;
    $("pol-resultado").hidden = true;
  });
  function numero(input) {
    const v = Number(input.value);
    const ok = input.value.trim() !== "" && Number.isFinite(v);
    marcar(input, ok);
    return ok ? v : null;
  }
  $("form-politica").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (ev.submitter && ev.submitter.getAttribute("aria-disabled") === "true") return;
    const delay = numero(P.delay), slots = numero(P.slots), retry = numero(P.retry);
    const slotsOk = slots !== null && Number.isInteger(slots);
    marcar(P.slots, slotsOk);
    if (delay === null || !slotsOk || retry === null) { toast("Confira os campos marcados.", "erro"); return; }
    const dados = {
      download_delay: delay, concurrent_requests_per_domain: slots,
      crawl_strategy: P.estrategia.value === "__outro" ? P.outro.value : P.estrategia.value,
      max_retry_after: retry, robots_txt_obey: P.robots.checked,
    };
    if (P.override.value.trim()) dados.policy_override = P.override.value.trim();
    const r = await api("/api/politica", dados);
    $("pol-resultado").hidden = false;
    const v = $("pol-veredito");
    limpar(v);
    $("pol-ok").hidden = true;
    if (!r.ok) {
      const c = caixaErro(r.erro);
      if (r.erro && /^RSP-P/.test(r.erro.code || "")) c.append(el("p", { class: "dica" }, "O policy_override só vale para o ritmo (e é auditado); não libera robots.txt nem estratégia."));
      v.append(c);
      c.firstChild.focus();
      return;
    }
    v.append(caixa("ok", "Política válida"));
    limpar($("pol-efetivo"));
    $("pol-efetivo").append(tabelaKV(Object.entries(r.efetivo || {})));
    $("pol-codigo").textContent = r.codigo || "";
    $("pol-ok").hidden = false;
    S.polEfetivo = r.efetivo || {};
  });
  $("pol-copiar").addEventListener("click", (ev) => copiar($("pol-codigo").textContent, ev.currentTarget));
  $("pol-usar").addEventListener("click", () => {
    const e = S.polEfetivo || {};
    if (e.download_delay !== undefined) $("c-delay").value = String(e.download_delay);
    if (e.concurrent_requests_per_domain !== undefined) $("c-slots").value = String(e.concurrent_requests_per_domain);
    if (["bfs", "dfs"].includes(e.crawl_strategy)) $("c-estrategia").value = e.crawl_strategy;
    toast("Valores copiados para o Crawl.", "ok");
    ir("crawl");
  });

  // --- Ambiente e info ---------------------------------------------------------------------------------------------
  async function carregarAmbiente() {
    const msg = $("amb-msg");
    limpar(msg);
    const lista = $("amb-lista");
    const r = S.info ? { ok: true, ...S.info } : await api("/api/info", {});
    if (!r.ok) { limpar(lista); msg.append(caixaErro(r.erro)); return; }
    const jl = await api("/api/crawl/lista", {});
    const lim = r.limites || LIM;
    const linhas = [
      ["Versão", r.versao],
      ["User-Agent efetivo", r.user_agent],
      ["Contato", r.contact || "sem contato (UA genérico)"],
      ["Saída de rede", r.proxy ? `proxy ${r.proxy}: o site vê o IP do proxy, não o seu` : "direta: o site vê o seu IP"],
      ["Rede privada", r.allow_private ? "liberada" : "bloqueada"],
      ["Escrita (POST/PUT)", r.allow_write ? "ligada" : "desligada (só GET)"],
      ["Base do crawl", `${r.crawl_base}${r.crawl_persistente ? "" : ""}`],
      ["Checkpoint persistente", r.crawl_persistente ? "sim" : "não (diretório temporário)"],
      ["Job atual", jl.ok && jl.ativo ? jl.ativo : "nenhum"],
      ["Máx. de caracteres", lim.max_chars.join(" a ")],
      ["Timeout (s)", lim.timeout.join(" a ")],
      ["Páginas por crawl", lim.max_paginas.join(" a ")],
      ["Campos por crawl", String(lim.max_campos)],
      ["Itens guardados", fmt(lim.max_itens)],
      ["Corpo POST/PUT (caracteres)", fmt(lim.max_corpo)],
    ];
    limpar(lista);
    for (const [k, val] of linhas) lista.append(el("dt", {}, k), el("dd", { class: "quebra" }, String(val)));
  }
  $("amb-copiar").addEventListener("click", (ev) => copiar($("amb-cmd").textContent, ev.currentTarget));

  function aplicarInfo() {
    const i = S.info;
    if (!i) return;
    for (const k of Object.keys(LIM)) if (i.limites && i.limites[k] !== undefined) LIM[k] = i.limites[k];
    $("f-versao").textContent = "versão " + i.versao;
    $("f-contato").textContent = i.contact ? "contato " + i.contact : "sem contato: UA genérico";
    $("f-saida").textContent = i.proxy ? "saída: proxy " + i.proxy : "saída: direta";
    $("f-saida").title = i.proxy
      ? "Leitura, screenshot e crawl saem por este proxy, fixo nesta execução. O site vê o IP do proxy e o User-Agent do raspador."
      : "Sem proxy: o site vê o IP desta máquina. Para usar um, abra o painel com raspador ui --proxy.";
    const rede = $("chip-rede"), esc = $("chip-escrita");
    rede.textContent = "rede privada: " + (i.allow_private ? "liberada" : "bloqueada");
    esc.textContent = "escrita: " + (i.allow_write ? "ligada" : "desligada");
    rede.classList.toggle("on", !!i.allow_private);
    esc.classList.toggle("on", !!i.allow_write);
    F.max.max = String(LIM.max_chars[1]);
    F.timeout.max = String(LIM.timeout[1]);
    $("c-max").max = String(LIM.max_paginas[1]);
    if (i.allow_write) F.corpo.maxLength = LIM.max_corpo;
    $("ler-corpo-dica").textContent = `até ${fmt(LIM.max_corpo)} caracteres`;
    ajustarLer();
    contarCampos();
    avisoChave();
  }

  // --- início ----------------------------------------------------------------------------------------------------
  async function iniciar() {
    if (!TOKEN) { marcarSemToken(); return; }
    const r = await api("/api/info", {});
    if (r.ok) { S.info = r; aplicarInfo(); if (S.rota === "ambiente") carregarAmbiente(); }
    else if (r.erro) { $("f-versao").textContent = "versão ?"; }
    await atualizarLista();
  }
  contarCampos();
  ajustarLer();
  rotear(false);
  if (S.rota === "ler") F.url.focus();
  if (!TOKEN) marcarSemToken();
  iniciar();
})();
