# Locally tagged snapshot of the running UID-1001 runtime, including its pinned dependencies.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
ARG REVISION
LABEL org.opencontainers.image.revision=${REVISION}
WORKDIR /freqtrade
COPY --chown=1001:1001 freqtrade/exchange/exchange_ws.py freqtrade/exchange/exchange_ws.py
COPY --chown=1001:1001 freqtrade_commit freqtrade_commit
USER ftuser
