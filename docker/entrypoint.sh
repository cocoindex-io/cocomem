#!/bin/sh
# First start: take every mounted session folder and build the index. Its
# output goes to stderr, so that an MCP client reading stdout sees only the
# protocol. With nothing mounted, init says so and the container stops.
# Commands that need no index run as they are.
set -e
case "$1" in
    version|--version|--help|-h) exec cocomem "$@" ;;
esac
if [ ! -f "$COCOMEM_DIR/settings.yml" ]; then
    cocomem init --yes 1>&2
fi
exec cocomem "$@"
