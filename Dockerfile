# Build with BuildKit. Only the final stage contains ARM64 executables.
ARG PYTHON_IMAGE=python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7
FROM --platform=$BUILDPLATFORM ${PYTHON_IMAGE} AS packages
ARG TARGETPLATFORM
WORKDIR /build
COPY requirements.lock .
RUN test "$TARGETPLATFORM" = "linux/arm64" && \
    grep -Ev '^(pytest|pluggy|iniconfig|Pygments|colorama)' requirements.lock > runtime.txt && \
    python -m pip install --disable-pip-version-check --no-cache-dir --no-compile \
    --target /packages --platform manylinux2014_aarch64 --platform manylinux_2_17_aarch64 \
    --platform manylinux_2_28_aarch64 --platform manylinux_2_34_aarch64 \
    --python-version 3.13 --implementation cp --abi cp313 --only-binary=:all: -r runtime.txt
ADD --checksum=sha256:16689df0be23a5f819571eaee2942e3e173e74828a5efbd4ef48ad369470c7cc https://github.com/GopeedLab/gopeed/releases/download/v2.0.0/gopeed-web-v2.0.0-linux-arm64.zip /build/gopeed.zip
RUN python -c "from zipfile import ZipFile; from pathlib import Path; Path('gopeed').write_bytes(ZipFile('gopeed.zip').read('gopeed-web-v2.0.0-linux-arm64/gopeed'))" && \
    mkdir -p /volumes/data /volumes/downloads

FROM ${PYTHON_IMAGE}
LABEL org.opencontainers.image.title="Portal Gun" \
      org.opencontainers.image.source="https://github.com/EchoSixHIYA/Portal-Gun" \
      org.opencontainers.image.licenses="AGPL-3.0-only"
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/data PORTAL_CONTAINER=1
COPY --from=packages /packages/ /usr/local/lib/python3.13/site-packages/
COPY --from=packages --chmod=0755 /build/gopeed /usr/local/bin/gopeed
COPY --from=packages --chown=10001:10001 /volumes/ /
WORKDIR /app
COPY LICENSE .
COPY portal_gun/ portal_gun/
# The isolated entry point drops privileges before accessing either volume.
VOLUME ["/data", "/downloads"]
EXPOSE 19781
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 CMD ["python", "-I", "-S", "-c", "import http.client; c=http.client.HTTPConnection('127.0.0.1',19781,timeout=4); c.request('GET','/api/auth/session'); assert c.getresponse().status==200"]
ENTRYPOINT ["python", "-I", "-S", "/app/portal_gun/container_entry.py"]
