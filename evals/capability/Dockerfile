FROM node:22-bookworm@sha256:452a97b71465cc1dfb61eddf8e5f3b6f156bab7de21f37d25d8a61eaccc24844
RUN apt-get update && apt-get install -y --no-install-recommends python3-venv && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/python && chown -R node:node /opt/python \
    && npm install -g @anthropic-ai/claude-code@2.1.318 && claude --version
ENV PATH="/opt/python/bin:${PATH}" DISABLE_AUTOUPDATER=1
RUN install -d -o node -g node /home/node/work
USER node
WORKDIR /home/node/work
# Claude reads the subscription token once from an anonymous pipe. Its tools inherit no token.
ENV CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR=3
ENTRYPOINT ["/bin/sh","-ec","test \"$PWD\" = /home/node/work && test -z \"$(ls -A .)\" || exit 70; exec 3<&0; exec /usr/local/bin/claude \"$@\" </dev/null","claude"]
