# Imagem do raspador com o Chromium do Playwright (sem patch de stealth) e o extra mcp.
#   docker run --rm ghcr.io/alexandrecamerini/raspador ler https://quotes.toscrape.com/
#   docker run --rm -i ghcr.io/alexandrecamerini/raspador mcp --contact mailto:voce@exemplo.com
# Não roda `scrapling install` (ferramentas de impressão digital do modo stealth): só `playwright install chromium`.
# Imagens base fixadas por tag e digest; o Dependabot (ecossistema docker) atualiza os dois.
FROM ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af AS uv

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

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
