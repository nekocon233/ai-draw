FROM python:3.10-slim AS antigravity

ARG TARGETARCH
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
# Official release assets and SHA512 values from the Linux CLI release manifests.
RUN set -eu; \
    case "$TARGETARCH" in \
        amd64) archive=linux-x64/cli_linux_x64.tar.gz; \
            sha=329e6075826b130477140cc53d19c51dc92336d417283902d33414a0bef4e3fbc9c504c93d8c3174ed5e2449d9378edffefbaeaca0c0a1c40a4b2fb74fb7fe81 ;; \
        arm64) archive=linux-arm/cli_linux_arm64.tar.gz; \
            sha=e4c21ab9f2d4e201f987eac13a57a984874d5ac5baea8f8aed7a976bd218f1a691c6cb6ac67aa9316f1653c4da83bc1df2d44748d00b4748cfe507ee5f0c7f4a ;; \
        *) echo "Unsupported Antigravity architecture: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    curl -fsSL --retry 3 -o /tmp/agy.tar.gz \
        "https://storage.googleapis.com/antigravity-public/antigravity-cli/1.5.26-5842117080252416/$archive"; \
    printf '%s  /tmp/agy.tar.gz\n' "$sha" | sha512sum -c -; \
    tar -xzf /tmp/agy.tar.gz -C /tmp antigravity; \
    install -m 0755 /tmp/antigravity /usr/local/bin/agy

FROM python:3.10-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 10001 agy && useradd -m -u 10001 -g agy agy \
    && install -d -m 0700 -o agy -g agy /run/agy-image /home/agy/.gemini/antigravity-cli

COPY --from=antigravity /usr/local/bin/agy /usr/local/bin/agy
COPY --chown=agy:agy --chmod=0600 tools/agy_image/settings.json /home/agy/.gemini/antigravity-cli/settings.json
WORKDIR /opt/agy-image
COPY utils/agy_image_protocol.py ./utils/
COPY tools/agy_image/acp.py tools/agy_image/worker.py ./tools/agy_image/

USER agy
CMD ["python", "-m", "tools.agy_image.worker"]
