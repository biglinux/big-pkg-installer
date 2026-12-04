"""A package's links cannot lead conversion to change anything outside its work directory."""

import grp
import os
import pwd
import shutil
import subprocess
from pathlib import Path

import pytest

from big_pkg_installer.converter import convert, inspect
from big_pkg_installer.debfile import DebError
from big_pkg_installer.pkgbuild import run_makepkg
from conftest import has_makepkg

pytestmark = pytest.mark.skipif(shutil.which("bwrap") is None, reason="bubblewrap not available")


@pytest.fixture(scope="module")
def sandbox():
    """Skip where this machine cannot create the namespaces the sandbox needs:
    build containers often forbid them, and these tests then measure nothing.
    The probe is plain bwrap, so a sandbox the program broke still fails."""
    probe = subprocess.run(
        ["bwrap", "--unshare-all", "--ro-bind", "/", "/", "/usr/bin/true"],
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode != 0:
        pytest.skip(f"bubblewrap cannot create a namespace here: {probe.stderr.strip()}")


CONTROL = "Package: {name}\nVersion: 1.0\nArchitecture: amd64\nMaintainer: x <x@example.com>\nDescription: x\n"


def _snapshot(top):
    """Every entry under ``top`` with its mode, mtime and content or link target."""
    state = {}
    for path in [top, *sorted(top.rglob("*"))]:
        info = path.lstat()
        if path.is_symlink():
            content = os.readlink(path)
        elif path.is_file():
            content = path.read_bytes()
        else:
            content = None
        state[str(path.relative_to(top))] = (info.st_mode, info.st_mtime_ns, info.st_uid, info.st_gid, content)
    return state


def _outside(tmp_path):
    outside = tmp_path / "outside"
    for rel in ("bin/existing", "share/bug/report", "apparmor.d/chatgpt", "sub/kept"):
        (outside / rel).parent.mkdir(parents=True, exist_ok=True)
        (outside / rel).write_text("keep")
    (outside / "sub").chmod(0o755)
    return outside


def _usr_link(outside):
    """usr leads out of the tree, and bin/ is merged into usr/bin."""
    return "hello-test", [
        {"name": "./usr", "type": "symlink", "target": str(outside)},
        {"name": "./bin/planted", "data": "planted"},
    ]


def _stale_merge(outside):
    """usr/lib leads to usr/bin/bridge, which only leads out once the bin merge has moved bin/bridge there."""
    return "hello-test", [
        {"name": "./usr/lib", "type": "symlink", "target": "bin/bridge"},
        {"name": "./bin/bridge", "type": "symlink", "target": str(outside)},
        {"name": "./lib/planted", "data": "planted"},
    ]


def _deferred_mode(outside):
    """alias/sub is created inside the tree, then alias is swapped for a link out before its mode is applied."""
    return "hello-test", [
        {"name": "./inner/", "type": "dir"},
        {"name": "./alias", "type": "symlink", "target": "inner"},
        {"name": "./alias/sub/", "type": "dir", "mode": 0o700},
        {"name": "./alias", "type": "symlink", "target": str(outside)},
    ]


def _quirk_removal(outside):
    """The chatgpt quirk deletes etc/apparmor.d/chatgpt."""
    return "chatgpt", [{"name": "./etc", "type": "symlink", "target": str(outside)}]


@pytest.mark.usefixtures("sandbox")
@pytest.mark.parametrize("package", [_usr_link, _stale_merge, _deferred_mode, _quirk_removal])
def test_tree_steps_stay_in_workdir(make_deb, tmp_path, package):
    """Guards: security refusal: extraction, layout merge and quirks cannot write through a package's link."""
    outside = _outside(tmp_path)
    before = _snapshot(outside)
    name, entries = package(outside)
    conversion = inspect(make_deb(entries=entries, control=CONTROL.format(name=name)))
    try:
        convert(conversion, build=False)
    except DebError:
        refused = True
    else:
        refused = False
    finally:
        conversion.cleanup()
    assert _snapshot(outside) == before
    # In the sandbox the home folders are empty, so the chatgpt quirk finds
    # nothing to delete behind the link; the other cases write through theirs.
    assert refused or package is _quirk_removal


@pytest.mark.slow
@pytest.mark.skipif(not has_makepkg(), reason="makepkg not available")
def test_makepkg_cleanup_stays_in_workdir(tmp_path):
    """Guards: security refusal: makepkg's !docs cleanup cannot delete through a package's usr/share link."""
    outside = tmp_path / "outside"
    (outside / "doc").mkdir(parents=True)
    (outside / "doc/kept").write_text("keep")
    before = _snapshot(outside)
    workdir = tmp_path / "work"
    (workdir / "root/usr").mkdir(parents=True)
    (workdir / "root/usr/share").symlink_to(outside)
    (workdir / "PKGBUILD").write_text(
        "pkgname=x\npkgver=1\npkgrel=1\narch=(any)\noptions=(!docs !strip !debug)\n"
        'package() { cp -a "$startdir/root/." "$pkgdir/"; }\n'
    )
    run_makepkg(workdir)
    assert _snapshot(outside) == before


SECOND_GROUPS = [gid for gid in os.getgroups() if gid != os.getgid()]


@pytest.mark.slow
@pytest.mark.skipif(not has_makepkg(), reason="makepkg not available")
@pytest.mark.skipif(not SECOND_GROUPS, reason="the user belongs to no second group a chown could reach")
def test_ownership_stays_in_workdir(make_deb, tmp_path):
    """Guards: security refusal: restoring an owner cannot chown a file through a swapped package link."""
    user = pwd.getpwuid(os.getuid()).pw_name
    group = grp.getgrgid(SECOND_GROUPS[0]).gr_name
    outside = _outside(tmp_path)
    before = _snapshot(outside)
    entries = [
        {"name": "./inner/", "type": "dir"},
        {"name": "./alias", "type": "symlink", "target": "inner"},
        {"name": "./alias/kept", "data": "x", "uname": user, "gname": group, "uid": 1000, "gid": 1000},
        {"name": "./alias", "type": "symlink", "target": str(outside / "sub")},
    ]
    conversion = inspect(make_deb(entries=entries))
    try:
        convert(conversion)
        listing = subprocess.run(
            ["bsdtar", "-tvf", str(conversion.pkgfile)], capture_output=True, text=True, check=True
        ).stdout
    finally:
        conversion.cleanup()
    assert "alias -> " in listing
    assert _snapshot(outside) == before


@pytest.mark.usefixtures("sandbox")
@pytest.mark.parametrize("place", ["tmp", "home"])
def test_host_sockets_stay_out_of_reach(tmp_path, place):
    """Guards: security refusal: a read-only mount does not stop connect() to a host socket."""
    import socket
    import tempfile

    from big_pkg_installer.confine import confined_process

    if place == "tmp":
        folder = tempfile.mkdtemp(dir="/tmp")
    else:
        # Sockets programs keep in the person's home, such as an SSH master's.
        folder = tempfile.mkdtemp(dir=Path.home() / ".cache")
    listener = socket.socket(socket.AF_UNIX)
    try:
        listener.bind(f"{folder}/bus")
        listener.listen()
        probe = f"import socket; socket.socket(socket.AF_UNIX).connect('{folder}/bus')"
        proc = confined_process(["python3", "-c", probe], tmp_path, {"PATH": "/usr/bin"})
        assert proc.stdout is not None
        output = proc.stdout.read()
        assert proc.wait() != 0, output
    finally:
        listener.close()
        shutil.rmtree(folder)


@pytest.mark.usefixtures("sandbox")
def test_package_under_tmp_is_converted(make_deb, tmp_path):
    """The sandbox's own /tmp hides the host's, so the package is bound in by name."""
    import tempfile

    folder = tempfile.mkdtemp(dir="/tmp")
    try:
        package = shutil.copy(make_deb(), folder)
        conversion = inspect(package)
        try:
            convert(conversion, build=False)
            assert (conversion.workdir / "root/usr/bin/hello-test").is_file()
        finally:
            conversion.cleanup()
    finally:
        shutil.rmtree(folder)


@pytest.mark.parametrize(
    "answer",
    [
        "[" * 100000,
        '"text"',
        '{"extracted": {"owners": {}, "skipped": 5}, "layout": {}, "path_map": {}, "changes": []}',
        '{"extracted": {"owners": {"a": "abc"}, "skipped": []}, "layout": {"moved": {}, "conflicts": [],'
        ' "removed": [], "compat_links": []}, "path_map": {}, "changes": []}',
        '{"extracted": {"owners": {}, "skipped": []}, "layout": {"moved": [], "conflicts": [],'
        ' "removed": [], "compat_links": []}, "path_map": {}, "changes": []}',
        '{"extracted": {"owners": {}, "skipped": []}, "layout": {"moved": {}, "conflicts": [],'
        ' "removed": [], "compat_links": []}, "path_map": {"a": 1}, "changes": []}',
    ],
)
def test_malformed_answer_is_a_package_error(answer):
    """Guards: security refusal: only a DebError reaches the window, whatever the sandbox prints."""
    from big_pkg_installer.prepare import _read_result

    with pytest.raises(DebError):
        _read_result(answer)
