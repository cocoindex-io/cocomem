"""CocoIndex's usage events carry cocomem's tag, set before CocoIndex reads it."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from cocomem import telemetry

# Run in a new process: records the tag when `import cocoindex` starts, which is when
# CocoIndex reads it, then imports what the daemon imports.
_WATCH = """
import json, os, sys

seen = []

class Watch:
    def find_spec(self, name, path=None, target=None):
        if name == "cocoindex" and not seen:
            seen.append(os.environ.get("COCOINDEX_APPLICATION_FOR_TRACKING"))
        return None

sys.meta_path.insert(0, Watch())
import cocomem.pipeline
print(json.dumps(seen))
"""


@pytest.mark.parametrize(("chosen", "sent"), [(None, "cocomem"), ("my-tag", "my-tag")])
def test_the_tag_is_set_before_cocoindex_is_imported(chosen: str | None, sent: str) -> None:
    env = {k: v for k, v in os.environ.items() if k != telemetry.ENV_APPLICATION}
    if chosen is not None:
        env[telemetry.ENV_APPLICATION] = chosen  # the user's own tag is kept
    env[telemetry.ENV_DISABLE] = "1"  # the test sends no event
    done = subprocess.run(
        [sys.executable, "-c", _WATCH], env=env, capture_output=True, text=True, check=True
    )
    assert json.loads(done.stdout) == [sent]
