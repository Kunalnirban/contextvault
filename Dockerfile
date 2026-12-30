FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir ".[crypto]" && useradd -m app
USER app
ENV CTXVAULT_HOME=/data
VOLUME /data
EXPOSE 8765
HEALTHCHECK CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8765/health')"
# CTXVAULT_TOKEN must be set; put TLS in front (Caddy, nginx, Cloudflare Tunnel)
CMD ["ctxvault", "serve-http", "--host", "0.0.0.0", "--port", "8765"]
