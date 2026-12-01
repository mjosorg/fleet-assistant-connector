ARG BUILD_FROM=ghcr.io/hassio-addons/base:21.1.0

FROM $BUILD_FROM

# Only log warnings/errors for s6 service start/stop — the default (2) logs
# every service starting/stopping on every boot, which is just noise here.
ENV S6_VERBOSITY=1

# Install requirements for add-on. jq, bash and curl already come with the base
# image; pip is only needed during the build, so it's removed afterwards.
RUN \
  apk add --no-cache \
    wireguard-tools \
    nftables \
    python3 \
    && apk add --no-cache --virtual .build-dependencies \
    py3-pip \
    && pip install --no-cache-dir --break-system-packages \
       requests~=2.34.2 \
       fastapi~=0.165.0 \
       uvicorn~=0.55.0 \
       websockets~=17.4 \
    && apk del --no-cache .build-dependencies

COPY rootfs /
