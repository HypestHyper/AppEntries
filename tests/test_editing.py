import pytest

from app_entries import desktop_entries as de
from app_entries import editing as ed
from app_entries import overrides as ov

FULL = """[Desktop Entry]
Type=Application
Name=Files
Name[de]=Dateien
GenericName=File Manager
Comment=Access and organize files
Keywords=folder;manager;
Icon=org.gnome.Nautilus
Exec=nautilus --new-window %U
Categories=GNOME;GTK;Utility;Core;
Actions=new-window;
X-Custom=keep me

[Desktop Action new-window]
Name=New Window
Exec=nautilus --new-window
"""


def only(xdg):
    (app,) = de.scan(xdg.env)
    return app


def group(path):
    return de.DesktopFile(path.read_text()).group_dict()


def test_read_fields(xdg):
    xdg.write(xdg.sys_b, "files.desktop", FULL)
    f = ed.read_fields(only(xdg), xdg.env)
    assert f.name == "Files" and f.generic_name == "File Manager" and f.keywords == ["folder", "manager"]
    assert f.command == "nautilus --new-window %U" and f.env == []
    assert f.categories == ["Utility"] and f.show_in == "all"
    assert [(a.id, a.name, a.enabled) for a in f.actions] == [("new-window", "New Window", True)]


def test_edit_system_app_writes_copy_with_only_changes(xdg):
    sys_file = xdg.write(xdg.sys_b, "files.desktop", FULL)
    app = only(xdg)
    f = ed.read_fields(app, xdg.env)
    new = ed.copy_fields(f, name="My Files", env=["GTK_THEME=Adwaita:dark"], terminal=True,
                         categories=["Utility", "System"], show_in="except", desktops=["KDE"])
    new.actions[0].enabled = False
    change = ed.plan_edit(app, new, xdg.env)
    ov.apply(change)
    d = group(xdg.user / "files.desktop")
    assert d["Name"] == "My Files" and "Name[de]" not in d          # the new name shows in any language
    assert d["Exec"] == "env GTK_THEME=Adwaita:dark nautilus --new-window %U"
    assert d["Terminal"] == "true" and d["NotShowIn"] == "KDE;" and "OnlyShowIn" not in d
    assert d["Categories"] == "System;Utility;GNOME;GTK;Core;"
    assert "Actions" not in d
    assert d["X-Custom"] == "keep me" and d["Comment"] == "Access and organize files"
    assert d[de.MANAGED_KEY] == "true" and de.CHECKSUM_KEY not in d
    assert "[Desktop Action new-window]" in (xdg.user / "files.desktop").read_text()
    assert sys_file.read_text() == FULL
    app = only(xdg)
    assert app.name == "My Files"
    # Restore original takes it all back.
    ov.apply(ov.plan_restore_original(app))
    assert only(xdg).name == "Files"


def test_edit_users_own_file_in_place(xdg):
    text = "[Desktop Entry]\n# mine\nType=Application\nName=Mine\nExec=/home/me/run.sh\n"
    user = xdg.write(xdg.user, "mine.desktop", text)
    app = only(xdg)
    new = ed.copy_fields(ed.read_fields(app, xdg.env), icon="/home/me/icon.png", prefers_gpu=True)
    ov.apply(ed.plan_edit(app, new, xdg.env))
    out = user.read_text()
    assert "# mine" in out and "Icon=/home/me/icon.png" in out and "PrefersNonDefaultGPU=true" in out
    assert de.MANAGED_KEY not in out


def test_editing_a_hidden_copy_keeps_it_hidden(xdg):
    xdg.write(xdg.sys_b, "files.desktop", FULL)
    ov.set_hidden(only(xdg), True, xdg.env)
    app = only(xdg)
    ov.apply(ed.plan_edit(app, ed.copy_fields(ed.read_fields(app, xdg.env), comment="Mine"), xdg.env))
    app = only(xdg)
    assert app.hidden and app.comment == "Mine"
    assert not ov.is_pristine(de.DesktopFile((xdg.user / "files.desktop").read_text()))


def test_no_change_is_none(xdg):
    xdg.write(xdg.sys_b, "files.desktop", FULL)
    app = only(xdg)
    assert ed.plan_edit(app, ed.read_fields(app, xdg.env), xdg.env) is None
    assert not (xdg.user / "files.desktop").exists()


def test_validation(xdg):
    xdg.write(xdg.sys_b, "files.desktop", FULL)
    app = only(xdg)
    f = ed.read_fields(app, xdg.env)
    assert ed.validate(ed.copy_fields(f, name=" ")) == ["The name can't be empty."]
    assert ed.validate(ed.copy_fields(f, env=["bad value"]))
    assert ed.validate(ed.copy_fields(f, show_in="only", desktops=[]))
    with pytest.raises(ValueError):
        ed.plan_edit(app, ed.copy_fields(f, command=""), xdg.env)


