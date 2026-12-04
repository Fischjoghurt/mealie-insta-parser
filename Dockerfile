FROM python:3.12-alpine

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    XDG_CACHE_HOME=/cache

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY mealie_insta_parser ./mealie_insta_parser
RUN pip install . \
    && rm -rf /app/build /app/*.egg-info \
    && addgroup -g 1000 app \
    && adduser -D -H -u 1000 -G app app \
    && mkdir -p /cache/mealie-insta-parser \
    && chown -R 1000:1000 /cache

# The named volume is mounted here; on first use Docker copies the
# 1000:1000 ownership of this directory into the empty volume.
VOLUME /cache

USER 1000:1000
EXPOSE 8080

HEALTHCHECK --interval=60s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import os,urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/status' % (os.environ.get('PORT') or '8080'), timeout=4).status == 200 else 1)"]

ENTRYPOINT ["mealie-insta-parser"]
CMD ["serve"]
