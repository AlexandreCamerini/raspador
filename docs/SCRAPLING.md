# Guia do Scrapling 0.5.1

O raspador é construído sobre o [Scrapling](https://github.com/D4Vinci/Scrapling), de Karim Shoair (licença BSD
3-Clause). Este guia mostra como usar o Scrapling diretamente: a biblioteca em Python, a linha de comando e o
servidor MCP. Também explica o que muda em relação ao raspador. Todos os nomes, parâmetros e padrões citados aqui
foram conferidos na versão instalada no projeto, a `scrapling[fetchers]==0.5.1`.

> Usar o Scrapling direto é usar a ferramenta sem a camada de conformidade. Ele não consulta o robots.txt por
> padrão, não se identifica como robô e, por padrão, se apresenta como um navegador Chrome. Com isso, a
> responsabilidade pelas regras do site, pelos termos de uso e pela LGPD fica com quem roda o código. Para coletar
> dentro das regras sem ter de lembrar delas a cada uso, prefira o raspador ([GUIA](GUIA.md)).

## Sumário

1. [Onde está instalado](#1-onde-está-instalado)
2. [Requisição HTTP em Python](#2-requisição-http-em-python)
3. [Parser: selecionar e extrair](#3-parser-selecionar-e-extrair)
4. [Sessões e versão assíncrona](#4-sessões-e-versão-assíncrona)
5. [Navegador](#5-navegador)
6. [Spiders](#6-spiders)
7. [Linha de comando](#7-linha-de-comando)
8. [Servidor MCP](#8-servidor-mcp)
9. [Scrapling direto ou raspador](#9-scrapling-direto-ou-raspador)

## 1. Onde está instalado

O Scrapling vem como dependência do raspador. Os exemplos rodam a partir da raiz do repositório:

```bash
.venv/bin/python -c "import scrapling; print(scrapling.__version__)"
```

Os comandos `scrapling` e `scrapling-mcp` ficam em `.venv/bin/`. O navegador só é preciso para a seção 5 e é
instalado uma vez, com `.venv/bin/scrapling install`.

## 2. Requisição HTTP em Python

`Fetcher` faz requisições sem navegador. É rápido e serve para a maioria das páginas que não dependem de
JavaScript.

```python
from scrapling.fetchers import Fetcher

page = Fetcher.get("https://quotes.toscrape.com")
print(page.status)                    # 200
print(page.headers["content-type"])
for quote in page.css(".quote"):
    print(quote.css(".text::text").get(), "|", quote.css(".author::text").get())
```

Os métodos são `get`, `post`, `put` e `delete`. Parâmetros úteis:

| Parâmetro | Padrão | O que faz |
|---|---|---|
| `timeout` | `30` | Tempo máximo em segundos |
| `headers` | nenhum | Headers extras (um `dict`) |
| `params` | nenhum | Parâmetros de query string |
| `retries`, `retry_delay` | `3`, `1` | Novas tentativas em caso de falha |
| `follow_redirects` | `"safe"` | Segue redirecionamentos |
| `verify` | `True` | Confere o certificado TLS |
| `proxy` | nenhum | `http://usuario:senha@host:porta` |
| `impersonate` | `"chrome"` | Navegador cuja assinatura TLS e de headers é imitada |
| `stealthy_headers` | `True` | Gera headers de navegador real |

Os dois últimos são o ponto em que o Scrapling se diferencia de um cliente HTTP comum: por padrão, a requisição
se passa por um Chrome. Se você usar o Scrapling direto e quiser ser identificado, defina o User-Agent você mesmo:

```python
page = Fetcher.get(
    "https://quotes.toscrape.com",
    stealthy_headers=False,
    headers={"User-Agent": "meu-coletor/1.0 (+contato@exemplo.com)"},
)
```

O objeto devolvido é uma `Response`. Ela tem `status`, `reason`, `headers`, `cookies`, `request_headers`, `body`
(os bytes) e `url`, e é também um `Selector` (próxima seção).

## 3. Parser: selecionar e extrair

O parser vale tanto para uma `Response` quanto para HTML que você já tenha em mãos:

```python
from scrapling.parser import Selector

page = Selector(html_texto, url="https://exemplo.com/")
```

| Chamada | Devolve |
|---|---|
| `page.css(".titulo::text").getall()` | Todos os textos que casam |
| `page.css(".titulo::text").get()` | O primeiro texto, ou `None` |
| `page.css("a::attr(href)").getall()` | Os valores de um atributo |
| `page.xpath("//h2/text()").getall()` | O mesmo, com XPath |
| `page.find_by_text("Preço")` | O primeiro elemento com esse texto |
| `page.find_by_regex(r"R\$ ?\d+")` | O primeiro elemento cujo texto casa com a regex |
| `page.find_all("div", class_="item")` | Busca por tag e atributos |
| `elemento.find_similar()` | Elementos com a mesma estrutura que `elemento` (ótimo para listas) |
| `elemento.text`, `elemento.attrib` | Texto e atributos do elemento |
| `elemento.parent`, `elemento.children`, `elemento.siblings` | Navegação na árvore |
| `elemento.generate_css_selector` | O seletor CSS que chega nele |
| `page.urljoin("/x")` | O link relativo transformado em absoluto |
| `elemento.re(r"\d+")`, `elemento.re_first(...)` | Regex no texto |

Exemplo do `find_similar`: selecione um produto e o Scrapling acha os outros do mesmo tipo.

```python
primeiro = page.css(".product")[0]
todos = [primeiro, *primeiro.find_similar()]
```

## 4. Sessões e versão assíncrona

Para várias requisições ao mesmo site, a sessão reaproveita a conexão e os cookies:

```python
from scrapling.fetchers import FetcherSession

with FetcherSession(timeout=20) as s:
    pagina1 = s.get("https://quotes.toscrape.com/page/1/")
    pagina2 = s.get("https://quotes.toscrape.com/page/2/")
```

Os parâmetros da sessão são os mesmos da tabela da seção 2 e valem para todas as requisições dela. Em código
assíncrono, use `AsyncFetcher` (`await AsyncFetcher.get(url)`) ou `FetcherSession` dentro de `async with`.

## 5. Navegador

Na 0.5.1, o único fetcher com navegador é o `StealthyFetcher`, junto com `StealthySession` e
`AsyncStealthySession`. Ele abre um Chromium modificado (patchright), feito para não ser reconhecido como
automação.

```python
from scrapling.fetchers import StealthyFetcher

page = StealthyFetcher.fetch("https://quotes.toscrape.com/js/")
```

Não há na 0.5.1 um fetcher de navegador "comum", sem disfarce: o `DynamicFetcher` de versões anteriores não
existe nesta versão. Há também `RemoteSession`, que conecta a um navegador já em execução por CDP.

Se o site barra o acesso automatizado (CAPTCHA, desafio do Cloudflare, 403 ou 429), essa é a resposta dele.
Insistir com navegador disfarçado é contornar a decisão do dono do site e pode violar os termos de uso e a
legislação. Para páginas em JavaScript dentro das regras, use o modo navegador do raspador: ele usa o Playwright,
consulta o robots.txt e se identifica.

## 6. Spiders

As spiders percorrem um site inteiro, com fila, limite de taxa e checkpoint para retomar depois.

```python
from scrapling.spiders import Spider

class Citacoes(Spider):
    name = "citacoes"
    start_urls = ["https://quotes.toscrape.com/"]
    robots_txt_obey = True   # o padrão do Scrapling é False

    async def parse(self, response):
        for q in response.css(".quote"):
            yield {"texto": q.css(".text::text").get(), "autor": q.css(".author::text").get()}
        proxima = response.css("li.next a::attr(href)").get()
        if proxima:
            yield response.follow(proxima)

resultado = Citacoes(crawldir="./crawl-citacoes").start()
```

- `crawldir` liga o checkpoint. Interrompido com Ctrl-C, o crawl recomeça de onde parou na próxima execução.
- Também há spiders prontas: `CrawlSpider` (com `CrawlRule` e `LinkExtractor`), `SitemapSpider`,
  `XMLFeedSpider`, `CSVFeedSpider`, `SiteToMarkdownSpider` e `ShopifySpider`.
- Ganchos: `on_start`, `on_close`, `on_error`, `on_scraped_item` e `is_blocked`.

O `robots_txt_obey` vem desligado. Ligue sempre: no raspador, essa consulta é obrigatória e não dá para
desligar.

## 7. Linha de comando

```bash
.venv/bin/scrapling extract get "https://quotes.toscrape.com" saida.md
```

A extensão do arquivo define o formato: `.html` grava o HTML, `.md` converte para Markdown e `.txt` grava só o
texto.

| Opção de `extract get` | O que faz |
|---|---|
| `-s, --css-selector` | Grava só o que casar com o seletor |
| `-H "Chave: Valor"` | Header extra (pode repetir) |
| `-p chave=valor` | Parâmetro de query (pode repetir) |
| `--cookies "a=1; b=2"` | Cookies |
| `--timeout 30` | Tempo máximo em segundos |
| `--ai-targeted` | Só o conteúdo principal, sem elementos ocultos (para mandar a um LLM) |
| `--no-stealthy-headers` | Não gera headers de navegador; combine com `-H "User-Agent: ..."` |

Outros subcomandos de `extract`: `post`, `put` e `delete` (os outros métodos HTTP) e `fetch`, que usa o
`StealthyFetcher`.

Console interativo para testar seletores:

```bash
.venv/bin/scrapling shell
```

## 8. Servidor MCP

`scrapling mcp` expõe o Scrapling como ferramentas para agentes de IA. Pelo padrão ele roda por stdio; com
`--http`, escuta em `127.0.0.1:8000`. As ferramentas dele incluem as de navegador furtivo. Não configure o
`scrapling mcp` no lugar do `raspador mcp`: o do raspador tem as mesmas leituras com robots.txt, identificação e
proteção de rede. Nunca use `--host 0.0.0.0` sem `--auth-token`, porque isso deixa a máquina aberta para a rede.

## 9. Scrapling direto ou raspador

| Ponto | Scrapling direto | raspador |
|---|---|---|
| robots.txt | Não consulta por padrão (`robots_txt_obey = False`) | Sempre consulta, sem opção de desligar |
| Identificação | Se passa por Chrome (`impersonate`, `stealthy_headers`) | User-Agent próprio, identificado |
| Navegador | Só furtivo (`StealthyFetcher`) | Playwright comum, sem disfarce |
| Bloqueio (403, 429, CAPTCHA) | Tem ferramentas para contornar | Para e devolve o código do erro |
| Rede interna (SSRF) | Sem proteção | Bloqueia IPs privados, de loopback e de metadados de nuvem |
| Parser, spiders, checkpoint | Sim | Os mesmos, herdados |
| Interface | CLI, shell e MCP | CLI, shell, MCP e painel (`raspador ui`) |

Na prática:
- Para ler um site, extrair dados ou fazer crawl, use o raspador.
- Use o Scrapling direto quando precisar de algo que o raspador não expõe, como o parser solto sobre um HTML que
  você já tem, ou ao estudar a biblioteca.
- Ao usar o Scrapling direto contra um site de terceiros, ligue o `robots_txt_obey`, desligue os
  `stealthy_headers` e se identifique no User-Agent.