def test_env_split_and_join():
    assert ed.split_env("env A=1 B=x/y prog --flag %U") == (["A=1", "B=x/y"], "prog --flag %U")
    assert ed.split_env('env "A=a b" prog') == (["A=a b"], "prog")
    assert ed.split_env("env -u X prog") == ([], "env -u X prog")
    assert ed.split_env("prog") == ([], "prog")
    assert ed.join_env(["A=a b", "B=1"], "prog %F") == 'env "A=a b" B=1 prog %F'
    assert ed.join_env([], "prog") == "prog"


def test_values_are_escaped(xdg):
    xdg.write(xdg.sys_b, "files.desktop", FULL)
    app = only(xdg)
    new = ed.copy_fields(ed.read_fields(app, xdg.env), comment="line one\nline two",
                         command="sh -c \"echo a\\\\b\"", keywords=["a;b", "c"])
    ov.apply(ed.plan_edit(app, new, xdg.env))
    raw = group(xdg.user / "files.desktop")
    assert raw["Comment"] == "line one\\nline two"
    assert raw["Keywords"] == "a\\;b;c;"
    assert de.unescape(raw["Exec"]) == "sh -c \"echo a\\\\b\""
    back = ed.read_fields(only(xdg), xdg.env)
    assert back.comment == "line one\nline two" and back.keywords == ["a;b", "c"]


