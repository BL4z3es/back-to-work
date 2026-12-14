FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY plugin ./plugin
COPY .claude-plugin ./.claude-plugin
RUN pip install --no-cache-dir . && rm -rf /app/* /app/.claude-plugin \
 && useradd --system --uid 10001 btw && mkdir /data && chown btw /data

USER btw
ENV BTW_DATA=/data BTW_HOST=0.0.0.0 BTW_PORT=8787 PYTHONUNBUFFERED=1
EXPOSE 8787
VOLUME /data
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8787/v1/health',timeout=3)"
CMD ["back-to-work", "serve"]
