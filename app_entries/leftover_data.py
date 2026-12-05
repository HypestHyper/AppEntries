"""Data folders left behind by apps that are no longer installed. Pure
Python, no GTK. Only looks; nothing is moved here.

Only what can be told for certain is listed:
- Flatpak keeps each app's data in ~/.var/app/<app ID> after it's uninstalled.
- Snap keeps each snap's data in ~/snap/<name>.
- Apps that name their folders after their app ID (org.example.App) in
  ~/.config, ~/.local/share, ~/.local/state and ~/.cache, when no app with
  that ID is installed in any form and nothing on the system answers to that
  name (a D-Bus service).
Folders named in plain words (~/.config/gimp) aren't guessed at: many belong
to libraries and parts of the desktop, not to apps."""
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Callable, Optional

from .uninstall import folder_size

_APP_ID = re.compile(r"^[a-z][a-z0-9_-]*(\.[A-Za-z0-9_-]+){2,}$")
# Parts of the system, not apps, whatever their folders look like.
_SYSTEM = ("org.freedesktop.", "org.gtk.", "org.gnome.Shell", "org.kde.plasma", "org.kde.kwin")
SELF = "io.github.HypestHyper.AppEntries"


@dataclass
class Leftover:
    path: str
    name: str           # the app ID or snap name it belonged to
    why: str            # "flatpak", "snap" or "app-id"
    size: int = 0


def _home(env) -> str:
    return env.get("HOME") or os.path.expanduser("~")


def _xdg(env, var: str, rel: str) -> str:
    return env.get(var) or os.path.join(_home(env), rel)


def _listdir(path: str) -> list[str]:
    try:
        return sorted(n for n in os.listdir(path) if os.path.isdir(os.path.join(path, n))
                      and not os.path.islink(os.path.join(path, n)))
    except OSError:
        return []


def _dbus_names(dirs: Iterable[str]) -> set[str]:
    out = set()
    for d in dirs:
        for sub in ("dbus-1/services", "dbus-1/system-services"):
            try:
                names = os.listdir(os.path.join(d, sub))
            except OSError:
                continue
            out.update(n[:-len(".service")].lower() for n in names if n.endswith(".service"))
    return out


def _desktop_ids(dirs: Iterable[str]) -> set[str]:
    """Every .desktop file anywhere (hidden ones too), by ID."""
    out = set()
    for d in dirs:
        base = os.path.join(d, "applications")
        for _root, _subs, files in os.walk(base):
            for f in files:
                if f.endswith(".desktop"):
                    out.add(f[:-len(".desktop")].lower())
    return out


def find(installed_ids: Iterable[str], flatpaks: Optional[set[str]] = None, snaps_root: str = "/snap",
         env=None, data_dirs: Optional[list[str]] = None, sizes: bool = True,
         run: Optional[Callable] = None) -> list[Leftover]:
    """Data folders of apps that are gone. `installed_ids`: the IDs of the
    apps in your menus (with or without .desktop). `flatpaks`: installed
    Flatpak IDs (asked of Flatpak when None)."""
    env = os.environ if env is None else env
    home = _home(env)
    if flatpaks is None:
        flatpaks = installed_flatpaks(run)
    if data_dirs is None:
        data_dirs = [_xdg(env, "XDG_DATA_HOME", ".local/share")] + \
            (env.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":") + \
            ["/var/lib/flatpak/exports/share", os.path.join(home, ".local/share/flatpak/exports/share")]
    known = {i.lower().removesuffix(".desktop") for i in installed_ids} | {f.lower() for f in flatpaks or ()}
    known |= _desktop_ids(data_dirs) | _dbus_names(data_dirs) | {SELF.lower()}
    out: list[Leftover] = []

    if flatpaks is not None:
        var_app = os.path.join(home, ".var", "app")
        for n in _listdir(var_app):
            if n not in flatpaks and n.lower() not in known:
                out.append(Leftover(os.path.join(var_app, n), n, "flatpak"))

    snap_home = os.path.join(home, "snap")
    for n in _listdir(snap_home):
        if not os.path.exists(os.path.join(snaps_root, n)):
            out.append(Leftover(os.path.join(snap_home, n), n, "snap"))

    for base in (_xdg(env, "XDG_CONFIG_HOME", ".config"), _xdg(env, "XDG_DATA_HOME", ".local/share"),
                 _xdg(env, "XDG_STATE_HOME", ".local/state"), _xdg(env, "XDG_CACHE_HOME", ".cache")):
        for n in _listdir(base):
            if not _APP_ID.match(n) or n.startswith(_SYSTEM) or n.lower() in known:
                continue
            # Folders of an app's own parts (org.example.App.Helper) count as the app's.
            if any(n.lower().startswith(k + ".") for k in known if _APP_ID.match(k)):
                continue
            out.append(Leftover(os.path.join(base, n), n, "app-id"))

    if sizes:
        for item in out:
            item.size = folder_size(item.path)
    return sorted(out, key=lambda x: (-x.size, x.path))


def installed_flatpaks(run=None) -> Optional[set[str]]:
    """IDs of installed Flatpak apps and runtimes, in every installation;
    an empty set if Flatpak isn't installed; None if it couldn't say."""
    import shutil

    from . import pkgmanagers
    if not shutil.which("flatpak"):
        return set()
    run = run or pkgmanagers.run
    r = run(["flatpak", "list", "--columns=application"])
    if r is None or r[0] != 0:
        return None
    return {line.strip() for line in r[1].splitlines() if line.strip() and not line.startswith("Application")}
