"""Where an app came from: its package, version, when it was installed and
by whom (where that's recorded), its size and what it depends on.

Only reads. Each package manager is asked without root, or its own records
are read, and nothing is guessed: what a manager doesn't record is left
empty, and the page says so. Pure Python, no GTK.

`summary()` is the quick part (one question to the package manager);
`dependencies()` adds the lists, which take longer. Both are remembered
until a package database changes, so opening an app again is instant."""
import gzip
import os
import re
import shlex
import struct
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from . import APP_ID, VERSION, appimages, launchers, pkgmanagers, uninstall, webapps

Run = Callable[[list[str]], Optional[tuple[int, str]]]


@dataclass
class Dep:
    name: str
    installed: bool = True
    why: str = ""                 # for optional ones: what it adds


@dataclass
class Details:
    kind: str = ""                # package, flatpak, snap, appimage, file, steam, distrobox or ""
    manager: str = ""             # pacman, apt, Flatpak, Snap, …
    package: str = ""
    version: str = ""
    repo: str = ""                # where the package came from, in words
    foreign: bool = False         # not from the distribution's own repositories
    date: float = 0               # a Unix time, 0 if unknown
    date_label: str = ""          # installed, updated (installed or last updated) or file
    reason: str = ""              # you or dependency, "" if not recorded
    by: str = ""                  # the user who installed it, "" if not recorded
    scope: str = ""               # system (all users) or user (just you)
    size: int = 0                 # bytes, 0 if unknown
    path: str = ""                # the program file, for apps that are just a file
    origin: str = ""              # the web address a download came from
    updates_from: str = ""        # e.g. "GitHub: owner/repo"
    runtime: str = ""             # a Flatpak's runtime
    publisher: str = ""
    note: str = ""                # one line for kinds there's nothing more to say about
    full: bool = False            # dependencies() has filled the lists below
    depends: list[Dep] = field(default_factory=list)
    required_by: list[str] = field(default_factory=list)
    optional: list[Dep] = field(default_factory=list)
    store: str = ""               # for a game: the store it came from (Epic, GOG, Amazon…)
    shared_with: int = 0          # other apps using the same Flatpak runtime
    runtime_size: int = 0
    # Launchers made with App Entries: webapp, commands, program or appimage.
    made: str = ""
    made_date: float = 0          # when its launcher file last changed
    site: str = ""                # a web app's address
    browser: str = ""             # the browser it opens in, and how that's installed
    data_size: int = 0            # a web app's own sign-ins and data
    shell: str = ""               # what runs a commands launcher
    folder: str = ""              # the folder the app lives in, when it has its own
    homepage: str = ""            # the project's address, as its package records it
    installer: str = ""           # pipx, uv, pip or git, for apps installed with those
    project: str = ""             # a GitHub address found for it
    update_cmd: list = field(default_factory=list)   # commands that update it, run in a terminal
    raw: dict = field(default_factory=dict, repr=False)   # what the quick question returned, kept for later


class System:
    """How to reach the system: run commands, find programs, read files.
    Tests give their own."""

    def __init__(self, run: Run = pkgmanagers.run, which=None, root: str = "", home: str = ""):
        import shutil
        self.run = run
        self.which = which or shutil.which
        self.root = root
        self.home = home or os.path.expanduser("~")
        self._managers = None

    def p(self, path: str) -> str:
        return self.root + path if self.root and path.startswith("/") else path

    def managers(self):
        if self._managers is None:
            self._managers = pkgmanagers.detect(self.run, self.which)
        return self._managers

    def out(self, argv) -> str:
        r = self.run(argv)
        return r[1] if r is not None and r[0] == 0 else ""


# Commands that run the next word with something changed (environment,
# graphics card, priority): the app is what they run.
WRAPPERS = {"env", "sh", "bash", "dash", "zsh", "flatpak", "snap", "nohup", "setsid", "nice", "ionice", "taskset",
            "gamemoderun", "prime-run", "mangohud", "optirun", "primusrun", "pvkrun", "switcherooctl", "firejail",
            "systemd-run", "dbus-run-session", "run", "--"}
# Commands that open an address, so another app does the work.
OPENERS = {"xdg-open", "gio", "gtk-launch", "gtk4-launch", "kde-open", "kde-open5", "kioclient", "kioclient5",
           "exo-open", "gvfs-open", "mimeopen", "handlr", "dex"}

# ---------------------------------------------------------------------------
# remembering answers


_cache: dict = {}
_DBS = ("/var/lib/pacman/local", "/var/lib/dpkg/status", "/var/lib/rpm", "/usr/lib/sysimage/rpm",
        "/var/lib/flatpak/app", "/var/lib/snapd/state.json", "/var/db/xbps", "/lib/apk/db/installed",
        "/nix/var/nix/profiles")


def _stamp(sysm: System, files=()) -> tuple:
    out = []
    home = "" if sysm.home == os.path.expanduser("~") else sysm.home
    for p in [sysm.p(d) for d in _DBS] + [os.path.join(flatpak_dir("user", home), "app")] + list(files):
        try:
            out.append(os.stat(p).st_mtime_ns)
        except OSError:
            out.append(0)
    return tuple(out)


def _key(app) -> tuple:
    return (app.id, app.base_path, app.source_path, app.exec)


def cached(app, sysm: Optional[System] = None) -> Optional[Details]:
    """The remembered details, if nothing has changed since, else None."""
    hit = _cache.get(_key(app))
    if hit is None:
        return None
    stamp, d = hit
    return d if stamp == _stamp(sysm or _default(), [d.path] if d.path else []) else None


_sys = None


def _default() -> System:
    global _sys
    if _sys is None:
        _sys = System()
    return _sys


# ---------------------------------------------------------------------------
# the quick part


def summary(app, sysm: Optional[System] = None) -> Details:
    sysm = sysm or _default()
    d = cached(app, sysm)
    if d is not None:
        return d
    d = _summary(app, sysm)
    _cache[_key(app)] = (_stamp(sysm, [d.path] if d.path else []), d)
    return d


def _program(app) -> str:
    """The first word of its command that's a file, made absolute."""
    try:
        words = shlex.split(app.exec)
    except ValueError:
        words = app.exec.split()
    import shutil
    for w in words:
        if "=" in w and not w.startswith("/"):
            continue        # env VAR=value
        if os.path.basename(w) in WRAPPERS:
            continue        # runs the next word: that's the app
        if os.path.basename(w) in OPENERS:
            return ""       # opens an address: some other app does the work
        p = w if os.path.isabs(w) else (shutil.which(w) or "")
        if p and os.path.isfile(p):
            return p
        if not w.startswith("-"):
            break
    return ""


