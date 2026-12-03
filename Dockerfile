ARG BUILD_FROM=ghcr.io/hassio-addons/base:21.1.0

FROM $BUILD_FROM

# Only log warnings/errors for s6 service start/stop — the default (2) logs
# every service starting/stopping on every boot, which is just noise here.
ENV S6_VERBOSITY=1

# Date, time and timezone on every log line (e.g. "2026-12-01 12:12:40 UTC+0100").
# bashio reads this for its own log lines; our scripts reuse it so all lines match.
# The timezone comes from the TZ variable the Supervisor sets from Home Assistant.
ENV LOG_TIMESTAMP="%F %T UTC%z"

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
