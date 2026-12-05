"""Edit an app's launcher entry: name, icon, command, where it appears.

Edits go into the user's copy of the entry (made from the system entry if
there isn't one yet), touching only the keys that changed. Pure Python, no GTK.
"""
import os
import re
import shutil
from dataclasses import dataclass, field, replace
from typing import Optional

from . import desktop_entries as de
from .desktop_entries import CHECKSUM_KEY, HIDDEN_KEY, MANAGED_KEY, TRY_EXEC_KEY, DesktopFile, is_true
from .overrides import Change, OverrideError, override_path, read_text

# Main menu categories from the Desktop Menu Specification, with plain names.
MAIN_CATEGORIES = [
    ("AudioVideo", "Sound and video"),
    ("Development", "Programming"),
    ("Education", "Education"),
    ("Game", "Games"),
    ("Graphics", "Graphics"),
    ("Network", "Internet"),
    ("Office", "Office"),
    ("Science", "Science"),
    ("Settings", "Settings"),
    ("System", "System"),
    ("Utility", "Accessories"),
]

# Additional categories from the Desktop Menu Specification, under the main
# ones they go with (some go with more than one). Menus and software centres
# use them for sub-folders and search.
EXTRA_CATEGORIES = {
    "AudioVideo": [("Audio", "Audio"), ("Video", "Video"), ("Music", "Music"), ("Player", "Player"),
                   ("Recorder", "Recorder"), ("AudioVideoEditing", "Audio and video editing"), ("Mixer", "Mixer"),
                   ("Midi", "MIDI"), ("Sequencer", "Sequencer"), ("Tuner", "Tuner"), ("TV", "TV"),
                   ("DiscBurning", "Disc burning")],
    "Development": [("IDE", "IDE"), ("TextEditor", "Text editor"), ("Debugger", "Debugger"),
                    ("RevisionControl", "Version control"), ("Building", "Building"), ("Profiling", "Profiling"),
                    ("GUIDesigner", "Interface designer"), ("WebDevelopment", "Web development"),
                    ("Database", "Databases"), ("Translation", "Translation")],
    "Education": [("Languages", "Languages"), ("Math", "Maths"),
                  ("ComputerScience", "Computer science"), ("Geography", "Geography"), ("History", "History"),
                  ("Literature", "Literature"), ("Art", "Art"), ("Music", "Music"), ("Sports", "Sports"),
                  ("Construction", "Construction")],
    "Game": [("ActionGame", "Action"), ("AdventureGame", "Adventure"), ("ArcadeGame", "Arcade"),
             ("BoardGame", "Board"), ("BlocksGame", "Blocks"), ("CardGame", "Card"), ("KidsGame", "Kids"),
             ("LogicGame", "Puzzle and logic"), ("RolePlaying", "Role-playing"), ("Shooter", "Shooter"),
             ("Simulation", "Simulation"), ("SportsGame", "Sports"), ("StrategyGame", "Strategy"),
             ("Emulator", "Emulator")],
    "Graphics": [("Photography", "Photography"), ("RasterGraphics", "Painting and photo editing"),
                 ("VectorGraphics", "Vector drawing"), ("2DGraphics", "2D"), ("3DGraphics", "3D"),
                 ("Viewer", "Viewer"), ("Scanning", "Scanning"), ("OCR", "Text recognition"),
                 ("Publishing", "Publishing")],
    "Network": [("WebBrowser", "Web browser"), ("Email", "Email"), ("InstantMessaging", "Messaging"),
                ("Chat", "Chat"), ("VideoConference", "Video calls"), ("Telephony", "Phone calls"),
                ("IRCClient", "IRC"), ("Feed", "News feeds"), ("News", "News"), ("FileTransfer", "File transfer"),
                ("P2P", "Peer to peer"), ("RemoteAccess", "Remote access"), ("HamRadio", "Amateur radio")],
    "Office": [("WordProcessor", "Word processing"), ("Spreadsheet", "Spreadsheets"),
               ("Presentation", "Presentations"), ("Viewer", "Viewer"), ("Email", "Email"),
               ("Calendar", "Calendar"), ("ContactManagement", "Contacts"), ("Finance", "Finance"),
               ("ProjectManagement", "Project management"), ("Database", "Databases"), ("Chart", "Charts"),
               ("FlowChart", "Diagrams"), ("Dictionary", "Dictionary"), ("Publishing", "Publishing")],
    "Science": [("Math", "Maths"), ("Physics", "Physics"), ("Chemistry", "Chemistry"), ("Biology", "Biology"),
                ("Astronomy", "Astronomy"), ("ArtificialIntelligence", "Artificial intelligence"),
                ("ComputerScience", "Computer science"), ("DataVisualization", "Data visualisation"),
                ("NumericalAnalysis", "Numerical analysis"), ("Engineering", "Engineering"),
                ("Electronics", "Electronics"), ("Robotics", "Robotics"), ("Geography", "Geography"),
                ("Geology", "Geology"), ("Maps", "Maps"), ("MedicalSoftware", "Medical"),
                ("ImageProcessing", "Image processing"), ("Economy", "Economics")],
    "Settings": [("DesktopSettings", "Desktop"), ("HardwareSettings", "Hardware"), ("Printing", "Printing"),
                 ("PackageManager", "Software"), ("Security", "Security"), ("Accessibility", "Accessibility")],
    "System": [("TerminalEmulator", "Terminal"), ("FileManager", "File manager"), ("Monitor", "System monitor"),
               ("Filesystem", "Disks and file systems"), ("PackageManager", "Software"), ("Emulator", "Emulator"),
               ("Security", "Security")],
    "Utility": [("TextEditor", "Text editor"), ("Calculator", "Calculator"), ("Clock", "Clock"),
                ("Archiving", "Archives"), ("Compression", "Compression"), ("FileTools", "File tools"),
                ("TextTools", "Text tools"), ("Maps", "Maps"), ("Accessibility", "Accessibility")],
}
EXTRA_KEYS = list(dict.fromkeys(k for items in EXTRA_CATEGORIES.values() for k, _n in items))


