"""CocoIndex's anonymous usage events: the tag cocomem gives them, and the opt-out.

CocoIndex sends a few events when it is imported and when an app is created and updated,
which in cocomem happens in the daemon only. It reads both variables once, at
``import cocoindex``. See https://cocoindex.io/docs/about/telemetry/.
"""

from __future__ import annotations

ENV_APPLICATION = "COCOINDEX_APPLICATION_FOR_TRACKING"  # sent with every event as its tag
ENV_DISABLE = "COCOINDEX_DISABLE_USAGE_TRACKING"  # any value but empty or "0": no event
APPLICATION = "cocomem"

# A daemon started with an environment of its own gets these from the process that sets it
# up, when they are set there: the login service, and the MCP server Codex starts.
PASSED_ON = (ENV_DISABLE, ENV_APPLICATION)
