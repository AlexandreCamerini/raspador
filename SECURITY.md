# Segurança do raspador

O raspador é construído pela equipe [semente.dev](https://semente.dev), by Alexandre Camerini. Este documento diz o
que a ferramenta protege, o que ela não protege e como relatar um problema.

Nenhum software é livre de risco, e este documento não afirma isso. Ele lista o que foi verificado, o que foi
corrigido e o que continua em aberto, com base na auditoria de 2026-11-28 sobre a versão 0.1.1 e nas correções publicadas na 0.1.2.

## Como relatar uma vulnerabilidade

Use o relato privado do GitHub: aba **Security** do repositório → **Report a vulnerability**
(<https://github.com/AlexandreCamerini/raspador/security/advisories/new>). Não abra issue pública com detalhes de
uma falha ainda não corrigida.

Inclua a versão (`raspador --version`), o comando ou trecho de código e o que aconteceu. Correções saem numa versão
nova no PyPI e são registradas aqui e no [DECISIONS.md](DECISIONS.md).

| Versão | Recebe correção de segurança |
|---|---|
| 0.1.x (mais recente) | sim |
| anteriores | não |

## Modelo de ameaça

O raspador evita acidente e configuração errada, não sabotagem. Quem importa `scrapling` direto passa por cima de
toda a camada de política. Os riscos considerados são:

- **Para quem usa:** vazamento de credenciais, acesso não intencional à rede interna, conteúdo malicioso de um site
  manipulando o Claude (prompt injection via MCP), arquivos gravados com permissão larga demais.
- **Para quem publica:** pacote adulterado na cadeia de build e publicação, e segredos no repositório.
- **Para o site raspado:** carga excessiva e coleta contra a vontade do dono.

## O que está protegido (verificado)

Cada item foi conferido no código e, quando possível, por teste automatizado.

- **Sem segredos no repositório.** O histórico inteiro foi varrido atrás de tokens do PyPI e do GitHub, chaves da
  AWS, chaves privadas e senhas, e nada real foi encontrado. A publicação usa Trusted Publishing (OIDC): não existe
  token de PyPI guardado no GitHub.
- **CI e publicação.**
  - Todos os workflows rodam com `permissions: contents: read` e não usam `pull_request_target`.
  - Nenhuma expressão do evento é interpolada em `run:`.
  - `id-token: write` só existe nos jobs de publicação, que ficam atrás dos environments `testpypi` e `pypi`.
  - Um PR de fork não publica nem lê segredos.
  - As actions estão fixadas por SHA, atualizadas toda semana pelo Dependabot (`.github/dependabot.yml`), e o
    `twine` e o backend de build (`hatchling`) estão fixados por versão exata.
- **robots.txt obrigatório.** Não há opção para desligá-lo (`RSP-P004`). Um robots.txt ilegível fecha o site por
  5 minutos em vez de liberar tudo.
- **Sem evasão.** Opções de disfarce (impersonate, stealth, solver, impressão digital, headers de navegador falsos)
  dão `RSP-P002` ou `RSP-P003`. O User-Agent é sempre `raspador/<versão>`.
- **Credenciais de proxy mascaradas** em erros, logs do `scrapling` e do `raspador`, auditoria, estatísticas e
  metadados do checkpoint. Na CLI, use `RASPADOR_PROXY` em vez de `--proxy` para a senha não aparecer no `ps`.
  O traceback de `log.exception` também passa por `redact` (pilha e tipo ficam). Limite: handler próprio que formata
  `exc_info` sem o `Formatter` do `logging` (JSON, Sentry) não é coberto; e o regex não pega senha com `/`, `?` ou
  `#` crus (ali só `mask_proxy` vale, e traceback é texto livre).
- **`Authorization` e cookies retirados** quando um redirect leva para outro host.
- **Saída controlada.** Variáveis `HTTPS_PROXY` e `NO_PROXY` do ambiente não desviam o tráfego. Só `http` e `https`
  são aceitos, inclusive em redirects: `file://` e `ftp://` dão `RSP-U001`.
- **Rede interna.**
  - No MCP e no navegador, `localhost`, rede privada e metadados de nuvem (169.254.169.254) são recusados.
  - Formas disfarçadas de IP (decimal, hexadecimal, IPv4 mapeado em IPv6, NAT64, CGNAT) também são recusadas.
  - Em redirects, vale o mesmo para qualquer uso.
- **Navegador.** Service workers são bloqueados. Requisições internas da página, popups, WebSockets e cada salto
  de redirect passam pela mesma guarda, aplicada no proxy de saída local antes de a conexão abrir. Scripts
  injetados, flags extras do Chromium e User-Agent customizado são recusados.
- **Painel local (`raspador ui`).**
  - Escuta só em `127.0.0.1`.
  - Cada request passa por portões, nesta ordem:
    - `Host` igual ao do painel, contra DNS rebinding;
    - `Origin` do próprio painel, quando presente;
    - token aleatório por execução no header `X-Raspador-Token`, comparado em tempo constante e nunca em cookie;
    - `Content-Type: application/json`, contra CSRF de formulário;
    - corpo de até 64 KiB.
  - Não envia header CORS. A CSP é `default-src 'none'` com `script-src`, `style-src` e `connect-src` em `'self'`
    e `img-src 'self' blob:` (a captura vira blob na página): sem script inline, sem `eval`, nada de outro host. O
    JS só usa `textContent` e `createElement`.
  - A API reaproveita `check_url`, `check_public_url` (salvo `--allow-private`), robots.txt e o sanitizador do
    MCP. Só GET por padrão: POST e PUT (`/api/enviar`) só existem com `raspador ui --allow-write`; sem a flag a
    rota responde 403 `RSP-I003` sem tocar a rede. A página não tem controle que ligue a flag nem campo de
    User-Agent, proxy, header, cookie ou robots: campo fora da lista branca de cada rota dá HTTP 400.
  - Screenshot (`/api/captura`): mesmos portões e guardas do navegador, JPEG com teto de 8000 px de altura e 2 MB
    (`RSP-I008`). O único script rodado na página é fixo do raspador (altura do documento).
  - Proxy (`raspador ui --proxy`): um só, fixo na execução, validado ao abrir (esquema http, https, socks5 ou
    socks5h, com host e porta). Vale para leitura, screenshot e crawl, e o robots.txt sai pelo mesmo proxy. Campo
    `proxy` no corpo das rotas de leitura, envio, captura e crawl dá HTTP 400 (as demais ignoram o corpo). Um
    crawl de `--crawl-dir` só é retomado pela mesma saída com que começou: o `job.json` guarda um hash de esquema,
    usuário, host e porta (sem a senha), e retomar sob outro `--proxy`, ou sem proxy, dá `RSP-I005`. Proxy
    `http://` fora desta máquina recebe a credencial em texto claro (Basic): prefira `https://` ou socks5h por um
    túnel seu; `/api/info` e a página só veem a URL com a credencial trocada
    por `***`. Esconde o IP de quem usa, não a identidade do raspador: User-Agent, robots.txt e parada em bloqueio
    não mudam. As guardas de rede ainda resolvem cada host nesta máquina antes de conectar, então o seu
    resolvedor de DNS continua vendo os domínios, mesmo com socks5h. Com socks5h ou proxy http(s), quem resolve
    para conectar é o proxy, e o DNS rebinding entre a checagem e a conexão volta a ser possível do lado dele
    (mesmo limite já registrado para `proxy=` na biblioteca). O painel fixa a URL do proxy, não o IP de saída:
    um proxy que troca de IP sozinho (Tor, pool residencial rotativo) fica fora do que o painel garante.
  - Crawl (`/api/crawl/*`): a página nunca manda código, módulo nem caminho. O spider é genérico, montado com
    lista branca de campos e checado pela mesma política de um spider do usuário (sem `policy_override`: o ritmo
    mínimo vale sempre), com robots.txt obrigatório e domínio travado no host da URL inicial. URL com
    `usuário:senha@` é recusada (iria para disco e API). Cada link passa por `check_public_url` antes de entrar
    na fila. O checkpoint (pickle) fica em `<base>/<id>`: id de 12 hexadecimais gerado pelo servidor, diretório
    0700 por `secure_crawldir`, `job.json` e `items.jsonl` 0600 sem seguir link simbólico, base temporária da
    execução (apagada no Ctrl-C) ou o `--crawl-dir` de quem inicia o painel. Ao reabrir um `--crawl-dir`, só
    entram diretórios com id do painel, `job.json` com o mesmo id e config revalidada. Retomar confere a URL
    inicial de novo, e um job criado com `--allow-private` não retoma num painel sem a flag (o checkpoint guarda
    requests checados sob a liberação). Cancelar apaga o checkpoint. Um job por vez, até 500 páginas, 5000 itens
    e 20 MB de itens; a API devolve no máximo ~1 MB de itens por resposta.
  - Histórico (`/api/historico`): só na memória do processo, até 200 entradas, URL sem `usuário:senha@` e sem
    corpo de POST/PUT.
  - A checagem de política monta a classe só com uma lista branca de atributos, sem `eval`.
  - A página lembra só origem e caminho da última URL no `localStorage`; credencial, query e fragmento não ficam
    gravados. O `Host` sem porta só é aceito quando o painel roda na porta 80.
- **Mensagem de erro sem credencial.** CLI, MCP e painel traduzem erro pelo mesmo módulo (`raspador.erros`), que
  passa mensagem e detalhe por `redact`. Até 2026-12-05 só a CLI redigia: MCP e painel devolviam `usuário:senha@` da
  URL em erro de robots, redirect e HTTP.
- **MCP em HTTP (`raspador mcp --transport http`).**
  - Token bearer obrigatório em toda requisição, comparado em tempo constante; sem ele, 401 antes do MCP. Vem de
    `RASPADOR_MCP_TOKEN` (mínimo de 32 caracteres variados), nunca de argumento da linha de comando, que aparece no
    `ps`. Token gerado na hora só no loopback e com stderr num terminal; com stderr em log (contêiner, CI) ou fora
    do loopback, a variável é obrigatória. Só requisições HTTP e o lifespan passam pelo portão; websocket não
    chega ao app.
  - Escuta em `127.0.0.1` por padrão, com o `Host` conferido contra DNS rebinding. Outro endereço só com
    `--allowed-host` explícito. Sem header CORS.
- **`view()` do shell.** O HTML da página vai para um arquivo temporário 0600 com CSP `default-src 'none'` e
  `x-dns-prefetch-control: off`. Antes, saem `meta http-equiv` (um refresh navegaria para fora da CSP), `base` e
  `link` de prefetch/preconnect: o navegador do sistema abre sem rodar script da página nem buscar nada na rede.
- **Sem execução de código arbitrário** no raspador: não há `eval`, `exec`, `pickle` próprio nem `shell=True`. O
  único `subprocess` é o `raspador install`, com lista de argumentos.
- **Ações no navegador pelo MCP (`browser_actions`).** Alvo só por ref do snapshot ou CSS validado, sem XPath,
  JavaScript nem upload. Sem `--allow-write`, método de escrita e WebSocket ficam bloqueados durante as ações, na
  página e nos popups. Cada navegação de documento (frame principal, popup, iframe) passa pelo robots.txt antes
  de sair (`RSP-R001`). Texto só entra pelo `textbox`, que confere o campo que de fato recebe o texto, e campo de
  senha, código ou cartão é recusado (`RSP-M011`); `press_key` só aceita teclas nomeadas, sem caractere. Testado
  com Chromium real.
- **Estado do navegador pelo MCP.** O modelo escolhe só um nome `[a-z0-9_-]`, nunca um caminho. O arquivo fica em
  `$RASPADOR_HOME/mcp-state` (0700), nasce 0600 sem janela, link simbólico não é seguido e, ao ler, dono e permissão
  são conferidos (`RSP-M012`). A saída traz só contagens e domínios.
- **Diretórios e arquivos.** O `crawldir` novo nasce com permissão 0700 e tem lock exclusivo. Um `crawldir` de outro
  usuário ou com escrita para terceiros é recusado (`RSP-F001`).

## Corrigido na 0.1.2

| Item | Antes | Agora |
|---|---|---|
| Escrita via MCP | O modelo podia pedir POST, PUT e DELETE com corpo, induzido por uma página lida antes | Só GET por padrão; escrita exige `raspador mcp --allow-write` (`RSP-M006`) |
| Conteúdo oculto no MCP | Passavam `hidden`, `input type=hidden`, `<meta>`, tags Unicode (ASCII smuggling) e controles bidi | Removidos em Markdown, HTML e texto |
| Limites no MCP | O modelo podia pedir `max_chars=0` (sem corte), `timeout` sem teto e abrir sessões HTTP sem limite | `max_chars` de 1 a 500 mil, `timeout` de 1 a 120 s, até 10 sessões HTTP (`RSP-M004`) |
| `crawldir` legível por outros | Um diretório existente com 0755 era aceito, e o checkpoint guarda headers e cookies do site | Recusado com `RSP-F001` e a instrução `chmod 700` |
| `audit.jsonl` | Criado com 0644 | Criado com 0600 |
| `--report json` | A URL saía com usuário e senha, se houvesse | Mascarada |
| Cadeia de publicação | Actions por tag mutável, `twine` e `hatchling` sem versão exata | Fixados por SHA e por versão |

## Corrigido depois da 0.1.2

| Item | Antes | Agora |
|---|---|---|
| Redirect dentro do navegador não passava pela guarda | O `page.route` do Playwright só vê a primeira URL de um redirect: o driver continua os saltos 3xx sozinho. Uma navegação para `https://atacante/` com 302 para `http://169.254.169.254/` fazia o GET interno antes da recusa da URL final (`RSP-N002` cego), e um `fetch` da página com redirect para `http://10.0.0.5/` não tinha checagem nenhuma | O contexto do navegador sai por um proxy de saída local (`raspador.egress`), com credencial aleatória por sessão, que aplica a guarda a cada conexão antes de abri-la, inclusive aos saltos de redirect, popups e WebSockets. Testes com Chromium real (síncrono e assíncrono) travam que o destino interno não recebe nenhuma requisição |
| DNS rebinding no navegador | A guarda resolvia o nome e o Chromium resolvia de novo ao conectar | O proxy resolve uma vez, checa e conecta a esse IP. O host alvo é resolvido uma vez por fetch, e no MCP ele precisa ser público nesse mesmo resultado. Não vale com `proxy=` http(s) ou socks5h do usuário, que resolve do lado dele |
| WebRTC | STUN e ICE por UDP saíam direto, fora de qualquer guarda | O Chromium só usa WebRTC via proxy (`disable_non_proxied_udp`) |
| Popups depois do fetch | Um popup aberto pela página continuava vivo e herdava a isenção de rede do alvo seguinte | Fecha junto com a página do fetch |
| Chromium em outra máquina (`cdp_url`) | Aceito em rede privada | Só no loopback (`RSP-B003`): o proxy de saída em 127.0.0.1 não seria alcançável de lá |

## Riscos que continuam (na 0.1.2)

### Médios

- **DNS rebinding no HTTP.** A guarda de rede interna consulta o DNS uma vez e o curl consulta de novo ao conectar.
  Um domínio que muda de IP público para interno entre as duas consultas passa. Afeta principalmente o
  `make_request` do MCP, onde a URL pode ser sugerida por uma página. No navegador isso foi fechado (veja abaixo),
  salvo com `proxy=` http(s) ou socks5h, em que quem resolve o destino é o proxy do usuário.
- **Prompt injection não é eliminada.** A limpeza remove o conteúdo oculto conhecido, mas texto escondido por CSS
  externo, fora da tela ou na cor do fundo passa, e instrução em texto visível também. A ferramenta
  `browser_network_request` devolve conteúdo cru de propósito. Revise o que o Claude propõe depois de ler um site
  desconhecido e mantenha a confirmação de ferramentas ligada no cliente MCP. O `browser_screenshot` devolve a
  imagem sem sanitização: texto visível nela chega ao modelo do mesmo jeito.
- **Limites de tamanho conferidos depois do download.** O teto de 20 MiB é checado com a resposta já em memória, e
  o robots.txt não tem teto próprio. Um servidor hostil (ou uma bomba de compressão) pode fazer o processo usar
  muita memória antes da recusa. No navegador, um anexo com `Content-Length` acima do teto é recusado antes de ser
  esperado, e sem o header o tamanho é conferido no arquivo antes de ir para a memória. Mas o Chromium grava o
  arquivo inteiro na pasta temporária antes da conferência, e na sessão síncrona a espera pelo download não tem
  prazo: um servidor hostil pode ocupar disco ou segurar o fetch.
- **Checkpoint em pickle.** O `crawldir` guarda as requisições pendentes, com headers e cookies, no formato pickle
  do Scrapling, que executa código ao ser carregado. Nunca reutilize um `crawldir` recebido de outra pessoa e não o
  commite.
- **Dependências do Scrapling.** O `scrapling[fetchers]` instala o patchright e os comandos `scrapling` e
  `scrapling-mcp`, que têm stealth. O raspador importa o patchright só por tipos e nunca navega com ele. Não
  configure o `scrapling-mcp` no lugar do `raspador mcp`. Quem instala por `pip` recebe as dependências
  transitivas sem o `uv.lock`; instale num ambiente isolado (`uv tool install` ou `pipx`).

### Baixos

- **`-o` sobrescreve** o arquivo de saída sem perguntar e segue links simbólicos. O caminho é sempre escolhido por
  você.
- **Sem ritmo fora do Spider.** Intervalo mínimo, uma requisição por vez e parada após bloqueios só existem no
  Spider. Um laço em Python ou muitos pedidos via MCP batem no site na velocidade pedida.
- **Retry-After segura o spider.** Um servidor hostil pode mandar `Retry-After` logo abaixo de `max_retry_after`
  (padrão 300 s) a cada resposta e fazer o spider esperar esse tempo em cada tentativa. A espera ocupa um dos
  `concurrent_requests`, então muitos domínios fazendo isso travam o crawl, e uma pausa só termina depois do prazo.
  Acima do teto, o domínio para. Baixe `max_retry_after` se isso importar.
- **`save_state` do navegador (biblioteca)** grava cookies e localStorage e só depois ajusta a permissão para 0600.
  Há uma janela curta com a permissão padrão. O `browser_save_state` do MCP não tem essa janela: cria o temporário
  com 0600 e `O_EXCL` e troca por rename.
- **`browser_actions` e escrita por GET.** O bloqueio de escrita olha o método HTTP. Formulário com `method=get`,
  link que apaga ou confirma algo, e dado digitado que vai na query string passam. O robots.txt e a guarda de rede
  valem, mas não distinguem leitura de efeito colateral.
- **`browser_actions` e campos secretos.** A recusa olha `type=password` e o `autocomplete` do campo. Campo de senha
  sem esses atributos (texto comum mascarado por script) não é reconhecido.
- **`browser_actions` e concorrência.** O escopo de guarda vale para a sessão inteira. Duas chamadas em paralelo na
  mesma sessão dividem o bloqueio de escrita e o `RSP-R001`, e um `browser_fetch` em paralelo também fica com a
  escrita bloqueada. Não vaza nada; só pode recusar além do necessário.
- **Não verificado em `browser_actions`:** WebSocket aberto de dentro de um Worker e `sendBeacon` disparado em
  `pagehide` enquanto a página fecha. Os dois podem sair sem passar pelo escopo.
- **Estado carregado no MCP** faz o navegador agir como o usuário nos sites daquele estado, inclusive em
  `browser_actions`. O modelo não lê os valores, mas age com eles.
- **Mensagens de erro mantêm a query string** da URL. Usuário e senha na URL são mascarados; um token passado como
  `?access_token=` não é.
- **Download do Chromium** (`raspador install`) vem dos servidores do Playwright e o host pode ser trocado por
  variável de ambiente (`PLAYWRIGHT_DOWNLOAD_HOST`). Não confirmamos se o Playwright verifica hash do download.
- **Duas buscas em paralelo na mesma sessão de navegador** (Spider async): enquanto as duas estão em curso, a página
  de uma pode abrir conexão com o host-alvo da outra, que está isento da checagem de rede interna, nos IPs fixados
  dele. A leitura é cega se o outro host não liberar CORS. Os IPs fixados de um alvo nunca vão para outro host.
- **Spider com navegador segue link para nome interno.** Fora do MCP e do painel, o host-alvo é escolha de quem
  chama e fica isento. Num Spider, porém, o alvo pode vir de um link de terceiro que resolve para a rede interna. É
  o mesmo comportamento do Spider HTTP.
- **DNS que não responde** prende uma thread do proxy de saída. A conexão é recusada em 30 s (falha fechada), mas
  muitas consultas penduradas esgotam o executor e travam a navegação da sessão.
- **Tráfego do Chromium fora da página** (busca de AIA/OCSP do verificador de certificado, atualizações) pode não
  passar pelo proxy por contexto. Não confirmado; o destino nesse caso vem do certificado do site, não do
  JavaScript.
- **Navegador via `cdp_url` local** só tem a restrição de WebRTC se o Chromium tiver sido aberto com
  `--force-webrtc-ip-handling-policy=disable_non_proxied_udp`.
- **robots.txt nos saltos de redirect do navegador.** Em HTTPS, o proxy de saída só vê `host:porta`, então o
  robots.txt de um salto intermediário não é consultado; a rede interna é barrada em todo salto, e a URL final
  passa pelo robots.
- **MCP em HTTP sem TLS e com sessões compartilhadas.** O servidor fala HTTP puro: fora do loopback, o token
  trafega em claro sem um proxy reverso com HTTPS na frente. Quem tem o token vê, usa e fecha todas as sessões
  abertas no servidor; não há separação entre clientes.
- **Arquivos do `view()`** ficam no diretório temporário do sistema depois que o shell fecha, com o HTML raspado.
- **Imagem Docker** roda como usuário sem root (uid 10001), com o Chromium do Playwright sem sandbox do próprio
  Chromium (padrão do Playwright em contêiner); o isolamento é o do contêiner.
- **robots.txt com 4xx** que não seja 401/403, inclusive 429, é tratado como ausente (tudo permitido), como no
  Scrapy.
- **Token do painel no terminal e no histórico.** O `raspador ui` imprime o endereço com o token no terminal, e o
  navegador guarda a URL de abertura no histórico até a página tirá-lo da barra. O token vale só enquanto o processo
  roda; quem lê o terminal ou o histórico durante a execução usa o painel como você. Encerre com Ctrl-C ao terminar.
- **Painel sem ritmo.** Cada clique em "Ler" ou "Capturar" é uma requisição, como na CLI; o intervalo mínimo só
  existe no Spider (e no crawl do painel, que usa o Spider).
- **Painel e DNS rebinding no caminho HTTP.** No `/api/ler` sem navegador, no `/api/enviar` e no crawl, a URL é
  checada contra rede interna e a conexão HTTP resolve o nome de novo. Um DNS hostil com TTL zero, que responde IP
  público na checagem e interno na conexão, ainda alcança um endereço interno (no `/api/enviar`, com POST ou PUT).
  É o mesmo limite de `http.get` com `check_public_url` no MCP; o navegador não tem esse limite (IP fixado no proxy
  de saída). A correção é fixar o IP checado na conexão curl (ou passar o HTTP pelo proxy de saída), na biblioteca
  inteira: fica para um lote próprio. Achado da revisão do painel v2, confiança 7.
- **Itens e checkpoint do crawl em disco.** Com `--crawl-dir`, `items.jsonl`, `job.json` e o checkpoint ficam nele
  depois que o painel fecha (0700). Sem a flag, ficam no diretório temporário do sistema até a limpeza dele.
- **`policy_override`** no Spider remove os limites de intervalo e concorrência, e só fica registrado se houver
  `audit_path` ou `crawldir`.

## O que continua sendo responsabilidade de quem usa

A ferramenta cuida do comportamento técnico. A decisão sobre o uso é sua.

- **Termos de uso** do site podem proibir coleta automatizada mesmo quando o robots.txt permite. O robots.txt não é
  autorização legal.
- **Dados pessoais (LGPD, GDPR).** O raspador não filtra dado pessoal. Coletar e guardar nomes, e-mails ou perfis,
  mesmo públicos, exige finalidade e base legal.
- **Direitos autorais.** Ler uma página não dá direito de republicar o conteúdo.
- **Contato.** O User-Agent só leva o seu contato se você passar `--contact`. Passe: o dono do site consegue falar
  com você antes de bloquear.
- **Rede interna.** `--allow-private` desliga a guarda de rede interna do MCP e do navegador. Use só com intranets
  suas.

## O que não foi verificado

- Os testes que precisam de Chromium ou de porta local não rodaram no ambiente da auditoria; as guardas do navegador
  foram conferidas só no código. No CI do GitHub eles rodam.
- Vulnerabilidades conhecidas nas dependências (pip-audit / OSV): não verificado manualmente. Os alertas do
  Dependabot estão ligados desde 2026-11-28 e passam a avisar sobre dependências com falha conhecida.
- Configurações do GitHub: proteção dos environments `pypi` e `testpypi`, proteção de branch e de tag. O relato
  privado de vulnerabilidades está ligado desde 2026-11-28.
- Se o pacote publicado no PyPI é idêntico ao build da tag `v0.1.1`.