def known_category(c: str) -> bool:
    """A category the editor shows: a main one or an additional one."""
    return c in EXTRA_KEYS or any(c == k for k, _n in MAIN_CATEGORIES)


def order_categories(cats) -> list[str]:
    """Main categories first, then additional ones, each in the usual order;
    ones the editor doesn't know keep their place at the end."""
    cats = list(dict.fromkeys(cats))
    main = [k for k, _n in MAIN_CATEGORIES if k in cats]
    extra = [k for k in EXTRA_KEYS if k in cats]
    return main + extra + [c for c in cats if c not in main and c not in extra]


# Desktops as they appear in XDG_CURRENT_DESKTOP and OnlyShowIn/NotShowIn.
DESKTOPS = [
    ("GNOME", "GNOME"), ("KDE", "KDE Plasma"), ("XFCE", "Xfce"), ("X-Cinnamon", "Cinnamon"),
    ("MATE", "MATE"), ("LXQt", "LXQt"), ("Budgie", "Budgie"), ("Pantheon", "Pantheon"),
    ("COSMIC", "COSMIC"), ("Hyprland", "Hyprland"), ("sway", "Sway"), ("niri", "niri"),
    ("Unity", "Unity"),
]

# Common launch fixes, as the environment variables they set. Each toolkit
# reads its own: GTK, Qt, Electron (28 and newer), Firefox and SDL.
DISPLAY_ENV = {
    # Wayland first, X11 if there's no Wayland (an X11 session): the app still starts.
    "wayland": ["GDK_BACKEND=wayland,x11", "QT_QPA_PLATFORM=wayland;xcb", "ELECTRON_OZONE_PLATFORM_HINT=wayland",
                "MOZ_ENABLE_WAYLAND=1"],
    "x11": ["GDK_BACKEND=x11", "QT_QPA_PLATFORM=xcb", "ELECTRON_OZONE_PLATFORM_HINT=x11", "MOZ_ENABLE_WAYLAND=0",
            "SDL_VIDEODRIVER=x11"],
}
DARK_ENV = ["GTK_THEME=Adwaita:dark", "ADW_DEBUG_COLOR_SCHEME=prefer-dark"]
# What Wayland was before it fell back to X11: still shown as Wayland.
_OLD_WAYLAND = ["GDK_BACKEND=wayland", "QT_QPA_PLATFORM=wayland", "ELECTRON_OZONE_PLATFORM_HINT=wayland",
                "MOZ_ENABLE_WAYLAND=1"]
