"""Extract a package, merge its layout and apply its quirk, confined to its tree."""

import json
import lzma
import os
import sys
import tarfile
import zlib
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from compression import zstd

from .confine import confined_process, stop
from .debfile import DebError
from .extract import Cancelled, ExtractResult
from .i18n import _
from .layout import LayoutReport, normalize_layout
from .package import open_package
from .quirks import quirk_for
from .rpmfile import is_rpm

APP_DIR = Path(__file__).resolve().parent.parent
PROGRESS = "progress "
RESULT = "result "
# What a damaged payload raises while it is unpacked.
_DAMAGED = (EOFError, tarfile.TarError, lzma.LZMAError, zlib.error, zstd.ZstdError)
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
    # makepkg links its sources into src/: bwrap binds a file, not a link to one.
    package = package.resolve()
    argv = [sys.executable, "-P", "-m", "big_pkg_installer.prepare", CONFINED, str(package), str(root), arch]
    proc = confined_process(argv, root, {**os.environ, "PYTHONPATH": str(APP_DIR)}, readable=(package,))
    assert proc.stdout is not None  # confined_process pipes it
    result_line = None
    output = []
    try:
        for line in proc.stdout:
            if cancelled and cancelled():
                raise Cancelled()
            if line.startswith(PROGRESS):
                if progress:
                    try:
                        progress(float(line.removeprefix(PROGRESS)))
                    except ValueError:
                        pass
            elif line.startswith(RESULT):
                result_line = line.removeprefix(RESULT)
            else:
                output.append(line)
    except BaseException:
        stop(proc)
        raise
    proc.wait()
    if result_line is None or proc.returncode not in (0, 1):
        # Python's own report of an error the step did not expect: its last line names it.
        detail = output[-1].strip() if output else f"exit code {proc.returncode}"
        raise DebError(_("The package could not be prepared: {detail}").format(detail=detail))
    return _read_result(result_line)


def _read_result(line: str) -> PreparedTree:
    try:
        result = json.loads(line)
        if "error" in result:
            raise DebError(str(result["error"]))
        extracted = result["extracted"]
        return PreparedTree(
            extracted=ExtractResult(
                owners={str(path): tuple(owner) for path, owner in extracted["owners"].items()},
                skipped=extracted["skipped"],
            ),
            layout=LayoutReport(**result["layout"]),
            path_map=dict(result["path_map"]),
            changes=[str(change) for change in result["changes"]],
        )
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise DebError(_("The package could not be prepared: {detail}").format(detail=exc)) from None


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
    except _DAMAGED:
        if is_rpm(package):
            message = _("The RPM package is truncated or corrupted.")
        else:
            message = _("The Debian package is truncated or corrupted.")
        print(RESULT + json.dumps({"error": message}))
        return 1
    except (DebError, OSError) as exc:
        print(RESULT + json.dumps({"error": str(exc)}))
        return 1
    print(RESULT + json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
