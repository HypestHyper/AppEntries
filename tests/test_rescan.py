from unittest.mock import Mock

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")

from app_entries.ui import app  # noqa: E402


def test_automatic_change_with_nothing_to_do_does_not_rescan(monkeypatch):
    monkeypatch.setattr(app, "run_bg", lambda work, done: done(work()))
    win = Mock()
    app.MainWindow._run_changes(win, lambda: [None], None, "", quiet_if_empty=True)
    win.queue_rescan.assert_not_called()
    app.MainWindow._run_changes(win, lambda: [None], None, "")
    win.queue_rescan.assert_called_once_with(0)