_DISPLAY_NAMES = {e.split("=", 1)[0] for v in DISPLAY_ENV.values() for e in v}
_DARK_NAMES = {e.split("=", 1)[0] for e in DARK_ENV}


def _env_name(line: str) -> str:
    return line.split("=", 1)[0].strip()


def display_mode(env: list[str]) -> str:
    """Which display the variables ask for: "wayland", "x11", "" (the
    desktop's choice: none of them set) or "custom" (some, set by hand)."""
    mine = {e.strip() for e in env if _env_name(e) in _DISPLAY_NAMES}
    if not mine:
        return ""
    for mode, wanted in (*DISPLAY_ENV.items(), ("wayland", _OLD_WAYLAND)):
        if mine == set(wanted):
            return mode
    return "custom"


def with_display(env: list[str], mode: str) -> list[str]:
    """The variables with the display set to `mode` ("" for the desktop's
    choice); the others are kept as they are."""
    kept = [e for e in env if _env_name(e) not in _DISPLAY_NAMES]
    return kept + list(DISPLAY_ENV.get(mode, []))


def dark_on(env: list[str]) -> bool:
    return set(DARK_ENV) <= {e.strip() for e in env}


def with_dark(env: list[str], on: bool) -> list[str]:
    kept = [e for e in env if _env_name(e) not in _DARK_NAMES]
    return kept + (list(DARK_ENV) if on else [])


_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_ENV_PREFIX = re.compile(r'^env\s+((?:(?:[A-Za-z_][A-Za-z0-9_]*=[^\s"]*|"[A-Za-z_][A-Za-z0-9_]*=[^"]*")\s+)+)(.*)$',
                         re.DOTALL)


@dataclass
class Action:
    id: str
    name: str
    enabled: bool
    command: str = ""
    mine: bool = False          # added with App Entries: its name and command can be changed


ADDED_KEY = "X-AppEntries-Added"


def new_action_id(name: str, taken) -> str:
    """An ID for a quick action you add, from its name, not one of `taken`."""
    base = "app-entries-" + (re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "action")
    aid, n = base, 2
    while aid in taken:
        aid, n = f"{base}-{n}", n + 1
    return aid


@dataclass
class Fields:
    name: str = ""
    generic_name: str = ""
    comment: str = ""
    keywords: list[str] = field(default_factory=list)
    icon: str = ""
    command: str = ""
    env: list[str] = field(default_factory=list)   # NAME=value
    terminal: bool = False
    prefers_gpu: bool = False
    wm_class: str = ""
    categories: list[str] = field(default_factory=list)  # main and additional ones the editor shows
    show_in: str = "all"                                 # all, only or except
    desktops: list[str] = field(default_factory=list)
    actions: list[Action] = field(default_factory=list)
    workdir: str = ""                                    # Path: the folder it starts in
    hidden: bool = False                                 # kept out of launcher menus


def current_desktops(env=None) -> list[str]:
    env = os.environ if env is None else env
    return [d for d in (env.get("XDG_CURRENT_DESKTOP") or "").split(":") if d]


# ---------------------------------------------------------------------------
# Values


