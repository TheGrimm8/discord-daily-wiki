FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    WEB_PORT=8080

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY *.py ./
COPY static ./static

# Feeds, progress and the web panel password live here - map it to appdata on Unraid
VOLUME /data
EXPOSE 8080

HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"WEB_PORT\",\"8080\")}/healthz', timeout=4)"

# Version details shown in the web panel (set by the GitHub build)
ARG APP_UPDATED=""
ARG APP_COMMIT=""
ENV APP_UPDATED=$APP_UPDATED \
    APP_COMMIT=$APP_COMMIT

CMD ["python", "bot.py"]
