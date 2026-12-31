"""Whether this computer may be the machine of an item. What runs there is root, mounts file systems and makes networks.
So it is only for a computer that nobody needs afterwards, and that says so with `MINICOMB_THROWAWAY=1`, as a container
of `scripts/test.sh` does.
"""

import fcntl
import os
import subprocess
from functools import cache
from pathlib import Path

from minicomb.engine.files import layers


@cache
def is_ready() -> bool:
    """Whether this machine may be used. Then it has what a history needs, so that no test is skipped unnoticed."""
    if os.environ.get("MINICOMB_THROWAWAY") != "1":
        return False
    if os.geteuid():
        raise RuntimeError("MINICOMB_THROWAWAY=1 needs root")
    # Tests take a machine away right after a reply, and here a save holds nothing up.
    layers.QUIET_S = layers.SAVE_PAUSE = 0
    with Path("/run/minicomb-tests").open("w") as lock:  # Several runs of pytest may begin at once.
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not Path("/usr/local/lib/minicomb/crun").exists():
            subprocess.run(["bash", "-c", layers.SETUP], check=True)
    return True