def escape(value: str) -> str:
    """The reverse of desktop_entries.unescape for string values."""
    return (value.replace("\\", "\\\\").replace("\n", "\\n").replace("\t", "\\t")
            .replace("\r", "\\r"))


def split_list(value: str) -> list[str]:
    """Split a ;-list, keeping escaped semicolons (\\;) inside items."""
    items = re.split(r"(?<!\\);", value)
    return [de.unescape(v.replace("\\;", ";")) for v in items if v.strip()]


def join_list(items: list[str]) -> str:
    items = [i.strip() for i in items if i.strip()]
    return ";".join(escape(i).replace(";", "\\;") for i in items) + ";" if items else ""


def split_env(exec_line: str) -> tuple[list[str], str]:
    """`env A=1 B=2 prog` -> (["A=1", "B=2"], "prog"). Anything fancier is
    left in the command as it is."""
    m = _ENV_PREFIX.match(exec_line.strip())
    if not m:
        return [], exec_line.strip()
    env = [v.strip('"') for v in re.findall(r'"[^"]*"|\S+', m.group(1))]
    return env, m.group(2).strip()


def join_env(env: list[str], command: str) -> str:
    env = [e.strip() for e in env if e.strip()]
    if not env:
        return command.strip()
    args = [f'"{e}"' if any(c in e for c in " \t;") else e for e in env]
    return "env " + " ".join(args) + " " + command.strip()


# ---------------------------------------------------------------------------
# Reading


def _source_text(app: de.App) -> str:
    path = app.override_path or app.base_path or app.source_path
    if app.override_path and app.base_path:
        own = read_text(app.override_path)
        if own is not None and not DesktopFile(own).group_dict().get("Exec", "").strip():
            path = app.base_path  # a bare hide file: edit the full entry instead
    text = read_text(path)
    if text is None:
        raise OverrideError(path, "the entry file is missing")
    return text


def read_fields(app: de.App, env=None) -> Fields:
    """The values a launcher uses now, as the editor shows them."""
    df = DesktopFile(_source_text(app))
    d = df.group_dict()
    locales = de.locale_names(env)
    env_vars, command = split_env(de.unescape(d.get("Exec", "")))
    only, never = split_list(d.get("OnlyShowIn", "")), split_list(d.get("NotShowIn", ""))
    enabled = split_list(d.get("Actions", ""))
    actions = []
    for group in df.groups():
        if group.startswith("Desktop Action "):
            aid = group[len("Desktop Action "):]
            g = df.group_dict(group)
            name = de.localized(g, "Name", locales) or aid
            actions.append(Action(aid, name, aid in enabled, de.unescape(g.get("Exec", "")),
                                  is_true(g.get(ADDED_KEY))))
    return Fields(
        name=de.localized(d, "Name", locales),
        generic_name=de.localized(d, "GenericName", locales),
        comment=de.localized(d, "Comment", locales),
        keywords=split_list(de.localized(d, "Keywords", locales)),
        icon=de.localized(d, "Icon", locales),
        command=command,
        env=env_vars,
        terminal=is_true(d.get("Terminal")),
        prefers_gpu=is_true(d.get("PrefersNonDefaultGPU")),
        wm_class=de.unescape(d.get("StartupWMClass", "")),
        categories=[c for c in split_list(d.get("Categories", "")) if known_category(c)],
        show_in="only" if only else "except" if never else "all",
        desktops=only or never,
        actions=actions,
        workdir=de.unescape(d.get("Path", "")),
        hidden=app.hidden,
    )


# ---------------------------------------------------------------------------
# Checking and writing


def validate(fields: Fields) -> list[str]:
    """Problems that stop saving, in plain words."""
    problems = []
    if not fields.name.strip():
        problems.append("The name can't be empty.")
    if not fields.command.strip():
        problems.append("The command can't be empty.")
    bad = [e for e in fields.env if e.strip() and not _ENV_NAME.match(e.strip())]
    if bad:
        problems.append("Environment variables need the form NAME=value: {}".format(", ".join(bad)))
    for a in fields.actions:
        if a.mine and not (a.name.strip() and a.command.strip()):
            problems.append("Each quick action you add needs a name and a command.")
            break
    if fields.show_in != "all" and not fields.desktops:
        problems.append("Pick at least one desktop, or choose “Every desktop”.")
    return problems


