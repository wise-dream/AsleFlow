"""Container healthcheck: the publisher loop must have completed a cycle recently.

Exit code 0 when the heartbeat file is fresh, 1 otherwise.
"""

from __future__ import annotations

import os
import sys
import time

DEFAULT_PATH = "/tmp/asleflow-heartbeat"  # noqa: S108 - container-local file


def main() -> int:
    path = os.environ.get("HEARTBEAT_PATH", DEFAULT_PATH)
    interval = float(os.environ.get("PUBLISH_POLL_SECONDS", "30"))
    max_age = max(3 * interval, 120)
    try:
        age = time.time() - os.stat(path).st_mtime
    except FileNotFoundError:
        print(f"no heartbeat at {path}")
        return 1
    if age > max_age:
        print(f"heartbeat is {age:.0f}s old (limit {max_age:.0f}s)")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
