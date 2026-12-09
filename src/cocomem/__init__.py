"""cocomem: search the session history of your coding agents."""

import os

from cocomem import telemetry
from cocomem._version import __version__

# Identify cocomem in CocoIndex's usage events. Must be set before any `import cocoindex`
# runs (the value is read once at telemetry init time); every cocomem process imports this
# package first. A value the user set is kept. See cocoindex-io/cocoindex#1992.
os.environ.setdefault(telemetry.ENV_APPLICATION, telemetry.APPLICATION)

__all__ = ["__version__"]
