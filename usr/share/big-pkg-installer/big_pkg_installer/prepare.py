"""Extract a package, merge its layout and apply its quirk, confined to its tree."""

import json
import os
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from .confine import confined_process
from .debfile import DebError
from .extract import Cancelled, ExtractResult
from .layout import LayoutReport, normalize_layout
from .package import open_package
from .quirks import quirk_for

APP_DIR = Path(__file__).resolve().parent.parent
PROGRESS = "progress "
# first argument of the process started inside the sandbox
CONFINED = "--confined"


@dataclass
class PreparedTree:
    extracted: ExtractResult
    layout: LayoutReport
    path_map: dict[str, str]
    changes: list[str]


def prepare_tree(
    package: Path,
    root: Path,
    arch: str,
    progress: Callable[[float], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> PreparedTree:
    """Turn ``package`` into the tree pacman will install for ``arch``, in a sandbox that can write only ``root``."""
    root.mkdir(parents=True, exist_ok=True)
    argv = [sys.executable, "-P", "-m", "big_pkg_installer.prepare", CONFINED, str(package.absolute()), str(root), arch]
    proc = confined_process(argv, root, {**os.environ, "PYTHONPATH": str(APP_DIR)})
    assert proc.stdout is not None  # confined_process pipes it
    output = []
    for line in proc.stdout:
        if cancelled and cancelled():
            proc.terminate()
            proc.wait()
            raise Cancelled()
        if line.startswith(PROGRESS):
            if progress:
                progress(float(line.removeprefix(PROGRESS)))
        else:
            output.append(line)
    proc.wait()
    try:
        result = json.loads(output[-1])
    except (IndexError, ValueError):
        # an unexpected exception: its traceback ends with the line that names it
        raise DebError(output[-1].strip() if output else f"exit code {proc.returncode}") from None
    if "error" in result:
        raise DebError(result["error"])
    extracted = result["extracted"]
    return PreparedTree(
        extracted=ExtractResult(
            owners={path: tuple(owner) for path, owner in extracted["owners"].items()},
            skipped=extracted["skipped"],
        ),
        layout=LayoutReport(**result["layout"]),
        path_map=result["path_map"],
        changes=result["changes"],
    )


def _prepare_here(package: Path, root: Path, arch: str) -> dict:
    opened = open_package(package)
    extracted = opened.extract(root, progress=lambda fraction: print(f"{PROGRESS}{fraction}", flush=True))
    layout, path_map = normalize_layout(root, arch)
    changes = quirk_for(opened.name).apply_files(root)
    return {"extracted": asdict(extracted), "layout": asdict(layout), "path_map": path_map, "changes": changes}


def main(argv: list[str]) -> int:
    """``PACKAGE ROOT ARCH``: the package() step of an exported PKGBUILD."""
    if argv[0] == CONFINED:
        return _confined_main(*argv[1:])
    package, root, arch = argv
    try:
        prepare_tree(Path(package), Path(root), arch)
    except DebError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


def _confined_main(package: str, root: str, arch: str) -> int:
    try:
        result = _prepare_here(Path(package), Path(root), arch)
    except (DebError, OSError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