def _set_text(df: DesktopFile, key: str, value: str) -> None:
    """Set a (possibly translated) key so the new value shows in any language."""
    _remove_translations(df, key)
    if value.strip():
        df.set(key, escape(value.strip()))
    else:
        df.remove(key)


def _remove_translations(df: DesktopFile, key: str) -> None:
    for k, _v in list(df.items()):
        if k.startswith(key + "["):
            df.remove(k)


def _set_bool(df: DesktopFile, key: str, on: bool) -> None:
    if on:
        df.set(key, "true")
    else:
        df.remove(key)


def _set_list(df: DesktopFile, key: str, items: list[str]) -> None:
    value = join_list(items)
    if value:
        df.set(key, value)
    else:
        df.remove(key)


# Programs that start something else; their presence says nothing about the app.
_WRAPPERS = {"env", "sh", "bash", "dash", "zsh", "fish", "flatpak", "snap", "steam", "distrobox",
             "distrobox-enter", "gtk-launch", "xdg-open", "gio", "kioclient", "kioclient5", "exo-open",
             "pkexec", "sudo", "nix", "toolbox", "python", "python3", "java", "wine", "mono"}


def _set_try_exec(df: DesktopFile, app: de.App, env=None) -> None:
    """Give an edited copy of a system package's app a TryExec naming its
    program, so desktops that honour TryExec (GNOME, KDE, Xfce and others)
    leave the copy out of menus as soon as the package is removed, before
    App Entries next runs. Only for a program found under /usr or /opt, and
    never over a TryExec the entry came with."""
    from . import health
    d = df.group_dict()
    ours = is_true(d.get(TRY_EXEC_KEY))
    if d.get("TryExec") and not ours:
        return
    if ours:
        df.remove("TryExec")
        df.remove(TRY_EXEC_KEY)
    if health.source_of(app) != "system":
        return
    program = health.program_of(de.unescape(d.get("Exec", "")))
    if not program or "$" in program or "%" in program or os.path.basename(program) in _WRAPPERS:
        return
    env = os.environ if env is None else env
    found = program if os.path.isabs(program) else shutil.which(program, path=":".join(health.search_dirs(env)))
    if found and found.startswith(("/usr/", "/opt/")) and os.path.isfile(found):
        df.set("TryExec", found)
        df.set(TRY_EXEC_KEY, "true")


