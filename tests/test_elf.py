import glob
import os
import struct

import pytest

from big_pkg_installer import elf
from big_pkg_installer.elf import is_elf, read_elf


def test_reads_program():
    info = read_elf("/usr/bin/ls")
    assert info is not None
    assert info.is_program
    assert "libc.so.6" in info.needed


def test_reads_library_soname():
    libs = sorted(glob.glob("/usr/lib/libz.so.1*"))
    if not libs:
        pytest.skip("zlib not installed")
    # libz.so.1 itself is a link, which the reader leaves alone.
    info = read_elf(os.path.realpath(libs[0]))
    assert info.soname == "libz.so.1"
    assert not info.is_program


def test_foreign_header_only(tmp_path):
    # 32-bit ARM ELF header without program headers
    header = b"\x7fELF" + bytes([1, 1, 1]) + bytes(9)
    header += struct.pack("<HHIIIIIHHHHHH", 3, 40, 1, 0, 0, 0, 0, 52, 32, 0, 40, 0, 0)
    path = tmp_path / "arm.so"
    path.write_bytes(header)
    info = read_elf(str(path))
    assert info.machine == 40 and info.elfclass == 1


def test_not_elf(tmp_path):
    path = tmp_path / "text"
    path.write_text("#!/bin/sh\n")
    assert read_elf(str(path)) is None


@pytest.mark.parametrize(
    ("machine", "debian"),
    [
        # Debian's architecture names (dpkg-architecture -L).
        ("x86_64", "amd64"),
        ("aarch64", "arm64"),
        ("armv7l", "armhf"),
        ("i686", "i386"),
        ("i586", "i386"),
        ("ppc64le", "ppc64el"),
        ("riscv64", "riscv64"),
        ("mystery64", "mystery64"),
    ],
)
def test_debian_arch_names(monkeypatch, machine, debian):
    """Guards: regression: the installer window and dpkg --print-architecture
    kept separate tables, keyed by different names."""
    monkeypatch.setattr(elf.platform, "machine", lambda: machine)
    assert elf.debian_arch() == debian


def test_link_and_fifo_are_not_read(tmp_path):
    """Guards: security refusal: a FIFO in a package tree must not block the scan."""
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    link = tmp_path / "ls"
    link.symlink_to("/usr/bin/ls")

    assert not is_elf(str(fifo))
    assert read_elf(str(fifo)) is None
    assert read_elf(str(link)) is None
