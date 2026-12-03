"""Turn Debian maintainer scripts into a pacman .install file.

The scripts are embedded verbatim and executed with the same arguments dpkg
would use. A temporary directory with small replacements for Debian-only
tools (dpkg, debconf, deb-systemd-helper, adduser, ...) is put first in PATH
so ``set -e`` scripts do not abort on a missing command.
"""

import re
import secrets
from dataclasses import dataclass, field

from .i18n import _

# Shell snippet that writes the compatibility tools into "$1".
SHIMS = r'''
_bigpkg_shims() {
    d=$1
    for t in dpkg-maintscript-helper dpkg-divert dpkg-trigger dpkg-statoverride \
             update-alternatives invoke-rc.d update-rc.d apt-key apt-get apt \
             update-menus update-mime install-docs install-info-wrapper \
             update-icon-caches lintian alternatives semanage restorecon chcon \
             fixfiles rpmkeys dnf yum zypper; do
        printf '#!/bin/sh\nexit 0\n' > "$d/$t"
    done
    cat > "$d/dpkg" <<'BIG_PKG_SHIM'
#!/bin/sh
case "$1" in
    --compare-versions)
        r=$(vercmp "$2" "$4")
        case "$3" in
            lt|"<<") [ "$r" -lt 0 ] ;;
            le|"<=") [ "$r" -le 0 ] ;;
            eq|"=")  [ "$r" -eq 0 ] ;;
            ne)      [ "$r" -ne 0 ] ;;
            ge|">=") [ "$r" -ge 0 ] ;;
            gt|">>") [ "$r" -gt 0 ] ;;
            *) exit 1 ;;
        esac ;;
    --print-architecture)
        case "$(uname -m)" in
            x86_64) echo amd64 ;; aarch64) echo arm64 ;; armv7l) echo armhf ;;
            i?86) echo i386 ;; ppc64le) echo ppc64el ;; *) uname -m ;;
        esac ;;
    -L|--listfiles) pacman -Qlq "$2" 2>/dev/null ;;
    -l|--list|-s|--status|-S|--search) exit 1 ;;
    *) exit 0 ;;
esac
BIG_PKG_SHIM
    cat > "$d/dpkg-query" <<'BIG_PKG_SHIM'
#!/bin/sh
exit 1
BIG_PKG_SHIM
    cat > "$d/deb-systemd-helper" <<'BIG_PKG_SHIM'
#!/bin/sh
while [ "${1#-}" != "$1" ]; do shift; done
action=$1; shift
[ -d /run/systemd/system ] && [ "$(id -u)" = 0 ] || exit 0
case "$action" in
    enable) systemctl enable "$@" >/dev/null 2>&1 || true ;;
    disable|purge|mask) systemctl disable "$@" >/dev/null 2>&1 || true ;;
    unmask) systemctl unmask "$@" >/dev/null 2>&1 || true ;;
    was-enabled|debian-installed|update-state) exit 0 ;;
esac
exit 0
BIG_PKG_SHIM
    cat > "$d/deb-systemd-invoke" <<'BIG_PKG_SHIM'
#!/bin/sh
while [ "${1#-}" != "$1" ]; do shift; done
[ -d /run/systemd/system ] && [ "$(id -u)" = 0 ] || exit 0
systemctl "$@" >/dev/null 2>&1 || true
exit 0
BIG_PKG_SHIM
    cat > "$d/adduser" <<'BIG_PKG_SHIM'
#!/bin/sh
system=; group=; home=; shell=; ingroup=; nohome=1; args=
while [ $# -gt 0 ]; do
    case "$1" in
        --system) system=1 ;;
        --group) group=1 ;;
        --home) home=$2; shift ;;
        --shell) shell=$2; shift ;;
        --ingroup) ingroup=$2; shift ;;
        --gecos|--uid|--gid|--firstuid|--lastuid|--conf) shift ;;
        --create-home) nohome= ;;
        --*) ;;
        *) args="$args $1" ;;
    esac
    shift
done
set -- $args
[ $# -eq 0 ] && exit 0
if [ $# -ge 2 ]; then gpasswd -a "$1" "$2" >/dev/null 2>&1; exit 0; fi
getent passwd "$1" >/dev/null && exit 0
opts=
[ -n "$system" ] && opts="$opts -r"
[ -n "$group" ] && opts="$opts -U"
[ -n "$ingroup" ] && opts="$opts -g $ingroup"
[ -n "$home" ] && opts="$opts -d $home"
[ -n "$nohome" ] && opts="$opts -M" || opts="$opts -m"
opts="$opts -s ${shell:-/usr/bin/nologin}"
useradd $opts "$1" >/dev/null 2>&1 || true
exit 0
BIG_PKG_SHIM
    cat > "$d/addgroup" <<'BIG_PKG_SHIM'
#!/bin/sh
system=; args=
for a in "$@"; do case "$a" in --system) system=1 ;; --*) ;; *) args="$args $a" ;; esac; done
set -- $args
[ $# -eq 0 ] && exit 0
if [ $# -ge 2 ]; then gpasswd -a "$1" "$2" >/dev/null 2>&1; exit 0; fi
getent group "$1" >/dev/null && exit 0
groupadd ${system:+-r} "$1" >/dev/null 2>&1 || true
exit 0
BIG_PKG_SHIM
    cat > "$d/deluser" <<'BIG_PKG_SHIM'
#!/bin/sh
for a in "$@"; do case "$a" in --*) ;; *) userdel "$a" >/dev/null 2>&1; exit 0 ;; esac; done
BIG_PKG_SHIM
    cat > "$d/delgroup" <<'BIG_PKG_SHIM'
#!/bin/sh
for a in "$@"; do case "$a" in --*) ;; *) groupdel "$a" >/dev/null 2>&1; exit 0 ;; esac; done
BIG_PKG_SHIM
    cat > "$d/confmodule" <<'BIG_PKG_SHIM'
# debconf replacement: every question is answered with its default
db_get() { RET=""; return 0; }
db_metaget() { RET=""; return 0; }
for _f in db_input db_go db_set db_fset db_reset db_register db_unregister \
          db_subst db_clear db_title db_beginblock db_endblock db_capb \
          db_purge db_stop db_version db_settitle db_progress db_info db_x_loadtemplatefile; do
    eval "$_f() { return 0; }"
done
BIG_PKG_SHIM
    chmod 755 "$d"/*
}

_bigpkg_run() {
    script=$1; shift
    tmp=$(mktemp -d /run/big-pkg-installer.XXXXXX 2>/dev/null || mktemp -d /tmp/big-pkg-installer.XXXXXX) || return 0
    _bigpkg_shims "$tmp"
    cat > "$tmp/script"
    chmod 755 "$tmp/script"
    created=
    for repo_dir in /etc/apt /usr/share/keyrings /etc/yum.repos.d /etc/zypp; do
        [ -e "$repo_dir" ] || created="$created $repo_dir"
    done
    PATH="$tmp:$PATH" BIG_PKG_SHIM="$tmp" DEBIAN_FRONTEND=noninteractive \
        DPKG_MAINTSCRIPT_NAME="$script" DPKG_MAINTSCRIPT_PACKAGE="@DEBNAME@" \
        DPKG_MAINTSCRIPT_ARCH="@DEBARCH@" $(sed -n '1s/^#!//p' "$tmp/script") "$tmp/script" "$@"
    status=$?
    [ $status -ne 0 ] && echo "big-pkg-installer: the $script script exited with status $status" >&2
    # APT/YUM/zypper repositories and keys are meaningless on pacman systems
    for repo_dir in $created; do rm -rf "$repo_dir"; done
    rm -rf "$tmp"
    return 0
}
'''


