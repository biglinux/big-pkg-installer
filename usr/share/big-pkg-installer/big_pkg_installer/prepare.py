"""Extract a package, merge its layout and apply its quirk, confined to its tree."""

import json
import math
import os
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from .confine import confined_process, stop
from .debfile import DebError
from .extract import Cancelled, ExtractResult
from .i18n import _
from .layout import LayoutReport, normalize_layout
from .package import open_package
from .quirks import quirk_for

APP_DIR = Path(__file__).resolve().parent.parent
PROGRESS = "progress "
RESULT = "result "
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
    # The running interpreter, not sys.executable: Python resolves that from
    # argv[0], which the graphical launcher's `exec -a` sets to its own name.
    argv = [
        os.readlink("/proc/self/exe"),
        "-P",
        "-m",
        "big_pkg_installer.prepare",
        CONFINED,
        str(package),
        str(root),
        arch,
    ]
    proc = confined_process(argv, root, {**os.environ, "PYTHONPATH": str(APP_DIR)}, readable=(package, APP_DIR))
    assert proc.stdout is not None  # confined_process pipes it
    result_line = None
    output = []
    try:
        for line in proc.stdout:
            if cancelled and cancelled():
                raise Cancelled()
            if line.startswith(PROGRESS):
                fraction = _fraction(line.removeprefix(PROGRESS))
                if progress and fraction is not None:
                    progress(fraction)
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


def _fraction(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _read_result(line: str) -> PreparedTree:
    """The child's answer, refused unless every field has the type the caller uses."""
    try:
        result = json.loads(line)
        if not isinstance(result, dict):
            raise TypeError("not an object")
        if "error" in result:
            raise DebError(_text(result["error"]))
        extracted = result["extracted"]
        layout = _mapping(result["layout"])
        return PreparedTree(
            extracted=ExtractResult(
                owners={_text(path): _owner(owner) for path, owner in _mapping(extracted["owners"]).items()},
                skipped=_texts(extracted["skipped"]),
            ),
            layout=LayoutReport(
                moved=_string_map(layout["moved"]),
                conflicts=_texts(layout["conflicts"]),
                removed=_texts(layout["removed"]),
                compat_links=_texts(layout["compat_links"]),
            ),
            path_map=_string_map(result["path_map"]),
            changes=_texts(result["changes"]),
        )
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        raise DebError(_("The package could not be prepared: {detail}").format(detail=exc)) from None


def _text(value) -> str:
    if not isinstance(value, str):
        raise TypeError(f"expected text, got {type(value).__name__}")
    return value


def _mapping(value) -> dict:
    if not isinstance(value, dict):
        raise TypeError(f"expected an object, got {type(value).__name__}")
    return value


def _texts(value) -> list[str]:
    if not isinstance(value, list):
        raise TypeError(f"expected a list, got {type(value).__name__}")
    return [_text(item) for item in value]


def _string_map(value) -> dict[str, str]:
    return {_text(key): _text(item) for key, item in _mapping(value).items()}


def _owner(value) -> tuple[str, str]:
    owner = tuple(_texts(value))
    if len(owner) != 2:
        raise ValueError("an owner is a user and a group")
    return owner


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
        print(RESULT + json.dumps({"error": str(exc)}))
        return 1
    print(RESULT + json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
