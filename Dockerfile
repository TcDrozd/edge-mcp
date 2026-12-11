FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    EDGE_MCP_HOST=0.0.0.0 \
    EDGE_MCP_PORT=8000 \
    EDGE_MCP_TOOLS_FILE=/config/tools.yaml \
    EDGE_MCP_AUDIT_DB=/data/audit.db \
    FASTMCP_CHECK_FOR_UPDATES=off

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install . \
    && useradd --system --uid 10001 --home-dir /nonexistent --shell /usr/sbin/nologin edgemcp \
    && mkdir -p /data /config \
    && chown edgemcp /data

USER edgemcp
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"

CMD ["edge-mcp"]
