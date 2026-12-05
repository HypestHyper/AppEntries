"""The edit form for an app's launcher entry, shown on its page. Nothing is
written until Save is pressed."""
import os
from gettext import gettext as _

from gi.repository import Gtk

from .. import editing, health, launchers, overrides, symbols
from .app_card import gicon_for
from .categories import CategoryPicker
from .dialogs import choose_icon_file
from .entry_view import EntryView
from .icon_picker import IconPicker, preview_texture
from .widgets import Group, Toggle, WrapBox, button, card, hbox, label, section, vbox


def _field(title, explanation, widget):
    """A titled field, with a sentence under it where what it does isn't
    obvious from its title."""
    box = vbox(6, label(title, ("body", "option-title")), widget)
    if explanation:
        box.append(label(explanation, ("small", "dim"), wrap=True, chars=60))
    return box


def _entry(text, placeholder="", mono=False):
    e = Gtk.Entry(text=text, placeholder_text=placeholder, hexpand=True)
    if mono:
        e.add_css_class("mono")
    return e


def _switch_field(title, explanation, active, cb):
    sw = Toggle(active, cb)
    sw.update_property([Gtk.AccessibleProperty.LABEL], [title])
    head = hbox(12, label(title, ("body", "option-title")), sw)
    head.get_first_child().set_hexpand(True)
    box = vbox(4, head)
    if explanation:
        box.append(label(explanation, ("small", "dim"), wrap=True, chars=60))
    return box, sw


def _chips(options, selected):
    box = WrapBox(6, 6)
    buttons = {}
    for key, text in options:
        b = Gtk.ToggleButton(label=text, active=key in selected)
        b.add_css_class("filter")
        box.append(b)
        buttons[key] = b
    return box, buttons


