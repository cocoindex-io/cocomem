# cocomem in a container.
#
# The index, its daemon and the MCP server run inside; the agents' session
# folders come in as read-only mounts at the places the agents keep them,
# so that `cocomem init` finds them as it would on the host:
#
#   docker build -f docker/Dockerfile -t cocomem .
#   docker run -i --rm \
#     -v ~/.claude:/root/.claude:ro \
#     -v ~/.codex:/root/.codex:ro \
#     -v ~/.gemini:/root/.gemini:ro \
#     -v cocomem-data:/var/cocomem \
#     cocomem
#
# The first start runs `cocomem init --yes`, which indexes every mounted
# folder, then the MCP server starts on stdin and stdout. Later starts reuse
# the index kept in the cocomem-data volume. Any other cocomem command runs
# the same way: `docker run --rm -v ... cocomem search --all "retry logic"`.
#
# Debian slim, not Alpine: cocoindex ships Rust wheels built against glibc.

FROM python:3.12-slim

RUN pip install --quiet uv

# Settings, index and daemon log. A volume here keeps them between runs.
ENV COCOMEM_DIR=/var/cocomem
VOLUME /var/cocomem

COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]
CMD ["mcp"]

# Last, so that only this layer changes from one release to the next. The
# default installs the latest release from PyPI; a build with
# `--build-arg COCOMEM_INSTALL_SPEC=/src` installs this source tree instead,
# and `--build-arg COCOMEM_VERSION=0.1.4` gives it its version, since the
# image has no git for hatch-vcs to ask. The bind mount is writable because
# hatch-vcs writes _version.py while it builds; the mount is gone from the
# image afterwards.
ARG COCOMEM_INSTALL_SPEC=""
ARG COCOMEM_VERSION=""
RUN --mount=type=bind,source=.,target=/src,rw=true \
    env ${COCOMEM_VERSION:+SETUPTOOLS_SCM_PRETEND_VERSION=$COCOMEM_VERSION} \
    uv pip install --system "${COCOMEM_INSTALL_SPEC:-cocomem}"
