# The API and the CLI. The entry point is the chunkvault command.

FROM python:3.12-alpine AS build
RUN python -m venv /venv
ENV PATH=/venv/bin:$PATH
WORKDIR /src
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes --only-binary :all: -r requirements.txt
# Google's library ships descriptions of all its APIs, about 100 MB. Only Drive is needed.
RUN find /venv -path '*/discovery_cache/documents/*' ! -name 'drive.v3.json' -type f -delete
COPY pyproject.toml README.md ./
COPY app app
RUN pip install --no-cache-dir --no-deps . && pip uninstall -y pip

FROM python:3.12-alpine
# ffmpeg creates the preview pictures of videos.
RUN apk upgrade --no-cache \
    && apk add --no-cache ffmpeg \
    && adduser -D -u 1000 chunkvault \
    && install -d -o chunkvault -g chunkvault /data /data/cache /tokens
COPY --from=build /venv /venv
ENV PATH=/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    CHUNKVAULT_CREDENTIALS_FILE=/run/secrets/credentials.json \
    CHUNKVAULT_TOKEN_DIR=/tokens \
    CHUNKVAULT_CACHE_DIR=/data/cache \
    CHUNKVAULT_DATABASE_URL=sqlite:////data/chunkvault.db
WORKDIR /data
USER 1000
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --start-interval=1s \
    CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8000/health"]
ENTRYPOINT ["chunkvault"]
CMD ["serve", "--host", "0.0.0.0"]