class EditForm(Gtk.Box):
    """The fields for one app. `on_change(form)` runs after every change;
    `start` is a draft to begin from instead of the saved entry. The Hidden
    switch is on the page, so the form keeps whatever the app is."""

    def __init__(self, app, on_change, glyph_color="#888888", highlight=None, start=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.app = app
        self._on_change = on_change
        self._glyph = glyph_color
        self.original = editing.read_fields(app)
        f = start or self.original
        page = self
        self._ready = False

        # Name and description
        page.append(section(_("Name and description"), _("What launchers show for this app.")))
        c = card()
        self.name = _entry(f.name)
        c.append(_field(_("Name"), "", self.name))
        self.generic = _entry(f.generic_name, _("For example: Web Browser"))
        c.append(_field(_("Kind of app"), _("A short description of what kind of app it is. Some launchers show it "
                                            "under the name or search it."), self.generic))
        self.comment = _entry(f.comment)
        c.append(_field(_("Description"), "", self.comment))
        self.keywords = _entry(", ".join(f.keywords), _("For example: browser, internet, web"))
        c.append(_field(_("Search words"), _("Extra words that find this app when you search a launcher, "
                                             "separated by commas."), self.keywords))
        page.append(c)

        # Icon
        page.append(section(_("Icon")))
        c = card()
        self.preview = Gtk.Image(pixel_size=48, accessible_role=Gtk.AccessibleRole.PRESENTATION)
        tile = Gtk.Box(valign=Gtk.Align.CENTER)
        tile.add_css_class("icon-tile")
        tile.append(self.preview)
        self.icon = _entry(f.icon, _("An icon name or an image file"), mono=True)
        self.icon.set_valign(Gtk.Align.CENTER)
        choose = button(_("File…"), "folder_open", "tonal", self._choose_icon, small=True,
                        tooltip=_("Use an image file"))
        material = button(_("Styled…"), "palette", "tonal", self._pick_material, small=True,
                          tooltip=_("A Material Symbol or one of your own icons, with your tile, colour and border"))
        for b in (choose, material):
            b.set_valign(Gtk.Align.CENTER)
        c.append(_field(_("Icon"), _("An icon name from your icon theme, like firefox, or an image file. Styled… "
                                     "draws a symbol or one of your icons on a tile, saved when you press Save."),
                        hbox(12, tile, self.icon, material, choose)))
        self.picked = None
        page.append(c)

        # Command
        page.append(section(_("Command")))
        c = card()
        self.command = _entry(f.command, mono=True)
        c.append(_field(_("Command"), _("What runs when you open the app. Codes like %U and %F are replaced by the "
                                        "files or links you open it with."), self.command))
        self.command_warning = label("", ("small", "warn-text"), wrap=True, chars=60)
        c.append(self.command_warning)
        self.workdir = _entry(f.workdir, _("The usual one"), mono=True)
        choose_dir = button(_("Choose…"), "folder_open", "tonal", small=True, cb=self._choose_workdir)
        c.append(_field(_("Working folder"), _("The folder it starts in. Some games, scripts and Windows programs "
                                               "only work when started from their own folder."),
                        hbox(10, self.workdir, choose_dir)))
        self.env = Gtk.TextView(accepts_tab=False, wrap_mode=Gtk.WrapMode.CHAR, top_margin=8, bottom_margin=8,
                                left_margin=10, right_margin=10)
        self.env.add_css_class("mono")
        self.env.add_css_class("textarea")
        self.env.get_buffer().set_text("\n".join(f.env))
        self.env.set_size_request(-1, 64)
        # Common fixes, set as the variables below so you can see what they do.
        self._env_quiet = False
        self.display = Group([("", _("Desktop's choice")), ("wayland", _("Wayland")), ("x11", _("X11")),
                              ("custom", _("Your own"))], editing.display_mode(f.env), self._display_picked)
        self.display.set_shown("custom", editing.display_mode(f.env) == "custom")
        c.append(_field(_("Display"), _("Blurry, flickering or won't start? Try the other one. Wayland is sharper on "
                                        "scaled screens; X11 works with more older apps. Sets the variables "
                                        "below for GTK, Qt, Electron and Firefox apps."), self.display))
        box, self.dark = _switch_field(
            _("Dark style"), _("For GTK apps that stay light in a dark desktop. Uses the Adwaita dark look."),
            editing.dark_on(f.env), self._dark_picked)
        c.append(box)
        c.append(_field(_("Environment variables"), _("Settings passed to this app only, one per line, like "
                                                      "GDK_SCALE=2 or GTK_THEME=Adwaita:dark."), self.env))
        box, self.terminal = _switch_field(_("Run in a terminal"), "", f.terminal, lambda _v: self._changed())
        c.append(box)
        box, self.gpu = _switch_field(
            _("Use the dedicated graphics card"),
            _("On computers with two graphics cards, asks to start the app on the more powerful one."),
            f.prefers_gpu, lambda _v: self._changed())
        c.append(box)
        self.wm_class = _entry(f.wm_class, mono=True)
        c.append(_field(_("Window class"), _("Lets docks and taskbars match the app's windows to this entry. "
                                             "Only change it if a running app shows a generic icon."), self.wm_class))
        page.append(c)

        # Where it appears
        current = editing.current_desktops()
        here = ", ".join(current) if current else _("unknown")
        page.append(section(_("Where it appears")))
        c = card()
        self.cats = CategoryPicker(f.categories, self._changed)
        c.append(_field(_("Menu folders"), _("For launchers that sort apps into folders. Pick one to see more "
                                             "detailed ones, which some menus and software centres use."),
                        self.cats))
        self.show_in = Group([("all", _("Every desktop")), ("only", _("Only these")),
                              ("except", _("All except these"))], f.show_in, self._show_in_picked)
        self._desk_quiet = False
        self._desk_kept = list(f.desktops)
        known = [k for k, _n in editing.DESKTOPS]
        options = list(editing.DESKTOPS) + [(d, d) for d in current + f.desktops if d not in known]
        options = list(dict(options).items())
        desks, self.desk_buttons = _chips(options, f.desktops)
        c.append(_field(_("Desktops"), _("Some desktops and launchers only show apps meant for them. Choose "
                                         "where this app is listed. Your current desktop: {desktop}.")
                        .format(desktop=here), vbox(10, self.show_in, desks)))
        page.append(c)

        # Quick actions: the app's own can be turned off; ones you add can be changed.
        self.action_switches = []
        self.own_actions = []       # (Action, name entry, command entry, switch, row)
        page.append(section(_("Quick actions"), _("Extra commands in the app's right-click menu in some launchers "
                                                  "and docks. Turn one off to leave it out, or add your own.")))
        c = card()
        self.actions_card = c
        for a in f.actions:
            if a.mine:
                self._add_own_action(a)
                continue
            sw = Toggle(a.enabled, lambda _v: self._changed())
            sw.update_property([Gtk.AccessibleProperty.LABEL], [a.name])
            row = hbox(12, label(a.name, ("body",)), sw)
            row.get_first_child().set_hexpand(True)
            c.append(row)
            self.action_switches.append((a, sw))
        self.add_action_btn = button(_("Add a quick action"), "add", "tonal", small=True,
                                     cb=lambda *_: (self._add_own_action(None), self._changed()))
        self.add_action_btn.set_halign(Gtk.Align.START)
        c.append(self.add_action_btn)
        page.append(c)

        # The file itself, folded away: the fields above are the friendly way.
        self.code = EntryView(_("Each line is a key and its value. The fields above are a friendlier way to "
                                "change these lines; highlighted lines are what Save changes."))
        if highlight is not None:
            self.code.set_colors(highlight)
        c = card()
        c.append(self.code)
        file_box = Gtk.Expander(label=_("The entry file launchers read"))
        file_box.add_css_class("entry-expander")
        file_box.set_child(c)
        file_box.set_margin_top(18)
        page.append(file_box)
        self._current_text = editing.preview(app, self.original)

        self.problems = label("", ("small", "error-text"), wrap=True, chars=60)
        self.problems.set_margin_top(12)
        page.append(self.problems)
        where = app.override_path or os.path.join("~/.local/share/applications", app.id)
        page.append(label(_("Saving writes your own copy of this entry to {path}. Restore original puts the "
                            "system version back.").format(path=where) if app.system and not app.override_path else
                          _("Saving changes {path}. You can undo it right after.").format(path=where),
                          ("small", "faint"), wrap=True, chars=60))

        for e in (self.name, self.generic, self.comment, self.keywords, self.icon, self.command, self.wm_class,
                  self.workdir):
            e.connect("changed", lambda *_: self._changed())
        self.env.get_buffer().connect("changed", lambda *_: self._env_typed())
        for b in self.desk_buttons.values():
            b.connect("toggled", self._desk_toggled)

        self._ready = True
        self._changed()

    # The Display choice and Dark style switch, and the variables box: each
    # follows the other.

    def _env_lines(self):
        buf = self.env.get_buffer()
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        return [line.strip() for line in text.splitlines() if line.strip()]

    def _set_env(self, lines):
        self._env_quiet = True
        self.env.get_buffer().set_text("\n".join(lines))
        self._env_quiet = False
        self._changed()

    def _display_picked(self, mode):
        if mode != "custom":
            self.display.set_shown("custom", False)
            self._set_env(editing.with_display(self._env_lines(), mode))

    def _dark_picked(self, on):
        self._set_env(editing.with_dark(self._env_lines(), on))

    def _env_typed(self):
        if not self._env_quiet:
            lines = self._env_lines()
            mode = editing.display_mode(lines)
            self.display.set_shown("custom", mode == "custom")
            self.display.set_active(mode)
            self.dark.set_value(editing.dark_on(lines))
        self._changed()

    def _choose_workdir(self, *_a):
        from .dialogs import choose_file

        def chosen(path):
            if path:
                self.workdir.set_text(path)
        start = self.workdir.get_text().strip()
        choose_file(self.get_root(), _("Choose the folder it starts in"), chosen, folder=True,
                    start=os.path.expanduser(start) if start else None)

    def _add_own_action(self, a):
        """A quick action you added (or a new, empty one): its name, command,
        an on/off switch and Remove."""
        if a is None:
            taken = {x.id for x, _s in self.action_switches} | {x.id for x, *_r in self.own_actions}
            a = editing.Action(editing.new_action_id(_("action"), taken), "", True, "", True)
        name = _entry(a.name, _("Name, like New private window"))
        cmd = _entry(a.command, _("Command, like firefox --private-window"), mono=True)
        sw = Toggle(a.enabled, lambda _v: self._changed())
        sw.update_property([Gtk.AccessibleProperty.LABEL], [_("Show this quick action")])
        row = vbox(6, hbox(10, name, sw), cmd)
        row.add_css_class("card-inner")
        entry = (a, name, cmd, sw, row)

        def remove(*_x):
            self.own_actions.remove(entry)
            self.actions_card.remove(row)
            self._changed()
        rm = button(_("Remove"), "delete", "text", small=True, cb=remove)
        rm.set_halign(Gtk.Align.START)
        row.append(rm)
        for e in (name, cmd):
            e.connect("changed", lambda *_x: self._changed())
        self.own_actions.append(entry)
        before = getattr(self, "add_action_btn", None)
        if before is not None and before.get_parent() is self.actions_card:
            self.actions_card.insert_child_after(row, before.get_prev_sibling())
        else:
            self.actions_card.append(row)
        if a.name == "":
            name.grab_focus()

    def fields(self):
        buf = self.env.get_buffer()
        env_text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        actions = [editing.Action(a.id, a.name, sw.get_active(), a.command, False) for a, sw in self.action_switches]
        actions += [editing.Action(a.id, name.get_text(), sw.get_active(), cmd.get_text(), True)
                    for a, name, cmd, sw, _row in self.own_actions]
        return editing.Fields(
            name=self.name.get_text(),
            generic_name=self.generic.get_text(),
            comment=self.comment.get_text(),
            keywords=[k.strip() for k in self.keywords.get_text().split(",") if k.strip()],
            icon=self.icon.get_text().strip(),
            command=self.command.get_text(),
            env=[line.strip() for line in env_text.splitlines() if line.strip()],
            terminal=self.terminal.get_active(),
            prefers_gpu=self.gpu.get_active(),
            wm_class=self.wm_class.get_text().strip(),
            categories=self.cats.selected(),
            show_in=self.show_in.active() or "all",
            desktops=[k for k, b in self.desk_buttons.items() if b.get_active()],
            actions=actions,
            workdir=self.workdir.get_text().strip(),
            hidden=self.app.hidden,
        )

    def _changed(self):
        f = self.fields()
        problems = editing.validate(f)
        self.problems.set_label(" ".join(_(p) for p in problems))
        self.problems.set_visible(bool(problems))
        self.code.show(editing.preview(self.app, f), self._current_text)
        if self.picked is not None and f.icon == self._picked_path():
            self.preview.set_from_paintable(preview_texture(self.picked, 48))
        else:
            self.preview.set_from_gicon(gicon_for(f.icon))
        program = health.program_of(f.command)
        if program and not health.is_installed(program, os.environ):
            self.command_warning.set_label(_("{program} wasn't found in your PATH or the usual program folders. "
                                             "You can still save it.").format(program=program))
            self.command_warning.set_visible(True)
        else:
            self.command_warning.set_visible(False)
        if self._ready:
            self._on_change(self)

    # The desktop chips and Every desktop / Only these / All except these
    # agree: picking a desktop under Every desktop means Only these; clearing
    # the last one, or choosing Every desktop, means every desktop again.

    def _set_desks(self, keys):
        self._desk_quiet = True
        for k, b in self.desk_buttons.items():
            b.set_active(k in keys)
        self._desk_quiet = False

    def _picked_desks(self):
        return [k for k, b in self.desk_buttons.items() if b.get_active()]

    def _desk_toggled(self, *_):
        if self._desk_quiet:
            return
        picked = self._picked_desks()
        mode = self.show_in.active()
        if picked and mode == "all":
            self.show_in.set_active("only")
        elif not picked and mode != "all":
            self.show_in.set_active("all")
        if picked:
            self._desk_kept = picked
        self._changed()

    def _show_in_picked(self, mode):
        if mode == "all":
            if self._picked_desks():
                self._desk_kept = self._picked_desks()
            self._set_desks(())
        elif not self._picked_desks():
            # Back to Only these or All except these: the desktops picked before, or the current one.
            self._set_desks(self._desk_kept or editing.current_desktops()[:1])
        self._changed()

    def is_valid(self):
        return not editing.validate(self.fields())

    def dirty(self):
        """Whether anything differs from the saved entry."""
        return self.picked is not None or _comparable(self.fields()) != _comparable(self.original)

    def _picked_path(self):
        return launchers.icon_path(launchers.PREFIX + "icon-" + self.app.id)

    def _pick_material(self, *_):
        def picked(choice):
            self.picked = choice
            self.icon.set_text(self._picked_path())
            self.preview.set_from_paintable(preview_texture(choice, 48))

        current = self.icon.get_text().strip()
        previous = None
        if os.path.isabs(current) and current.endswith(".svg"):
            # An icon App Entries drew before opens with the same settings.
            try:
                previous = symbols.choice_from_svg(overrides.read_text(current) or "")
            except overrides.OverrideError:
                previous = None
        start = self.picked or previous or symbols.IconChoice("apps", "outlined", "rounded", "#2e9e7e")
        IconPicker(self.get_root(), start, picked, self._glyph).present()

    def _choose_icon(self, *_args):
        current = self.icon.get_text()
        choose_icon_file(self.get_root(), self.icon.set_text,
                         start=os.path.dirname(current) if os.path.isabs(current) else None)

    def result(self):
        """(fields, picked icon or None) to save, or None if a field is wrong."""
        fields = self.fields()
        if editing.validate(fields):
            return None
        picked = self.picked if self.picked is not None and fields.icon == self._picked_path() else None
        return fields, picked


def _comparable(f):
    """Fields with what the form tidies (spaces, empty lines) tidied."""
    from dataclasses import replace
    return replace(f, name=f.name.strip(), generic_name=f.generic_name.strip(), comment=f.comment.strip(),
                   command=f.command.strip(), icon=f.icon.strip(), wm_class=f.wm_class.strip(),
                   keywords=[k.strip() for k in f.keywords if k.strip()], env=[e.strip() for e in f.env if e.strip()],
                   categories=sorted(f.categories), desktops=sorted(f.desktops))
