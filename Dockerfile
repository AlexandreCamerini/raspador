# Imagem do raspador com o Chromium do Playwright (sem patch de stealth) e o extra mcp.
#   docker run --rm ghcr.io/alexandrecamerini/raspador ler https://quotes.toscrape.com/
#   docker run --rm -i ghcr.io/alexandrecamerini/raspador mcp --contact mailto:voce@exemplo.com
# Não roda `scrapling install` (ferramentas de impressão digital do modo stealth): só `playwright install chromium`.
# Imagens base fixadas por tag e digest; o Dependabot (ecossistema docker) atualiza os dois.
FROM ghcr.io/astral-sh/uv:0.13.1@sha256:4a1f3666816dafadd20ceb71eac9a7d56d7ef30279f7d64048519ab901ada336 AS uv

FROM python:3.15-slim-bookworm@sha256:498829c717b1e59fc42f0e7865eafe4e04ca0f70a3769d4ae70ba218df54507c

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/raspador \
    PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright \
    PATH=/opt/raspador/bin:$PATH \
    PYTHONUNBUFFERED=1

WORKDIR /src
COPY pyproject.toml uv.lock README.md LICENSE NOTICE ./
COPY src ./src

# Dependências do lock exato; o pacote entra não-editável, então o código-fonte sai da imagem depois.
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    uv sync --locked --no-dev --extra mcp --no-editable \
    && playwright install --with-deps chromium \
    && rm -r /src /root/.cache \
    && useradd --create-home --uid 10001 raspador

USER raspador
WORKDIR /home/raspador
ENV RASPADOR_HOME=/home/raspador/.raspador

ENTRYPOINT ["raspador"]
CMD ["--help"]
