"""Limites de screenshot compartilhados pelo MCP (`browser_screenshot`) e pelo painel (`/api/captura`).

JPEG (menor que PNG para foto de página), altura e bytes com teto que quem pede não muda.
"""

MAX_SCREENSHOT_HEIGHT = 8_000
MAX_SCREENSHOT_BYTES = 2_000_000
JPEG_QUALITY = 70