SCRIPTS_MARKER = "# ---- maintainer scripts ----"


@dataclass
class InstallScript:
    text: str | None
    scripts: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


_SHEBANG_FIX = {
    "/bin/dash": "/bin/sh",
    "/usr/bin/dash": "/bin/sh",
}


def _prepare(body: str, notes: list[str], name: str) -> str:
    lines = body.splitlines()
    if not lines or not lines[0].startswith("#!"):
        lines.insert(0, "#!/bin/sh")
    else:
        interpreter = lines[0][2:].strip().split()
        if interpreter and interpreter[0] in _SHEBANG_FIX:
            lines[0] = "#!" + " ".join([_SHEBANG_FIX[interpreter[0]], *interpreter[1:]])
    text = "\n".join(lines) + "\n"
    text = re.sub(r"/usr/share/debconf/confmodule\b", "${BIG_PKG_SHIM}/confmodule", text)
    if "/etc/apt/" in text or "apt-key" in text:
        notes.append(_("The {script} script configures an APT repository; that part has no effect on this system.").format(script=name))
    return text


def _delimiter(*bodies: str) -> str:
    while True:
        token = "BIG_PKG_EOF_" + secrets.token_hex(4).upper()
        if not any(token in body for body in bodies):
            return token


def _assemble(
    prepared: dict[str, str],
    plan: list[tuple[str, list[tuple[str, tuple[str, ...]]]]],
    extra_post_install: str,
    pkgname: str,
    arch: str,
    origin: str,
    notes: list[str],
) -> InstallScript:
    """Write the .install file: one pacman hook per entry of ``plan``."""
    if not prepared and not extra_post_install.strip():
        return InstallScript(text=None, notes=notes)
    delim = _delimiter(*prepared.values(), extra_post_install)
    extra = "".join(f"    {line}\n" for line in extra_post_install.strip().splitlines())
    functions = []
    for func, calls in plan:
        body = ""
        for script, args in calls:
            if script in prepared:
                command = " ".join(["_bigpkg_run", script, *args])
                body += f"    {command} <<'{delim}'\n{prepared[script]}{delim}\n"
        if func in ("post_install", "post_upgrade"):
            body += extra
        if body.strip():
            functions.append(f"{func}() {{\n{body}}}\n")
    header = (
        f"# Generated by big-pkg-installer from the maintainer scripts of {pkgname}.\n"
        f"# The original {origin} scripts are kept verbatim below.\n"
    )
    shims = SHIMS.replace("@DEBNAME@", pkgname).replace("@DEBARCH@", arch)
    text = header + shims + "\n" + SCRIPTS_MARKER + "\n\n" + "\n".join(functions)
    return InstallScript(text=text, scripts=sorted(prepared), notes=notes)


