# raspador

Raspagem web que respeita o site, construída sobre o [Scrapling](https://github.com/D4Vinci/Scrapling) 0.5.1.

Um produto da equipe [semente.dev](https://semente.dev), by Alexandre Camerini.

> Primeira vez? Comece pelo [guia de uso](https://github.com/AlexandreCamerini/raspador/blob/main/docs/GUIA.md). Riscos, mitigações e como relatar uma
> vulnerabilidade estão em [SECURITY.md](https://github.com/AlexandreCamerini/raspador/blob/main/SECURITY.md).

- O robots.txt é sempre respeitado. Na CLI, no MCP e nos spiders não há como desligá-lo (`RSP-P004`). A regra usada
  é a do grupo `raspador` ou, se ele não existir, a do grupo `*`.
- Toda requisição se identifica com o User-Agent `raspador/<versão>`, e você pode acrescentar um contato
  (`--contact`).
- Não há evasão anti-bot: nada de imitar navegador, impressão digital TLS, solver de Cloudflare, stealth ou
  rotação de proxy para fugir de bloqueio.

As opções que o Scrapling oferece para disfarce não existem no raspador. Se você tentar usá-las, recebe um erro
`RSP-P...` que diz o motivo e o que fazer em vez disso. O raspador usa uma allowlist (o que não está na lista é
recusado) porque o upstream repassa ao curl qualquer opção que não conhece.

> Em sites com anti-bot (Cloudflare, desafios JavaScript, bloqueio por impressão digital), o raspador falha onde o
> Scrapling passaria. É intencional. Na CLI e no MCP, a falha vem com o código (`RSP-H403`, por exemplo) e o aviso
> de que o raspador não contorna bloqueios. Na API Python, o 403 volta como resposta normal (`page.status`). Se
> você precisa desses dados, peça acesso ou use a API oficial do site.

> Modelo de ameaça: o raspador evita acidente e configuração errada, não sabotagem. Quem importa `scrapling`
> direto passa por cima desta camada.

## Instalação

Requer Python 3.12 ou mais novo. No PyPI o pacote se chama `raspador-compliant`, porque o nome `raspador` já
pertence a outro projeto. O import e o comando continuam sendo `raspador`.

```bash
pip install raspador-compliant              # biblioteca + CLI
pip install "raspador-compliant[mcp]"       # + servidor MCP
raspador install                            # baixa o Chromium; só é necessário para fetch/navegador
```

Para usar só a CLI, isolada do resto do sistema: `uv tool install "raspador-compliant[mcp]"` (ou `pipx install`).
Sem Python na máquina, há uma imagem com o Chromium já instalado, publicada a cada versão a partir da próxima:
`docker run --rm ghcr.io/alexandrecamerini/raspador ler https://quotes.toscrape.com/` (para o MCP em stdio,
`docker run --rm -i ghcr.io/alexandrecamerini/raspador mcp`).

> Não instale `raspador-compliant` no mesmo ambiente que o pacote `raspador` do PyPI (outro projeto, parado desde
> 2013): os dois criam o módulo `raspador` e um sobrescreve o outro.

| Extra | O que traz |
|---|---|
| (nenhum) | HTTP, parser, spiders, CLI e navegador. O Playwright já vem com o `scrapling[fetchers]`, que também instala o patchright e os comandos `scrapling` e `scrapling-mcp` (com stealth). O raspador importa o patchright só por tipos e nunca navega com ele; não configure o `scrapling-mcp` no lugar do `raspador mcp` |
| `browser` | fixa o Playwright na série 1.64, a mesma revisão de Chromium do upstream |
| `mcp` | SDK do MCP para o `raspador mcp`, com o mesmo pin do Playwright |
| `shell` | IPython para o `raspador shell` |
| `uvloop` | loop de eventos mais rápido para `Spider.start(use_uvloop=True)` (winloop no Windows) |
| `acervo` | DuckDB para o acervo local (`raspador tema --salvar`, `raspador acervo`, botão Salvar no acervo do painel); a biblioteca ocupa uns 45 MB |

Para usar como biblioteca num projeto: `uv add raspador-compliant`. Para trabalhar no código, veja
[Desenvolvimento](#desenvolvimento).

## Uso rápido

### CLI

`raspador` sem nada mostra exemplos. O comando do dia a dia é `ler`:

```bash
raspador ler https://quotes.toscrape.com/                  # a página, legível, na tela
raspador ler https://quotes.toscrape.com/ -o pagina.md     # grava num arquivo
raspador ler https://quotes.toscrape.com/ -s "span.text"   # só o trecho que interessa (seletor CSS)
raspador ler https://quotes.toscrape.com/js/ --js          # página montada por JavaScript (raspador install antes)
```

Na tela, `ler` mostra Markdown: títulos, listas e links continuam reconhecíveis. Com `-o`, o formato vem da
extensão: `.md` gera Markdown, `.html` gera HTML, qualquer outra gera texto.

Para scripts e casos avançados (headers, cookies, proxy, `--report json`) existem `get` e `fetch`, com o arquivo de
saída opcional (sem ele, texto na tela):

```bash
raspador get https://exemplo.com.br/noticia noticia.md --contact mailto:voce@exemplo.com
raspador fetch https://exemplo.com.br/app pagina.html --wait-selector "#conteudo"
```

`post`, `put` e `delete` também existem, mas ficam fora da ajuda principal (`raspador post --help`).

Para usar proxy com credencial, passe a URL pela variável `RASPADOR_PROXY`, e não por `--proxy`, para que a senha
não fique no histórico do shell nem no `ps`.

| Saída | Significado |
|---|---|
| 0 | ok |
| 1 | bug do raspador |
| 2 | uso errado (URL, seletor, proxy inválido) |
| 3 | política: opção recusada (`RSP-P...`) |
| 4 | seletor não encontrou nada; em `tema` e `acervo procurar`, nada encontrado |
| 5 | rede: falha de conexão, robots.txt ilegível (`RSP-R002`), Chromium não abriu, redirect interno, resposta grande demais, HTTP 4xx/5xx que não é bloqueio |
| 6 | bloqueado: robots.txt nega (`RSP-R001`), 401/403/407/429 |
| 7 | não foi possível gravar o arquivo de saída; acervo indisponível, em uso ou inválido (`RSP-F005`) |

#### Pesquisar um tema (`raspador tema`)

Quando você não tem o site, só o assunto, `tema` faz duas etapas: uma API de busca descobre as páginas e o raspador
lê cada uma como no `ler`, com robots.txt, User-Agent identificado e sem contorno. Página que nega ou bloqueia fica
de fora e aparece no relatório com o código do motivo.

Sem custo nenhum, dentro do Claude Code: peça "pesquise <tema> e leia com o raspador". O agente busca com a
ferramenta de busca dele (`WebSearch`) e lê cada página com o `make_request` do raspador, que respeita o robots.txt.
A skill `raspador` descreve esse fluxo. A CLI e o painel fazem o mesmo sem você abrir o agente: com o provedor
`claude`, o raspador chama o Claude Code em modo headless só para buscar.

Três provedores de busca (`--provedor` ou a variável `RASPADOR_SEARCH_PROVIDER`):

| Provedor | Custo | Configuração | Volume |
|---|---|---|---|
| `claude`: Claude Code instalado e logado nesta máquina | sem custo extra: usa a sua assinatura | nenhuma (só `claude` e `/login`) | o limite de uso do seu plano; cada pesquisa leva de 15 a 60 s |
| `you`: [MCP gratuito da You.com](https://you.com/docs/build-with-agents/mcp-server) | grátis, sem conta nem cartão | nenhuma | pequeno e sem garantia: a documentação fala em cerca de 100 consultas por dia, mas na prática a cota grátis pode esgotar bem antes (`RSP-S004`) |
| `brave`: [Brave Search API](https://brave.com/search/api/) | plano da Brave (pede cartão) | `RASPADOR_SEARCH_KEY` | o do seu plano |

Sem escolha explícita, vale `brave` se `RASPADOR_SEARCH_KEY` existir, senão `claude` se o Claude Code estiver
instalado, senão `you`.

```bash
raspador tema "energia solar no Brasil" --pais BR --idioma pt-br     # sem chave: Claude Code (ou You.com)
export RASPADOR_SEARCH_KEY=...   # opcional: chave criada em https://api-dashboard.search.brave.com
raspador tema "energia solar no Brasil" --pais BR --idioma pt-br     # com chave: Brave
raspador tema "python asyncio" -n 20 -o asyncio.jsonl                # um objeto JSON por resultado
raspador tema "eleições 2026" --recencia semana --so-busca           # só a lista, sem ler as páginas
raspador tema "energia solar no Brasil" --salvar                     # também grava no acervo local (DuckDB)
```

- A chave da Brave vem só da variável `RASPADOR_SEARCH_KEY`. Não existe opção de linha de comando para ela, para não
  ficar no histórico do shell nem no `ps`, e o painel e o MCP também não recebem a chave por campo.
- Na You.com cada pesquisa é uma chamada só (até 100 resultados por chamada), e `--pais`/`--idioma` viram os
  filtros `loc:`/`lang:` que a própria You.com aceita na consulta. Limite de uso (`RSP-S004`) não é repetido. Ela
  usa o cliente MCP, que vem no extra `[mcp]` (`pip install "raspador-compliant[mcp]"`); proxy SOCKS só socks5 ou
  socks5h, com o pacote `socksio` instalado.
- No Claude Code, o raspador roda `claude -p` numa pasta temporária vazia, só com a ferramenta `WebSearch`, sem
  servidores MCP e sem os hooks, plugins e settings do usuário (os plugins embutidos do Claude Code continuam; plugin
  de fora encerra a sessão), e sem salvar a sessão. O modelo (padrão `haiku`, troque com `RASPADOR_CLAUDE_MODEL`)
  faz de 1 a 3 buscas e escolhe as páginas, mas só entram URLs que a busca devolveu de fato: endereço que o modelo
  escrever fora disso é descartado. Se ele passar de 3 buscas, a sessão é parada e ficam os links crus já devolvidos.
- Para não virar cobrança por uso: antes da sessão, `claude auth status` precisa mostrar login pela assinatura
  (claude.ai, servido pela Anthropic); o processo roda sem as variáveis `ANTHROPIC_*` (chave, token, base URL de
  gateway) nem as de Bedrock, Vertex e Foundry; e a sessão é encerrada se o início dela mostrar outra fonte de
  cobrança, outro destino ou uso de crédito extra. Tudo isso é `RSP-S001` (ou `RSP-S004` no crédito extra). Limite de
  uso do plano vira `RSP-S004`; sem login, `RSP-S001`. Na escolha automática, Claude Code sem login ou sem
  assinatura cai na You.com, como se não estivesse instalado; com `--provedor claude`, o erro aparece. Outro
  executável: `RASPADOR_CLAUDE_BIN`. `--pais`, `--idioma` e `--recencia` viram preferência no pedido ao modelo, não
  filtro garantido. Com `--proxy`, ele vai para o Claude Code como `HTTPS_PROXY` (só http/https).
- Até 50 resultados por consulta (`-n`, padrão 10). Na Brave, cada chamada à API traz até 20 e gasta uma consulta da sua
  cota; com o teto por domínio, resultados repetidos do mesmo site são descartados e pode ser preciso pedir a
  próxima página. O raspador para quando junta o pedido ou a API diz que não há mais, e nunca passa de 10 chamadas.
  HTTP 429 da API (`RSP-S004`) não é repetido; a mensagem diz quando a janela esgotada (por segundo ou mensal)
  volta.
- `--max-por-dominio` (padrão 2, `0` desliga) espalha a leitura entre sites e poupa cada um; `--intervalo` (padrão
  1 s, mínimo 0,5 s) é a pausa entre uma leitura e a próxima.
- A chamada à API de busca não é raspagem (são APIs oficiais para uso programático), então não consulta
  robots.txt. Na Brave e na You.com, o host é fixo, redirect para outro host não é seguido, o proxy do ambiente é ignorado e a
  saída é a mesma das leituras (User-Agent do raspador e `--proxy`, se houver). As URLs
  devolvidas vêm de terceiros, então passam também pela guarda de endereço interno antes de serem lidas.
- `-o` aceita `.jsonl` (campos `consulta`, `posicao`, `url`, `titulo`, `descricao`, `idade`, `ok`, `status`,
  `url_final`, `erro`, `conteudo`, `truncado`, `coletado_em`) ou `.md`. Saída 0 com ao menos uma página lida, 4 se
  nada foi lido. Sem resultado, o arquivo é gravado assim mesmo (vazio ou só com o cabeçalho), para não sobrar o de
  uma execução anterior.
- Os termos do provedor valem para o que você guarda: a política de uso da You.com proíbe armazenar ou redistribuir
  em massa o conteúdo das buscas, e na Brave depende do seu plano.

#### Acervo local (`--salvar`, `raspador acervo`)

`--salvar` grava a pesquisa num arquivo DuckDB local, além da saída de sempre. O padrão é
`~/.raspador/acervo.duckdb`; troque com `--acervo ARQUIVO` ou a variável `RASPADOR_ACERVO`. Precisa do extra
`[acervo]` (`pip install "raspador-compliant[acervo]"`); sem ele, `--salvar` falha antes da busca (`RSP-F005`) e
não gasta consulta.

```bash
raspador tema "energia solar no Brasil" --salvar
raspador acervo procurar "geração distribuída"      # todas as palavras, sem diferenciar acento nem maiúscula
raspador acervo procurar "aneel" --json             # uma linha JSON por página
raspador acervo info                                 # páginas, pesquisas e tamanho no disco
raspador acervo compactar                            # devolve ao disco o espaço de páginas atualizadas
raspador acervo importar energia.jsonl               # grava um JSONL do `tema -o` sem refazer a busca
```

- Uma linha por URL. Ler a mesma página de novo troca o texto; uma leitura que falha depois (bloqueio, erro de
  rede) atualiza status e erro, mas mantém o último texto bom e a data dele. Uma leitura mais antiga que a guardada
  (gravada fora de ordem) não substitui a mais nova. Corpo binário (PDF, imagem) não conta como falha, e leitura sem
  texto (página vazia) registra a tentativa sem trocar o texto guardado. Resultado só de busca (`--so-busca`)
  entra sem texto e não apaga o que já havia. Cada gravação também registra a pesquisa (consulta, provedor, data) e
  em que posição cada URL apareceu.
- Disco: o arquivo é criado no formato v1.2 do DuckDB, que comprime texto longo com zstd, e com bloco de 16 KB.
  Medido com 50 páginas de uns 21 KB cada: 225 KB, contra 2,1 MB no formato padrão do DuckDB e 1,1 MB num SQLite
  simples. Atualizar páginas deixa espaço livre que o DuckDB reaproveita mas não devolve; `raspador acervo
  compactar` reescreve o arquivo e devolve. O arquivo precisa de DuckDB 1.2 ou mais novo para abrir.
- Segurança: pasta criada 0700; arquivo e trava nascem 0600. O DuckDB recria o WAL a cada gravação e o raspador
  o ajusta para 0600 logo depois do COMMIT; numa pasta aberta a outros usuários ele fica legível nesse intervalo,
  então mantenha o acervo numa pasta 0700, como a padrão. A conexão abre sem acesso a arquivo externo nem extensão
  (o SQL não lê outro arquivo nem baixa nada) e todo valor entra por parâmetro. Um arquivo DuckDB com qualquer
  objeto que não seja do acervo (tabela, view, macro, sequência ou schema) é recusado antes de qualquer alteração.
  Acervo de versão anterior é atualizado na primeira gravação, numa transação.
- Concorrência: `<acervo>.lock` deixa um processo gravar ou compactar por vez, e leituras (`procurar`, `info`) em
  paralelo entre si. Quem encontra o acervo em uso tenta de novo por até 5 s e então falha com `RSP-F005`. Onde o
  `flock` não funciona (SMB, NFS sem lockd, Windows) ou o `.lock` não pode ser criado numa leitura, fica só a
  trava do DuckDB, e `compactar` se recusa a rodar (sem a trava, uma gravação no meio da troca se perderia). Se a gravação do `tema --salvar` falhar depois da busca, a saída JSONL (`-o arquivo.jsonl`) permite gravar
  depois com `raspador acervo importar`, sem gastar outra consulta: ele valida o arquivo inteiro (cada linha precisa
  de `coletado_em`, que o JSONL do `tema` sempre traz), grava tudo numa transação e pula pesquisa (consulta e data)
  que já está no acervo, então rodar de novo não duplica.
- Datas: o acervo guarda UTC. `procurar --json` sai com `+00:00`; `info` mostra no horário local.
- O acervo guarda o que você leu, para consulta sua. Republicar o conteúdo depende dos termos de cada site e do
  provedor de busca (veja o item acima sobre a You.com).

### Python

```python
import raspador

page = raspador.get("https://exemplo.com.br/noticia", contact="mailto:voce@exemplo.com")
titulo = page.css("h1::text").get()
print(page.markdown(main_content_only=True))

with raspador.http_session(contact="mailto:voce@exemplo.com") as s:   # cookies e conexões entre chamadas
    s.get("https://exemplo.com.br/a")
    s.get("https://exemplo.com.br/b")
```

`async_http_session` é a versão assíncrona. O parser é o do Scrapling: `css`, `xpath`, `find_similar`,
`re`, `follow` e seletor adaptativo (`raspador.Selector`).

O seletor adaptativo guarda os elementos em SQLite, em `~/.raspador/adaptive.db` (ou em `$RASPADOR_HOME`). Para
mudar o arquivo, use `raspador.adaptive.configure("proj/adaptive.db")`. Para usar outro backend, passe
`configure(storage=MinhaClasse)`. A classe herda `scrapling.core.storage.StorageSystemMixin`, implementa `save` e
`retrieve` e recebe a `url` no `__init__`. Ela é responsável por separar os dados por domínio
(`self._get_base_url()`) e por ser thread-safe. `adaptive.reset()` volta ao padrão.

### Navegador

```python
from raspador import browser

with browser.BrowserSession(contact="mailto:voce@exemplo.com") as b:
    page = b.fetch("https://exemplo.com.br/app", wait_selector="#conteudo")
```

O Chromium é o do Playwright, sem patch de stealth. A URL pedida é checada contra endereço interno, com resolução de
DNS. Dentro da página, requisições para `localhost`, `*.localhost`, IP interno literal ou hostname que resolve
para IP interno são abortadas (uma consulta de DNS por host na sessão). A mesma guarda vale para popups e
WebSockets, e service workers ficam bloqueados. Se a navegação terminar em outro host, a URL final passa pela mesma
checagem. Para uma intranet sua, `BrowserSession(allow_private=True)` (no MCP, `--allow-private`) desliga essa
guarda. O robots.txt é checado antes de abrir a aba e de novo na URL final, se ela
mudou. `BrowserSession(check_robots=False)` pula a checagem prévia: é o
que o spider usa, porque o engine já consultou o robots.txt antes.

Web components com Shadow DOM aberto: `b.fetch(url, pierce_shadow=True)` (na CLI, `raspador fetch --pierce-shadow`;
no MCP, `browser_fetch` com `pierce_shadow`) devolve o HTML com cada shadow root dentro de um elemento
`<shadow-root>`, e os seletores CSS e XPath passam a enxergá-lo. O snapshot é o mesmo JavaScript constante do
Scrapling. Shadow root fechado (`mode: 'closed'`) não aparece, como no Scrapling: lê-lo exigiria injetar script na
página antes de ela carregar, e o raspador não injeta script.

Arquivos também vêm pelo navegador. Um corpo que não é HTML (imagem, JSON, texto) volta cru em `page.body`, com o
status e os headers da resposta, como no Scrapling. Um anexo que o Chromium baixa (`Content-Disposition:
attachment`, PDF) é lido do disco do download e apagado em seguida:

```python
from pathlib import Path

with browser.BrowserSession() as b:
    pdf = b.fetch("https://exemplo.com.br/relatorio.pdf")
    Path("relatorio.pdf").write_bytes(pdf.body)
```

O download passa pelas mesmas guardas da navegação. A URL final é checada contra endereço interno e no robots.txt
antes de o arquivo ser lido. Um `Content-Length` acima de `max_bytes` é recusado sem esperar o corpo. Sem esse
header, o tamanho é conferido no arquivo, antes de lê-lo para a memória. Se a navegação não entregou resposta, o
`status` fica 0. Na sessão assíncrona, a espera pelo fim do download tem o teto de `timeout`. Na síncrona, não tem
(o Playwright não oferece). Um download disparado por clique dentro de `page_action` não é capturado.

### Spider

```python
from raspador import Spider


class Noticias(Spider):
    name = "noticias"
    start_urls = ["https://exemplo.com.br/"]
    contact = "mailto:voce@exemplo.com"
    allowed_domains = {"exemplo.com.br"}

    async def parse(self, response):
        for item in response.css("article"):
            yield {"titulo": item.css("h2::text").get()}
        for href in response.css("a.proxima::attr(href)").getall():
            yield response.follow(href)


resultado = Noticias(crawldir="./crawl-noticias").start()   # crawldir: retoma de onde parou
resultado.items.to_json("noticias.json")
```

Padrões: `download_delay = 1.0` (o mínimo é 0,5 s, abaixo disso o raspador recusa), 1 requisição simultânea por
domínio e autothrottle ligado. Redirects são seguidos salto a salto, com domínio e robots.txt checados em cada um.
Depois de `max_consecutive_blocks` respostas de bloqueio seguidas (401, 403, 407, 429, 444, 500, 502, 503 e 504,
retries incluídos), o domínio para. Quando a resposta de bloqueio traz `Retry-After` (em segundos ou data HTTP), o
spider não manda nada a esse domínio antes do prazo, com ou sem autothrottle. Se o pedido passar de
`max_retry_after` (padrão 300 s), o domínio para em vez de esperar. Valor ilegível, como `nan`, é ignorado.

A ordem da fila é `crawl_strategy = "bfs"` (padrão, por nível) ou `"dfs"` (desce no ramo antes de voltar); a
prioridade do request vence a estratégia, e a retomada pelo `crawldir` mantém a ordem. Os limites de ritmo não
mudam. Outro valor dá `RSP-P011` na definição da classe, mesmo com `policy_override`.

Durante a execução, recusas da política, robots.txt negado ou ilegível e domínios parados vão para `audit.jsonl`,
no `crawldir` ou em `audit_path`. Sem nenhum dos dois, nada é gravado. Recusas na definição da classe (P004, P005, P011)
são lançadas antes do spider existir e não entram no arquivo. O arquivo registra a URL sem query string, fragmento
nem credencial.

### Proxy

Um proxy fixo por sessão serve para geolocalização: `raspador.get(url, proxy="http://host:porta")` ou
`RASPADOR_PROXY`. Para vários proxies, use o `ProxyPool` com afinidade estática: cada domínio registrável (eTLD+1)
sai sempre pela mesma entrada.

```python
from raspador import ProxyEntry, ProxyPool, Spider

pool = ProxyPool(
    [ProxyEntry("http://u:senha@br.proxy:8080", label="br1", group="brasil"),
     ProxyEntry("http://u:senha@us.proxy:8080", label="us1", group="eua")],
    affinity={"loja.com.br": "brasil"},   # domínio -> grupo ou label
    default_group="eua",
)

class Precos(Spider):
    name = "precos"
    proxy_pool = pool
    ...
```

Por política, o pool não tem failover: se um proxy cai, o request falha, sem trocar de proxy e sem sair direto.
O pool não aceita credencial do site nem `verify=False`, porque atende todos os domínios. Nas sessões do pool só
passam `accept*` e `user-agent`. Em cada request passam também `referer`, `origin`, `content-type`, `cache-control`,
`pragma`, `if-none-match`, `if-modified-since` e `range`. Qualquer outro header (`Authorization`, `Cookie`,
`X-Api-Key`...), `cookies=`, `cert=` ou usuário e senha na URL dão `RSP-P010`, antes de qualquer envio, inclusive
do robots.txt. A senha do proxy é mascarada em erros,
nos logs do `scrapling` e do `raspador`, na auditoria, nas estatísticas e no checkpoint. O motivo de cada uma dessas decisões está em
[replica/plano-seguranca-proxypool.md](replica/plano-seguranca-proxypool.md).

### MCP (Claude Code, Claude Desktop)

É o jeito mais simples de usar: você pede em português e o Claude usa o raspador por baixo, com as mesmas regras.

```bash
uv tool install "raspador-compliant[mcp]"
claude mcp add --scope user raspador -- raspador mcp --contact mailto:voce@exemplo.com
```

Por padrão o servidor só faz GET. POST, PUT e DELETE pedidos pelo modelo dão `RSP-M006`, a menos que você inicie o
servidor com `--allow-write`: o robots.txt não governa escrita, e uma página lida antes pode induzir o modelo a
enviar dados para um site de terceiros. `max_chars` vai de 1 a 500 mil, `timeout` de 1 a 120 s e há no máximo 10
sessões HTTP e 5 navegadores abertos.

Depois, numa conversa do Claude Code: *"Usa o raspador para pegar as citações e os autores das 3 primeiras páginas de
quotes.toscrape.com e monta uma tabela."* Se o site negar no robots.txt, o Claude recebe o código `RSP-R001` e
explica em vez de insistir.

O servidor oferece estas ferramentas, todas sem evasão: `search_web`, `make_request`, `open_request_session`,
`session_make_request`, `browser_open`, `browser_fetch`, `browser_screenshot`, `browser_extract`,
`browser_actions`, `browser_save_state`, `browser_load_state`, `browser_network_requests`,
`browser_network_request`, `list_sessions` e `close_session`. As páginas devolvidas por `make_request`, `session_make_request` e
`browser_fetch` são sanitizadas: elementos ocultos por estilo inline, `hidden`, `aria-hidden`, `<template>`, inputs
ocultos, metadados, comentários e caracteres invisíveis (largura zero, tags Unicode, controles bidi, seletores de
variação, caracteres de controle e de formato) são removidos.
Isso reduz, mas não elimina, o risco de prompt injection: texto escondido por CSS externo, posicionado fora da tela ou
na cor do fundo passa, e instrução em texto visível também. `search_web` só devolve título, URL e resumo de cada
resultado do provedor de busca (a Brave, com a chave em `RASPADOR_SEARCH_KEY` no ambiente do servidor; sem ela, o
Claude Code se instalado, ou a You.com grátis); o modelo lê as páginas com `make_request`. Para proteger a sua cota
de uma página que induza buscas em laço, cada chamada de `search_web` faz no máximo uma consulta à API (no Claude Code,
uma sessão com até 3 buscas) e cada execução do servidor faz no máximo 50 chamadas (`RSP-S004`); entrada inválida ou
chave ausente não conta. Já o
`browser_network_request` devolve o corpo da resposta cru, por exemplo o JSON de uma API, e deve ser tratado como
conteúdo não confiável. A primeira URL de cada chamada é recusada se apontar para `localhost` ou rede privada, a
menos que o servidor seja iniciado com `--allow-private`. Dentro do navegador vale a mesma guarda descrita acima.

`browser_screenshot` devolve uma imagem JPEG: a janela visível, a página inteira (cortada em 8.000 px de altura)
ou um elemento (`css_selector`). A captura usa o mesmo caminho do `browser_fetch`: robots.txt, guarda de rede e
URL final. Se uma checagem falhar, nenhuma imagem é devolvida. A imagem não passa pelo sanitizador. Texto oculto
por CSS não aparece, mas texto visível na imagem chega ao modelo como qualquer conteúdo da página. Acima de 2 MB,
a imagem é recusada (`RSP-M008`).

`browser_extract` devolve a árvore de acessibilidade da página (papéis, nomes e textos, com refs `[ref=eN]` do
próprio Playwright, sem script injetado) ou os formatos do `browser_fetch`. As refs valem dentro do snapshot e num
`browser_actions` da mesma URL, que refaz o mesmo snapshot antes de agir. O snapshot não tem o que está oculto por `display:none`, `hidden` ou
`aria-hidden`, mas traz o que o Markdown não traz: nomes acessíveis (`aria-label`, `alt`, `title`), destino de links
e o conteúdo de iframes. Texto escondido por CSS (fora da tela, transparente) também passa. Trate tudo como dado.
A busca (`search`) é texto literal, sem diferenciar caixa: regex escolhida pelo modelo poderia travar o servidor.

`browser_actions` abre a URL, roda até 30 ações em ordem (clique, hover, mouse, roda, preencher campo, checkbox,
radio, opção de select, tecla, resposta a diálogo e esperas) e devolve o log das ações e a página resultante no
formato do `browser_extract`. Cada ação mira uma ref `eN` do snapshot ou um seletor CSS; não há XPath, JavaScript,
upload de arquivo nem o atraso "humano" do upstream. A primeira ação que falha encerra o lote e o teto de tempo vale
para o lote inteiro. As guardas durante as ações:

- sem `--allow-write`, POST, PUT, DELETE e PATCH disparados pela página (envio de formulário, `fetch`) são
  bloqueados e contados no log, e WebSocket fica fechado (`RSP-M006`). Formulário bloqueado não sai da página;
- cada navegação de documento passa pelo robots.txt antes de sair, além da guarda de rede e da checagem da URL final.
  Frame principal ou popup negado dá `RSP-R001`; iframe negado só não carrega;
- texto só entra pelo `textbox`, que confere o campo que de fato recebe o texto (inclusive o campo de um `<label>`).
  Campo de senha, código de uso único ou cartão (`type=password`, `autocomplete` de senha, `one-time-code` ou `cc-*`)
  é recusado (`RSP-M011`). `press_key` aceita só teclas nomeadas (Enter, Tab, Escape, setas). Login fica com você;
- status e headers devolvidos são os da última navegação (o POST do formulário, não o `goto`).

Escrita por GET (formulário com `method=get`, link que apaga) não é bloqueada: o método não a distingue de leitura.

`browser_save_state` salva cookies, localStorage e IndexedDB da sessão com um nome (`[a-z0-9][a-z0-9_-]*`, até 64)
em `$RASPADOR_HOME/mcp-state/<nome>.json`, com 0600 num diretório 0700, sem sobrescrever a menos que
`overwrite=true` (`RSP-M012`). `browser_load_state` recria o contexto da sessão com esse estado. O modelo escolhe
só o nome, nunca o caminho, e recebe só contagens e domínios, nunca valores. Um estado carregado faz o navegador agir
como você naquele site: salve só o que aceita entregar ao modelo.

As ferramentas de texto (`make_request`, `session_make_request`, `browser_fetch`, `browser_extract`) recusam corpo binário com
`RSP-M009` em vez de devolver lixo: o MCP não baixa arquivo. Para isso, use a biblioteca.

Para um cliente que não abre processo local (outra máquina, contêiner), há o transporte HTTP streamable:

```bash
export RASPADOR_MCP_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
raspador mcp --transport http --port 8000      # http://127.0.0.1:8000/mcp
claude mcp add --transport http raspador http://127.0.0.1:8000/mcp --header "Authorization: Bearer $RASPADOR_MCP_TOKEN"
```

Toda requisição precisa de `Authorization: Bearer <token>` (sem ele, 401 antes de qualquer ferramenta). O token vem
de `RASPADOR_MCP_TOKEN` (no mínimo 32 caracteres variados, sem espaço), nunca de argumento de linha de comando. Sem a
variável, um token aleatório é gerado e mostrado uma vez, mas só no loopback e com a saída num terminal: num
contêiner ou em CI a saída vai para log, e aí a variável é obrigatória. O servidor escuta em `127.0.0.1` e confere o header `Host` contra DNS
rebinding. Outro endereço (`--host 0.0.0.0`, por exemplo num contêiner) exige `--allowed-host` com o host:porta que
os clientes usam; não há TLS, então ponha um proxy reverso com HTTPS na frente. Quem tem o token enxerga e fecha
todas as sessões abertas no servidor.

Para agentes que usam Agent Skills, [skills/raspador/SKILL.md](skills/raspador/SKILL.md) descreve as ferramentas,
os comandos e o que fazer com cada código de erro (copie a pasta para `~/.claude/skills/` ou para `.claude/skills/`
do projeto).

### Painel local (`raspador ui`)

Para testar sem escrever código, há um painel no navegador:

```bash
raspador ui --contact mailto:voce@exemplo.com
```

O comando abre o navegador num endereço como `http://127.0.0.1:53841/#token=...`. Cada tela abre com um "Como funciona" curto,
cada campo tem uma explicação em linguagem simples, e Ler e Crawl têm exemplos de um clique em sites de treino
(quotes.toscrape.com e books.toscrape.com) que mostram um resultado real. São seis telas:

- **Ler página:** URL, seletor CSS, formato (Markdown, texto ou HTML), limite de caracteres e timeout, pelo HTTP ou
  pelo Chromium (com `wait_selector`, rede ociosa, Shadow DOM aberto e sem imagens/fontes). Mostra status, URL
  final, tempo, cabeçalhos da resposta (`Set-Cookie` omitido) e o conteúdo sanitizado, para copiar ou baixar. No
  modo **Screenshot**, captura a janela, a página inteira (cortada em 8000 px) ou um elemento, em JPEG.
- **Pesquisar tema:** o mesmo que `raspador tema`, em duas etapas visíveis. Primeiro a busca (Brave, Claude Code ou You.com) lista
  as páginas (título, URL e resumo); você desmarca o que não interessa e pede **Ler marcadas**, que lê uma
  página por vez pelo mesmo caminho da tela Ler (com 1 s entre elas), mostrando o status ou o código de quem ficou de
  fora. Essas URLs vêm de terceiros, então passam pela guarda de endereço interno mesmo com `--allow-private`.
  Se o navegador estiver ocupado com outra leitura, a fila para (`RSP-I001`) em vez de marcar o resto como falha.
  O resultado sai em Markdown ou JSONL, ou vai para o acervo local com **Salvar no acervo** (veja `--acervo`
  abaixo). O provedor é o do ambiente de quem iniciou o painel: com
  `RASPADOR_SEARCH_KEY`, a Brave; sem ela, o Claude Code se instalado, senão a You.com grátis, e a tela avisa de
  qual está em uso.
- **Crawl:** um spider genérico com checkpoint. Você dá a URL inicial, o seletor dos links a seguir, o seletor dos
  itens e os campos (`span.t::text`, `a::attr(href)` ou um seletor de elemento, que vira o texto dele), o máximo de
  páginas (até 500) e o ritmo (`download_delay`, concorrência por domínio, `bfs`/`dfs`). Campos `::attr(href)` e
  `::attr(src)` saem como endereço completo. O robots.txt vale sempre,
  o domínio fica travado no host inicial e não há `policy_override`. Um job por vez, com progresso, pausar (grava o
  checkpoint), retomar e cancelar; os itens (até 5000) saem em JSON ou CSV.
- **Histórico:** as leituras, pesquisas, capturas, envios e crawls desta execução (só em memória, URL sem usuário e senha).
- **Política do spider:** valida `download_delay`, `concurrent_requests_per_domain`, `crawl_strategy`,
  `max_retry_after`, `robots_txt_obey` e `policy_override` com a mesma checagem da definição da classe, sem buscar
  nada na rede, e devolve a classe pronta para colar.
- **Ambiente:** versão, User-Agent efetivo, contato, flags e limites, só leitura.

O painel escuta só em `127.0.0.1` e exige o token do endereço em cada chamada. As liberações são do comando, nunca
da página:

- `--allow-private`: aceita `localhost` e rede privada (recusados por padrão);
- `--allow-write`: mostra o envio de POST e PUT (por padrão só GET; sem a flag a API responde `RSP-I003`);
- `--crawl-dir DIR`: guarda checkpoints e itens em `DIR` (0700), para retomar um crawl depois de reiniciar o
  painel. Sem ela, ficam num diretório temporário desta execução.
- `--acervo ARQUIVO` (ou `RASPADOR_ACERVO`): onde o botão **Salvar no acervo** da tela Pesquisar tema grava (padrão
  `~/.raspador/acervo.duckdb`). O painel grava o que ele mesmo buscou e leu nesta execução; a página só diz qual
  pesquisa salvar, não manda conteúdo. Guarda as 20 pesquisas e as 500 leituras mais recentes (até 20 milhões de
  caracteres somados, 20 mil por leitura), cada leitura ligada à pesquisa em que foi feita e com a hora em que
  aconteceu. Só entra como falha o que com certeza é da página (status HTTP, robots que nega, redirect para
  endereço interno, resposta grande demais); falha de rede, robots inalcançável, erro do navegador e corpo binário
  não mudam o que o acervo diz da página. Salvar de novo sem leitura nova responde "já estava salva"; depois de ler
  mais páginas, grava outra versão da pesquisa.
- `--proxy URL` (ou a variável `RASPADOR_PROXY`): leitura, screenshot e crawl saem por este proxy, fixo durante a
  execução (`http://`, `https://`, `socks5://` ou `socks5h://`, com host e porta). O site vê o IP do proxy em vez
  do seu, mas continua vendo o User-Agent `raspador/<versão>`, e robots.txt e bloqueios valem igual. A página não
  tem campo para trocar de proxy, e o topo e a tela Ambiente mostram o proxy sem a credencial. O painel fixa a URL
  do proxy, não o IP de saída: use um proxy seu com IP estável, não Tor nem pool rotativo. O seu DNS ainda vê os
  domínios, porque as guardas de rede resolvem cada host nesta máquina. Com senha, prefira
  a variável: `RASPADOR_PROXY=socks5h://usuario:senha@host:1080 raspador ui`.

Outras opções: `--port` (padrão: uma livre) e `--no-browser` (só mostra o endereço). Ctrl-C pausa o crawl ativo e
encerra.

### Shell (`raspador shell`)

IPython com o raspador carregado (extra `shell`): `get`, `post`, `put`, `delete` e `fetch` (Chromium) guardam a
resposta em `page`; `view()` abre a última página no navegador do sistema, gravada num arquivo temporário privado
com uma CSP que não deixa script rodar nem nada ser buscado na rede. O que a CSP não cobre sai do HTML antes:
`meta http-equiv` (refresh para outro site), `base` e `link` de prefetch/preconnect. O arquivo fica no diretório
temporário do sistema depois que o shell fecha.

`uncurl(cmd)` lê um comando do "Copy as cURL" do DevTools e `curl2fetcher(cmd)` o executa pelo raspador. O comando
copiado sempre traz headers que a política recusa (`sec-ch-ua*`, `sec-fetch-*`, User-Agent de navegador, Referer de
outro site): eles saem do pedido, ficam listados em `dropped` e são avisados no log, em vez de o pedido inteiro ser
recusado. Cookies e os demais headers seguem; o robots.txt continua valendo.

## Códigos de erro

| Código | Significado |
|---|---|
| RSP-P001 | opção fora da allowlist |
| RSP-P002 | opção de evasão (impersonate, stealth, solver, impressão digital) |
| RSP-P003 | header de disfarce, nome de header fora do padrão HTTP, ou credencial em header que vazaria (`Proxy-Authorization`) |
| RSP-P004 | tentativa de desligar o robots.txt |
| RSP-P005 | `download_delay` abaixo de 0,5 s ou `concurrent_requests_per_domain` fora de 1 a 4, sem `policy_override`; `download_delay` que não é número real finito (`Decimal` não serve) ou slots que não são inteiro, mesmo com override |
| RSP-P006 | rotação de proxy, proxy por request, pool com navegador, ou dois proxies para o mesmo domínio na mesma execução |
| RSP-P007 | sessão criada com os padrões de disfarce do upstream (use `http.spider_session()`) |
| RSP-P009 | CDP remoto público (navegador de terceiros) |
| RSP-P010 | regra do ProxyPool (esquema, TLS, credencial do site na sessão do pool) |
| RSP-P011 | `crawl_strategy` diferente de `"bfs"` ou `"dfs"` |
| RSP-R001 | o robots.txt nega a URL |
| RSP-R002 | o robots.txt não pôde ser lido (rede, proxy ou 5xx); o site fica fechado por 5 min. No painel, crawl que não leu o robots.txt da URL inicial termina em "falhou" (não em "concluído") e não entra em "robots negado" |
| RSP-U001 / U002 / U003 | URL, seletor CSS ou proxy inválido |
| RSP-N001 / N002 / N003 | falha de rede, redirect para endereço interno, resposta maior que o limite (20 MiB) |
| RSP-B001 / B002 | o Chromium não abriu, ou a página não carregou |
| RSP-B003 | navegador numa configuração em que a guarda de rede não vale: `cdp_url` fora do loopback, ou proxy `socks4`/`socks4a` |
| RSP-F001 … F005 | crawldir inseguro ou em uso, falha ao gravar, arquivo de estado do navegador ausente, acervo indisponível (DuckDB ausente, arquivo em uso ou inválido) |
| RSP-M001 … M009 | MCP: sessão inexistente, histórico desligado, requisição fora do histórico, limite de sessões ou navegadores, filtro de rede inválido, escrita desligada (use `--allow-write`), seletor do screenshot ou do extract sem elemento, screenshot acima de 2 MB, corpo binário (PDF, imagem) pedido como texto |
| RSP-M011 | MCP `browser_actions`: digitar em campo de senha, código ou cartão é recusado; preencha você |
| RSP-M012 | MCP: estado salvo inexistente, já existente sem `overwrite`, link simbólico, permissão aberta ou formato inválido |
| RSP-I001 … I008 | painel (`raspador ui`): navegador ocupado, crawl já rodando, escrita desligada (use `--allow-write`), job de crawl inexistente, job num estado que não permite o pedido (ou retomado por outro proxy), erro inesperado no crawl, seletor do screenshot sem elemento, screenshot acima de 2 MB |
| RSP-S001 … S005 | pesquisa por tema: provedor sem credencial (chave da Brave ausente em `RASPADOR_SEARCH_KEY`, Claude Code ausente, sem login ou fora da assinatura), consulta, parâmetro ou provedor inválido, chave recusada pela API, limite de consultas (HTTP 429 da Brave, cota grátis da You.com, limite do plano no Claude Code ou teto de 50 buscas por execução do MCP), falha de rede ou resposta inesperada do provedor |
| RSP-H\<status\> | o servidor respondeu HTTP 4xx/5xx |

## Limites conhecidos

- O Scrapling está fixado em `==0.5.1`. O raspador depende de detalhes internos dele (sessões, engine do spider),
  e por isso atualizar a versão exige rodar os testes de contrato (`tests/test_contract_upstream.py`).
- HTML aninhado em mais de ~2.046 níveis é truncado pelo libxml2 (o parser do lxml, usado pelo Scrapling), mesmo
  com `huge_tree`: o que passa desse ponto some do documento, sem erro. Vale também para o Scrapling original.
- O ProxyPool v1 é só HTTP: não funciona com sessão de navegador no mesmo spider e não tem failover.
- No navegador, todo o tráfego sai por um proxy de saída local, que checa cada conexão (inclusive os saltos de
  redirect, que o `page.route` do Playwright não vê), resolve o DNS uma vez e conecta ao IP checado. Com um
  `proxy=` http(s) ou socks5h, quem resolve é o seu proxy: aí DNS rebinding entre a checagem e a conexão não é
  coberto. Em HTTPS o proxy só vê `host:porta`, então o robots.txt não é checado nos saltos intermediários de um
  redirect, só na URL final. O tráfego da página passa por Python, o que custa vazão em páginas pesadas.
- No HTTP (biblioteca, CLI e requisições HTTP do MCP), DNS rebinding não é coberto: o endereço é checado numa
  consulta de DNS e o curl resolve de novo ao conectar. IPs literais, `localhost` e metadados de nuvem são sempre
  barrados; um domínio que troca de IP entre as duas consultas não é. A CLI e a biblioteca não checam endereço
  interno na primeira URL (só nos redirects), porque quem escolhe a URL é você.
- O limite de 20 MiB é conferido depois do download, e o robots.txt não tem limite próprio: um servidor hostil
  pode fazer o processo usar muita memória antes da recusa.
  No anexo do navegador, a memória fica protegida (o tamanho é conferido no arquivo antes da leitura), mas o
  Chromium grava o arquivo inteiro em disco antes disso.
- Fora do Spider não há intervalo entre requisições: um laço em Python ou o modelo via MCP batem no site na
  velocidade pedida.
- O checkpoint do `crawldir` é um pickle do upstream com as requisições pendentes, incluindo headers e cookies do
  site. O raspador exige o diretório com 0700 e do próprio usuário, mas nunca carregue um `crawldir` de outra pessoa:
  pickle executa código ao ser lido.
- Com ProxyPool, um token na query string (`params={"access_token": ...}`) não é detectável e sai pelo proxy.
- Um robots.txt com 4xx que não seja 401/403, inclusive 429, é tratado como ausente (tudo permitido), como no Scrapy.
- A integração com Scrapy (`raspador.integrations.scrapy`) é testada num passo próprio do CI, com o Scrapy
  instalado só ali: ele não está nas dependências.
- A paridade de funcionalidades com o Scrapling e o que ficou de fora de propósito estão em
  [replica/parity.md](replica/parity.md).

## Desenvolvimento

```bash
uv sync
uv run ruff check src tests && uv run ruff format --check src tests
uv run pyright
uv run playwright install chromium
uv run pytest -q -rs
```

Os testes que precisam de Chromium ou de porta local pulam sozinhos quando o ambiente não permite, e a saída diz o
motivo. Os bugs encontrados e corrigidos estão em [replica/bugs.md](replica/bugs.md).

## Licença

BSD 3-Clause ([LICENSE](LICENSE)). O raspador redistribui o Scrapling como dependência; a licença dele está em
[NOTICE](NOTICE).

## Créditos

Concepção e construção: equipe [semente.dev](https://semente.dev), by Alexandre Camerini. Base de raspagem:
[Scrapling](https://github.com/D4Vinci/Scrapling), de Karim Shoair.
