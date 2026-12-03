"""Run the steps that write in a package's tree under bubblewrap.

A package can ship a link to anywhere. Inside the sandbox the whole host is
read-only except ``writable``, so no link the package ships can carry a write,
a deletion or a mode change out of it, whichever step follows the link.
"""

import subprocess
from pathlib import Path


def confined_process(argv: list[str], writable: Path, env: dict[str, str]) -> subprocess.Popen[str]:
    """Start ``argv`` in ``writable`` with no network; stdout and stderr come merged, one line at a time."""
    path = str(writable)
    # Under fakeroot (an exported PKGBUILD) the preload would make bwrap take itself for root.
    env = {name: value for name, value in env.items() if name != "LD_PRELOAD"}
    sandbox = [
        "bwrap",
        "--ro-bind", "/", "/",
        "--dev", "/dev",
        "--proc", "/proc",
        "--bind", path, path,
        "--chdir", path,
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--",
    ]
    return subprocess.Popen(
        [*sandbox, *argv],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