def build_install(
    scripts: dict[str, str],
    debname: str,
    debarch: str,
    extra_post_install: str = "",
) -> InstallScript:
    """Debian maintainer scripts, called with the arguments dpkg uses."""
    notes: list[str] = []
    prepared = {name: _prepare(body, notes, name) for name, body in scripts.items() if body and body.strip()}
    plan = [
        ("pre_install", [("preinst", ("install",))]),
        ("post_install", [("postinst", ("configure", "''"))]),
        ("pre_upgrade", [("preinst", ("upgrade", '"$2"'))]),
        ("post_upgrade", [("postinst", ("configure", '"$2"'))]),
        ("pre_remove", [("prerm", ("remove",))]),
        ("post_remove", [("postrm", ("remove",))]),
    ]
    return _assemble(prepared, plan, extra_post_install, debname, debarch, "Debian", notes)


def _prepare_rpm(name: str, script, notes: list[str]) -> str | None:
    if script.is_lua:
        notes.append(_("The {script} script is written in Lua for RPM itself and was skipped.").format(script=name))
        return None
    interpreter = " ".join(script.interpreter) or "/bin/sh"
    if not script.body.strip():
        # "%post -p /sbin/ldconfig": the scriptlet is just a program
        return f"#!/bin/sh\nexec {interpreter}\n"
    text = f"#!{interpreter}\n{script.body.rstrip()}\n"
    if "/etc/yum.repos.d" in text or "rpm --import" in text or "/etc/zypp/" in text:
        notes.append(_("The {script} script configures a DNF/YUM repository; that part has no effect on this system.").format(script=name))
    return text


def build_install_rpm(scripts: dict, pkgname: str, extra_post_install: str = "") -> InstallScript:
    """RPM scriptlets, called with the arguments rpm uses (1 install, 2 upgrade, 0 removal)."""
    notes: list[str] = []
    prepared = {}
    for name, script in scripts.items():
        text = _prepare_rpm(name, script, notes)
        if text:
            prepared[name] = text
    plan = [
        ("pre_install", [("pretrans", ()), ("pre", ("1",))]),
        ("post_install", [("post", ("1",)), ("posttrans", ())]),
        ("pre_upgrade", [("pretrans", ()), ("pre", ("2",))]),
        ("post_upgrade", [("post", ("2",)), ("posttrans", ())]),
        ("pre_remove", [("preun", ("0",))]),
        ("post_remove", [("postun", ("0",))]),
    ]
    return _assemble(prepared, plan, extra_post_install, pkgname, "", "RPM", notes)
