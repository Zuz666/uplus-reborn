# Reproducible current-Core Linux verification environment for U+ Reborn.
# Built from explicit stage inputs by tools/delivery.py; never mutates at runtime.

FROM node:22.24.0-alpine3.24@sha256:c61d3350ca158f233d0089b94230c2225bbad04cf25d7c7b9f7dd1a113ff8a75 AS node

FROM ghcr.io/home-assistant/home-assistant:2026.12.4@sha256:c3df3045f5b54ba0d889fe0f584284fb0c0feb249e2cfd93c1908e831d6cbfea AS core-current
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/LICENSE /usr/local/share/licenses/node/LICENSE
RUN test "$(node --version)" = "v22.23.3"
ENTRYPOINT []
WORKDIR /workspace
