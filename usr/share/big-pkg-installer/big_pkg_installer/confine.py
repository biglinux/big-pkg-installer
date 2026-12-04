"""Run the steps that write in a package's tree under bubblewrap.

A package can ship a link to anywhere. Inside the sandbox the whole host is
read-only except ``writable``, so no link the package ships can carry a write,
a deletion or a mode change out of it, whichever step follows the link.
"""

import subprocess
from pathlib import Path


def confined_process(
    argv: list[str], writable: Path, env: dict[str, str], readable: tuple[Path, ...] = ()
) -> subprocess.Popen[str]:
    """Start ``argv`` in ``writable`` with no network; stdout and stderr come merged, one line at a time.

    ``readable`` names what the step reads from the hidden folders, such as a
    package in the person's Downloads or the program itself in a checkout.
    """
    path = str(writable)
    # Under fakeroot (an exported PKGBUILD) the preload would make bwrap take itself for root.
    env = {name: value for name, value in env.items() if name not in {"LD_PRELOAD", "DBUS_SESSION_BUS_ADDRESS"}}
    env["TMPDIR"] = "/tmp"
    sandbox = [
        "bwrap",
        "--ro-bind", "/", "/",
        # A read-only mount does not stop connect(): these empty folders hide the
        # session bus, the user's systemd, agents' and programs' sockets in the
        # home folders and the other ones kept there.
        "--tmpfs", "/run",
        "--tmpfs", "/tmp",
        "--tmpfs", "/var/tmp",
        "--tmpfs", "/home",
        "--tmpfs", "/root",
        "--dev", "/dev",
        "--proc", "/proc",
    ]
    for extra in readable:
        sandbox += ["--ro-bind", str(extra), str(extra)]
    sandbox += [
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


def stop(proc: subprocess.Popen[str]) -> None:
    """End ``proc`` and wait until nothing in its sandbox runs: its output closes only then."""
    proc.terminate()
    assert proc.stdout is not None  # confined_process pipes it
    for _line in proc.stdout:
        pass
    proc.wait()
