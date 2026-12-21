# Decisões

## 2026-11-27: nome de distribuição `raspador-compliant`

- Contexto: `raspador` no PyPI pertence a outro projeto (fgmacedo/raspador, "extract data from semi-structured
  text documents", última versão 0.2.2 em 2013-10-30). No TestPyPI o nome está livre, mas publicar lá com um nome
  que não dá para usar no PyPI não testa nada de útil.
- Decisão: distribuição `raspador-compliant` (`pip install raspador-compliant`). Import, CLI (`raspador`) e
  repositório não mudam.
- Motivo: livre no PyPI e no TestPyPI; diz o diferencial no nome. Reversível até o primeiro upload ao PyPI real.
- Alternativas descartadas: `raspador-br` (sugere escopo só brasileiro); reivindicar `raspador` pela PEP 541
  (semanas ou meses, pode ser negado, publicação parada até lá).
- Risco conhecido: o pacote antigo também instala o módulo `raspador`. Quem tiver os dois no mesmo ambiente terá
  conflito de import. Improvável (o antigo está parado há 13 anos), mas fica aqui.
- Decisão tomada sem pergunta (sessão autônoma). Revisar antes do upload ao PyPI.

## 2026-11-27: TestPyPI publicado

- `raspador-compliant` 0.1.0 publicado no TestPyPI pela run 46026659979 (Trusted Publishing, sem token).
- A primeira tentativa falhou com `invalid-publisher` porque não havia pending publisher na conta do TestPyPI.
  O publisher foi cadastrado em 2026-11-27 (projeto `raspador-compliant`, `AlexandreCamerini/raspador`,
  `publicar.yml`, environment `testpypi`) e a run seguinte passou. O environment do GitHub foi criado sozinho.
- Verificado num venv limpo com
  `uv pip install --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple/
  --index-strategy unsafe-best-match raspador-compliant==0.1.0`: `raspador --version` retorna 0.1.0 e
  `import raspador` resolve para o site-packages do venv.
- `unsafe-best-match` só se usa neste teste. O TestPyPI aceita upload de qualquer pessoa, então uma dependência
  pode vir de lá. Isso não acontece com quem instala pelo PyPI real.

## 2026-11-27: PyPI publicado

- `raspador-compliant` 0.1.0 publicado em https://pypi.org/project/raspador-compliant/ pela run 46049021655,
  disparada pela tag `v0.1.0`.
- As duas primeiras tentativas falharam com `invalid-publisher`: a conta do pypi.org não tinha pending publisher.
  Ele foi cadastrado com environment `pypi` e o job passou na mesma tag.
- Verificado num venv limpo, só com o índice padrão: `uv pip install raspador-compliant==0.1.0`,
  `raspador --version` retorna 0.1.0.
- Próxima versão: subir `version` no pyproject e em `__init__.py`, depois criar a tag `vX.Y.Z`. O publisher do
  PyPI já está ativo, então não precisa cadastrar de novo.

## 2026-11-27: 0.1.1 publicada (CLI amigável)

- Contexto: na 0.1.0 a CLI copiava a interface do Scrapling. `get` exigia o argumento OUTPUT, e quem não é
  desenvolvedor não conseguia usar.
- Mudanças:
  - novo comando `raspador ler URL`, que mostra a página em Markdown na tela, com `-o`, `-s` e `--js`;
  - OUTPUT opcional em `get` e `fetch`;
  - `raspador` sem argumentos mostra exemplos;
  - `post`, `put` e `delete` continuam funcionando, mas não aparecem mais na ajuda.
- Links e imagens relativos no Markdown passam a sair absolutos, resolvidos contra a URL da página. A correção
  fica em `render()` (`_render.py`) e por isso vale para a CLI e para o MCP. `mailto:` e URLs que já são
  absolutas passam sem mudança. A correção foi feita depois que um teste manual da 0.1.1 ainda sem publicar
  mostrou links como `(about)`, que não funcionam fora do site.
- Publicada pela run 46078289400, disparada pela tag `v0.1.1` (commit 72f6404), que passou na primeira tentativa.
  Gate antes da tag: ruff limpo, pyright sem erros, pytest com 355 passed e 14 skipped.
- Verificação depois da publicação, instalando do PyPI com `uv tool install --force "raspador-compliant[mcp]==0.1.1"`:
  - `raspador --version` mostra 0.1.1;
  - `ler` em quotes.toscrape.com devolve links absolutos;
  - `httpbin.org/deny` é recusado com RSP-R001 e exit 6.
- Teste do MCP:
  - Por um cliente stdio: as 9 tools aparecem, `make_request` traz as 10 citações de quotes.toscrape.com e
    `httpbin.org/deny` é recusado com RSP-R001.
  - Pelo Claude Code em modo headless (Haiku), com um pedido em linguagem natural: as 10 citações saíram com os
    autores corretos.
- Problema que pode voltar: depois de instalar uma versão nova, o zsh pode continuar chamando o binário antigo
  em `~/.local/bin` porque guarda o caminho em cache. `hash -r` resolve.

## 2026-11-28: auditoria de segurança, guia de uso e crédito semente.dev

- Uma auditoria independente feita só por leitura, sobre a 0.1.1, não encontrou nada de severidade alta: nenhum
  segredo no histórico, nenhuma execução remota e nenhuma forma de um PR de fork publicar. Achados e riscos residuais
  estão em `SECURITY.md`.
- Corrigido e publicado na 0.1.2:
  - O MCP só faz GET por padrão. POST, PUT e DELETE agora exigem `raspador mcp --allow-write` (`RSP-M006`).
    **Muda comportamento**: quem dependia de escrita via MCP precisa da flag.
  - A sanitização do MCP passou a remover `hidden`, `input type=hidden`, `<meta>`/`<link>`, tags Unicode e
    controles bidi.
  - O MCP recebeu limites: `max_chars` de 1 a 500 mil, `timeout` de 1 a 120 s e no máximo 10 sessões HTTP.
  - Um `crawldir` existente que grupo ou outros podem ler é recusado. O motivo é que o checkpoint guarda headers e
    cookies.
  - `audit.jsonl` passa a ser criado com permissão 0600, e `--report json` mascara a credencial na URL.
  - As actions passaram a ser fixadas por SHA, com `twine==7.0.0` e `hatchling==1.33.0`. O hatchling 1.33 gera
    metadata 2.5, que o twine 6.2 recusa.
- Documentação: `docs/GUIA.md`, voltado a quem usa, e `SECURITY.md`. Promessas exageradas do README foram
  corrigidas:
  - a sanitização não elimina prompt injection;
  - a CLI e a biblioteca não checam rede interna na primeira URL;
  - há DNS rebinding no HTTP e no MCP;
  - não existe ritmo fora do Spider.
- Crédito: "equipe semente.dev, by Alexandre Camerini" no README, no guia e no SECURITY. `authors` e
  `[project.urls]` foram adicionados ao pyproject e só aparecem no PyPI na próxima versão. O titular do copyright na
  LICENSE passou de "os autores do raspador" para "Alexandre Camerini (semente.dev)".
- Pendências de configuração do repositório: ligar o relato privado de vulnerabilidades (o link do SECURITY.md
  depende dele) e os alertas do Dependabot.

## 2026-11-28: 0.1.2 publicada

- Commit 5031def. O CI passou (run 46146542765) com os testes de Chromium e de porta local, que pulam no
  ambiente local.
- A tag `v0.1.2` disparou a run 46146966661, que passou na primeira tentativa: build e pypi deram success, testpypi
  foi pulado. Foi a primeira publicação com as actions fixadas por SHA, `twine==7.0.0` e `hatchling==1.33.0`.
- O índice do PyPI levou cerca de 1 minuto para mostrar a versão depois do upload, e o primeiro
  `uv tool install ==0.1.2` falhou por isso.
- Verificação, instalando do PyPI com `uv tool install --refresh --force "raspador-compliant[mcp]==0.1.2"`:
  - `raspador --version` mostra 0.1.2;
  - `raspador mcp --help` lista `--allow-write`;
  - `ler -s small.author` retornou "Albert Einstein".
- MCP contra o site real:
  - GET devolveu os 10 autores;
  - POST foi recusado com RSP-M006;
  - `max_chars=0` foi rejeitado.
  - `claude mcp list` continua mostrando o raspador como connected.
- Antes da atualização, o mesmo teste na 0.1.1 instalada deixou o POST passar. Isso confirma que a correção só vale
  para quem atualizar.

## 2026-11-28: relato privado e Dependabot ligados

- Ligados pela API do GitHub: o relato privado de vulnerabilidades (`private-vulnerability-reporting`, com
  `enabled=true`) e os alertas do Dependabot (`vulnerability-alerts`, respondendo 204). O link "Report a
  vulnerability" do SECURITY.md passa a funcionar.
- Continua sem `.github/dependabot.yml`. Por isso os alertas avisam sobre dependências com falha, mas ninguém abre
  PR para atualizar os SHAs fixados das actions.

## 2026-11-28: dependabot.yml para as actions

- O `.github/dependabot.yml` cobre o ecossistema `github-actions`. Ele roda toda segunda-feira, no fuso de
  São Paulo, e junta todas as actions num único PR (grupo `actions`). Os commits saem com o prefixo `ci`.
- Mantém atualizados os SHAs fixados em `ci.yml`, `publicar.yml` e `aceite-real.yml`, junto com o comentário de
  versão (`# v4`).
- Dependências Python ficaram fora: o `uv.lock` é atualizado à mão e o Scrapling é fixado de propósito, porque
  atualizar exige rodar os testes de contrato.

## 2026-11-28: workflow de publicação testado depois do PR 1 do Dependabot

- O PR 1 do Dependabot (squash, commit 14f9977) atualizou as actions:
  - checkout de v4 para v7.0.1;
  - upload-artifact de v4 para v7.0.2;
  - download-artifact de v4 para v8.0.2;
  - setup-uv de v6 para v10.4.0.
- O CI do PR e o CI do main passaram. O CI não executa o `publicar.yml`.
- Para testar o `publicar.yml` antes da próxima tag, rodei o disparo manual (`workflow_dispatch`, run 46158736024),
  que publica a 0.1.2 no TestPyPI. Resultado: build success, testpypi success, pypi skipped.
- Verificado num venv limpo com `uv pip install --index-url https://test.pypi.org/simple/ --extra-index-url
  https://pypi.org/simple/ --index-strategy unsafe-best-match "raspador-compliant[mcp]==0.1.2"`:
  - `raspador --version` retorna 0.1.2;
  - `raspador mcp --help` lista `--allow-write`;
  - `import raspador` vem do site-packages do venv.
- Conclusão: o caminho de publicação funciona com as actions novas. A próxima tag deve publicar no PyPI sem
  surpresa.

## 2026-11-28: benchmark de parsing

- `benchmarks/parsing.py` reproduz o caso "5000 nested elements" do benchmark do Scrapling: parse +
  `css(".item::text").getall()`. Mede o `raspador.Selector`, o Selector do upstream e o lxml cru com as mesmas
  opções de parser e a mesma XPath que o `::text` compila. Fica fora do wheel.
- Resultado local (mediana de 50, três rodadas): raspador 23-24 ms, upstream 24 ms, lxml 22-25 ms. A camada
  custa 0,98-1,01x sobre o upstream, e o raspador fica a 0,98-1,05x do lxml. O cssselect + `.text`, sem o `::text`,
  leva ~5 ms: o custo está na XPath do `::text` avaliada pelo libxml2 em árvore profunda, não nos wrappers.
- `tests/test_benchmark_parsing.py` trava razões, não tempos absolutos: camada <= 1,5x e lxml <= 3,0x, com folga
  para ruído de CI.
- Achado: o libxml2 2.14.6 (lxml 6.1.3) trunca HTML em ~2.046 níveis de profundidade, mesmo com `huge_tree`. Com
  N=5000 os três extraem só 2.046 textos, e o resto some sem erro. Vale para o Scrapling original. Registrado
  em "Limites conhecidos" do README e travado no teste, que avisa se uma versão nova do lxml mudar isso.
- `replica/features.csv`: a linha de performance de parsing passou de `no` para `yes`. Parity: 84.9 -> 86.2.

## 2026-11-28: testes dos lifecycle hooks

- `tests/test_lifecycle_hooks.py` trava o contrato de `on_start`, `on_close` e `on_error` no `raspador.Spider`. O
  código é do engine do upstream; não houve mudança em `src`.
- O contrato travado:
  - `on_start(resuming=False)` roda antes de qualquer requisição, inclusive o robots.txt;
  - `resuming` é `True` ao retomar de um `crawldir`;
  - `on_close` roda no fim, também na pausa e depois de exceção no `parse`;
  - se o `on_start` falhar, a exceção sobe e o `on_close` não roda.
- Chegam ao `on_error`:
  - exceções do callback;
  - `PolicyError` de opção de evasão no request;
  - `OffsiteRequest` em redirect para fora;
  - `RobotsDenied` em redirect para caminho proibido;
  - `DomainStopped` depois de bloqueios seguidos.
- Não chega: URL pedida que o robots.txt proíbe. O engine do upstream descarta antes do fetch e só conta em
  `stats.robots_disallowed_count`. Documentado no GUIA, seção 5.
- Sem implementação nova, o teste não tinha como falhar primeiro. Para provar que ele não é vazio, fiz uma mutação:
  tirei o `raise` do `RobotsDenied` no redirect e o do `DomainStopped`. Os dois testes correspondentes falharam, e o
  `src` foi restaurado.
- `replica/features.csv`: a linha dos lifecycle hooks passou de `partial` para `yes`. Parity: 86.2 -> 86.8.

## 2026-11-28: Retry-After próprio no Spider

- Lacuna no upstream: o Retry-After só é honrado pelo AutoThrottle, e o valor é truncado em
  `autothrottle_max_delay` (60 s por padrão). Com o AutoThrottle desligado, o pedido é ignorado. Nos dois casos, um
  `Retry-After: 300` faz o retry sair antes do que o site pediu.
- O raspador agora guarda um prazo absoluto por domínio em `Spider._not_before`, gravado no `is_blocked`. O
  `GuardedSessionManager._guarded_fetch` espera o que falta até o prazo antes de qualquer request ao domínio, por
  HTTP ou por navegador, e confere de novo se o domínio foi parado durante a espera.
- Escolhi prazo em vez de duração porque o engine já dormiu o delay do AutoThrottle antes do fetch. Assim as duas
  esperas não se somam, e outros requests ao mesmo domínio também respeitam o prazo.
- `max_retry_after` (padrão 300 s): acima dele o domínio para (`domain_stopped`, com o pedido no detalhe) em vez de
  esperar. É validado em `check_spider_class` antes do `policy_override`: só aceita número finito maior ou igual a
  0, e nenhum valor desliga o respeito ao Retry-After. O código de erro continua `RSP-P005`; não há RSP novo.
- Parser próprio (`_retry_after`), em vez do `parse_retry_after` do upstream, por dois motivos: não depende de
  detalhe interno, e recusa valor não finito. O do upstream devolve `nan` para "nan", e um prazo `nan` faria a
  espera sumir sem aviso.
- Revisão independente antes do commit. Achados corrigidos, cada um com teste que falhou primeiro:
  - Alto: com redirect entre hosts (ex.com 301 para www.ex.com, que responde 429), o prazo era gravado só no host
    final e conferido no host pedido, e os saltos não passavam pela checagem. Resultado: o Retry-After era
    ignorado. Agora o prazo e a parada valem para o host final e para o host pedido (`response.request`), e todo
    salto entre hosts chama `_aguardar_prazo`.
  - Médio: a espera era calculada uma vez só. Se outra task estendesse o prazo durante o sono, o request saía antes
    do novo prazo. Agora a espera roda em laço até o prazo vigente.
  - Baixo: o parser aceitava o que o `float()` aceita (`1_0`, dígitos não ASCII, `+5`). Agora só aceita
    `-?[0-9]+(.[0-9]+)?`.
  - Baixo: `max_retry_after = 1 << 2000` levantava `OverflowError` em vez de `PolicyError`.
  - Testes: a parada do domínio durante a espera ganhou teste, e o teste do AutoThrottle deixou de depender da
    latência real.
- O que fica em aberto:
  - O prazo, `_stopped_domains` e `_block_streak` vivem só em memória. Um resume pelo `crawldir` em outro processo
    não herda o Retry-After pendente; a dívida já existia nos outros dois.
  - O Retry-After só é lido em resposta de bloqueio. Não é lido no robots.txt, em 3xx nem em status fora de
    `BLOCKED_CODES`.
  - Data HTTP sem fuso reconhecido é tratada como UTC. A RFC exige GMT.
  - A validação do teto roda na definição da classe. Atribuir na instância depois disso não é conferido.
- O escopo é só o Spider. `raspador.get`, a CLI e o MCP continuam sem ritmo, como o README já diz.
- Custo, registrado no SECURITY (riscos baixos): um servidor hostil consegue fazer o spider esperar até o teto em
  cada tentativa. A espera ocupa um dos `concurrent_requests`, e uma pausa só termina depois do prazo.
- Testes em `tests/test_retry_after.py`:
  - os de comportamento falharam primeiro: Retry-After sem AutoThrottle, Retry-After acima do `max_delay`, prazo
    absoluto e parada acima do teto;
  - os do parser e os da validação do teto também ficaram vermelhos antes da implementação;
  - a caracterização do AutoThrottle (dobra sem header, usa o Retry-After e trunca no `max_delay`) passou de
    primeira, porque é código do upstream.
- `replica/features.csv`: "AutoThrottle com backoff em bloqueio e Retry-After" e "Detecção de bloqueio + retries
  customizáveis" passaram de `partial` para `yes`. Parity: 86.8 -> 88.2.

## 2026-11-28: backend de storage adaptativo plugável

- `adaptive.configure(storage=Classe)` troca o SQLite por uma classe própria. A classe:
  - herda `scrapling.core.storage.StorageSystemMixin`;
  - implementa `save` e `retrieve`;
  - recebe `url` no `__init__`.
- O raspador embrulha a classe numa subclasse com `lru_cache`, porque o upstream recusa classe sem `__wrapped__`.
  A subclasse aceita o `storage_file` que o upstream passa, descarta esse valor e repassa só a `url`. Fica uma
  instância por URL, como no `RaspadorStorage`.
- `configure(db_path)` continua igual e volta ao SQLite se havia backend plugado. Passar os dois, ou nenhum, dá
  `ValueError`. Uma classe que não herda o mixin, uma classe abstrata ou uma instância no lugar da classe dão
  `TypeError`. `reset()` volta ao padrão.
- Todos os pontos que fixavam `RaspadorStorage` passaram a chamar `adaptive.storage_class()` na hora do uso: o
  `Selector`, o `selector_config()`, as respostas HTTP, o navegador e a integração com Scrapy. Os testes cobrem o
  `Selector`, o `selector_config` e o HTTP. O navegador e o Scrapy usam a mesma função, mas não têm teste próprio:
  o Chromium só roda no CI e o Scrapy não é dependência.
- Isolamento por domínio e thread-safety ficam com o backend do usuário. O README diz isso. Não é risco novo de
  segurança: o código do backend é do próprio usuário.
- `test_contract_upstream.py` agora trava também `"url": url` e `storage(**storage_args)` no
  `Selector.__init__` do upstream, que é do que o embrulho depende.
- `replica/features.csv`: "Backend de storage plugável" passou de `partial` para `yes`. Parity: 88.2 -> 88.8.

## 2026-11-28: CI do branch de gaps via PR

- O `ci.yml` só roda em push para `main` ou em pull request. O push do branch `claude/raspador-handoff-gaps-b65e4e`
  (benchmark, hooks, Retry-After e storage plugável) não dispara o CI.
- Por decisão do dono do repositório, foi aberto um PR do branch para a `main`. Opção reversível: a `main` não
  muda até o merge.
- O CI do PR valida também os testes de Chromium, os únicos que cobrem o `browser.py` alterado pelo storage
  plugável.

## 2026-11-28: MCP browser_screenshot

- A ferramenta nova `browser_screenshot(session_id, url, full_page, css_selector, wait_selector, network_idle,
  timeout_ms)` devolve uma imagem JPEG (qualidade 70) mais uma nota em texto.
- Não navega por conta própria. A captura roda no `page_action` do `AsyncBrowserSession.fetch`, então herda robots,
  guarda de rede por requisição e checagem da URL final. A imagem só sai se o `fetch` voltar sem exceção. Um teste
  trava esse invariante: erro depois da captura não devolve imagem.
- Os limites não podem ser mudados pelo modelo:
  - página inteira cortada em 8.000 px de altura, via `clip`; a altura vem de um `evaluate` com expressão
    constante, sem dado do modelo;
  - teto de 2 MB (`RSP-M008`);
  - `timeout_ms` entre 1 s e 120 s, garantido pelo schema;
  - `css_selector` validado antes de navegar.
- Seletor sem elemento dá `RSP-M007`. Status >= 400 dá `RSP-H<status>`, como no `browser_fetch`, e não devolve
  imagem.
- A imagem não passa pelo sanitizador. Texto oculto por CSS não aparece nela, mas texto visível chega ao modelo.
  Isso está registrado no SECURITY, junto da prompt injection, e na nota de retorno.
- Revisão de segurança independente: nenhum achado com confiança >= 8. A sugestão do teste de invariante foi
  incorporada.
- O "observe" do upstream ficou de fora. Por isso a linha do `features.csv` está em `partial`. Parity: 88.8 -> 89.1.
- Local: o teste de stdio (`test_stdio_de_verdade_lista_as_ferramentas`) sobe o executável do venv principal, que
  importa o checkout da `main`. Neste worktree ele falha até o merge. O CI usa o pacote do branch. O teste real
  com Chromium também só roda no CI.

## 2026-11-28: download de arquivos pelo navegador

- O upstream (conversor do Playwright) devolve cru o corpo que não é HTML. O raspador sempre devolvia
  `page.content()`: imagem e JSON viravam o HTML do visualizador do Chromium, e um anexo ou PDF quebrava o `goto`
  ("Download is starting").
- Agora, nos dois `fetch` (síncrono e assíncrono):
  - sem `html` no Content-Type, o corpo vem de `nav.body()`, com status, headers e encoding reais. Sem
    Content-Type, segue o DOM;
  - quando a navegação vira download, o arquivo vem do evento `download` do próprio Chromium. A requisição passou
    pelo `page.route` da guarda. `context.request`, `page.request` e `route.fetch()` não foram usados porque
    pulariam a guarda.
- Guardas do anexo, nesta ordem:
  - URL final do download pela guarda de rede interna e pelo robots;
  - `Content-Length` acima de `max_bytes` recusado sem esperar o arquivo;
  - tamanho no disco conferido antes da leitura para a memória;
  - `cancel()` e `delete()` em qualquer saída.
- Na sessão assíncrona, a espera pelo download tem o teto de `timeout`. Na síncrona, não tem, porque o Playwright
  não oferece. Fica registrado no SECURITY.
- Status: vem da última resposta de navegação do frame principal. Sem ela, fica 0, sem 200 inventado.
- MCP: nenhuma ferramenta nova e nenhum caminho de arquivo vindo do modelo. `make_request`,
  `session_make_request` e `browser_fetch` recusam corpo binário com `RSP-M009` em vez de devolver lixo.
- Fora do escopo: download disparado por clique dentro de `page_action`, e limite de disco durante o download (o
  Chromium grava antes de qualquer checagem).
- Testes com página falsa cobrem os dois caminhos, e o teste real com Chromium (imagem inline e PDF como anexo,
  síncrono e assíncrono) roda só no CI. O lote só fecha com esse job verde. Parity: 89.1 -> 89.8.
- Revisão de segurança independente: nenhum achado com confiança >= 7. Dois ajustes de confiança baixa foram
  incorporados: o anexo só usa status e headers da resposta com a mesma URL do download, e um download sem
  Content-Type sai como `application/octet-stream`, para o MCP nunca convertê-lo em texto.

## 2026-11-28: Shadow DOM (pierce_shadow)

- O que mudou: `pierce_shadow=True` em `BrowserSession.fetch` e `AsyncBrowserSession.fetch`, `raspador fetch
  --pierce-shadow` e o parâmetro `pierce_shadow` do MCP `browser_fetch`. O HTML devolvido inclui cada shadow root
  aberto dentro de `<shadow-root>`.
- O snapshot é o `SHADOW_SNAPSHOT_JS` do upstream, importado e não copiado. É JS constante, sem dado do chamador nem
  do modelo, e só lê o DOM. Um teste de contrato trava a existência dele.
- `pierce_shadow` entrou na allowlist de opções do navegador. `init_script` continua recusado.
- Shadow root fechado não é lido. O upstream 0.5.1 também não lê: o snapshot usa `node.shadowRoot`, que é null nesse
  caso. Ler exigiria interceptar `attachShadow` com script injetado antes da página carregar, o mesmo gancho do
  patch de fingerprint. A linha do `features.csv` virou `yes`, com essa nota.
- Falha no `evaluate`, página sem shadow root ou retorno que não é string caem no `page.content()`, como no upstream.
- No MCP, o conteúdo do shadow root passa pelo mesmo sanitizador. Um teste confirma que um `hidden` dentro dele some.
- O teste real com Chromium (root aberto lido, fechado ausente, síncrono e assíncrono) só roda no CI. Parity:
  89.8 -> 90.5.
- Revisão independente: nenhum achado com confiança >= 6. Ela também rodou o sanitizador contra `<style>`,
  `<template>`, `hidden`, `display:none` e `aria-hidden` dentro de `<shadow-root>`, e nada escapou. O teste do MCP
  passou a travar esses casos. Fica em aberto, com confiança 4: quando o snapshot falha, o chamador recebe o DOM
  sem os shadow roots, e o aviso só aparece no log.

## 2026-11-28: Estratégia BFS/DFS (crawl_strategy)

- O que mudou: `crawl_strategy: ClassVar[Literal["bfs", "dfs"]] = "bfs"` no `raspador.Spider`. O engine do upstream
  já lê `getattr(spider, "crawl_strategy", "bfs")` e o scheduler ordena por (prioridade, contador), com contador
  crescente no BFS e decrescente no DFS. A camada só declara e valida. Um teste de contrato trava o `getattr` do
  engine, o `ValueError` do scheduler e o `reversed(...)` da retomada no DFS.
- Validação em `check_spider_class`, com código próprio `RSP-P011`, antes do retorno do `policy_override`: a opção
  não afrouxa nenhum limite, então não há motivo para override. Sem isso, o valor inválido só estourava como
  `ValueError` cru no `start()`. Só a string exata `"bfs"` ou `"dfs"` passa (`"BFS"`, `None`, `True` e lista são
  recusados). `RSP-P008` ficou de fora porque está reservado no design para o aviso de offsite.
- O DFS não toca o ritmo: `download_delay`, 1 slot por domínio e o Retry-After próprio valem igual, e há teste para
  cada um. Prioridade maior continua saindo primeiro nas duas estratégias.
- Testes com site falso (`tests/test_crawl_strategy.py`): ordem exata BFS e DFS numa árvore de dois níveis,
  prioridade, pausa e retomada pelo `crawldir` nas duas estratégias (a sequência final é igual à de um crawl sem
  pausa) e um 503 com Retry-After no meio de um ramo DFS. O retry do upstream sai com `priority - 1`, ou seja,
  depois de toda a fila de prioridade 0, também no DFS; o teste trava essa sequência. Os testes de ordem passaram já no vermelho, porque
  caracterizam o upstream; os de política e do padrão falharam primeiro. Parity: 90.5 -> 91.1.

## 2026-11-29: Painel local (`raspador ui`)

- O que mudou: comando `raspador ui`, que serve uma página local com três abas (ler página, política do spider,
  ambiente). Módulo `raspador.webui` e arquivos estáticos em `raspador/webui_static/`.
- Só stdlib (`http.server.ThreadingHTTPServer`), sem FastAPI, Flask nem CDN: nenhuma dependência nova num pacote com
  pins fechados, e a página não carrega nada de fora. O custo é um servidor simples, um request por thread e sem
  streaming. Para um painel de teste de um usuário só, isso basta.
- Um servidor local que busca URLs é alvo de SSRF a partir de qualquer aba aberta. Os portões ficam em
  `Painel.handle`, uma função pura testada sem abrir porta. A ordem e a razão de cada um estão no SECURITY.md. O
  token vai no fragmento da URL, que não chega ao servidor nem ao Referer, e a página o tira da barra de endereço.
- `--allow-private` é flag de quem inicia o painel, como no MCP. A página não tem como ligá-la.
- Só GET e só uma lista branca de campos: campo desconhecido (por exemplo `metodo`) dá HTTP 400, não é ignorado.
- A aba de política monta uma subclasse real de `Spider` com `type()` e só os atributos da lista branca, para rodar
  a mesma checagem do `__init_subclass__`. O código gerado usa `repr` nas strings: o valor do usuário não vira código.
- O mapeamento de exceção para `{code, message, hint}` é uma terceira cópia, ao lado do `_guarded` do MCP e do
  `_run_fetch` da CLI. Unificar as três fica como dívida: mexer nas mensagens do MCP e da CLI está fora deste lote.
  (Paga em 2026-12-05: `raspador.erros`.)
- Fora da v1: crawl com progresso, `pytest` pela página e escrita de arquivo de configuração. O painel testa
  configuração; quem roda o spider é o código do usuário.
- Testes: `tests/test_webui.py` com 85 casos (portões, guardas reaproveitadas, política, código gerado e um smoke
  test com servidor real, que pula quando o sandbox não deixa abrir porta). Verificação manual no navegador:
  leitura real do quotes.toscrape.com, recusa de 169.254.169.254 com `RSP-N002`, `RSP-P005` e `dfs` na aba de
  política, largura de celular e console sem erro. O wheel inclui os três arquivos estáticos.
- Revisão de segurança independente: nada com confiança >= 6 nos portões do painel. Ela achou, fora deles:
  - um furo na política da biblioteca (confiança 8). `download_delay = NaN` passava em `delay < 0.5` sem
    `policy_override`, e o sleep do upstream volta na hora com NaN: crawl sem intervalo e sem auditoria. Agora
    `download_delay` precisa ser número finito e `concurrent_requests_per_domain` inteiro, mesmo com override
    (`RSP-P005`). Override só de espaço ou que não é texto deixou de liberar o ritmo. O painel também recusa os
    literais `NaN` e `Infinity` no JSON;
  - o redirect não interceptado no navegador (confiança 7), que é anterior ao painel. Foi registrado no SECURITY e
    fica para um lote próprio.
- Ajustes da mesma revisão:
  - JSON com aninhamento fundo ou inteiro gigante dá 400, em vez de derrubar a thread;
  - um segundo pedido com JavaScript enquanto o navegador está ocupado responde na hora, em vez de esperar sem
    prazo;
  - o socket tem timeout de 30 s;
  - HEAD passa pelos mesmos portões;
  - há testes novos para a guarda rodar antes de abrir o navegador e para host que resolve para rede privada.

## 2026-11-29: guarda de rede nos saltos de redirect do navegador (proxy de saída)

- Problema: no Playwright 1.64.1, para requisição com `redirectedFrom` o driver manda `Fetch.continueRequest` sozinho
  (código do `crNetworkManager` no `coreBundle.js`), antes de o Python receber qualquer evento. Saltos 3xx não
  passavam por `route_decision`/`internal_by_dns` nem pelo robots. Reproduzido com Chromium real: a navegação para
  um 302 interno chegava ao destino antes do `RSP-N002`, e o `fetch` da página com redirect para outro host interno
  chegava sem checagem. Com a página numa origem pública, o próprio Chromium (Local Network Access) recusa o
  `fetch` para loopback, então o teste do cenário 2 usa origem em loopback para não depender disso.
- Opções avaliadas:
  - Abortar em `page.on("request")` quando `redirected_from` for interno: descartada. O evento chega depois de o
    driver continuar a requisição, e `Request` não tem abort. O GET já saiu.
  - `route.fetch(max_redirects=0)` seguindo a cadeia na mão: descartada. Só guarda o primeiro salto que o
    navegador refaz, o seguinte é continuado de novo pelo driver. Também tira as requisições do navegador.
  - Proxy de saída local por contexto: escolhida. É o único ponto que vê toda conexão antes de abrir.
- Como ficou: `raspador.egress.EgressProxy` (asyncio numa thread própria, serve sync e async) em 127.0.0.1, porta
  aleatória, credencial aleatória por sessão via auth de proxy do Playwright. Ele vai no `new_context(proxy=...)`
  (vale para `load_state` e `cdp_url` local), com `bypass="<-loopback>"` explícito para localhost e 127.0.0.1
  passarem pelo proxy mesmo com `PLAYWRIGHT_DISABLE_FORCED_CHROMIUM_PROXIED_LOOPBACK`. A decisão é
  `browser.egress_verdict`, função pura com a mesma regra do `route_decision` (host alvo isento, `allow_private`,
  `blocked_domains`). Ela resolve uma vez, e o proxy conecta só aos IPs checados.
  - Recusa: 403 no CONNECT, conexão fechada sem resposta no HTTP em texto. A sessão traduz a falha de navegação
    para `RSP-N002` quando o proxy recusou um destino interno.
  - HTTP em texto: uma requisição por conexão (`Connection: close` nos dois sentidos), porque o Chromium
    reaproveita a conexão com o proxy entre hosts.
- Ganho:
  - Fecha os dois cenários antes do GET.
  - Fecha DNS rebinding no navegador (efeito colateral do IP fixado).
  - Popups, workers e WebSocket ficam na mesma guarda.
  - A credencial do `proxy=` do usuário sai do argv do Chromium: o proxy de saída encadeia http, https, socks5 e
    socks5h.
- Custo:
  - Todo byte da página passa por Python, o que custa vazão em páginas pesadas.
  - Uma conexão por requisição em HTTP sem TLS.
  - O 407 inicial dobra a primeira conexão.
  - Mais uma peça para morrer. Se o proxy cai, o navegador perde a rede, ou seja, falha fechada.
- Onde quebra:
  - `cdp_url` fora do loopback agora é `RSP-B003`: o 127.0.0.1 do proxy é o da outra máquina. Antes era aceito em
    rede privada. É mudança de comportamento, escolhida em vez de documentar um furo.
  - Proxy socks4/socks4a no navegador também vira `RSP-B003` (não encadeado).
  - Com `proxy=` http(s) ou socks5h, o proxy do usuário resolve o destino, e o rebinding volta a ser possível do
    lado dele.
  - Em HTTPS o proxy só vê `host:porta`: o robots de saltos intermediários não é checado, só o da URL final.
    Registrado no SECURITY.md.
- Testes:
  - `tests/test_browser_redirect_guard.py`: decisão pura e `RSP-B003`, que rodam no sandbox.
  - Proxy sem Chromium (407, recusa sem conectar, IP checado, `Connection: close`, túnel, encadeamento com a
    credencial do usuário, cabeçalho gigante), marcado `localnet`.
  - Chromium real nos dois cenários, síncrono e assíncrono, mais `allow_private` e página real pelo proxy, marcado
    `chromium` + `localnet`.
  - Os quatro testes de cenário falharam antes da correção, com o canário recebendo `/meta-data` e `/api`, e
    passam depois. O teste do C4 (proxy com Basic auth) continua verde pelo encadeamento.
- Revisão de segurança independente, antes do commit, achou um bypass com confiança 8, já corrigido.
  - O host alvo era isento pelo nome, e o proxy resolvia de novo a cada conexão. Um alvo com TTL 0 que, depois da
    checagem, passasse a apontar para 127.0.0.1 levaria a página (ou o MCP, sem `allow_private`) à rede interna.
  - Agora `pin_target` resolve o alvo uma vez por fetch, e o proxy usa só esses IPs para ele.
  - No MCP (`public_target=True`), o alvo que resolve para interno no pin é recusado (`RSP-N002`). Isso fecha também
    a janela entre o `check_public_url` e a conexão.
  - Teste com Chromium: o alvo é consultado no DNS uma vez só, inclusive para os recursos da própria página.
- Correções dos demais achados da mesma revisão:
  - WebRTC (confiança 6): o UDP do STUN/ICE sai fora de qualquer proxy. O launch passou a ter
    `--force-webrtc-ip-handling-policy=disable_non_proxied_udp`, e um teste com canário UDP trava isso. É guarda de
    rede, não disfarce: o User-Agent e o resto da identificação não mudam. O `block_webrtc` do upstream continua
    recusado como opção de usuário. Com `cdp_url` local, a flag vale só se o seu Chromium foi aberto com ela.
  - Popup que sobrevivia ao fetch: ele usaria a isenção de rede do próximo alvo. As páginas abertas durante o
    fetch fecham junto com ela.
  - Conexões penduradas: prazo para o cabeçalho de resposta (150 s), túnel ocioso (300 s) e veredito/DNS (30 s),
    mais um teto de 256 conexões simultâneas.
  - Ficou em aberto, sem confirmação (confiança 4): tráfego do Chromium que não é da página (busca de AIA/OCSP do
    verificador de certificado) pode sair pelo contexto de rede do sistema, sem o proxy por contexto. Registrado no
    SECURITY.md.
- Segunda passada da revisão, sobre as correções.
  - Sem bypass no MCP nem na sessão síncrona.
  - Na sessão async com fetches simultâneos (confiança 7), alvo e IPs eram atributos globais regravados entre
    `await`s. Com isso, a página de um alvo podia receber os IPs internos fixados de outro.
    - Agora há um mapa `host -> (IPs fixados, fetches em curso)`, protegido por lock e lido pela thread do proxy.
    - O host que é alvo de um fetch em curso usa os IPs dele; qualquer outro passa pela checagem completa.
  - Os popups passaram a ser rastreados pela página de origem (`page.on("popup")`, recursivo), e não pela diferença
    das páginas do contexto. Assim um fetch não fecha a página de outro fetch simultâneo.
  - Ficam registrados no SECURITY.md:
    - a isenção pelo nome do alvo de outro fetch em curso, que dá leitura cega sem CORS;
    - o Spider com navegador seguindo link para nome interno, igual ao Spider HTTP;
    - a thread presa num DNS que não responde.
- O item "Redirect dentro do navegador não passa pela guarda", registrado como pendente na entrada do painel, saiu dos
  riscos do SECURITY.md e foi para "Corrigido depois da 0.1.2". O painel com JavaScript ligado usa a mesma sessão de
  navegador e herda a correção.

## 2026-12-02: Correções do ultrareview do painel

- O que mudou: oito dos nove achados (todos nit) do ultrareview do PR 7. O nono, a terceira cópia do mapeamento de
  exceção, continua como dívida registrada acima.
- URL malformada (`http://[::1`, rótulo acima de 63 caracteres, nome acima de 253) vira `InvalidURL` em `check_url`,
  antes de qualquer DNS. Antes, o `ValueError` do `urlsplit` ou do codec IDNA escapava e o painel respondia 500.
- O painel separa as duas causas de `RSP-N002`. URL inicial interna sugere `--allow-private`. Redirect para endereço
  interno diz que é sempre recusado, porque a flag não libera redirect.
- Na porta 80 o navegador omite a porta no `Host` e no `Origin`; o painel aceita `127.0.0.1` e `localhost` sem porta
  só nesse caso.
- A página guarda no `localStorage` só `origin + pathname` da última URL: usuário, senha, query e fragmento não vão
  para o disco. A URL completa continua só no campo.
- A página relê o token em `hashchange`: colar a URL de um painel reiniciado na mesma aba não exige recarregar.
- Política e auditoria usam o mesmo predicado, `override_ativo` (texto com algo além de espaço). Antes, um override
  só de espaço não liberava o ritmo, mas ia para o log de auditoria como se tivesse liberado.
- `download_delay` aceita qualquer `numbers.Real` finito (int, float, `Fraction`, numpy); slots aceita
  `numbers.Integral`. `Decimal` continua recusado: não é `numbers.Real` e quebra o `loop.call_later` do upstream
  (float + Decimal). A mensagem de slots não inteiro deixou de sugerir `policy_override`, que não resolve esse caso.
- Testes: `tests/test_revisao_ui.py`.

## 2026-12-05: Mapeamento de erro único (`raspador.erros`)

- O que mudou: o achado 9 do ultrareview, a dívida registrada no painel. CLI (`_run_fetch`), MCP (`_guarded`,
  `_check_status`) e painel (`_descrever`) traduziam as mesmas exceções em três cópias, e a dica do `RSP-N002`
  corrigida no painel continuava errada nas outras duas. Agora `erros.descrever(e, canal)` devolve uma `Falha`
  (código, mensagem, dica, tipo, detalhe e, se for o caso, o `PolicyError`), e `erros.falha_http` cobre o HTTP >= 400.
- Cada frente só decide a forma: a CLI mapeia o tipo para o código de saída (uso 2, política 3, rede 5, bloqueio 6),
  o MCP junta tudo numa linha de `ToolError` e o painel devolve JSON. O código RSP e o código de saída não mudaram.
- O canal entra só onde a dica precisa nomear algo do próprio canal: a flag de proxy da CLI, o
  `raspador mcp --allow-private` ou `raspador ui --allow-private`, e `--timeout`/`--wait-selector` contra `timeout`.
- Exceção que o módulo não conhece devolve None e a frente relança: bug continua aparecendo como bug.
- Mudou de texto, sem mudar código: o MCP passa a mandar dica em redirect bloqueado, proxy inválido e rede, e a CLI
  diz o tipo da exceção de rede na mensagem (o `repr` completo segue só no `-v`).
- A redação de credencial passou para `erros`. Antes só a CLI passava a mensagem por `redact`, então MCP e painel
  devolviam `usuário:senha@` de URL em erro de robots, redirect e HTTP. Furo anterior a este lote, achado pela
  revisão independente.
- O `--report json` da CLI mantém a forma de antes para erro de política: `message` com o texto completo (motivo e
  alternativa) e `hint` nulo.
- Testes: `tests/test_erros.py`, com cada exceção conhecida nos três canais, bug não mascarado (inclusive no
  `_guarded` do MCP), dica de redirect sem `--allow-private`, credencial redigida nos três canais, o JSON de política
  da CLI e uma checagem de que as três frentes chamam `erros.descrever`.

## 2026-12-05: MCP `browser_extract`

- O que mudou: ferramenta nova que abre a URL no navegador da sessão e devolve o snapshot de acessibilidade
  (padrão) ou Markdown, HTML ou texto, com busca opcional. Mesmo caminho do `browser_fetch` e do
  `browser_screenshot`: robots.txt, guarda de endereço interno, status HTTP, recusa de binário.
- O snapshot vem de `Locator.aria_snapshot(mode="ai")` do Playwright 1.64, que já gera as refs `[ref=eN]`. Nada de
  script nosso na página, e o modelo não escolhe código para rodar. O snapshot não passa pelo sanitizador de DOM:
  traz nomes acessíveis (`aria-label`, `alt`, `title`), destino de link e iframes, que o Markdown não traz. O README
  diz isso; o cabeçalho "dado, não instrução" é a defesa que resta para esse texto.
- `strip_invisible` (em `_render`) vale para o snapshot e para toda saída sanitizada do MCP. A revisão independente
  mostrou que o filtro anterior deixava passar seletores de variação (usados para contrabandear texto), operadores
  invisíveis, preenchimentos Hangul, braille vazio e caracteres de controle. Agora sai tudo que é categoria Cf ou Cc
  (menos quebra de linha e tabulação), mais uma lista explícita. Custo: emoji perde o seletor de variação e o ZWJ,
  e aparece na forma simples.
- Ajustes da mesma revisão: o seletor do snapshot usa `css=` (o motor que o `check_selector` validou); status HTTP
  de erro tem precedência sobre "seletor sem elemento"; a busca quebra só em `\n` e conta linhas, não ocorrências.
- As refs não servem para nada fora do snapshot: cada chamada abre e fecha a página, e não há `browser_actions`
  (que depende do seu sim). A linha da matriz fica `partial` com esse motivo, em vez de marcar `yes` por um recurso
  inerte.
- Busca literal, sem regex. O `re` do Python não pode ser interrompido, e um padrão escolhido pelo modelo (ou
  plantado numa página lida antes) com backtracking catastrófico travaria o servidor MCP do usuário. Regex num
  subprocesso morto por timeout resolveria, mas abriria um segundo `subprocess` no projeto, o que o SECURITY hoje
  diz que não existe. Fica fora até haver pedido.
- Limites que o modelo não desliga: termo de 1 a 200 caracteres, até 5 linhas de contexto, `max_chars` e timeout
  com as faixas das outras ferramentas.
- Testes: `tests/test_mcp_extract.py`, com página falsa e `Response` real do upstream; o formato real veio depois, em `tests/test_mcp_chromium.py`.


## 2026-12-05: Zerar o backlog da matriz

O que restava aberto em `replica/features.csv` foi resolvido de três jeitos, registrados separadamente para o score
não misturar entrega com reclassificação (95.1 só com entregas; 97.7 com as linhas tiradas por política).

Entregue, com teste:

- Flake do download no CI (`test_chromium_real_imagem_e_anexo`): o `goto` levanta "Download is starting" com o
  evento `download` já emitido e o handler ainda na fila do dispatcher do Playwright; o `wait_for_event` registrado
  depois perdia o evento e esperava 30 s. Agora a espera bombeia a fila com `wait_for_timeout` até a lista encher
  (`_wait_download`), com o mesmo teto. Teste de regressão com página falsa que só entrega o evento na espera.
- `browser_network_requests` devolvia `"id": null` sempre: lia `meta["request_id"]`, e o `NetworkRecorder` grava
  `network_id`. A matriz dizia que isso estava corrigido; não estava. Teste sem navegador e teste com Chromium real.
- Testes MCP com Chromium real (`tests/test_mcp_chromium.py`): formato verdadeiro do `aria_snapshot` no
  `browser_extract` e histórico de rede ponta a ponta. Pulam no sandbox; o CI falha se pularem.
- uvloop: o `start(use_uvloop=True)` já repassava; sem o pacote o anyio estourava `ModuleNotFoundError` no meio do
  start. Extra `[uvloop]` e erro antes de abrir sessão, dizendo o que instalar.
- `scrapling_response`: o teste usava uma resposta falsa que o `isinstance` do upstream rejeita, então nunca teria
  passado; reescrito com `HtmlResponse` real. Passo de CI com `--extra uvloop --extra shell --with scrapy` que falha
  se algum desses testes pular.
- `raspador shell` (extra `[shell]`): IPython com `get/post/put/delete/fetch` do raspador, `uncurl`/`curl2fetcher` e
  `view`. Os headers do "Copy as cURL" que a política recusa saem e são listados, em vez de recusar o pedido: o
  DevTools sempre manda `sec-ch-ua*`, e recusar tornaria o atalho inútil; a identidade continua a do raspador. Sem
  `-c`: executar código do argumento exigiria `exec`, e o SECURITY diz que não há. `view` grava 0600 com CSP
  `default-src 'none'`.
- MCP em HTTP streamable com token (`raspador mcp --transport http`). Token bearer próprio (middleware ASGI,
  comparação em tempo constante) em vez do OAuth do SDK, que exige um servidor de autorização. Token só por variável
  de ambiente; fora do loopback exige `--allowed-host` (sem lista, o SDK não confere Host fora do loopback). Testes
  com o app ASGI em memória e o cliente MCP oficial, sem abrir porta.
- Agent Skill em `skills/raspador/SKILL.md`, com teste que confere ferramentas, códigos e ritmo contra o código.
- Imagem Docker: lock exato, extra `mcp`, só o Chromium do Playwright (nada de `scrapling install`), usuário sem
  root. CI builda e testa a cada PR; o `publicar.yml` empurra para o GHCR só em tag `v*`, depois da checagem de
  versão. Não foi buildada localmente (sem Docker no sandbox): a verificação é o job `imagem` do CI.

Fora por política ou segurança (`skip`):

- HTTP/3: `http3`/`http_version` estão em `_EVASION_KWARGS` desde o M1; no curl_cffi o HTTP/3 anda com o
  impersonate. Reabrir é decisão do dono do projeto, não desta rodada.
- DNS-over-HTTPS: o proxy de saída do navegador resolve uma vez e conecta ao IP checado; DoH no Chromium resolveria
  fora dessa guarda. Com proxy http(s)/socks5h o DNS já é do proxy, então o vazamento que o DoH evita não existe.
- `browser_evaluate`: proibido pela política do projeto.
- `browser_observe` (linha nova, separada do screenshot): o upstream o descreve para desafios temporizados e
  CAPTCHAs, e ele pede página viva entre chamadas.

Revisão independente (antes do commit), corrigido com teste:

- `view()`: a CSP não cobre navegação de topo; um `meta refresh` da página levaria o navegador do sistema a outro
  site (beacon com o IP de quem abriu). Agora `meta http-equiv`, `base` e `link` de prefetch/preconnect saem do HTML
  (lxml) e entra `x-dns-prefetch-control: off`.
- Publicação da imagem: dependia só do `build`, então sairia sem o gate de aprovação do environment `pypi` e mesmo
  com o PyPI falhando. Agora `needs: [build, pypi]`; `:latest` só em versão final; bases fixadas por digest.
- Timeout de espera do download levantava o `TimeoutError` nativo (subclasse de `OSError`), e `erros` o traduzia
  como falha de rede. Agora é o `TimeoutError` do Playwright (RSP-B002), com prazo por relógio monotônico e
  `timeout=0` sem limite.
- MCP em HTTP: token gerado não sai mais em stderr que não é terminal (log de contêiner/CI) nem fora do loopback;
  esquema `Bearer` sem diferenciar caixa; token só com espaço ou pouca variedade recusado; `[::1]` normalizado e o
  próprio host:porta no allowlist; websocket barrado no portão.
- `uncurl` com `-X DELETE -d` levava o corpo embora em silêncio; agora segue no DELETE.

Esperando decisão: `browser_actions` em lote e save/load de estado pelo MCP (a regra é perguntar antes). Na sessão
autônoma em que este lote foi feito, a pergunta foi bloqueada; ficaram em aberto (nem implementadas nem marcadas
`skip`), porque fechar por política também é decisão do dono. O
`browser_extract` segue `partial` até lá, porque as refs não têm uso sem ações. O ProxyRotator segue `partial` porque
rotação por request é proibida (P006).

## 2026-12-06: MCP `browser_actions` e save/load de estado

O dono decidiu implementar os dois itens que estavam esperando decisão ("Implementar as duas").

`browser_actions(session_id, url, actions, ...)` é um `session.fetch` com `page_action`: abre a URL, tira o snapshot
de acessibilidade do `body` (o mesmo do `browser_extract` sem `css_selector`, que registra as refs no Playwright),
roda as ações e devolve o log mais a página resultante, pelo mesmo pós-processamento do `browser_extract`.

- Cada chamada abre e fecha a página, como o resto do MCP. As refs de um `browser_extract` valem no `browser_actions`
  da mesma URL porque a numeração do `aria_snapshot(mode="ai")` é determinística para a mesma página. Verificado com
  Chromium real. Página que muda entre carregamentos (A/B, anúncio) pode mudar as refs; o log mostra a ação que falhou.
- Ações portadas do upstream: click, hover, move, mouse_down, mouse_up, wheel, textbox, checkbox, radio, combobox,
  press_key, dialog, wait_time, wait_element, wait_load. Fora: `slowly` (atraso aleatório imitando gente é evasão) e
  upload (leria arquivo local a pedido de uma página). Alvo é ref `(f\d+)?e\d+` ou CSS validado pelo cssselect com
  `css=` fixado, sem XPath nem encadear motor do Playwright.
- Até 30 ações; `wait_time` até 10 s; o teto de tempo vale para o lote. A primeira ação que falha encerra o lote.
- Guardas, num escopo da sessão (`AsyncBrowserSession.action_scope`) aplicado na guarda da página (antes das rotas do
  `page_setup`) e na do contexto (popups):
  - sem `--allow-write`, método fora de GET/HEAD/OPTIONS é bloqueado. Fetch/XHR abortam; navegação de formulário
    recebe 204 e a página fica onde está (abortar deixava a página em `chrome-error://`, que a checagem de URL final
    recusava). WebSocket fecha durante o escopo: mensagem nele é escrita que o método não mostra;
  - navegação de documento passa pelo robots.txt antes de sair; frame principal ou popup negado aborta e a
    chamada dá `RSP-R001`, iframe negado só não carrega;
  - digitar em `type=password`, `autocomplete` de senha, `one-time-code` ou `cc-*` é recusado (`RSP-M011`). Texto só
    pelo `textbox`; `press_key` aceita só tecla nomeada.
- Status e headers passam a vir da última navegação do frame principal (`_last_navigation`), no fetch síncrono e no
  assíncrono. Depois de um clique que navega, o `goto` já não descreve a página.
- O contexto ganhou guarda de WebSocket (`route_web_socket`), que só existia por página: popups abriam WebSocket
  sem a guarda de rede.

Save/load: `browser_save_state(session_id, name, overwrite=False)` e `browser_load_state(session_id, name)`.

- O modelo escolhe só o nome (`^[a-z0-9][a-z0-9_-]{0,63}$`). O arquivo fica em `$RASPADOR_HOME/mcp-state` com a
  checagem do crawldir (0700, dono). Escrita por temporário 0600 com `O_EXCL|O_NOFOLLOW` e `os.replace`; leitura com
  `O_NOFOLLOW`, arquivo regular, dono e sem acesso de grupo/outros, até 10 MB, formato storage_state.
- O load passa o dict ao Playwright, não o caminho: o arquivo conferido é o arquivo lido.
- A saída traz contagens e domínios, nunca valores de cookie ou localStorage.
- Sobrescrever exige `overwrite=true` (`RSP-M012`).

Revisão de segurança independente, antes do commit. Corrigido com teste:

- recusa de campo secreto contornável de quatro jeitos: campo renderizado depois da checagem, `<label>` mirado (o
  `fill` do Playwright segue para o `control`), `press_key` tecla a tecla com foco em iframe ou shadow root, e
  `press_key` num alvo não focável depois de clicar no campo. Agora o `textbox` fixa o nó com `element_handle`,
  confere o campo redirecionado com JS fixo do servidor e preenche pelo mesmo nó; `press_key` só aceita tecla
  nomeada;
- robots pulado na primeira navegação de popup (o `Request.frame` ainda não existe): sem frame conta como principal;
- iframe não passava pelo robots e o snapshot traz o conteúdo dele: toda navegação de documento é conferida, e
  iframe negado só não carrega;
- `load_state` fechava o contexto antes de criar o novo: estado inválido deixava a sessão inutilizável. Agora cria,
  roteia e só então troca;
- `_last_navigation` pegava o 204 da guarda e respostas de download: agora só vale navegação com a URL da página;
- amostra de escritas bloqueadas limitada a 20, com contador;
- arquivo de estado: `os.link` no caso sem sobrescrita (sem TOCTOU), `O_NONBLOCK` contra FIFO, teto de 10 MB também
  ao gravar, e o erro de nome inexistente não lista mais os nomes salvos.

Limites registrados no SECURITY: escrita por GET passa, campo de senha sem atributo reconhecível passa, estado
carregado faz o navegador agir como o usuário, o escopo é da sessão (chamadas paralelas dividem o bloqueio), e
WebSocket de Worker e `sendBeacon` no `pagehide` não foram verificados.

Matriz: `browser_actions` e save/load viram `yes`; `browser_extract` segue `partial` só pela busca literal no lugar
de regex. Paridade 97.7 → 99.0, só com entregas.
## 2026-12-06: Painel v2 (interface gráfica do `raspador ui`)

- O que mudou: o painel virou uma interface com cinco telas (Ler página com modo Screenshot, Crawl, Histórico,
  Política do spider, Ambiente). Rotas novas em `raspador.webui`: `/api/enviar`, `/api/captura`, `/api/crawl/*`
  e `/api/historico`. Módulo novo `raspador.webui_crawl` (spider genérico e jobs). Flags novas no `raspador ui`:
  `--allow-write` e `--crawl-dir`. Limites de screenshot saíram do `mcp_server` para `raspador._captura`, usado
  pelo MCP e pelo painel.
- Evoluir, não criar outro: o painel de 2026-11-29 já tinha os portões (Host, Origin, token, Content-Type,
  tamanho) numa função pura revisada duas vezes, servidor só com stdlib e 85 testes. Um segundo painel (FastAPI,
  framework de frontend) traria dependência nova num pacote com pins fechados e uma segunda superfície de CSRF e
  rebinding para revisar. As rotas novas entram na mesma tabela e passam pelos mesmos portões.
- Isto reverte o "fora da v1: crawl com progresso" da entrada de 2026-11-29. O painel continua sem rodar código do
  usuário: o crawl é um spider genérico montado com lista branca de campos, não um spider arbitrário.
- Crawl:
  - checkpoint é pickle; por isso a página só manda um id opaco gerado pelo servidor, e o diretório é criado pelo
    servidor (`<base>/<id>`, 0700). A base é temporária ou o `--crawl-dir` de quem inicia o painel;
  - sem `policy_override` e sem campo de robots: o ritmo mínimo e o robots.txt valem sempre;
  - o `Spider` da biblioteca não checa rede interna em cada request (quem escreve o spider escolhe o alvo). No
    painel a URL vem da página, então cada link passa por `check_public_url` antes de entrar na fila;
  - pausar usa o `pause()` do upstream (checkpoint gracioso), chamado no loop do job por `call_soon_threadsafe`;
    cancelar cancela a tarefa. Um job por vez (`RSP-I002`);
  - só HTTP no crawl: o painel testa extração; spider com navegador continua sendo código do usuário.
- Escrita: rota separada (`/api/enviar`) em vez de um campo `metodo` no `/api/ler`, para o `/api/ler` continuar
  só GET e o teste antigo (`metodo` dá 400) valer. Sem `--allow-write`, 403 com `RSP-I003`.
- Códigos novos `RSP-I001` a `RSP-I008` (painel). O "navegador ocupado", que não tinha código, virou `RSP-I001`.
- CSP endurecida para `default-src 'none'` e `img-src 'self' blob:` (a captura vem em base64 e a página a mostra
  por blob URL).
- Histórico só na memória do servidor (até 200), URL sem credencial e sem corpo.
- Orquestração: três subagentes. Definição (requisitos, fluxos, direção visual, 30 critérios de aceite),
  orquestração (divergências spec x contrato e plano) e construção (os três estáticos). O contrato da API foi
  congelado pela sessão principal antes do frontend, para não haver dois escritores no `webui.py`.
- Testes: `tests/test_webui_v2.py` (escrita, captura com navegador falso, crawl de ponta a ponta contra o site
  falso, pausa e retomada com checkpoint, reabertura de `--crawl-dir`, ids forjados, histórico, portões em todas as
  rotas novas, CLI).
- Verificação no navegador (painel rodando fora do sandbox, quotes.toscrape.com): leitura em Markdown, recusa de
  169.254.169.254 como "Bloqueado por política" com `RSP-N002`, screenshot real pelo Chromium exibido por blob,
  crawl de 5 páginas com pausa (checkpoint em disco, diretório 0700), retomada sem repetir página (50 itens),
  histórico, Ambiente, 375 px sem rolagem horizontal, console sem erro, token fora da barra de endereço. Dois
  defeitos achados e corrigidos: "null" solto no resumo e título setext do Markdown não reconhecido.
- Revisão de segurança independente (7 achados, 4 provados por teste) e o que foi feito:
  - retomar um job criado com `--allow-private` num painel sem a flag reproduzia o checkpoint sem guarda
    (provado): agora `RSP-I005`, e retomar confere a URL inicial de novo;
  - DNS rebinding entre checar e conectar no caminho HTTP (confiança 7): limite da biblioteca, registrado no
    SECURITY como risco que continua, com a correção indicada;
  - credencial da URL do crawl ia para `job.json` e API (provado): URL com `usuário:senha@` dá 400;
  - pausa pedida logo depois de iniciar se perdia, porque o engine zera o pedido no começo do `crawl()` (provado):
    a pausa é reafirmada no `on_start`, e a página mantém Cancelar ativo durante "pausando";
  - job cancelado voltava como pausado depois de reiniciar (provado): cancelar apaga o checkpoint e o status
    terminal salvo vence;
  - corrida entre retomar e cancelar: as transições tomam o lock do gerente e depois o do job, nessa ordem;
  - base temporária nunca apagada: sai no Ctrl-C;
  - memória sem teto por bytes: 20 MB de itens por job e ~1 MB por resposta;
  - de baixa confiança: `fullmatch` no id ao reabrir e `job.json` com id diferente do diretório é ignorado.
- Painel auto-explicativo (pedido do dono: "auto explicativo e mostrar um resultado realista"): cada tela abre
  com um "Como funciona"; cada campo técnico ganhou rótulo em português e uma linha de explicação (o nome do
  parâmetro, como `download_delay`, fica entre parênteses para quem vem do código); o resultado abre com uma frase
  em linguagem simples ("Li o trecho .quote .text de quotes.toscrape.com em 0,7 s por HTTP: 904 caracteres; o site
  respondeu normalmente"), e o job de crawl também. Exemplos de um clique só em sites feitos para treino de raspagem
  (toscrape.com): Ler roda direto (só leitura); Crawl só preenche e espera o Iniciar, que pede confirmação. Um
  teste garante que os exemplos de crawl passam na validação do servidor. O Markdown da prévia passou a desenhar
  tabela e linha horizontal (a ficha de produto vinha como texto cru). Campo `::attr(href)`/`::attr(src)` sai com
  o endereço completo (`urljoin` com a URL da página): link relativo no CSV não serve fora do site. Ganho: um
  usuário novo chega a um resultado real sem ler documentação. Custo: cerca de 4 KB a mais de HTML e textos para
  manter em sincronia com a validação.
- Fora deste lote: reaproveitar `browser_actions` e o save/load de estado do PR 16 no painel, e linha "Chromium
  instalado" no Ambiente.

## 2026-12-07: Proxy fixo no painel (`raspador ui --proxy`)

- O que mudou: `raspador ui` ganhou `--proxy` (e lê `RASPADOR_PROXY`, como `get` e `fetch`). O proxy é validado
  ao abrir o painel (`webui.checar_proxy`) e repassado a `http.get`/`post`/`put`, à `BrowserSession` (que encadeia
  no proxy de saída) e à sessão do spider do crawl (`spider_session(proxy=...)`). `/api/info` devolve o proxy
  mascarado, e o painel o mostra na barra do topo e na tela Ambiente.
- Por quê: o dono pediu para não expor o IP da própria máquina ao ler sites pelo painel. Privacidade de quem usa
  cabe na política; esconder do site o que a ferramenta é não cabe.
- Limites deliberados: um proxy por execução, definido no comando. A página não escolhe nem troca de proxy, e não
  há pool nem rotação no painel: trocar de saída depois de um 403 ou 429 é evasão de bloqueio (mesmo motivo do
  `RSP-P006` no spider). Como o spider só garante um egress por domínio dentro de um run, o job do crawl guarda
  a impressão da saída e recusa ser retomado por outra (`RSP-I005`). O User-Agent continua `raspador/<versão>`. O painel fixa a URL, não o IP de saída: um
  proxy que roda IP sozinho (Tor, pool residencial) contorna esse limite por fora, e a documentação diz para não
  usar. Exemplos de proxy na ajuda e nos testes usam host genérico, nunca a porta do Tor.
- Recusado no mesmo pedido: modo furtivo do Scrapling, numa interface única ou separada, e "anonimato" no sentido
  de trocar de IP e de identidade para o site não conseguir barrar. Quem tem autorização do site usa o Scrapling
  direto, fora do raspador.

## 2026-12-18: Redação do traceback nos logs
- Problema: `log.exception` (painel em `webui.py`, crawl em `webui_crawl.py`, duas vezes) gravava o traceback sem
  redação. A mensagem do log já passava por `redact` na fábrica de registros (`install_log_redaction`), mas o
  `exc_info` não: a mensagem da exceção pode trazer `https://usuario:senha@host` ou URL de proxy com credencial.
- Decisão: a mesma fábrica formata o `exc_info` dos registros `scrapling*`/`raspador*` e guarda o texto redigido em
  `record.exc_text`, que o `Formatter` reaproveita. Um ponto só, sem editar cada `log.exception`; tipo da exceção e
  pilha continuam. O `%r` de exceção em `on_error` já era coberto pela mensagem. Não há outro `exc_info`,
  `format_exc` ou `.exception(` em `src/`.
- Custo e limite: formata o traceback por registro com exceção (raro). Handler que formata `exc_info` sozinho
  (JSON, Sentry) escapa; a regex não cobre senha com `/`, `?` ou `#` crus. Teste: `tests/test_redact_traceback.py`.

## 2026-12-18: crawl do painel separa robots.txt inalcançável de robots negado

- Contexto: com o robots.txt da URL inicial fora do ar (DNS, conexão recusada, timeout, proxy), o crawl do painel
  terminava "concluído", com 0 páginas, e o engine do upstream contava a falha em `robots_disallowed_count`: o
  usuário lia "o site bloqueou" quando a rede caiu. A biblioteca já distinguia (RSP-R002, auditoria
  `robots_unavailable`); a perda estava só no painel, que lê os contadores do engine.
- Decisão: gancho `Spider.on_robots_unavailable(url, reason)` (noop por padrão, chamado junto da auditoria); o painel
  o usa para registrar RSP-R002 nos eventos, contar `robots_unavailable_count` à parte e descontar de
  `robots_disallowed_count`. Crawl com 0 páginas e algum robots inalcançável termina em `erro` ("falhou"), com a
  dica de rede. Sem código novo; CLI e MCP não mudam.
- Premissa: "0 páginas + robots inalcançável" basta para dizer que a URL inicial não foi buscada por causa da rede.
  Se a URL inicial foi lida e só um link posterior teve robots inalcançável, o crawl segue "concluído" e o evento
  fica na lista.
- Não muda: robots inalcançável continua fechando o site (fail closed); nenhuma página é buscada.

## 2026-12-18: Pesquisa por tema (`raspador tema`, MCP `search_web`, tela do painel)

- Contexto: o raspador só lia URLs dadas. Para "raspar por tema" faltava a etapa de descoberta. Raspar a página de
  resultados de um buscador não serve: o robots.txt do Google nega `/search` e contornar isso é evasão.
- Decisão: descoberta pela Brave Search API (API oficial, chave própria do usuário), leitura pelo caminho de sempre.
  Módulo `busca.py` com `buscar` (consulta) e `ler`/`ler_todos` (cada resultado via `http.get` ou navegador, com
  robots.txt, guarda de endereço interno, limite de tamanho e o sanitizador do MCP). CLI `raspador tema`, ferramenta
  MCP `search_web` (só busca; o modelo lê com `make_request`) e tela "Pesquisar tema" no painel (rota
  `/api/pesquisa` só busca; a leitura volta por `/api/ler`).
- A chamada à API não passa pelo robots.txt: é um contrato com chave, não raspagem. Em troca, host fixo, sem seguir
  redirect, `retries=1` (cada tentativa gasta cota), User-Agent do raspador e o mesmo proxy fixo das leituras.
- Chave só do ambiente (`RASPADOR_SEARCH_KEY`): sem opção de CLI (histórico do shell, `ps`), sem campo no painel,
  sem parâmetro no MCP. O `/api/info` diz só se ela existe. Mensagem de erro da API passa por redação e troca a chave
  por `***` se a API a ecoar.
- Limites contra varredura em massa: até 50 resultados por consulta, até 10 chamadas por consulta (o `offset` da
  API vai de 0 a 9), parada quando `query.more_results_available` é falso (página incompleta só encerra se o campo
  faltar: `count` é máximo, não promessa), teto por domínio (padrão 2 na CLI e no painel), intervalo entre
  leituras (padrão 1 s, mínimo 0,5 s na CLI; 1 s fixo no painel), HTTP 429 da API sem nova tentativa (`RSP-S004`),
  e no MCP uma consulta à API por chamada de `search_web` e um teto de 50 por execução do servidor (validação e chave
  ausente não contam), contra página que induza o modelo a gastar a cota em laço.
- Painel: a leitura dos resultados manda `terceiros: true` ao `/api/ler`, que então aplica a guarda de endereço
  interno mesmo com `--allow-private` (a URL veio do índice, não do usuário). Navegador ocupado (`RSP-I001`)
  interrompe a fila em vez de marcar o resto como falha.
- Códigos novos `RSP-S001` a `RSP-S005` (prefixo S de "search"), descritos em `erros.descrever` como os demais.
- Alternativas descartadas: Google Programmable Search (exige conta Google e um mecanismo de busca configurado),
  Tavily/Exa (voltados a LLM, menos neutros como índice), SerpAPI e afins (raspam o Google por trás: evasão
  terceirizada).
- Limite conhecido: o raspador não sabe o plano do usuário na Brave; os termos sobre armazenar resultados ficam com
  ele (o README avisa). Sem teste contra a API real nesta sessão (não havia chave); o contrato testado é o da
  documentação pública da Brave (`X-Subscription-Token`, `count` até 20, `offset` até 9, `web.results`,
  `query.more_results_available`, `X-RateLimit-Reset`).

## 2026-12-18: Segundo provedor de busca, grátis: MCP da You.com

- Contexto: a Brave Search API pede cartão mesmo no plano grátis; o usuário pediu uma opção sem custo e sem cartão.
  Pesquisa de 18/12/2026 (páginas de preço, termos e robots.txt, com revisão adversarial): Google Custom Search
  fechado para clientes novos, Bing aposentado, Mojeek pede cartão, Serper/SerpApi raspam o Google (evasão
  terceirizada), DuckDuckGo/Startpage/Qwant negam busca automatizada no robots.txt ou têm anti-bot. Sem cartão e
  compatíveis: Exa e Tavily (com cadastro por e-mail) e o MCP gratuito da You.com (sem cadastro nenhum). O usuário
  escolheu a You.com.
- Decisão: provedor `you` em `busca.py`, falando com `https://api.you.com/mcp/free` pelo cliente MCP oficial
  (`mcp.Client` + `streamable_http_client`), ferramenta `you-search`. Cliente `httpx2` com o User-Agent do
  raspador, `trust_env=False`, sem redirect automático e o mesmo proxy fixo das leituras. Uma chamada por pesquisa
  (`count` até 100; com teto por domínio pede 100 para sobrar depois do filtro); `--pais`/`--idioma` viram
  `loc:`/`lang:` na consulta, que a ferramenta mapeia, e o limite de 400 caracteres vale depois disso.
- Escolha do provedor: argumento (`--provedor`), depois `RASPADOR_SEARCH_PROVIDER`; sem nenhum, `brave` se houver
  `RASPADOR_SEARCH_KEY`, senão `you`. Quem já tem a chave não muda de comportamento.
- Erros: recusa por limite ("Rate limited", "Free tier limit exceeded", HTTP 429) vira `RSP-S004` sem nova
  tentativa; o resto, `RSP-S005`, com redação. Exceções do anyio chegam em grupo: a classificação percorre o grupo e
  a cadeia de causas.
- Limite conhecido, medido: a documentação fala em cerca de 100 consultas por dia, mas no teste real de 18/12/2026
  a terceira chamada do dia já voltou "Free tier limit exceeded" (a primeira voltou "Rate limited", a segunda trouxe
  resultados). A cota grátis é pequena, compartilhada de forma não documentada e sem garantia; serve para uso
  ocasional. Para volume, a Brave (ou, num próximo passo, Exa/Tavily, grátis com cadastro por e-mail).
- Revisão adversarial (workflow, 10 achados confirmados), corrigida:
  - O cliente MCP transforma HTTP 429/5xx em erro JSON-RPC genérico: um gancho de resposta do `httpx2` anota o
    status real, e a mensagem do erro JSON-RPC também é conferida contra o padrão de limite. `ReadTimeout` do
    `httpx2` (que não herda de `TimeoutError`) conta como timeout.
  - O provedor depende do extra `[mcp]`: sem ele, `RSP-S001` de uso com a dica de instalação, antes da rede, e o
    painel mostra a pesquisa como indisponível.
  - O proxy passa por `policy.check_proxy`, como nas leituras; socks4/socks4a e SOCKS sem `socksio` são recusados
    com erro de uso em vez de falha de rede.
  - `buscar(..., chave=...)` sem provedor escolhe a Brave; `--provedor` não lê mais a variável pelo Click (que
    diferencia maiúsculas): `escolher_provedor` normaliza a variável igual para CLI, MCP e painel.
  - O painel diz se a You.com veio da variável ou do padrão; os textos não prometem mais "100 por dia".
- Testes: `_chamar_you` falso por padrão (um fixture autouse falha o teste se algo tentar a rede), interpretação
  real com transporte falso, o cliente MCP real sobre `httpx2.MockTransport` (429, 503, 302, timeout) e um teste de
  ponta a ponta de `busca.buscar` contra um servidor MCP local em memória (`httpx2.ASGITransport`), que confere a
  ferramenta, os argumentos e o User-Agent que chegou ao servidor.

## 2026-12-18: Pesquisa por tema sem custo pelo agente (skill)

- Contexto: a Brave pede cartão e a cota grátis da You.com esgotou na terceira chamada do dia. O usuário não quer
  custo nem cadastro.
- Decisão: dentro do Claude Code, a descoberta usa a busca do próprio agente (`WebSearch`), já paga pela assinatura,
  e a leitura usa o `make_request` do raspador. Registrado na skill `raspador` ("Pesquisar um tema sem custo"), sem
  código novo. Validado em 18/12/2026 com "energia solar no Brasil": 2 consultas, 8 fontes escolhidas, 6 lidas e 2
  recusadas pelo robots.txt (S&P Global e EIA, `RSP-R001`).
- Regra explícita: fonte recusada pelo robots.txt não é lida por outra ferramenta do agente (`WebFetch`, navegador,
  cache). Sem essa regra, o agente poderia contornar a política do raspador usando uma ferramenta que não é dele.
- Limite: só vale com agente. A CLI e o painel continuam dependendo de uma API de busca (Brave, You.com, ou Exa e
  Tavily, que são grátis com cadastro, num próximo passo).

## 2026-12-19: Terceiro provedor de busca: Claude Code em modo headless

- Contexto: a CLI e o painel rodam sem agente, então não aproveitam o `WebSearch` do Claude Code. As APIs de busca
  restantes pedem cartão (Brave) ou têm cota grátis pequena demais (You.com). Uma LLM sem busca não serve: inventa
  URLs e só conhece o que viu até a data de corte.
- Decisão: provedor `claude`, que roda `claude -p` só com a ferramenta `WebSearch` e pede saída estruturada
  (`--json-schema`). Vira o padrão sem chave da Brave quando o executável existe.
- Travas:
  - Só entram URLs que aparecem nos resultados crus do `WebSearch` (lidos do `stream-json`), não o que o modelo
    escrever. Sem lista aproveitável, entram os links crus, na ordem da busca.
  - Custo, antes da sessão: `claude auth status --json` precisa dar `loggedIn`, `authMethod` `claude.ai` e
    `apiProvider` `firstParty`. Só esses três campos são lidos; e-mail e organização do status não são guardados.
  - Custo, no ambiente: o processo roda sem nenhuma variável `ANTHROPIC_*` (chave, token, base URL de gateway), sem
    `CLAUDE_CODE_USE_*` (Bedrock, Vertex, Foundry) e sem o helper de chave.
  - Custo, durante a sessão (fail-closed): o `init` precisa trazer `apiKeySource` `none` e `served_by_anthropic`
    verdadeiro; campo ausente também encerra. `rate_limit_event` com `rejected` ou `isUsingOverage` (crédito extra
    pago) encerra com `RSP-S004`. A checagem prévia existe porque a do `init` chega tarde: o Claude Code pode já ter
    mandado a primeira requisição.
  - Isolamento: pasta temporária vazia, `--strict-mcp-config` sem servidores (nem o próprio raspador),
    `--setting-sources ""` (sem hooks, plugins nem permissões do usuário) e `--no-session-persistence`. Os plugins
    embutidos do Claude Code continuam carregados (não há flag para tirá-los sem cair na cobrança por chave); plugin
    que não seja embutido, ferramenta além de `WebSearch` e `StructuredOutput` ou servidor MCP encerram a sessão.
  - Limites: teto de tempo (4 vezes o timeout, entre 120 e 600 s), de saída (8 MB, lida com `readline` limitado) e
    de buscas (3; acima disso a sessão é parada e ficam os links crus já devolvidos). No estouro de tempo, o grupo de
    processos inteiro é encerrado.
  - Escolha automática: Claude Code instalado mas sem login ou fora da assinatura cai na You.com; proxy SOCKS também
    (o Claude Code só recebe proxy http/https). Escolha explícita mostra o erro.
  - Revisão adversarial (workflow com 4 revisores e 4 verificadores) confirmou 15 achados, todos corrigidos: trava de
    cobrança tardia e aberta para campo ausente; `ANTHROPIC_BASE_URL` e `served_by_anthropic` sem checagem; teto
    de buscas só no prompt; plugins não conferidos; URL malformada derrubando a pesquisa; crédito extra ignorado;
    regex de login e de limite largos demais (`oauth`, `authentication`, `overloaded`); linha sem fim na memória;
    timeout sem matar netos; escolha automática sem volta para a You.com e quebrando com proxy SOCKS; textos do
    README, da SKILL e da tabela de erros.
- Modelo padrão `haiku` (escolher e descrever links é extração); `RASPADOR_CLAUDE_MODEL` troca.
- Não usado: `--bare` (pula a leitura do keychain, onde fica o login da assinatura).
- Validado em 19/12/2026 com o Claude Code 2.1.348: uma sessão leva cerca de 15 s e faz 1 busca;
  `apiKeySource` é `none` com a assinatura.
- Limite conhecido: país, idioma e recência são pedidos ao modelo, não filtros da busca, então não são garantidos.


## 2026-12-20: Acervo local em DuckDB

- Pedido: gravar os resultados das pesquisas sem custo e gastando o mínimo de disco local. Elasticsearch foi
  descartado (imagem de mais de 1 GB, RAM reservada, Elastic Cloud pago a partir de cerca de US$ 99/mês fora do
  teste). Neon e Turso no plano grátis tirariam o dado da máquina; a escolha foi DuckDB local.
- `raspador/acervo.py`: um arquivo, tabelas `paginas` (chave = URL), `pesquisas` e `aparicoes`. Upsert com regra
  explícita: leitura ok troca o texto; leitura que falha atualiza status e erro e mantém o último texto bom e a data
  dele; resultado só de busca não toca em texto nem status.
- Disco: o padrão do DuckDB guarda texto longo sem compressão e usa bloco de 256 KB. Medido com 50 páginas de
  ~21 KB: 2,1 MB no padrão; 1,1 MB num SQLite simples; 225 KB com `storage_compatibility_version=v1.2.0` (zstd em
  texto longo) e `default_block_size=16384`. Custo: o arquivo só abre em DuckDB 1.2 ou mais novo, e a biblioteca
  ocupa uns 45 MB no ambiente (extra opcional `[acervo]`, fora da instalação básica). `compactar` reescreve o arquivo
  com `COPY FROM DATABASE`, porque o DuckDB não devolve ao disco o espaço de linhas atualizadas.
- Segurança: conexão com `enable_external_access=false` e sem autoload/autoinstall de extensão; valor só por
  parâmetro; pasta 0700 e arquivo 0600. A exceção é `compactar`, que precisa de `ATTACH`: os dois caminhos são do
  raspador (literal com aspas simples duplicadas), nenhum vem do conteúdo do acervo.
- Painel: a rota `/api/acervo/salvar` recebe só `pesquisa_id`. O servidor guarda as pesquisas (20) e as leituras de
  resultado (500, só as da tela Pesquisar tema, em Markdown e sem seletor) que ele mesmo fez, e grava a partir
  disso. A página não manda conteúdo, então não dá para injetar texto no acervo, e o corpo cabe no limite de 64 KB
  da API.
- Busca: `contains` sobre `strip_accents(lower(...))`, todas as palavras, título que casa primeiro. Sem a extensão
  FTS do DuckDB, que seria baixada da internet na primeira vez e ocuparia mais disco; para o volume de um acervo
  pessoal a varredura basta.
- Concorrência: cada operação abre e fecha a conexão. Revisão adversarial (23 achados) mostrou que isso não
  bastava: threads do painel compartilham a instância do DuckDB no mesmo processo (CHECKPOINT e upsert davam
  TransactionException depois do COMMIT), e `compactar` soltava a trava entre a cópia e o `os.replace`, perdendo
  gravações confirmadas. Agora: `threading.RLock` de módulo para o processo e `flock` em `<acervo>.lock` (exclusivo
  para gravar e compactar, compartilhado para ler), segurado por `compactar` até a troca; novas tentativas por até
  5 s; CHECKPOINT depois do COMMIT não derruba a gravação; ROLLBACK não esconde o erro original. Sem fcntl
  (Windows) fica só a trava do DuckDB.
- Arquivo de outro uso: marca `acervo_meta` (formato, versão). Sem a marca e com tabelas diferentes, recusa antes de
  qualquer DDL ou chmod; o esquema novo nasce numa transação. Todo `duckdb.Error` e `OSError` vira `RSP-F005`.
- Painel: leituras guardadas por (pesquisa, URL) com a hora da leitura, que vira o `lido_em`; o upsert compara
  `lido_em` e `atualizado_em` para não voltar no tempo. Não guarda RSP-I/RSP-U nem leitura truncada abaixo do teto.
- Normalização: termo e texto usam a mesma regra do SQL (minúscula e sem acento, sem expandir ligadura); o texto é
  gravado em NFC, e o trecho mapeia índice por caractere.
- Recuperação: `raspador acervo importar` grava um JSONL do `tema -o`, para não refazer uma busca paga quando a
  gravação falha. Valida tudo antes, grava numa transação só e pula (consulta, coletado_em) já gravado.
- Segunda rodada (verificação independente das correções): a checagem de banco alheio olhava só tabelas em `main`;
  agora usa `duckdb_tables/views/sequences/functions/schemas` e confere as colunas das quatro tabelas. O upsert
  comparava status com `atualizado_em`, que a linha só-busca também avança: ganhou `tentado_em` (formato 2,
  migrado numa transação na primeira gravação). A normalização do Python passou a seguir a do utf8proc (minúscula
  por caractere, remoção de Mn/Mc/Me, recomposição): zero diferenças contra o DuckDB 1.5 de U+0020 a U+2FFFF.
- Permissões: arquivo vazio pré-criado não serve (o DuckDB recusa) e o WAL é apagado e recriado pelo DuckDB, então
  não dá para nascer 0600 sem umask. O umask 077 do processo ficou só no connect que cria o arquivo (uma vez, e no
  `.compactando`), porque ele vale para todas as threads do painel; o WAL leva chmod logo após o COMMIT. A janela
  restante só importa em pasta aberta a outros usuários; a padrão é 0700.
- Terceira rodada: com flock indisponível, `compactar` recusa (gravar segue com a trava do DuckDB, que cobre o
  COMMIT; o compactar tem uma janela fora dela). `_combinar` segue a mesma regra do upsert (texto da leitura ok mais
  nova, status da tentativa mais nova). `importar` agrupa pela chave normalizada e exige `coletado_em`. Painel: só
  guarda falha que com certeza é da página (H, R001, N002, N003); salvar é serializado e idempotente por versão das
  leituras da pesquisa.
- Quarta rodada: falha sem código (corpo binário no `tema`, único caso em busca.py) vira só-busca; leitura ok sem
  texto (página vazia, binário exportado pelo painel) registra a tentativa sem trocar o texto. Antes o upsert apagava
  o texto bom ou trocava o status. Surrogate isolado vira U+FFFD; data que não é
  texto é recusada; empate de instante em `_combinar` dá a vitória à linha posterior, como o `>=` do upsert.
