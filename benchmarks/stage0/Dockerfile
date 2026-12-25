# The container of one review or author attempt of the stage 0 benchmark.
#
#   docker build --target base -t stage0-attempt:base benchmarks/stage0
#   docker build --target cli  -t stage0-attempt:cli  benchmarks/stage0
#
# "base" holds what the dev-trio wrapper needs and no model CLI: the runs with
# a stand-in CLI use it. "cli" adds the two CLIs at fixed versions and what
# Claude Code's command sandbox needs (bubblewrap, socat).
FROM debian@sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e AS base
RUN apt-get update \
 && apt-get install -y --no-install-recommends bash ca-certificates coreutils git jq python3 \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 1000 --shell /bin/bash bench
USER bench
WORKDIR /work/repo

FROM base AS cli
USER root
ARG CODEX_VERSION=0.179.0
ARG CLAUDE_VERSION=2.1.354
RUN apt-get update \
 && apt-get install -y --no-install-recommends bubblewrap nodejs npm socat \
 && rm -rf /var/lib/apt/lists/* \
 && npm install --global "@openai/codex@${CODEX_VERSION}" "@anthropic-ai/claude-code@${CLAUDE_VERSION}" \
 && npm cache clean --force
USER bench
