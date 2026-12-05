import os

from app_entries import leftover_data as ld


def _dir(*parts):
    os.makedirs(os.path.join(*parts), exist_ok=True)
    return os.path.join(*parts)


def test_data_left_by_apps_that_are_gone(tmp_path, monkeypatch):
    home = str(tmp_path / "home")
    snaps = _dir(str(tmp_path), "snap-root")
    _dir(snaps, "firefox")
    env = {"HOME": home, "XDG_DATA_DIRS": str(tmp_path / "usr")}
    gone = _dir(home, ".var/app/com.spotify.Client")
    with open(os.path.join(gone, "big"), "wb") as f:
        f.write(b"x" * 5000)
    _dir(home, ".var/app/org.gimp.GIMP")                       # still installed
    old_snap = _dir(home, "snap/vlc")
    _dir(home, "snap/firefox")
    config_gone = _dir(home, ".config/com.example.OldApp")
    _dir(home, ".config/org.example.Editor")                    # its app is in your menus
    _dir(home, ".config/org.example.Editor.Helper")             # a part of it
    _dir(home, ".config/gimp")                                  # plain names aren't guessed at
    _dir(home, ".local/share/org.freedesktop.Tracker3")         # part of the system
    _dir(home, ".cache/org.example.Service")                    # answers on D-Bus
    _dir(str(tmp_path), "usr/dbus-1/services")
    open(os.path.join(tmp_path, "usr/dbus-1/services/org.example.Service.service"), "w").close()
    _dir(str(tmp_path), "usr/applications")
    open(os.path.join(tmp_path, "usr/applications/org.example.Hidden.desktop"), "w").close()
    _dir(home, ".local/share/org.example.Hidden")               # a hidden entry is still installed

    found = ld.find(["org.example.Editor.desktop"], flatpaks={"org.gimp.GIMP"}, snaps_root=snaps, env=env)
    assert [(x.path, x.why) for x in found] == [(gone, "flatpak"), (config_gone, "app-id"), (old_snap, "snap")]
    assert found[0].size == 5000
    # When Flatpak couldn't say what's installed, its folders aren't listed.
    monkeypatch.setattr(ld, "installed_flatpaks", lambda run=None: None)
    assert all(x.why != "flatpak" for x in ld.find([], snaps_root=snaps, env=env))