def test_current_desktops():
    assert ed.current_desktops({"XDG_CURRENT_DESKTOP": "Hyprland"}) == ["Hyprland"]
    assert ed.current_desktops({"XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}) == ["ubuntu", "GNOME"]
    assert ed.current_desktops({}) == []


def test_hidden_switch_in_edit(xdg):
    xdg.write(xdg.sys_b, "files.desktop", FULL)
    app = only(xdg)
    f = ed.read_fields(app, xdg.env)
    assert f.hidden is False
    ov.apply(ed.plan_edit(app, ed.copy_fields(f, name="Mine", hidden=True), xdg.env))
    app = only(xdg)
    assert app.hidden and app.name == "Mine"
    ov.apply(ed.plan_edit(app, ed.copy_fields(ed.read_fields(app, xdg.env), hidden=False), xdg.env))
    app = only(xdg)
    assert not app.hidden and app.name == "Mine"


def test_edit_reads_through_a_bare_hide_file(xdg):
    xdg.write(xdg.sys_b, "files.desktop", FULL)
    user = xdg.write(xdg.user, "files.desktop", "[Desktop Entry]\nType=Application\nName=Files\nHidden=true\n")
    app = only(xdg)
    f = ed.read_fields(app, xdg.env)
    assert f.command == "nautilus --new-window %U" and f.hidden
    ov.apply(ed.plan_edit(app, ed.copy_fields(f, hidden=False), xdg.env))
    d = group(user)
    assert d["Exec"] == "nautilus --new-window %U" and "Hidden" not in d and not only(xdg).hidden


def test_preview_shows_the_file_after_saving(xdg):
    xdg.write(xdg.sys_b, "files.desktop", FULL)
    app = only(xdg)
    f = ed.read_fields(app, xdg.env)
    assert ed.preview(app, f, xdg.env) == FULL
    assert "Name=Changed" in ed.preview(app, ed.copy_fields(f, name="Changed"), xdg.env)
    assert ed.preview(app, ed.copy_fields(f, name=""), xdg.env) == FULL   # invalid: shows the file as it is


def test_edited_copy_gets_try_exec(xdg, monkeypatch):
    monkeypatch.setattr(ed.shutil, "which", lambda prog, path=None: f"/usr/bin/{prog}")
    monkeypatch.setattr(ed.os.path, "isfile", lambda p: p.startswith("/usr/bin/"))
    xdg.write(xdg.sys_b, "files.desktop", FULL)
    ov.apply(ed.plan_edit(only(xdg), ed.copy_fields(ed.read_fields(only(xdg), xdg.env), name="Mine"), xdg.env))
    d = group(xdg.user / "files.desktop")
    assert d["TryExec"] == "/usr/bin/nautilus" and d[de.TRY_EXEC_KEY] == "true"
    # A new command moves it along.
    app = only(xdg)
    ov.apply(ed.plan_edit(app, ed.copy_fields(ed.read_fields(app, xdg.env), command="thunar %U"), xdg.env))
    assert group(xdg.user / "files.desktop")["TryExec"] == "/usr/bin/thunar"
    # Through a wrapper, the program says nothing about the app: no TryExec.
    app = only(xdg)
    ov.apply(ed.plan_edit(app, ed.copy_fields(ed.read_fields(app, xdg.env), command="flatpak run x.y"), xdg.env))
    d = group(xdg.user / "files.desktop")
    assert "TryExec" not in d and de.TRY_EXEC_KEY not in d


def test_try_exec_the_entry_came_with_is_kept(xdg, monkeypatch):
    monkeypatch.setattr(ed.shutil, "which", lambda prog, path=None: f"/usr/bin/{prog}")
    xdg.write(xdg.sys_b, "files.desktop", FULL.replace("Icon=", "TryExec=nautilus\nIcon="))
    ov.apply(ed.plan_edit(only(xdg), ed.copy_fields(ed.read_fields(only(xdg), xdg.env), name="Mine"), xdg.env))
    d = group(xdg.user / "files.desktop")
    assert d["TryExec"] == "nautilus" and de.TRY_EXEC_KEY not in d


def test_detailed_categories_are_read_and_written_in_order(xdg):
    xdg.write(xdg.sys_b, "pix.desktop", "[Desktop Entry]\nType=Application\nName=Pix\nExec=pix\n"
              "Categories=Graphics;X-Vendor-Thing;Photography;\n")
    app = only(xdg)
    f = ed.read_fields(app, xdg.env)
    assert f.categories == ["Graphics", "Photography"]          # the vendor one isn't shown, but is kept
    new = ed.copy_fields(f, categories=["Viewer", "Graphics", "Office", "Photography"])
    ov.apply(ed.plan_edit(app, new, xdg.env))
    assert group(xdg.user / "pix.desktop")["Categories"] == "Graphics;Office;Photography;Viewer;X-Vendor-Thing;"


def test_every_detailed_category_goes_with_a_main_one():
    mains = {k for k, _n in ed.MAIN_CATEGORIES}
    assert set(ed.EXTRA_CATEGORIES) <= mains
    for main, items in ed.EXTRA_CATEGORIES.items():
        keys = [k for k, _n in items]
        assert len(keys) == len(set(keys)) and not set(keys) & mains, main
    assert ed.order_categories(["Emulator", "X-Odd", "Game", "Game"]) == ["Game", "Emulator", "X-Odd"]


def test_launch_fixes_are_environment_variables():
    env = ["FOO=1"]
    assert ed.display_mode(env) == ""
    wl = ed.with_display(env, "wayland")
    assert wl[0] == "FOO=1" and ed.display_mode(wl) == "wayland" and "QT_QPA_PLATFORM=wayland;xcb" in wl
    x = ed.with_display(wl, "x11")
    assert ed.display_mode(x) == "x11" and "GDK_BACKEND=wayland" not in x and "GDK_BACKEND=x11" in x
    assert ed.with_display(x, "") == ["FOO=1"]
    assert "GDK_BACKEND=wayland,x11" in wl and "QT_QPA_PLATFORM=wayland;xcb" in wl   # falls back to X11
    assert ed.split_env(ed.join_env(wl, "app"))[0] == wl
    assert ed.display_mode(["GDK_BACKEND=wayland", "QT_QPA_PLATFORM=wayland", "ELECTRON_OZONE_PLATFORM_HINT=wayland",
                            "MOZ_ENABLE_WAYLAND=1"]) == "wayland"            # saved by an earlier version
    assert ed.display_mode(["QT_QPA_PLATFORM=wayland"]) == "custom"       # set by hand: left alone
    dark = ed.with_dark(env, True)
    assert ed.dark_on(dark) and ed.with_dark(dark, False) == ["FOO=1"]
    assert not ed.dark_on(["GTK_THEME=Adwaita:dark"])


def test_working_folder_and_your_own_quick_actions(xdg):
    xdg.write(xdg.sys_b, "files.desktop", FULL)
    app = only(xdg)
    f = ed.read_fields(app, xdg.env)
    assert f.workdir == "" and not f.actions[0].mine
    new = ed.copy_fields(f, workdir="~/Games/Thing")
    aid = ed.new_action_id("Open Downloads", {a.id for a in new.actions})
    new.actions.append(ed.Action(aid, "Open Downloads", True, "nautilus ~/Downloads", mine=True))
    ov.apply(ed.plan_edit(app, new, xdg.env))
    d = group(xdg.user / "files.desktop")
    assert d["Path"] == xdg.env["HOME"] + "/Games/Thing" and d["Actions"] == f"new-window;{aid};"
    app = only(xdg)
    again = ed.read_fields(app, xdg.env)
    mine = again.actions[1]
    assert (mine.id, mine.name, mine.command, mine.mine) == (aid, "Open Downloads", "nautilus ~/Downloads", True)
    assert ed.plan_edit(app, again, xdg.env) is None                    # read back, nothing changed
    # Renamed, then removed: its group goes too; the app's own action stays.
    again.actions[1].name = "Downloads"
    ov.apply(ed.plan_edit(app, again, xdg.env))
    app = only(xdg)
    later = ed.read_fields(app, xdg.env)
    assert later.actions[1].name == "Downloads"
    later.actions = later.actions[:1]
    later.workdir = ""
    ov.apply(ed.plan_edit(app, later, xdg.env))
    text = (xdg.user / "files.desktop").read_text()
    assert f"Desktop Action {aid}" not in text and "[Desktop Action new-window]" in text and "Path=" not in text
    assert "\n\n\n" not in text
    bad = ed.copy_fields(later)
    bad.actions.append(ed.Action("x", "", True, "", mine=True))
    assert ed.validate(bad)
