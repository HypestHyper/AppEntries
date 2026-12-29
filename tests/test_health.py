import os

from conftest import entry

from app_entries import desktop_entries as de
from app_entries import health
from app_entries import overrides as ov


def with_path(xdg, tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for prog in ("thing", "real"):
        p = bin_dir / prog
        p.write_text("#!/bin/sh\n")
        os.chmod(p, 0o755)
    return dict(xdg.env, PATH=str(bin_dir))


def by_id(apps):
    return {a.id: a for a in apps}


def test_sources(xdg, tmp_path):
    flat = xdg.tmp / "flat" / "exports" / "share" / "applications"
    flat.mkdir(parents=True)
    (flat.parent.parent.parent / "flatpak").mkdir()
    env = dict(xdg.env, XDG_DATA_DIRS=xdg.env["XDG_DATA_DIRS"] + ":" + str(xdg.tmp / "flatpak" / "exports" / "share"))
    fp = xdg.tmp / "flatpak" / "exports" / "share" / "applications"
    fp.mkdir(parents=True)
    xdg.write(fp, "org.x.App.desktop", entry("Flat", "/usr/bin/flatpak run org.x.App"))
    xdg.write(xdg.sys_b, "sys.desktop", entry("Sys"))
    xdg.write(xdg.sys_b, "snapapp.desktop", entry("Snappy", "/snap/bin/snappy"))
    xdg.write(xdg.user, "img.desktop", entry("Img", "/home/me/Apps/Tool.AppImage"))
    xdg.write(xdg.user, "game.desktop", entry("Game", "steam steam://rungameid/620"))
    xdg.write(xdg.user, "mine.desktop", entry("Mine", "/home/me/run.sh"))
    apps = by_id(de.scan(env))
    got = {k: health.source_of(a) for k, a in apps.items()}
    assert got == {"org.x.App.desktop": "flatpak", "sys.desktop": "system", "snapapp.desktop": "snap",
                   "img.desktop": "appimage", "game.desktop": "steam", "mine.desktop": "user"}


def test_missing_programs(xdg, tmp_path):
    env = with_path(xdg, tmp_path)
    xdg.write(xdg.sys_b, "ok.desktop", entry("Ok", "env FOO=1 thing %U"))
    xdg.write(xdg.sys_b, "gone.desktop", entry("Gone", "nothere --x"))
    xdg.write(xdg.sys_b, "try.desktop", entry("Try", "real", TryExec="also-missing"))
    xdg.write(xdg.sys_b, "abs.desktop", entry("Abs", "/opt/nope/bin/app"))
    xdg.write(xdg.sys_b, "var.desktop", entry("Var", "$HOME/bin/x"))
    apps = de.scan(env)
    report = health.check(apps, env)
    got = {a.id: a.missing for a in apps}
    assert got == {"ok.desktop": "", "gone.desktop": "nothere", "try.desktop": "also-missing",
                   "abs.desktop": "/opt/nope/bin/app", "var.desktop": ""}
    assert sorted(a.id for a in report.missing) == ["abs.desktop", "gone.desktop", "try.desktop"]


def test_hidden_apps_with_missing_programs_are_not_reported(xdg, tmp_path):
    env = with_path(xdg, tmp_path)
    xdg.write(xdg.sys_b, "gone.desktop", entry("Gone", "nothere"))
    ov.set_hidden(de.scan(env)[0], True, env)
    assert health.check(de.scan(env), env).missing == []


def test_launcher_is_there_but_what_it_starts_is_gone(xdg, tmp_path):
    env = with_path(xdg, tmp_path)
    for prog in ("flatpak", "steam", "wine", "bottles-cli"):
        (tmp_path / "bin" / prog).write_text("#!/bin/sh\n")
        (tmp_path / "bin" / prog).chmod(0o755)
    home = xdg.tmp / "home"
    env.update(FLATPAK_SYSTEM_DIR=str(tmp_path / "fp"), FLATPAK_USER_DIR=str(tmp_path / "fpu"))
    (tmp_path / "fp" / "app" / "org.x.Here").mkdir(parents=True)

    steam = home / ".local/share/Steam/steamapps"
    steam.mkdir(parents=True)
    (steam / "appmanifest_620.acf").write_text('"AppState"\n{\n\t"appid"\t"620"\n}\n')

    # Bottles moved to a folder of the user's own, with a wrapped path.
    data = home / ".var/app/com.usebottles.bottles/data/bottles"
    (data / "bottles").mkdir(parents=True)
    (data / "data.yml").write_text(f"custom_bottles_path: {home}/Bottles\n")
    games = home / "Bottles/My-Games/drive_c/Games"
    (games / "Red Dead").mkdir(parents=True)
    (games / "Red Dead" / "Launcher.exe").touch()
    (games / "found.exe").touch()
    (home / "Bottles/My-Games/bottle.yml").write_text(
        "Arch: win64\nExternal_Programs:\n"
        "    1-a:\n        eagle_scan:\n            clean: true\n        name: Launcher\n"
        "        path: C:\\Games\\Red\n            Dead\\Launcher.exe\n        removed: null\n"
        "    2-b:\n        name: 'It''s gone'\n        path: C:\\Games\\gone.exe\n"
        "Name: My Games\n")

    prefix = home / "prefix"
    (prefix / "drive_c").mkdir(parents=True)
    (prefix / "drive_c" / "a.exe").touch()
    (home / "outside.exe").touch()

    run = "bottles-cli run -b 'My Games' -p "
    cases = {
        "fp-ok": ("flatpak run --command=x org.x.Here %U", ""),
        "fp-gone": ("flatpak run --command=x org.x.Gone %U", "org.x.Gone"),
        "steam-ok": ("steam steam://rungameid/620", ""),
        "steam-gone": ("steam steam://rungameid/621", "steam://rungameid/621"),
        "steam-shortcut": ("steam steam://rungameid/13835058055282163712", ""),
        "b-ok": (run + "Launcher", ""),
        "b-discovered": (run + "Found", ""),
        "b-deleted": (run + '"It\'s gone"', "It's gone"),
        "b-unknown": (run + "eurotrucks2", "eurotrucks2"),
        "b-no-bottle": ("bottles-cli run -b Nope -p Launcher", "Nope"),
        "w-ok": (f"env WINEPREFIX={prefix} wine C:\\\\\\\\a.exe", ""),
        "w-gone": (f"env WINEPREFIX={prefix} wine C:\\\\\\\\b.exe", "C:\\b.exe"),
        "w-no-prefix": (f"env WINEPREFIX={home}/nope wine start /ProgIDOpen x %f", f"{home}/nope"),
        "w-outside": (f"env WINEPREFIX={home}/nope wine {home}/outside.exe", ""),
        "w-default": ("wine start /unix %f", ""),
    }
    for name, (exec_, _want) in cases.items():
        xdg.write(xdg.user, name + ".desktop", entry(name, exec_))
    apps = de.scan(env)
    health.check(apps, env)
    assert {a.id[:-len(".desktop")]: a.missing for a in apps} == {k: want for k, (_e, want) in cases.items()}

    # A bottle folder on a drive that isn't there says nothing about its programs.
    (data / "data.yml").write_text("custom_bottles_path: /nowhere/Bottles\n")
    assert health.missing_program(by_id(de.scan(env))["b-no-bottle.desktop"], env) == ""


def test_heroic_and_lutris_games_that_are_gone(xdg, tmp_path):
    import json
    import sqlite3
    env = with_path(xdg, tmp_path)
    for prog in ("xdg-open", "lutris"):
        (tmp_path / "bin" / prog).write_text("#!/bin/sh\n")
        (tmp_path / "bin" / prog).chmod(0o755)
    home = xdg.tmp / "home"
    game = home / "Games/one"
    game.mkdir(parents=True)

    def put(path, data):
        (home / path).parent.mkdir(parents=True, exist_ok=True)
        (home / path).write_text(json.dumps(data))
    put(".config/heroic/gog_store/installed.json",
        {"installed": [{"appName": "1", "install_path": str(game)}, {"appName": "2", "install_path": "/nope/two"}]})
    put(".config/heroic/legendaryConfig/legendary/installed.json", {"Epic": {"install_path": str(game)}})
    put(".config/heroic/legendaryConfig/legendary/third-party-installed.json", [["EaGame", "Windows"]])
    put(".cache/lutris/game-paths.json", {"1": str(game), "3": "/nope/three.exe"})

    db = home / ".local/share/lutris/pga.db"
    db.parent.mkdir(parents=True)
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE games (id INTEGER, slug TEXT, directory TEXT, installed_at INTEGER, runner TEXT, "
                "platform TEXT, installed INTEGER)")
    con.executemany("INSERT INTO games VALUES (?, ?, '', 0, 'wine', '', ?)",
                    [(1, "one", 1), (2, "two", 0), (3, "three", 1), (4, "two-copies", 0), (5, "two-copies", 1)])
    con.commit()
    con.close()

    heroic, lutris = "heroic://launch?appName={}&runner={}", "lutris:rungame{}"
    cases = {
        heroic.format("1", "gog"): False,
        heroic.format("2", "gog"): True,                # listed, but its folder is gone
        heroic.format("9", "gog"): True,
        heroic.format("Epic", "legendary"): False,
        heroic.format("EaGame", "legendary"): False,    # installed by another store
        "heroic://launch/legendary/Epic": False,
        "heroic://launch/legendary/Gone": True,
        heroic.format("x", "nile"): False,              # no records for this store, so can't tell
        "heroic://launch/Epic": False,                  # doesn't say which store
        lutris.format("id/1"): False,
        lutris.format("id/1/Launch config"): False,
        lutris.format("id/2"): True,                    # uninstalled, still in the library
        lutris.format("id/3"): True,                    # its files are gone
        lutris.format("id/9"): True,
        lutris.format("/one"): False,
        lutris.format("/two-copies"): False,
    }
    for i, address in enumerate(cases):
        program = "xdg-open" if address.startswith("heroic") else "env LUTRIS_SKIP_INIT=1 lutris"
        xdg.write(xdg.user, f"{i}.desktop", entry(str(i), f'{program} "{address}"'))
    apps = by_id(de.scan(env))
    health.check(list(apps.values()), env)
    for i, (address, gone) in enumerate(cases.items()):
        assert apps[f"{i}.desktop"].missing == (address if gone else ""), address


def test_leftovers(xdg):
    xdg.write(xdg.sys_b, "still.desktop", entry("Still"))
    ov.set_hidden(de.scan(xdg.env)[0], True, xdg.env)
    # Files for apps that are gone: one App Entries made, one bare Hidden file.
    hide = de.DesktopFile(entry("Gone", NoDisplay="true", **{de.MANAGED_KEY: "true"}))
    hide.set(de.CHECKSUM_KEY, ov._digest(hide))   # as App Entries writes a hide copy
    xdg.write(xdg.user, "gone.desktop", hide.text())
    xdg.write(xdg.user, "bare.desktop", "[Desktop Entry]\nType=Application\nName=Bare\nHidden=true\n")
    # The user's own launcher is not a leftover.
    xdg.write(xdg.user, "mine.desktop", entry("Mine"))
    got = [(l.id, l.name) for l in health.find_leftovers(xdg.env)]
    assert got == [("bare.desktop", "Bare"), ("gone.desktop", "Gone")]


def test_duplicates(xdg):
    xdg.write(xdg.sys_b, "firefox.desktop", entry("Firefox"))
    xdg.write(xdg.sys_a, "org.mozilla.firefox.desktop", entry("firefox "))
    xdg.write(xdg.sys_b, "solo.desktop", entry("Solo"))
    xdg.write(xdg.sys_b, "a.desktop", entry("Twice"))
    xdg.write(xdg.sys_b, "b.desktop", entry("Twice", NoDisplay="true"))
    groups = health.find_duplicates(de.scan(xdg.env))
    assert [sorted(a.id for a in g) for g in groups] == [["firefox.desktop", "org.mozilla.firefox.desktop"]]
    # Once one copy is hidden, it's no longer a duplicate in the launcher.
    apps = by_id(de.scan(xdg.env))
    ov.set_hidden(apps["firefox.desktop"], True, xdg.env)
    assert health.find_duplicates(de.scan(xdg.env)) == []


def test_legacy_hidden(xdg):
    xdg.write(xdg.sys_b, "app.desktop", entry("Thing"))
    xdg.write(xdg.sys_b, "new.desktop", entry("New"))
    xdg.write(xdg.user, "app.desktop",
              f"[Desktop Entry]\nType=Application\nName=Thing\nHidden=true\n{de.MANAGED_KEY}=true\n")
    ov.set_hidden(by_id(de.scan(xdg.env))["new.desktop"], True, xdg.env)
    assert [a.id for a in health.legacy_hidden(de.scan(xdg.env))] == ["app.desktop"]


def test_program_of_handles_env_and_assignments():
    assert health.program_of("env -u GTK_THEME prog --x") == "prog"
    assert health.program_of("env --chdir /tmp FOO=1 prog") == "prog"
    assert health.program_of("env -i PATH=/bin /opt/app/run") == "/opt/app/run"
    assert health.program_of("FOO=1 BAR=2 prog %U") == "prog"
    assert health.program_of('"/opt/My App/app" --x') == "/opt/My App/app"
    assert health.program_of("systemsettings kcm_style") == "systemsettings"


def test_extra_program_folders(xdg, tmp_path):
    env = dict(xdg.env, PATH="")
    dirs = health.search_dirs(env)
    for d in ("/usr/games", "/snap/bin", "/run/current-system/sw/bin"):
        assert d in dirs
    assert os.path.join(env["HOME"], ".nix-profile", "bin") in dirs


def test_related_entries_in_opposite_states(xdg):
    xdg.write(xdg.sys_b, "gammastep.desktop", entry("gammastep", "gammastep", Icon="gammastep", NoDisplay="true"))
    xdg.write(xdg.sys_b, "gammastep-indicator.desktop",
              entry("Gammastep Indicator", "gammastep-indicator", Icon="gammastep"))
    # Same first word, different icon: not related.
    xdg.write(xdg.sys_b, "gammastep-cli.desktop", entry("Gammastep CLI", "gammastep", Icon="terminal"))
    # Same icon, same state: nothing to point out.
    xdg.write(xdg.sys_b, "office-a.desktop", entry("Office Writer", "a", Icon="office"))
    xdg.write(xdg.sys_b, "office-b.desktop", entry("Office Calc", "b", Icon="office"))
    apps = de.scan(xdg.env)
    health.check(apps, xdg.env)
    got = {a.id: a.related for a in apps}
    assert got["gammastep.desktop"] == ("Gammastep Indicator",)
    assert got["gammastep-indicator.desktop"] == ("gammastep",)
    assert got["gammastep-cli.desktop"] == () and got["office-a.desktop"] == ()


def test_customised(xdg):
    from app_entries import editing as ed
    xdg.write(xdg.sys_b, "a.desktop", entry("A"))
    xdg.write(xdg.sys_b, "b.desktop", entry("B"))
    xdg.write(xdg.sys_b, "c.desktop", entry("C"))
    apps = by_id(de.scan(xdg.env))
    ov.set_hidden(apps["a.desktop"], True, xdg.env)                      # plain hide: not customised
    ov.apply(ed.plan_edit(apps["b.desktop"], ed.copy_fields(ed.read_fields(apps["b.desktop"], xdg.env),
                                                            name="Bee"), xdg.env))
    xdg.write(xdg.user, "c.desktop", entry("C", "c --mine"))             # the user's own copy
    apps = de.scan(xdg.env)
    health.check(apps, xdg.env)
    assert {a.id: a.customised for a in apps} == {"a.desktop": False, "b.desktop": True, "c.desktop": True}


def test_bare_hide_file_is_not_customised(xdg):
    xdg.write(xdg.sys_b, "x.desktop", entry("X"))
    xdg.write(xdg.user, "x.desktop", "[Desktop Entry]\nType=Application\nName=X\nHidden=true\n")
    apps = de.scan(xdg.env)
    health.check(apps, xdg.env)
    assert apps[0].hidden and not apps[0].customised


def test_edited_copies_of_uninstalled_apps(xdg):
    xdg.write(xdg.sys_b, "gimp.desktop", entry("GIMP", "gimp"))
    gimp = de.scan(xdg.env)[0]
    from app_entries import editing
    fields = editing.read_fields(gimp, xdg.env)
    fields.name = "GIMP (mine)"
    ov.apply(editing.plan_edit(gimp, fields, xdg.env))
    copy = xdg.user / "gimp.desktop"
    assert health.find_uninstalled_edits(xdg.env) == ([], [])

    # Uninstalled: the edited copy is the app's only entry now. It isn't a leftover.
    (xdg.sys_b / "gimp.desktop").unlink()
    gone, back = health.find_uninstalled_edits(xdg.env)
    assert [lo.id for lo in gone] == ["gimp.desktop"] and back == []
    assert health.find_leftovers(xdg.env) == []
    apps = de.scan(xdg.env)
    report = health.check(apps, xdg.env)
    assert apps[0].uninstalled and [lo.id for lo in report.uninstalled] == ["gimp.desktop"]
    assert report.missing == []    # its own section, not "missing program"

    # Hidden from every launcher, and marked so it's done once.
    change = ov.plan_hide_uninstalled("gimp.desktop", "GIMP", str(copy))
    ov.apply(change)
    d = de.DesktopFile(copy.read_text()).group_dict()
    assert d["NoDisplay"] == "true" and d[de.UNINSTALLED_KEY] == "true" and d["Name"] == "GIMP (mine)"
    assert ov.plan_hide_uninstalled("gimp.desktop", "GIMP", str(copy)) is None

    # Shown again by hand: it stays shown (the mark says it was handled).
    ov.set_hidden(de.scan(xdg.env)[0], False, xdg.env)
    assert ov.plan_hide_uninstalled("gimp.desktop", "GIMP", str(copy)) is None
    ov.set_hidden(de.scan(xdg.env)[0], True, xdg.env)

    # Reinstalled: App Entries' hide comes off, the edits apply again.
    xdg.write(xdg.sys_b, "gimp.desktop", entry("GIMP", "gimp"))
    gone, back = health.find_uninstalled_edits(xdg.env)
    assert gone == [] and [lo.id for lo in back] == ["gimp.desktop"]
    ov.apply(ov.plan_bring_back("gimp.desktop", "GIMP", str(copy)))
    d = de.DesktopFile(copy.read_text()).group_dict()
    assert "NoDisplay" not in d and de.UNINSTALLED_KEY not in d and d["Name"] == "GIMP (mine)"
    assert health.find_uninstalled_edits(xdg.env) == ([], [])


def test_a_hide_you_made_yourself_stays_on_reinstall(xdg, tmp_path):
    xdg.write(xdg.user, "tool.desktop", entry("Tool", NoDisplay="true", **{de.MANAGED_KEY: "true",
                                                                          de.UNINSTALLED_KEY: "true"}))
    change = ov.plan_bring_back("tool.desktop", "Tool", str(xdg.user / "tool.desktop"))
    d = de.DesktopFile(change.after).group_dict()
    assert d["NoDisplay"] == "true" and de.UNINSTALLED_KEY not in d and change.hidden