def _keys(app) -> dict:
    try:
        with open(app.override_path or app.source_path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return {}
    keys = {}
    for line in text.split("\n[", 1)[0].splitlines():
        k, sep, v = line.partition("=")
        if sep and not line.startswith("#"):
            keys.setdefault(k.strip(), v.strip())
    keys["\0text"] = text
    return keys


def _made(app) -> str:
    """What kind of launcher App Entries made this, or ""."""
    keys = _keys(app)
    if app.source == "webapp" or keys.get("X-AppEntries-WebApp"):
        return "webapp"
    if not (app.created or keys.get("X-AppEntries-Created") == "true"):
        return ""
    spec = launchers.read_spec(keys.get("\0text", ""))
    return "commands" if spec is not None and spec.kind == "commands" else "program"


def _summary(app, sysm: System) -> Details:
    if app.id == APP_ID + ".desktop":
        return _self(sysm)
    made = _made(app)
    if made == "webapp":
        d = _webapp(app, sysm)
    elif made == "commands":
        d = _commands(app)
    else:
        d = _installed(app, sysm)
    if made:
        d.made = "appimage" if d.kind == "appimage" else made
        try:
            d.made_date = os.stat(app.override_path or app.source_path).st_mtime
        except OSError:
            pass
    return d


def _installed(app, sysm: System) -> Details:
    game = _game_launcher(app, sysm)
    if game is not None:
        return game
    wine = _wine(app, sysm)
    if wine is not None:
        return wine
    kind = uninstall.kind_of(app)
    if kind == "flatpak":
        return _flatpak(uninstall._flatpak_id(app), sysm)
    if kind == "snap":
        return _snap(uninstall._snap_name(app), sysm)
    if kind == "steam":
        return Details(kind="steam", manager="Steam", note="steam")
    if kind == "distrobox":
        box, _rest = uninstall._distrobox(app.exec)
        return Details(kind="distrobox", manager="Distrobox", package=box, note="distrobox")
    image = appimages.appimage_of(app.exec)
    if image:
        return _file(image, sysm, kind="appimage")
    # A package: the one that installed its entry, or else its program.
    for path in (app.base_path if app.system else "", _program(app)):
        if not path:
            continue
        m, pkg = pkgmanagers.owner_of(path, sysm.managers())
        if m is not None:
            return _package(m, pkg, sysm)
    prog = _program(app)
    if prog:
        return _file(prog, sysm, kind="file")
    return Details()


# -- App Entries itself, and launchers made with it -----------------------------


def _self(sysm) -> Details:
    pkg_dir = os.path.dirname(os.path.abspath(__file__))
    home = os.path.dirname(pkg_dir)
    d = Details(kind="self", manager="App Entries", version=VERSION, folder=home,
                scope="user" if home.startswith(sysm.home + os.sep) else "system",
                updates_from="GitHub: HypestHyper/AppEntries")
    d.size = uninstall.folder_size(pkg_dir)
    try:
        d.date, d.date_label = os.stat(os.path.join(pkg_dir, "__init__.py")).st_mtime, "updated"
    except OSError:
        pass
    return d


def _words(exec_line: str) -> list[str]:
    try:
        return shlex.split(exec_line)
    except ValueError:
        return exec_line.split()


def _browser_name(words: list[str]) -> str:
    names = {}
    for _bid, name, commands, flatpaks in webapps.BROWSERS:
        for c in list(commands) + list(flatpaks):
            names[c] = name
    for w in words:
        base = os.path.basename(w)
        if base in names:
            return names[base] + (" (Flatpak)" if base.count(".") >= 2 else "")
    return ""


def _webapp(app, sysm) -> Details:
    words = _words(app.exec)
    keys = _keys(app)
    d = Details(kind="made", scope="user")
    d.site = keys.get("X-AppEntries-WebApp") or next((w[len("--app="):] for w in words if w.startswith("--app=")), "")
    bid = keys.get("X-AppEntries-WebApp-Browser", "")
    named = next((name for b, name, _c, _f in webapps.BROWSERS if b == bid), "")
    d.browser = _browser_name(words) or named or (os.path.basename(words[0]) if words else "")
    # How the browser itself is installed, in a few words.
    b = _installed(app, sysm)
    if b.kind == "package":
        d.browser += f" ({b.manager} package {b.package})"
    elif b.kind == "flatpak":
        d.browser += f" ({b.package})" if "Flatpak" not in d.browser else ""
    profile = webapps.profile_of(app.exec)
    if profile and os.path.isdir(profile):
        d.folder, d.data_size = profile, uninstall.folder_size(profile)
    return d


def _commands(app) -> Details:
    d = Details(kind="made", scope="user")
    try:
        with open(app.override_path or app.source_path, encoding="utf-8", errors="replace") as f:
            spec = launchers.read_spec(f.read())
        d.shell = spec.shell if spec is not None else ""
    except OSError:
        pass
    return d


# -- packages -----------------------------------------------------------------


def _package(m, pkg: str, sysm: System) -> Details:
    if m.name == "pacman":
        return _pacman(pkg, sysm)
    if m.name == "apt":
        return _apt(pkg, sysm)
    if m.name in ("dnf", "zypper", "rpm-ostree", "rpm"):
        return _rpm(m, pkg, sysm)
    info = m.info(pkg)
    return Details(kind="package", manager=m.label, package=pkg, version=info.version, size=info.size,
                   foreign=info.foreign, scope="system")


def _fields(text: str, indented: bool = False) -> dict:
    """`Key : value` lines, with indented lines continuing the value. With
    `indented`, keys may be indented too (flatpak lines them up on the colon)."""
    fields, key = {}, None
    for line in text.splitlines():
        m = re.match(r"^\s*(\w[\w ]*?):\s?(.*)$" if indented else r"^(\S[^:]*?)\s*:\s?(.*)$", line)
        if m:
            key = m.group(1).strip()
            fields[key] = m.group(2).strip()
        elif key and line.startswith(" "):
            fields[key] += "\n" + line.strip()
    return fields


def _pacman(pkg, sysm):
    f = _fields(sysm.out(["pacman", "-Qi", pkg]))
    d = Details(kind="package", manager="pacman", package=pkg, version=f.get("Version", ""), scope="system")
    d.size = pkgmanagers._human_size(f.get("Installed Size", ""))
    d.foreign = sysm.out(["pacman", "-Qqm", pkg]).strip() == pkg
    d.repo = "foreign" if d.foreign else "distribution"
    reason = f.get("Install Reason", "")
    d.reason = "dependency" if "dependency" in reason.lower() else ("you" if reason else "")
    d.homepage = f.get("URL", "") if f.get("URL", "") != "None" else ""
    # The exact time is in pacman's own record; the printed date is a fallback.
    desc = sysm.p(f"/var/lib/pacman/local/{pkg}-{d.version}/desc")
    try:
        with open(desc, encoding="utf-8", errors="replace") as fh:
            m = re.search(r"%INSTALLDATE%\n(\d+)", fh.read())
        d.date = float(m.group(1)) if m else 0
    except OSError:
        d.date = _parse_date(f.get("Install Date", ""))
    d.date_label = "installed" if d.date else ""
    d.raw = f
    return d


def _parse_date(text: str) -> float:
    text = " ".join(text.split())
    for fmt in ("%a %b %d %H:%M:%S %Y", "%a %d %b %Y %H:%M:%S %Z", "%a %d %b %Y %I:%M:%S %p %Z",
                "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return time.mktime(time.strptime(text, fmt))
        except ValueError:
            continue
    return 0


def _apt(pkg, sysm):
    out = sysm.out(["dpkg-query", "-W", "-f", "${Version}\t${Installed-Size}\t${Architecture}\t${Homepage}\n",
                    pkg])
    parts = (out.splitlines()[0].split("\t") if out.strip() else []) + [""] * 4
    d = Details(kind="package", manager="apt", package=pkg, version=parts[0], scope="system", homepage=parts[3])
    d.size = int(parts[1]) * 1024 if parts[1].isdigit() else 0
    arch = parts[2]
    # Installed for something else? apt keeps that in extended_states.
    try:
        with open(sysm.p("/var/lib/apt/extended_states"), encoding="utf-8", errors="replace") as fh:
            for block in fh.read().split("\n\n"):
                b = _fields(block)
                if b.get("Package") == pkg and b.get("Auto-Installed") == "1":
                    d.reason = "dependency"
                    break
            else:
                d.reason = "you"
    except OSError:
        pass
    when, by = _apt_history(pkg, sysm)
    if when:
        d.date, d.date_label, d.by = when, "installed", by
    else:
        # The logs are gone: the date its file list was last written.
        for name in (f"{pkg}:{arch}.list", f"{pkg}.list"):
            try:
                d.date = os.stat(sysm.p("/var/lib/dpkg/info/" + name)).st_mtime
                d.date_label = "updated"
                break
            except OSError:
                continue
    return d


def _apt_history(pkg, sysm) -> tuple[float, str]:
    """(when, by whom) apt first installed it, from its history logs."""
    folder = sysm.p("/var/log/apt")
    try:
        names = [n for n in os.listdir(folder) if n.startswith("history.log")]
    except OSError:
        return 0, ""
    # Oldest first: history.log.9.gz … history.log.1.gz, history.log.
    def order(n):
        m = re.search(r"\.(\d+)", n)
        return -int(m.group(1)) if m else 0
    found = (0.0, "")
    pat = re.compile(r"(^|[ ,])" + re.escape(pkg) + r"(:[\w-]+)? \(")
    for n in sorted(names, key=order):
        path = os.path.join(folder, n)
        try:
            opener = gzip.open if n.endswith(".gz") else open
            with opener(path, "rt", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        for block in text.split("\n\n"):
            b = _fields(block)
            if pat.search(b.get("Install", "")):
                when = _parse_date(b.get("Start-Date", ""))
                by = re.sub(r"\s*\(\d+\)$", "", b.get("Requested-By", ""))
                if when and not found[0]:
                    found = (when, by)
        if found[0]:
            break
    return found


def _rpm(m, pkg, sysm):
    out = sysm.out(["rpm", "-q", "--qf", "%{VERSION}-%{RELEASE}\\t%{INSTALLTIME}\\t%{SIZE}\\t%{VENDOR}\\t%{URL}\\n",
                    pkg])
    parts = (out.splitlines()[0].split("\t") if out.strip() else []) + [""] * 5
    d = Details(kind="package", manager=m.label, package=pkg, version=parts[0], scope="system",
                homepage="" if parts[4] == "(none)" else parts[4])
    d.date = float(parts[1]) if parts[1].isdigit() else 0
    d.date_label = "installed" if d.date else ""
    d.size = int(parts[2]) if parts[2].isdigit() else 0
    d.repo = "" if parts[3] in ("", "(none)") else parts[3]
    return d


# -- Flatpak and Snap ---------------------------------------------------------


def flatpak_installations(root: str = "") -> list[tuple[str, str]]:
    """Flatpak installations besides the user's and the system's (an SD card,
    say), from /etc/flatpak/installations.d: [(name, folder)]."""
    import configparser
    import glob
    out = []
    for conf in sorted(glob.glob(root + "/etc/flatpak/installations.d/*.conf")):
        cp = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            cp.read(conf, encoding="utf-8")
        except (OSError, configparser.Error):
            continue
        for sec in cp.sections():
            m = re.fullmatch(r'Installation\s+"([^"]+)"', sec.strip())
            path = cp.get(sec, "Path", fallback="").strip()
            if m and path and m.group(1) not in ("user", "system", "default"):
                out.append((m.group(1), path))
    return out


def flatpak_dir(scope: str, home: str = "", env=None, root: str = "") -> str:
    """The folder a Flatpak installation keeps its apps in: "user", "system"
    or the name of another installation. Follows FLATPAK_USER_DIR,
    XDG_DATA_HOME and FLATPAK_SYSTEM_DIR the way Flatpak does; a home folder
    given here (tests, another root) wins over the environment."""
    env = os.environ if env is None else env
    if scope == "user":
        if home:
            return os.path.join(home, ".local/share/flatpak")
        if env.get("FLATPAK_USER_DIR"):
            return env["FLATPAK_USER_DIR"]
        data = env.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local/share")
        return os.path.join(data, "flatpak")
    if scope == "system":
        return root + (env.get("FLATPAK_SYSTEM_DIR") or "/var/lib/flatpak")
    for name, path in flatpak_installations(root):
        if name == scope:
            return root + path
    return ""


def _flatpak(fid, sysm):
    f = _fields(sysm.out(["flatpak", "info", fid]), indented=True)
    d = Details(kind="flatpak", manager="Flatpak", package=fid, version=f.get("Version", ""))
    d.repo = f.get("Origin", "")
    d.scope = "user" if f.get("Installation", "") == "user" else "system"
    d.size = pkgmanagers._human_size(f.get("Installed", "").replace("\xa0", " "))
    d.runtime = f.get("Runtime", "")
    inst = f.get("Installation", "")
    named = inst if inst not in ("", "user", "system", "default") else ""
    home = "" if sysm.home == os.path.expanduser("~") else sysm.home
    base = flatpak_dir(named or d.scope, home, root=sysm.root)
    ref = f.get("Ref", "")
    parts = ref.split("/")
    if len(parts) == 4:
        try:
            d.date = os.stat(os.path.join(base, "app", fid, parts[2], parts[3], "active", "deploy")).st_mtime
            d.date_label = "updated"
        except OSError:
            pass
    d.raw = f
    return d


def _snap(name, sysm):
    out = sysm.out(["snap", "list", name])
    rows = [l.split() for l in out.splitlines()[1:] if l.strip()]
    d = Details(kind="snap", manager="Snap", package=name, scope="system")
    if rows:
        row = rows[0] + [""] * 6
        d.version, rev, tracking, d.publisher = row[1], row[2], row[3], row[4].rstrip("*✓")
        d.repo = tracking
        try:
            d.size = os.stat(sysm.p(f"/var/lib/snapd/snaps/{name}_{rev}.snap")).st_size
        except OSError:
            pass
        try:
            d.date = os.stat(sysm.p(f"/snap/{name}/{rev}")).st_mtime
            d.date_label = "updated"
        except OSError:
            pass
    try:
        with open(sysm.p(f"/snap/{name}/current/meta/snap.yaml"), encoding="utf-8", errors="replace") as fh:
            m = re.search(r"^base:\s*(\S+)", fh.read(), flags=re.MULTILINE)
        if m:
            d.raw["base"] = m.group(1)
    except OSError:
        pass
    return d


# -- programs that are just a file --------------------------------------------


SHARED_DIRS = ("/usr/bin", "/bin", "/usr/sbin", "/sbin", "/usr/local/bin", "/usr/local/sbin", "/usr/games",
               "/opt/bin", "/snap/bin", "/usr/lib", "/usr/libexec", "/usr/share", "/usr/local/share", "/usr/local/lib",
               "/opt", "/tmp")


def _shared(folder: str, home: str) -> bool:
    """A folder many programs share, so its size says nothing about one app."""
    folder = folder.rstrip("/") or "/"
    shared = list(SHARED_DIRS) + [os.path.join(home, p) for p in
                                  (".local/bin", "bin", ".local/share", ".local", "Applications", "AppImages",
                                   "Downloads", "Desktop", ".local/share/applications", "")]
    return folder in [s.rstrip("/") for s in shared]


def real_program(path: str, depth: int = 0) -> str:
    """What a program really is: links followed, and for a small start
    script, the program or folder it starts (like App Entries' own)."""
    path = os.path.realpath(path)
    if depth > 2 or not os.path.isfile(path):
        return path
    try:
        if os.path.getsize(path) > 16384:
            return path
        with open(path, "rb") as f:
            text = f.read(16384)
    except OSError:
        return path
    if not text.startswith(b"#!"):
        return path
    body = text.decode("utf-8", "replace").split("\n", 1)[-1]
    for m in re.finditer(r"(?<![\w$])(/[\w.+@/-]+)", body):
        cand = m.group(1).rstrip("/")
        if not os.path.exists(cand) or os.path.realpath(cand) == path:
            continue
        if os.path.dirname(cand) in ("/bin", "/usr/bin", "/usr/local/bin") or cand in ("/bin", "/usr/bin", "/dev/null"):
            continue        # an interpreter or a tool, not the app
        return real_program(cand, depth + 1) if os.path.isfile(cand) else cand
    return path


def _own_folder(path: str, home: str) -> str:
    """The folder an app lives in on its own (/opt/thing, ~/Apps/Thing), or ""."""
    folder = path if os.path.isdir(path) else os.path.dirname(path)
    if os.path.basename(folder) in ("bin", "lib", "libexec"):
        folder = os.path.dirname(folder)
    # A Python environment inside the app's folder (iridia/venv): the app's folder.
    if os.path.basename(folder) in ("venv", ".venv", "env", ".env") and not _shared(os.path.dirname(folder), home):
        folder = os.path.dirname(folder)
    if _shared(folder, home) or folder in ("/", home):
        return ""
    return folder


def _file(path, sysm, kind="file"):
    d = Details(kind=kind, path=path, scope="user" if path.startswith(sysm.home + os.sep) else "system")
    try:
        st = os.stat(path)
        d.size, d.date, d.date_label = st.st_size, st.st_mtime, "file"
    except OSError:
        pass
    if kind == "file":
        real = real_program(path)
        folder = _own_folder(real, sysm.home)
        if folder:
            d.folder, d.size = folder, uninstall.folder_size(folder)
        elif real != path and os.path.isfile(real):
            d.size = os.path.getsize(real)
        _python_or_git(d, real, sysm.home)
        if not d.project and os.path.dirname(real) in [os.path.join(sysm.home, b) for b in OWN_BIN]:
            # Put here by an install script: the git copy it was built from, if it's still around.
            name = os.path.basename(real)
            checkout = source_checkout([name, name.split("-")[0]], sysm.home)
            if checkout:
                _c, remote = git_remote(checkout + "/", "/")
                d.raw["checkout"] = checkout
                d.installer = "built"
                if remote:
                    d.project = remote
                    d.updates_from = github_of(remote) or remote
    d.origin = download_origin(path)
    d.raw["update_info"] = update_info(path) if kind == "appimage" else ""
    d.updates_from = d.updates_from or (appimage_updates(path) if kind == "appimage" else "")
    if not d.updates_from:
        d.updates_from = github_of(d.origin)
    return d


def download_origin(path: str) -> str:
    """The web address a browser saved the file from, if it noted one."""
    for attr in ("user.xdg.origin.url", "user.xdg.referrer.url"):
        try:
            return os.getxattr(path, attr).decode("utf-8", "replace").strip("\0 ")
        except (OSError, AttributeError):
            continue
    return ""


def github_of(url: str) -> str:
    m = re.match(r"https?://(?:www\.)?github\.com/([\w.-]+)/([\w.-]+)", url or "")
    return f"GitHub: {m.group(1)}/{m.group(2)}" if m else ""


def update_info(path: str) -> str:
    """An AppImage's update information (its .upd_info section), as written."""
    return elf_section(path, ".upd_info").split(b"\0", 1)[0].decode("utf-8", "replace").strip()


def appimage_updates(path: str) -> str:
    """Where an AppImage says its updates come from, e.g. "GitHub: owner/repo", or ""."""
    info = update_info(path)
    if not info:
        return ""
    parts = info.split("|")
    if parts[0] in ("gh-releases-zsync", "gh-releases-direct") and len(parts) >= 3:
        return f"GitHub: {parts[1]}/{parts[2]}"
    if parts[0] == "zsync" and len(parts) >= 2:
        m = re.match(r"https?://([^/]+)", parts[1])
        return m.group(1) if m else ""
    return ""


def elf_section(path: str, name: str, limit: int = 1 << 16) -> bytes:
    """The bytes of one section of a 64- or 32-bit ELF file, or b""."""
    try:
        with open(path, "rb") as f:
            head = f.read(64)
            if head[:4] != b"\x7fELF":
                return b""
            is64, little = head[4] == 2, head[5] == 1
            e = "<" if little else ">"
            if is64:
                shoff, = struct.unpack_from(e + "Q", head, 0x28)
                shentsize, shnum, shstrndx = struct.unpack_from(e + "HHH", head, 0x3A)
            else:
                shoff, = struct.unpack_from(e + "I", head, 0x20)
                shentsize, shnum, shstrndx = struct.unpack_from(e + "HHH", head, 0x2E)
            if not shoff or shnum > 4096:
                return b""

            def header(i):
                f.seek(shoff + i * shentsize)
                raw = f.read(shentsize)
                if is64:
                    nm, _t, _fl, _a, off, size = struct.unpack_from(e + "IIQQQQ", raw)
                else:
                    nm, _t, _fl, _a, off, size = struct.unpack_from(e + "IIIIII", raw)
                return nm, off, size

            _n, str_off, str_size = header(shstrndx)
            f.seek(str_off)
            names = f.read(min(str_size, limit))
            for i in range(shnum):
                nm, off, size = header(i)
                if names[nm:names.find(b"\0", nm)] == name.encode():
                    f.seek(off)
                    return f.read(min(size, limit))
    except (OSError, struct.error, ValueError):
        pass
    return b""


# ---------------------------------------------------------------------------
# the slower part: what it needs and what needs it


def dependencies(app, sysm: Optional[System] = None) -> Details:
    sysm = sysm or _default()
    d = summary(app, sysm)
    if d.full:
        return d
    try:
        if d.kind == "package" and d.manager == "pacman":
            _pacman_deps(d, sysm)
        elif d.kind == "package" and d.manager == "apt":
            _apt_deps(d, sysm)
        elif d.kind == "package" and d.manager in ("dnf", "zypper", "rpm-ostree", "rpm"):
            _rpm_deps(d, sysm)
        elif d.kind == "flatpak":
            _flatpak_deps(d, sysm)
        elif d.kind == "snap" and d.raw.get("base"):
            d.depends = [Dep(d.raw["base"])]
    finally:
        d.full = True
    return d


def _names(text: str) -> list[str]:
    if not text or text.strip() == "None":
        return []
    return [re.split(r"[<>=]", w, maxsplit=1)[0] for w in text.split()]


def _pacman_deps(d, sysm):
    f = d.raw
    d.depends = [Dep(n) for n in _names(f.get("Depends On", ""))]
    d.required_by = _names(f.get("Required By", ""))
    for line in f.get("Optional Deps", "").split("\n"):
        line = line.strip()
        if not line or line == "None":
            continue
        installed = line.endswith("[installed]")
        line = line.removesuffix("[installed]").strip()
        if not re.match(r"^[\w@.+-]+(?:[<>=]+\S+)?:", line) and d.optional:
            # A long description carried on to the next line.
            d.optional[-1].why += " " + line
            d.optional[-1].installed = d.optional[-1].installed or installed
            continue
        name, _sep, why = line.partition(":")
        d.optional.append(Dep(re.split(r"[<>=]", name.strip(), maxsplit=1)[0], installed, why.strip()))


def _apt_list(text: str) -> list[str]:
    """`a (>= 1), b | c` -> ["a", "b or c"]."""
    out = []
    for item in text.split(","):
        alts = [re.sub(r"\s*\(.*?\)|:\w+$", "", a).strip() for a in item.split("|")]
        alts = [a for a in alts if a]
        if alts:
            out.append(" or ".join(alts))
    return out


def _dpkg_status(sysm) -> dict:
    """Every installed package's fields, read from dpkg's own record (far
    quicker than asking apt-cache)."""
    try:
        with open(sysm.p("/var/lib/dpkg/status"), encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return {}
    out = {}
    for block in text.split("\n\n"):
        f = _fields(block)
        if f.get("Package") and f.get("Status", "").endswith(" installed"):
            out[f["Package"]] = f
    return out


def _apt_deps(d, sysm):
    status = _dpkg_status(sysm)
    me = status.get(d.package, {})
    needs = _apt_list(me.get("Pre-Depends", "")) + _apt_list(me.get("Depends", ""))
    extra = _apt_list(me.get("Recommends", "")) + _apt_list(me.get("Suggests", ""))
    d.depends = [Dep(x, any(n in status for n in x.split(" or "))) for x in needs]
    d.optional = [Dep(x, any(n in status for n in x.split(" or "))) for x in extra]
    d.required_by = sorted(name for name, f in status.items() if name != d.package and any(
        d.package in x.split(" or ") for x in _apt_list(f.get("Pre-Depends", "")) + _apt_list(f.get("Depends", ""))))


def origin(app, sysm: Optional[System] = None) -> Details:
    """Fills in where an apt package came from (apt-cache takes about a
    second, so it's asked after the summary is shown)."""
    sysm = sysm or _default()
    d = summary(app, sysm)
    if d.kind != "package" or d.manager != "apt" or d.repo:
        return d
    lines = sysm.out(["apt-cache", "policy", d.package]).splitlines()
    sources, mine = [], False
    for line in lines:
        if line.startswith(" ***"):
            mine = True
        elif mine and re.match(r"^\s+\d+ ", line):
            sources.append(line.split(None, 1)[1].strip())
        elif mine:
            break
    repos = [x for x in sources if not x.startswith("/")]
    if repos:
        words = repos[0].split()
        url = re.sub(r"^\w+://", "", words[0]).rstrip("/")
        d.repo = f"{url} ({words[1]})" if len(words) > 1 else url
    elif sources:
        d.repo = "local"
    else:
        d.repo = "unknown"
    return d


def _rpm_deps(d, sysm):
    caps = [c.strip() for c in sysm.out(["rpm", "-q", "--requires", d.package]).splitlines()
            if c.strip() and not c.startswith("rpmlib(")]
    caps = [re.split(r"\s+[<>=]", c, maxsplit=1)[0] for c in caps]
    if caps:
        prov = sysm.out(["rpm", "-q", "--whatprovides", "--qf", "%{NAME}\\n"] + caps)
        names = [l.strip() for l in prov.splitlines() if l.strip() and " " not in l.strip()]
        d.depends = [Dep(n) for n in dict.fromkeys(names) if n != d.package]
    need = sysm.out(["rpm", "-q", "--whatrequires", "--qf", "%{NAME}\\n", d.package])
    d.required_by = list(dict.fromkeys(l.strip() for l in need.splitlines()
                                       if l.strip() and " " not in l.strip()))


def _flatpak_deps(d, sysm):
    if d.runtime:
        d.depends = [Dep(d.runtime)]
        f = _fields(sysm.out(["flatpak", "info", d.runtime]), indented=True)
        d.runtime_size = pkgmanagers._human_size(f.get("Installed", "").replace("\xa0", " "))
        rows = sysm.out(["flatpak", "list", "--app", "--columns=application,runtime"]).splitlines()
        d.shared_with = sum(1 for r in rows if r.split("\t")[-1].strip() == d.runtime
                            and r.split("\t")[0].strip() != d.package)


# ---------------------------------------------------------------------------
# apps installed with pip, pipx or uv, or from a git checkout


def _venv_of(path: str) -> str:
    """The Python environment a program is in (the folder with pyvenv.cfg), or ""."""
    folder = path if os.path.isdir(path) else os.path.dirname(path)
    for _ in range(3):
        if os.path.isfile(os.path.join(folder, "pyvenv.cfg")):
            return folder
        folder = os.path.dirname(folder)
    return ""


def _dists(venv: str):
    """(name, version, direct_url) of each package installed in an environment."""
    import glob
    import json
    for info in glob.glob(os.path.join(venv, "lib", "python*", "site-packages", "*.dist-info")):
        name, version, url, editable = "", "", "", False
        try:
            with open(os.path.join(info, "METADATA"), encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.startswith("Name:"):
                        name = line.split(":", 1)[1].strip()
                    elif line.startswith("Version:"):
                        version = line.split(":", 1)[1].strip()
                    elif not line.strip():
                        break
        except OSError:
            continue
        try:
            with open(os.path.join(info, "direct_url.json"), encoding="utf-8") as f:
                du = json.load(f)
            url = du.get("url", "")
            editable = bool((du.get("dir_info") or {}).get("editable"))
        except (OSError, ValueError, AttributeError):
            pass
        yield name, version, url, editable


def git_remote(start: str, stop: str) -> tuple[str, str]:
    """(the checkout's folder, its origin's address) for a folder inside a git
    checkout, looking a few folders up but not above `stop`."""
    folder = start if os.path.isdir(start) else os.path.dirname(start)
    for _ in range(5):
        if folder in ("/", stop, os.path.dirname(stop)):
            break
        cfg = os.path.join(folder, ".git", "config")
        if os.path.isfile(cfg):
            try:
                with open(cfg, encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                return folder, ""
            remotes = re.findall(r'\[remote "([^"]+)"\]([^\[]*)', text)
            remotes.sort(key=lambda r: r[0] != "origin")
            for _name, body in remotes:
                m = re.search(r"^\s*url\s*=\s*(\S+)", body, flags=re.MULTILINE)
                if m:
                    return folder, _https(m.group(1))
            return folder, ""
        folder = os.path.dirname(folder)
    return "", ""


def _https(url: str) -> str:
    """git@github.com:o/r.git and the like as https://github.com/o/r."""
    url = re.sub(r"^git\+", "", url)
    m = re.match(r"^(?:ssh://)?git@github\.com[:/](.+?)(?:\.git)?/?$", url)
    if m:
        return "https://github.com/" + m.group(1)
    return re.sub(r"\.git/?$", "", url)


def _python_or_git(d: Details, real: str, home: str) -> None:
    """Fill in how an app was installed with pip, pipx or uv, or from a git
    checkout, the GitHub project it came from, and the command that updates it."""
    venv = _venv_of(real)
    if venv:
        prog = os.path.basename(d.path).lower().replace("_", "-")
        tools = {"pip", "setuptools", "wheel", "uv", "pipx"}
        dists = [x for x in _dists(venv) if x[0].lower() not in tools]

        def fit(x):
            # The package the program belongs to: named like it, else one installed from an address.
            n = x[0].lower().replace("_", "-")
            return (not (n and (prog.startswith(n) or n.startswith(prog.split("-")[0]))), not x[2])
        dists.sort(key=fit)
        name, version, url, editable = dists[0] if dists else ("", "", "", False)
        d.version = d.version or version
        d.package = name
        rel = os.path.relpath(venv, home)
        python = os.path.join(venv, "bin", "python")
        if rel.startswith(".local/share/pipx/venvs/"):
            d.installer, d.update_cmd = "pipx", [["pipx", "upgrade", os.path.basename(venv)]]
        elif rel.startswith(".local/share/uv/tools/"):
            d.installer, d.update_cmd = "uv", [["uv", "tool", "upgrade", os.path.basename(venv)]]
        else:
            d.installer = "pip"
        if url.startswith("file://"):
            # Installed from a folder (often a git checkout): update that, then reinstall.
            src = url[len("file://"):]
            checkout, remote = git_remote(src + "/", "/")
            if remote:
                d.project = remote
                pull = [["git", "-C", checkout, "pull"]]
                if d.installer == "pip" and not editable:
                    pull.append([python, "-m", "pip", "install", "--upgrade", checkout])
                d.update_cmd = d.update_cmd if d.installer != "pip" else pull
        elif url:
            d.project = _https(url)
            if d.installer == "pip" and name:
                d.update_cmd = [[python, "-m", "pip", "install", "--upgrade", "git+" + d.project if
                                 "github.com" in d.project else name]]
        elif d.installer == "pip" and name:
            d.update_cmd = [[python, "-m", "pip", "install", "--upgrade", name]]
    if not d.project:
        checkout, remote = git_remote(real, home)
        if remote:
            d.installer = d.installer or "git"
            d.project = remote
            if not d.update_cmd:
                d.update_cmd = [["git", "-C", checkout, "pull"]]
    if d.project and not d.updates_from:
        d.updates_from = github_of(d.project) or d.project


# ---------------------------------------------------------------------------
# games and apps another launcher installed and starts


GAME_LAUNCHERS = {
    # name: (how it's called, address schemes, programs, Flatpak IDs)
    "heroic": ("Heroic Games Launcher", ("heroic",), ("heroic", "heroic-games-launcher"),
               ("com.heroicgameslauncher.hgl",)),
    "lutris": ("Lutris", ("lutris",), ("lutris",), ("net.lutris.Lutris",)),
    "bottles": ("Bottles", ("bottles",), ("bottles-cli", "bottles"), ("com.usebottles.bottles",)),
    "itch": ("itch", ("itch",), ("itch", "kitch"), ("io.itch.itch",)),
    "minigalaxy": ("Minigalaxy", ("minigalaxy",), ("minigalaxy",), ("io.github.sharkwouter.Minigalaxy",)),
    "steam": ("Steam", ("steam",), ("steam",), ("com.valvesoftware.Steam",)),
    "waydroid": ("Waydroid", (), ("waydroid",), ()),
    "toolbox": ("JetBrains Toolbox", (), ("jetbrains-toolbox",), ()),
}
GAMES = {"heroic", "lutris", "itch", "minigalaxy", "steam"}
TOOLBOX_APPS = "/JetBrains/Toolbox/apps/"


def managed_key(app) -> tuple[str, str]:
    """(launcher key, its argument) for an app another app installed and
    looks after (Heroic, Lutris, Waydroid, JetBrains Toolbox…), or ("", "")."""
    words = _words(app.exec)
    key, arg = _launcher_of(words)
    if key == "waydroid":
        arg = words[words.index("launch") + 1] if "launch" in words and words.index("launch") + 1 < len(words) else ""
    elif key == "bottles":
        arg = _option(words, ("-b", "--bottle"))
    if key:
        return key, arg
    prog = _program(app)
    if prog and TOOLBOX_APPS in real_program(prog):
        return "toolbox", ""
    return "", ""


def _option(words: list[str], names) -> str:
    for i, w in enumerate(words):
        for n in names:
            if w == n and i + 1 < len(words):
                return words[i + 1]
            if w.startswith(n + "="):
                return w.split("=", 1)[1]
    return ""
HEROIC_STORES = {"legendary": "Epic Games Store", "gog": "GOG", "nile": "Amazon Games", "sideload": "added by hand"}


def _launcher_of(words: list[str]) -> tuple[str, str]:
    """(launcher key, the address or argument it was given) for a command
    that hands a game to a game launcher, or ("", "")."""
    for i, w in enumerate(words):
        scheme = w.split(":", 1)[0].lower() if ":" in w and "/" not in w.split(":", 1)[0] else ""
        base = os.path.basename(w)
        for key, (_name, schemes, programs, flatpaks) in GAME_LAUNCHERS.items():
            if scheme in schemes:
                return key, w
            if base in programs or w in flatpaks:
                rest = [x for x in words[i + 1:] if not x.startswith("-")]
                return key, rest[0] if rest else ""
    return "", ""


def _json(path: str):
    import json
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _text(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def bottle_folder(home: str, name: str) -> Optional[str]:
    """A bottle's folder, "" if there's no such bottle, or None if that can't
    be told (its drive isn't there, say)."""
    bases, unsure = [], not name
    for data in (os.path.join(home, ".local/share/bottles"),
                 os.path.join(home, ".var/app/com.usebottles.bottles/data/bottles")):
        bases.append(os.path.join(data, "bottles"))
        m = re.search(r"^custom_bottles_path: *(.+)$", _text(os.path.join(data, "data.yml")), re.MULTILINE)
        custom = m.group(1).strip(" '\"") if m else ""
        if os.path.isabs(custom):
            bases.append(custom)
            unsure = unsure or not os.path.isdir(custom)
    bases = [b for b in bases if os.path.isdir(b)]
    for base in bases:
        for sub in sorted(os.listdir(base)):
            folder = os.path.join(base, sub)
            m = re.search(r"^Name: *(.+)$", _text(os.path.join(folder, "bottle.yml")), re.MULTILINE)
            if name and os.path.isdir(folder) and name in (sub, m.group(1).strip(" '\"") if m else ""):
                return folder
            # A bottle kept somewhere else, which this only points to.
            unsure = unsure or os.path.exists(os.path.join(folder, "placeholder.yml"))
    return None if unsure or not bases else ""


def bottle_programs(folder: str) -> Optional[dict[str, str]]:
    """{name: path} of the programs a bottle lists, or None if it can't be read."""
    text = _text(os.path.join(folder, "bottle.yml"))
    if "External_Programs:" not in text:
        return None
    m = re.search(r"^External_Programs:\n((?: +.*\n?)+)", text, re.MULTILINE)
    if not m:
        return {}
    # shortcut: reads only the YAML Bottles writes, use a YAML parser if more of the file is needed.
    body = re.sub(r"\n +(?! |['\"]?[\w-]+['\"]?:(?:\s|$)|- )", " ", m.group(1))   # join wrapped lines
    indent = len(body) - len(body.lstrip(" "))
    found: dict[str, str] = {}
    for block in re.split(rf"^ {{{indent}}}(?! )", body, flags=re.MULTILINE):
        got = {}
        for key, value in re.findall(r"^ +(name|path): (.*)$", block, re.MULTILINE):
            value = value.strip()
            got[key] = value[1:-1].replace("''", "'") if value.startswith("'") else value
        if "name" in got:
            found.setdefault(got["name"].strip('"'), got.get("path", ""))
    return found


def _heroic_dirs(home: str) -> list[str]:
    return [os.path.join(home, ".config", "heroic"),
            os.path.join(home, ".var", "app", "com.heroicgameslauncher.hgl", "config", "heroic")]


def heroic_target(address: str) -> tuple[str, str]:
    """(app name, runner) from heroic://launch?appName=…&runner=… or the older
    heroic://launch/runner/name."""
    from urllib.parse import parse_qs, urlparse
    url = urlparse(address)
    parts = [p for p in url.path.split("/") if p]
    if parts:
        return parts[-1], parts[-2] if len(parts) > 1 else ""
    q = parse_qs(url.query)
    return (q.get("appName") or [""])[0], (q.get("runner") or [""])[0]


def _heroic_game(home: str, app_name: str, runner: str) -> Optional[dict]:
    """What Heroic's own records say about one game: path, version. {} if it
    isn't installed, None if there are no records to tell."""
    known = False
    for base in _heroic_dirs(home):
        if runner == "legendary":
            for p in (os.path.join(base, "legendaryConfig", "legendary", "installed.json"),
                      os.path.join(os.path.dirname(base), "legendary", "installed.json")):
                data = _json(p)
                known = known or data is not None
                g = data.get(app_name) if isinstance(data, dict) else None
                if g:
                    return {"path": g.get("install_path", ""), "version": g.get("version", ""),
                            "title": g.get("title", "")}
            # Epic games another store installs (EA, say): [[name, platform]].
            other = _json(os.path.join(base, "legendaryConfig", "legendary", "third-party-installed.json"))
            if any(isinstance(g, list) and g[:1] == [app_name] for g in other or []):
                return {"path": "", "version": ""}
        elif runner == "gog":
            data = _json(os.path.join(base, "gog_store", "installed.json"))
            known = known or data is not None
            for g in data.get("installed", []) if isinstance(data, dict) else []:
                if g.get("appName") == app_name:
                    return {"path": g.get("install_path", ""), "version": g.get("version", "")}
        elif runner == "nile":
            data = _json(os.path.join(base, "nile_config", "nile", "installed.json"))
            known = known or data is not None
            for g in data if isinstance(data, list) else []:
                if g.get("id") == app_name:
                    return {"path": g.get("path", ""), "version": g.get("version", "")}
        elif runner == "sideload":
            data = _json(os.path.join(base, "sideload_apps", "library.json"))
            known = known or data is not None
            for g in data.get("games", []) if isinstance(data, dict) else []:
                if g.get("app_name") == app_name:
                    return {"path": os.path.dirname(g.get("install", {}).get("executable", "")), "version": ""}
    return {} if known else None


def lutris_target(address: str) -> str:
    """The game ID or name in lutris:rungameid/12 or lutris:rungame/name
    (a launch configuration may follow)."""
    m = re.search(r"rungame(?:id)?/([^/\s]+)", address)
    return m.group(1) if m else ""


def _lutris_game(home: str, game_id: str) -> Optional[dict]:
    """What Lutris' database says about one game. {} if it isn't there, None
    if there's no database to tell. Lutris keeps games it uninstalled, `gone`."""
    import sqlite3
    found = None
    for db, cache in ((os.path.join(home, ".local", "share", "lutris", "pga.db"),
                       os.path.join(home, ".cache", "lutris")),
                      (os.path.join(home, ".var", "app", "net.lutris.Lutris", "data", "lutris", "pga.db"),
                       os.path.join(home, ".var", "app", "net.lutris.Lutris", "cache", "lutris"))):
        if not os.path.isfile(db):
            continue
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1)
            con.row_factory = sqlite3.Row
            try:
                col = "id" if game_id.isdigit() else "slug"
                rows = con.execute(f"SELECT * FROM games WHERE {col} = ? ORDER BY installed DESC",
                                   (int(game_id) if game_id.isdigit() else game_id,)).fetchall()
            finally:
                con.close()
        except sqlite3.Error:
            continue
        found = found or {}
        if rows and (not found or rows[0]["installed"]):
            row = rows[0]
            # Where Lutris itself looks to tell whether a game's files are there.
            paths = _json(os.path.join(cache, "game-paths.json"))
            found = {"path": row["directory"] or "", "installed": row["installed_at"] or 0,
                     "runner": row["runner"] or "", "platform": row["platform"] or "", "gone": not row["installed"],
                     "target": (paths.get(str(row["id"])) or "") if isinstance(paths, dict) else ""}
            if row["installed"]:
                break
    return found


def _game_launcher(app, sysm) -> Optional[Details]:
    words = _words(app.exec)
    key, arg = managed_key(app)
    if not key or (key == "steam" and uninstall.kind_of(app) == "steam"):
        return None
    name = GAME_LAUNCHERS[key][0]
    d = Details(kind="managed", manager=name, note="managed", scope="user")
    info = {}
    if key == "heroic":
        app_name, runner = heroic_target(arg)
        d.package, d.store = app_name, HEROIC_STORES.get(runner, runner)
        info = _heroic_game(sysm.home, app_name, runner) or {}
    elif key == "lutris":
        d.package = lutris_target(arg)
        if d.package:
            info = _lutris_game(sysm.home, d.package) or {}
            if info.get("installed"):
                d.date, d.date_label = float(info["installed"]), "installed"
            d.store = info.get("runner", "")
    elif key == "waydroid":
        d.package, d.store = arg, "Android app"
    elif key == "bottles":
        d.package = arg
        d.raw["program"] = _option(words, ("-p", "--program"))
        info = {"path": bottle_folder(sysm.home, arg) or ""}
    elif key == "toolbox":
        real = real_program(_program(app))
        top = real[:real.index(TOOLBOX_APPS) + len(TOOLBOX_APPS)]
        folder = os.path.join(top, real[len(top):].split("/", 1)[0])
        d.package = os.path.basename(folder)
        info = {"path": folder}
        for root in (folder, os.path.dirname(os.path.dirname(real))):
            meta = _json(os.path.join(root, "product-info.json"))
            if isinstance(meta, dict):
                info["version"] = meta.get("version", "")
                break
    else:
        d.package = arg
    path = info.get("path", "")
    if path and os.path.isdir(path):
        d.folder, d.size = path, uninstall.folder_size(path)
        d.scope = "user" if path.startswith(sysm.home + os.sep) else "system"
    d.version = info.get("version", "")
    return d


# ---------------------------------------------------------------------------
# what a Flatpak can reach


SOCKETS = {
    "wayland": ("Wayland display", False), "x11": ("X11 display (less shut off from other apps)", True),
    "fallback-x11": ("X11 display, only when Wayland isn't there", False),
    "pulseaudio": ("Sound, and the microphone", False), "pipewire": ("PipeWire (sound and screen sharing)", False),
    "cups": ("Printing", False), "pcsc": ("Smart cards", False), "ssh-auth": ("Your SSH key agent", True),
    "gpg-agent": ("Your GPG key agent", True), "session-bus": ("Every app on your desktop session (full D-Bus)", True),
    "system-bus": ("System services (full system D-Bus)", True), "inherit-wayland-socket": ("Wayland display", False),
}
DEVICES = {
    "dri": ("Graphics acceleration", False), "all": ("All devices: webcams, controllers, USB and more", True),
    "kvm": ("Virtual machines (KVM)", False), "input": ("Input devices such as game controllers", False),
    "usb": ("USB devices", True), "shm": ("Shared memory", False),
}
SHARED = {"network": ("The internet and your network", False), "ipc": None}
FOLDERS = {
    "host": ("All files on the computer", True), "host-os": ("The system's programs and libraries", False),
    "host-etc": ("The system's settings in /etc", False), "home": ("Your whole home folder", True),
    "xdg-download": "Downloads", "xdg-documents": "Documents", "xdg-music": "Music", "xdg-pictures": "Pictures",
    "xdg-videos": "Videos", "xdg-desktop": "Desktop", "xdg-public-share": "Public", "xdg-templates": "Templates",
    "xdg-config": "~/.config", "xdg-data": "~/.local/share", "xdg-cache": "~/.cache", "xdg-run": "runtime files",
}


@dataclass
class Permission:
    group: str          # network, display, sound, devices, files, other
    text: str
    wide: bool = False  # reaches a lot: worth a look


def _keyfile(text: str) -> dict:
    out, group = {}, ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            group = line[1:-1]
            out.setdefault(group, {})
        elif "=" in line and group:
            k, v = line.split("=", 1)
            out[group][k.strip()] = v.strip()
    return out


def _merge(base: list[str], extra: list[str]) -> list[str]:
    """Overrides add items, and take them away with a leading !."""
    items = list(dict.fromkeys(x for x in base if x and not x.startswith("!")))
    for x in extra:
        if not x:
            continue
        if x.startswith("!"):
            items = [i for i in items if i.split(":")[0] != x[1:].split(":")[0]]
        elif x not in items:
            items.append(x)
    return items


def flatpak_permissions(fid: str, sysm: Optional[System] = None) -> list[Permission]:
    """What a Flatpak can reach, with your own and system-wide overrides
    (the changes Flatseal makes) applied."""
    sysm = sysm or _default()
    raw = sysm.out(["flatpak", "info", "--show-permissions", fid])
    if not raw.strip():
        raise RuntimeError(f"flatpak didn't say what {fid} can reach.")
    ctx = _keyfile(raw).get("Context", {})
    for scope in ("--system", "--user"):
        over = _keyfile(sysm.out(["flatpak", "override", scope, "--show", fid])).get("Context", {})
        for key in set(ctx) | set(over):
            ctx[key] = ";".join(_merge(ctx.get(key, "").split(";"), over.get(key, "").split(";")))
    out = []
    for item in ctx.get("shared", "").split(";"):
        what = SHARED.get(item)
        if what:
            out.append(Permission("network", *what))
    for item in ctx.get("sockets", "").split(";"):
        if item in SOCKETS:
            text, wide = SOCKETS[item]
            out.append(Permission("display" if item in ("wayland", "x11", "fallback-x11") else
                                  "sound" if item in ("pulseaudio", "pipewire") else "other", text, wide))
    for item in ctx.get("devices", "").split(";"):
        if item in DEVICES:
            out.append(Permission("devices", *DEVICES[item]))
    for item in ctx.get("filesystems", "").split(";"):
        if not item:
            continue
        name, _sep, mode = item.partition(":")
        sub = ""
        if name.startswith("xdg-") and "/" in name:
            name, sub = name.split("/", 1)
        known = FOLDERS.get(name)
        if isinstance(known, tuple):
            text, wide = known
        else:
            text, wide = ((known + ("/" + sub if sub else "")) if known else name), False
        if mode == "ro":
            text += " (read only)"
        out.append(Permission("files", text, wide and mode != "ro"))
    talk = [k for k, v in _keyfile(raw).get("Session Bus Policy", {}).items() if v in ("talk", "own")]
    if talk:
        out.append(Permission("other", "Talks to: " + ", ".join(sorted(talk)[:6]) +
                              (f" and {len(talk) - 6} more" if len(talk) > 6 else ""), False))
    return out


def home_install(app, home: str = "") -> Optional[tuple[str, str, str]]:
    """For an app that lives in your home folder outside any package:
    ("python", its folder, its Python environment) or ("folder", its folder,
    ""), or None. Only looks at files; quick enough for menus."""
    home = home or os.path.expanduser("~")
    prefix, exe = wine_prefix(app, home)
    if prefix:
        names = [app.name, app.id.removesuffix(".desktop"), os.path.splitext(os.path.basename(exe))[0]]
        own = prefix.startswith(home + os.sep) and not _shared(prefix, home) and \
            _named_like(os.path.basename(prefix), names)
        return ("folder", prefix, "") if own else None
    prog = _program(app)
    if not prog:
        return None
    real = real_program(prog)
    if not real.startswith(home + os.sep):
        return None
    names = [app.name, os.path.basename(prog), os.path.basename(real), app.id.removesuffix(".desktop")]

    def its_own(folder):
        # Named like the app, so it's the app's folder and not, say, ~/scripts or a dotfiles copy.
        return bool(folder) and not _shared(folder, home) and _named_like(os.path.basename(folder), names)
    venv = _venv_of(real)
    if venv:
        tool_dir = os.path.relpath(venv, home).startswith((".local/share/pipx/venvs/", ".local/share/uv/tools/"))
        folder = _own_folder(real, home)
        if its_own(folder):
            return "python", folder, venv
        if tool_dir or its_own(venv):
            return "python", venv, venv
        return None      # a Python environment shared by several tools
    checkout, _remote = git_remote(real, home)
    if its_own(checkout):
        return "folder", checkout, ""
    folder = _own_folder(real, home)
    return ("folder", folder, "") if its_own(folder) else None


def _norm(text: str) -> str:
    """Lower case letters only, versions and separators gone: "Zed-0.160.4" -> "zed"."""
    return re.sub(r"[^a-z]", "", re.sub(r"\d+(\.\d+)*", "", text.lower()))


def _named_like(folder_name: str, names) -> bool:
    f = _norm(folder_name)
    if len(f) < 3:
        return False
    for n in names:
        n = _norm(n)
        if len(n) >= 3 and (n in f or f in n):
            return True
    return False


def open_launcher(key: str, which=None, home: str = "") -> list[str]:
    """The command that opens a game launcher (Heroic, Lutris…)."""
    import shutil
    which = which or shutil.which
    home = home or os.path.expanduser("~")
    _name, schemes, programs, flatpaks = GAME_LAUNCHERS[key]
    for prog in programs:
        if which(prog):
            return [prog]
    if key == "toolbox":
        p = os.path.join(home, ".local/share/JetBrains/Toolbox/bin/jetbrains-toolbox")
        if os.path.isfile(p):
            return [p]
    for fid in flatpaks:
        if any(os.path.isdir(os.path.join(base, fid)) for base in
               ("/var/lib/flatpak/app", os.path.join(home, ".local/share/flatpak/app"))):
            return ["flatpak", "run", fid]
    return ["xdg-open", schemes[0] + "://"] if schemes else [programs[0]]


def wine_prefix(app, home: str = "") -> tuple[str, str]:
    """(the Wine prefix, the Windows program) for an entry that runs a
    Windows program with Wine, or ("", "")."""
    home = home or os.path.expanduser("~")
    words = _words(app.exec)
    if not any(os.path.basename(w) in ("wine", "wine64", "wine-stable", "wine-staging") for w in words) and \
            "/drive_c/" not in app.exec:
        return "", ""
    prefix = next((w.split("=", 1)[1] for w in words if w.startswith("WINEPREFIX=")), "")
    exe = next((w for w in words if w.lower().endswith((".exe", ".msi", ".lnk", ".bat"))), "")
    if not prefix and "/drive_c/" in exe:
        prefix = exe.split("/drive_c/", 1)[0]
    prefix = os.path.expanduser(prefix) if prefix else os.path.join(home, ".wine")
    return prefix, exe


def _wine(app, sysm) -> Optional[Details]:
    prefix, exe = wine_prefix(app, sysm.home)
    if not prefix:
        return None
    d = Details(kind="wine", manager="Wine", path=exe, scope="user" if prefix.startswith(sysm.home) else "system")
    if os.path.isdir(prefix):
        d.folder, d.size = prefix, uninstall.folder_size(prefix)
    return d


# ---------------------------------------------------------------------------
# where an app lives, and programs an install script put in ~/.local/bin

OWN_BIN = (".local/bin", "bin")
SOURCE_PLACES = ("", "src", "source", "code", "Code", "dev", "Dev", "git", "Git", "projects", "Projects",
                 "Repos", "repos", "Documents", "Downloads", "Apps", "apps", "build", "Builds", ".local/src")


def own_program(app, home: str = "") -> str:
    """A program file that sits in your own command folder (~/.local/bin or
    ~/bin) itself, not a link into an app's folder: put there by you or an
    install script (`./build.sh install`, `make install PREFIX=~/.local`).
    "" otherwise."""
    home = home or os.path.expanduser("~")
    prog = _program(app)
    if not prog or os.path.islink(prog):
        return ""
    folder = os.path.dirname(os.path.abspath(prog))
    return prog if folder in [os.path.join(home, b) for b in OWN_BIN] else ""


def source_checkout(names, home: str = "", limit: int = 400) -> str:
    """A git copy in your home folder named like the app (the one it was
    built from, usually), or "". Looks in the usual places, two levels down."""
    home = home or os.path.expanduser("~")
    looked = 0
    for place in SOURCE_PLACES:
        base = os.path.join(home, place)
        try:
            entries = sorted(os.listdir(base))
        except OSError:
            continue
        for n in entries:
            looked += 1
            if looked > limit:
                return ""
            path = os.path.join(base, n)
            if n.startswith(".") or not os.path.isdir(os.path.join(path, ".git")):
                continue
            if _named_like(n, names):
                return path
    return ""


def install_location(app, d: Optional["Details"] = None, home: str = "") -> str:
    """The folder an app is installed in, for Open file location: its own
    folder, the AppImage's or program's folder, a Flatpak's or Snap's, or
    where a package's program really lives. "" if there's nothing better
    than its entry file's folder."""
    home = home or os.path.expanduser("~")
    found = home_install(app, home)
    if found:
        return found[1]
    if d is not None:
        if d.folder and os.path.isdir(d.folder):
            return d.folder
        if d.kind == "flatpak" and d.package:
            for base in (os.path.join(home, ".local/share/flatpak/app"), "/var/lib/flatpak/app"):
                if os.path.isdir(os.path.join(base, d.package)):
                    return os.path.join(base, d.package)
        if d.kind == "snap" and d.package and os.path.isdir(f"/snap/{d.package}/current"):
            return f"/snap/{d.package}/current"
        if d.path and os.path.exists(d.path):
            return os.path.dirname(os.path.realpath(d.path))
    prog = _program(app)
    if prog:
        return os.path.dirname(real_program(prog)) if os.path.isfile(real_program(prog)) else os.path.dirname(prog)
    return ""
