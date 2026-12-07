# Procura in a container: the demo UI by default, or any command (CLI, MCP server, tests).
#   docker build -t procura .
#   docker run --rm -p 127.0.0.1:8765:8765 procura                      # UI with the recorded demo, no key needed
#   docker run --rm -p 127.0.0.1:8765:8765 -e ANTHROPIC_API_KEY -e PROCURA_ACCESS_CODE procura   # live runs
#   docker run --rm -i procura procura-mcp                               # MCP server on stdio
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOST=0.0.0.0 \
    PORT=8765 \
    PROCURA_LOG_DIR=/app/runs

WORKDIR /app
RUN useradd --create-home --uid 10001 procura

# dependencies first, so a code change does not reinstall them
COPY pyproject.toml README.md ./
COPY procura ./procura
RUN pip install --no-cache-dir -e .

COPY . .
RUN mkdir -p runs uploads && chown -R procura:procura runs uploads
USER procura

EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ['PORT'] + '/', timeout=4)"
CMD ["python", "-m", "procura.ui"]