def plan_edit(app: de.App, new: Fields, env=None) -> Optional[Change]:
    """The change that saves `new`, or None if nothing changed."""
    problems = validate(new)
    if problems:
        raise ValueError(" ".join(problems))
    old = read_fields(app, env)
    path = override_path(app, env)
    before = read_text(path)
    bare = before is not None and not DesktopFile(before).group_dict().get("Exec", "").strip()
    df = DesktopFile(before if before is not None and not bare else _source_text(app))
    if before is None or bare:
        df.lines[:0] = [
            f"# Copy made by App Entries with your changes to {app.id}.",
            "# Use Restore original in App Entries, or delete this file, to undo.",
        ]
        df.set(MANAGED_KEY, "true")
    else:
        df.remove(CHECKSUM_KEY)  # it's been edited now

    changed = False
    for attr, key in (("name", "Name"), ("generic_name", "GenericName"), ("comment", "Comment"),
                      ("icon", "Icon"), ("wm_class", "StartupWMClass")):
        if getattr(new, attr).strip() != getattr(old, attr).strip():
            _set_text(df, key, getattr(new, attr))
            changed = True
    if [k.strip() for k in new.keywords if k.strip()] != old.keywords:
        changed = True
        _remove_translations(df, "Keywords")
        _set_list(df, "Keywords", new.keywords)
    if (new.command.strip(), [e.strip() for e in new.env if e.strip()]) != (old.command, old.env):
        changed = True
        df.set("Exec", escape(join_env(new.env, new.command)))
    if new.terminal != old.terminal:
        changed = True
        _set_bool(df, "Terminal", new.terminal)
    if new.prefers_gpu != old.prefers_gpu:
        changed = True
        _set_bool(df, "PrefersNonDefaultGPU", new.prefers_gpu)
    if sorted(new.categories) != sorted(old.categories):
        changed = True
        others = [c for c in split_list(df.group_dict().get("Categories", "")) if not known_category(c)]
        _set_list(df, "Categories", order_categories(list(new.categories) + others))
    if (new.show_in, sorted(new.desktops)) != (old.show_in, sorted(old.desktops)):
        changed = True
        df.remove("OnlyShowIn")
        df.remove("NotShowIn")
        if new.show_in == "only":
            _set_list(df, "OnlyShowIn", new.desktops)
        elif new.show_in == "except":
            _set_list(df, "NotShowIn", new.desktops)
    if new.workdir.strip() != old.workdir.strip():
        changed = True
        if new.workdir.strip():
            # Launchers don't expand ~ or $HOME here: the full path is written.
            home = (env or os.environ).get("HOME") or os.path.expanduser("~")
            folder = re.sub(r"^(~|\$HOME|\$\{HOME\})(?=/|$)", lambda _m: home, new.workdir.strip())
            df.set("Path", escape(folder))
        else:
            df.remove("Path")
    def shape(actions):
        return [(a.id, a.enabled, a.mine, a.name.strip() if a.mine else "", a.command.strip() if a.mine else "")
                for a in actions]
    if shape(new.actions) != shape(old.actions):
        changed = True
        # Quick actions you added: written, rewritten or removed. The app's own are only turned on or off.
        keep = {a.id for a in new.actions}
        for a in old.actions:
            if a.mine and a.id not in keep:
                df.remove_group("Desktop Action " + a.id)
        # A new one gets an ID from its name, like app-entries-new-private-window.
        had = {a.id for a in old.actions}
        ids = {}
        taken = set(had)
        for a in new.actions:
            aid = a.id
            if a.mine and aid not in had:
                aid = new_action_id(a.name, taken)
            taken.add(aid)
            ids[id(a)] = aid
        for a in new.actions:
            if a.mine:
                group = "Desktop Action " + ids[id(a)]
                df.set("Name", escape(a.name.strip()), group)
                df.set("Exec", escape(a.command.strip()), group)
                df.set(ADDED_KEY, "true", group)
        _set_list(df, "Actions", [ids[id(a)] for a in new.actions if a.enabled])

    if new.hidden != old.hidden:
        changed = True
        df.remove("Hidden")
        if new.hidden:
            df.set("NoDisplay", "true")
        elif app.base_hidden and app.base_path:
            df.set("NoDisplay", "false")  # its package hides it: show it anyway
        else:
            df.remove("NoDisplay")
        df.remove(HIDDEN_KEY)

    if not changed:
        return None
    _set_try_exec(df, app, env)
    return Change(app.id, new.name.strip() or app.name, path, before, df.text(), new.hidden)


def preview(app: de.App, new: Fields, env=None) -> str:
    """The entry file as it will be after saving `new` (or as it is now)."""
    try:
        change = plan_edit(app, new, env)
    except ValueError:
        change = None
    if change is not None:
        return change.after
    return read_text(override_path(app, env)) or _source_text(app)


def copy_fields(fields: Fields, **changes) -> Fields:
    """A changed copy (lists copied too), for the editor and tests."""
    f = replace(fields, **changes)
    f.keywords, f.env, f.categories, f.desktops = list(f.keywords), list(f.env), list(f.categories), list(f.desktops)
    f.actions = [Action(a.id, a.name, a.enabled, a.command, a.mine) for a in f.actions]
    return f
