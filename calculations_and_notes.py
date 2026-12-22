# SPDX-License-Identifier: GPL-3.0-or-later
"""Calculations and Notes - IngeTrazo plugin."""

from __future__ import annotations

import contextlib
import io
import math
import re
import time
import traceback

from PySide6.QtCore import QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QLabel, QMessageBox,
    QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

try:
    from tools.base import Tool
except Exception:  # pragma: no cover
    try:
        from plugins import Tool
    except Exception:  # pragma: no cover
        Tool = object

try:
    from views.extension_api import ExtensionApp
except Exception:  # pragma: no cover
    ExtensionApp = None

PLUGIN_NAME = "Calculations and Notes"
PLUGIN_DATA_KEY = "calculations_and_notes"
LEGACY_PLUGIN_DATA_KEYS = ("side_notes", "python_notes")

_MATH_NAMES = (
    "sqrt", "sin", "cos", "tan", "asin", "acos",
    "atan", "atan2", "sinh", "cosh", "tanh", "log",
    "log10", "log2", "exp", "floor", "ceil", "fabs",
    "hypot", "degrees", "radians", "pi", "e", "tau",
    "inf", "nan", "gcd", "factorial",
)

_ASSIGN_RE = re.compile(
    r"^(\s*)([A-Za-z_][A-Za-z0-9_]*)\s*=(?!=)\s*(\S.*)$")
# A result appended by a previous run: the base
# expression is greedy, so the last " = " is the
# separator even when the expression compares.
_RESULT_RE = re.compile(r"^(\s*=.*\S)\s+=\s+\S.*$")
_OUTPUT_PREFIX = "    | "


def new_namespace():
    """Session namespace: math names, no import needed."""
    namespace = {"__builtins__": __builtins__}
    for name in _MATH_NAMES:
        if hasattr(math, name):
            namespace[name] = getattr(math, name)
    return namespace


def _format_result(value):
    if isinstance(value, float):
        if value == int(value) and abs(value) < 1e15:
            return repr(value)
        return repr(round(value, 10))
    return repr(value)


def _error_text(exc):
    return "Error: %s: %s" % (type(exc).__name__, exc)


def run_notes(text, namespace=None):
    """Run the calculations in a notes text.

    Returns (new_text, stats). Plain note lines are
    returned untouched. "=" lines gain or update an
    appended " = result"; assignment lines define
    variables; ">>>" lines execute and their printed
    output is shown below them, replaced on rerun.
    Errors are reported inline per line.
    """
    if namespace is None:
        namespace = new_namespace()
    else:
        for name in _MATH_NAMES:
            if name not in namespace and hasattr(math, name):
                namespace[name] = getattr(math, name)
        namespace.setdefault("__builtins__", __builtins__)

    lines = text.split("\n")
    out = []
    stats = {"expressions": 0, "assignments": 0,
             "statements": 0, "errors": 0}
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        stripped = line.strip()

        if stripped.startswith(">>>"):
            stats["statements"] += 1
            code = stripped[3:].strip()
            # Drop the output block of a previous run.
            while (index < len(lines)
                   and lines[index].startswith(
                       _OUTPUT_PREFIX)):
                index += 1
            out.append(line)
            buffer = io.StringIO()
            try:
                with contextlib.redirect_stdout(buffer):
                    exec(compile(code, "<notes>", "exec"),
                         namespace)
                printed = buffer.getvalue().rstrip("\n")
            except Exception as exc:
                stats["errors"] += 1
                printed = buffer.getvalue().rstrip("\n")
                if printed:
                    printed += "\n"
                printed += _error_text(exc)
            for printed_line in printed.split("\n"):
                if printed_line or printed:
                    out.append(_OUTPUT_PREFIX + printed_line)
            continue

        if stripped.startswith("="):
            stats["expressions"] += 1
            match = _RESULT_RE.match(line)
            base = match.group(1) if match else line.rstrip()
            code = base.strip()[1:].strip()
            try:
                value = eval(compile(code, "<notes>", "eval"),
                             namespace)
                out.append("%s = %s" % (
                    base, _format_result(value)))
            except Exception as exc:
                stats["errors"] += 1
                out.append("%s = %s" % (
                    base, _error_text(exc)))
            continue

        match = _ASSIGN_RE.match(
            re.sub(r"\s+# Error:.*$", "", line))
        if match:
            line = re.sub(r"\s+# Error:.*$", "", line)
            code = "%s = %s" % (match.group(2),
                                match.group(3))
            try:
                compiled = compile(code, "<notes>", "exec")
            except SyntaxError:
                # Not Python: a note that happens to
                # contain "=", left untouched.
                out.append(line)
                continue
            stats["assignments"] += 1
            try:
                exec(compiled, namespace)
                out.append(line)
            except Exception as exc:
                stats["errors"] += 1
                out.append("%s  # %s" % (
                    line.rstrip(), _error_text(exc)))
            continue

        out.append(line)

    return "\n".join(out), stats


def read_note_file(path):
    """Read an imported note file as text."""
    with open(path, "r", encoding="utf-8",
              errors="replace") as handle:
        return handle.read()


def write_note_file(path, text):
    """Write the notes to an exported file."""
    with open(path, "w", encoding="utf-8",
              newline="\n") as handle:
        handle.write(text)
    return path


def append_note_text(existing, imported):
    """Append imported text below existing notes."""
    imported = imported.strip("\n")
    if not existing.strip():
        return imported
    if not imported.strip():
        return existing
    return existing.rstrip("\n") + "\n\n" + imported


class CalculationsAndNotesPanel(QWidget):
    """Pinned notepad panel with Python calculations."""

    def __init__(self, app=None, parent=None):
        super().__init__(parent)
        self._app = app
        self._dock = None
        self._namespace = new_namespace()
        # The scene (file tab) the editor text belongs
        # to. Notes are only ever written to this scene,
        # never to whichever scene is current later.
        self._bound_scene = None
        self._bound_identity = None
        self._loading = False
        self._last_saved_text = None

        layout = QVBoxLayout(self)
        # No panel title: the plugin name already says it.
        self.editor = QPlainTextEdit()
        self.editor.setPlainText("")  # blank by default
        try:
            self.editor.setPlaceholderText(
                "Write notes and calculations...")
        except Exception:
            pass
        try:
            font = QFont("Consolas")
            font.setStyleHint(QFont.Monospace)
            self.editor.setFont(font)
        except Exception:
            pass
        layout.addWidget(self.editor, 1)

        row = QHBoxLayout()
        self.run_button = QPushButton("Run calculations")
        self.run_button.clicked.connect(self._run)
        row.addWidget(self.run_button)
        self.save_button = QPushButton("Save notes")
        self.save_button.clicked.connect(
            lambda: self._save(report=True))
        row.addWidget(self.save_button)
        self.import_button = QPushButton("Import note")
        self.import_button.clicked.connect(
            self._import_note)
        row.addWidget(self.import_button)
        self.export_button = QPushButton("Export note")
        self.export_button.clicked.connect(
            self._export_note)
        row.addWidget(self.export_button)
        layout.addLayout(row)

        self.status = QLabel(
            "Write notes and calculations, then run.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        # Save after edits, once typing pauses.
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(800)
        self._save_timer.timeout.connect(self._save)
        self.editor.textChanged.connect(self._edited)

        # Switching file tabs does not hide or show this
        # pinned panel, so poll for a scene change and
        # swap the notes with the tab.
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(300)
        self._poll_timer.timeout.connect(self._sync_scene)
        self._poll_timer.start()

        self._sync_scene()

    # -- scene and persistence -------------------------

    def _scene(self):
        # Prefer a tab-aware active/current scene when
        # the host exposes one, so switching file tabs
        # is seen even if a plain scene stays fixed.
        sources = [self._app]
        window = getattr(self._app, "window", None)
        if callable(window):
            try:
                window = window()
            except Exception:
                window = None
        sources.append(window)
        viewport = getattr(self._app, "viewport", None)
        if callable(viewport):
            try:
                viewport = viewport()
            except Exception:
                viewport = None
        sources.append(viewport)
        for attr in ("active_scene", "current_scene",
                     "scene", "model"):
            for source in sources:
                if source is None:
                    continue
                scene = getattr(source, attr, None)
                if scene is not None:
                    return (scene() if callable(scene)
                            else scene)
        return None

    def _file_label(self, scene):
        """File path or name identifying a scene, if any."""
        sources = [scene, self._app]
        window = getattr(self._app, "window", None)
        if callable(window):
            try:
                window = window()
            except Exception:
                window = None
        sources.append(window)
        for source in sources:
            if source is None:
                continue
            for attr in ("filepath", "file_path", "path",
                         "filename", "file_name",
                         "current_file", "current_path"):
                value = getattr(source, attr, None)
                if callable(value):
                    try:
                        value = value()
                    except Exception:
                        value = None
                if isinstance(value, str) and value:
                    return value
        for attr in ("name", "title"):
            value = getattr(scene, attr, None)
            if isinstance(value, str) and value:
                return value
        return ""

    def _scene_identity(self, scene):
        return (id(scene), self._file_label(scene))

    @staticmethod
    def _saved_text(scene):
        data = getattr(scene, "plugin_data", None)
        if not isinstance(data, dict):
            return None
        saved = data.get(PLUGIN_DATA_KEY)
        if saved is None:
            for legacy_key in LEGACY_PLUGIN_DATA_KEYS:
                saved = data.get(legacy_key)
                if saved is not None:
                    break
        if isinstance(saved, dict):
            text = saved.get("text")
            return text if isinstance(text, str) else None
        if isinstance(saved, str):
            return saved
        return None

    def _set_editor_text(self, text):
        self._loading = True
        try:
            self.editor.setPlainText(text)
        finally:
            self._loading = False

    def _bind_and_load(self, scene):
        """Bind the editor to a scene and show its notes."""
        self._bound_scene = scene
        self._bound_identity = self._scene_identity(scene)
        text = self._saved_text(scene)
        self._last_saved_text = text
        self._namespace = new_namespace()
        self._set_editor_text(text or "")
        if text:
            self.status.setText(
                "Notes reloaded from the scene.")

    def _sync_scene(self):
        """Follow file-tab switches, notes per scene.

        On a switch the editor text is first saved to
        the scene it was loaded from, then the new
        scene's own notes are loaded (blank when it has
        none). Returns True when the scene changed.
        """
        try:
            scene = self._scene()
            if scene is None:
                return False
            if self._bound_scene is None:
                orphan = self.editor.toPlainText()
                self._bind_and_load(scene)
                if orphan.strip() and not self._last_saved_text:
                    # Typed before any scene existed: keep
                    # it, now owned by this scene.
                    self._set_editor_text(orphan)
                    self._save_to(scene)
                return True
            if (scene is self._bound_scene
                    and self._scene_identity(scene)
                    == self._bound_identity):
                # Same file. Reload only if the saved
                # text changed behind an unedited editor
                # (file reopened into the same scene).
                saved = self._saved_text(scene)
                if (saved != self._last_saved_text
                        and self.editor.toPlainText()
                        == (self._last_saved_text or "")):
                    self._bind_and_load(scene)
                    return True
                return False
            # The current file changed.
            if scene is not self._bound_scene:
                # Save the editor text to its own scene
                # before leaving it.
                self._save_timer.stop()
                self._save_to(self._bound_scene)
            if scene is self._bound_scene:
                # Same scene object, new file label. If
                # its saved notes are still the ones this
                # editor came from, it is a rename or
                # Save As: keep editing the same notes.
                if self._saved_text(scene) == \
                        self._last_saved_text:
                    self._bound_identity = \
                        self._scene_identity(scene)
                    return False
                # A new file was loaded into the scene:
                # its plugin data was already swapped, so
                # saving the old text would contaminate
                # the new file. Just load its notes.
            self._bind_and_load(scene)
            return True
        except Exception:
            traceback.print_exc()
            return False

    def _load(self):
        """Reload notes of the current scene."""
        return self._sync_scene()

    def _save_to(self, scene):
        """Write the editor text into one given scene."""
        if scene is None:
            return False
        data = getattr(scene, "plugin_data", None)
        if data is None:
            try:
                scene.plugin_data = {}
                data = scene.plugin_data
            except Exception:
                data = None
        if not isinstance(data, dict):
            return False
        text = self.editor.toPlainText()
        data[PLUGIN_DATA_KEY] = {"text": text}
        if scene is self._bound_scene:
            self._last_saved_text = text
        return True

    def _save(self, report=False):
        try:
            if self._sync_scene():
                # The tab had changed: the old notes went
                # to their own scene and this scene's
                # notes are now shown. Writing the shown
                # text back would only mark it modified.
                if report:
                    self.status.setText(
                        "Notes of this file loaded; each "
                        "file keeps its own notes.")
                return True
            scene = self._bound_scene
            if scene is None:
                if report:
                    self.status.setText(
                        "No scene available to save in.")
                return False
            if not self._save_to(scene):
                if report:
                    self.status.setText(
                        "Scene does not accept plugin data.")
                return False
            if report:
                self.status.setText(
                    "Notes saved in the scene. Saving "
                    "the file keeps them; reopening "
                    "shows them again.")
            return True
        except Exception as exc:
            traceback.print_exc()
            if report:
                QMessageBox.warning(self, PLUGIN_NAME,
                                    str(exc))
            return False

    def _edited(self):
        if not self._loading:
            self._save_timer.start()

    def showEvent(self, event):
        # Reopening the panel on another scene reloads
        # that scene's notes.
        self._sync_scene()
        try:
            super().showEvent(event)
        except Exception:
            pass

    def focusInEvent(self, event):
        self._sync_scene()
        try:
            super().focusInEvent(event)
        except Exception:
            pass

    # -- importing -------------------------------------

    def _import_note(self):
        try:
            self._sync_scene()
            path, _filter = QFileDialog.getOpenFileName(
                self, "Import note", "",
                "Notes (*.txt *.md *.py);;"
                "Text (*.txt);;Markdown (*.md);;"
                "Python (*.py);;All files (*)")
            if not path:
                return False
            imported = read_note_file(path)
            new_text = append_note_text(
                self.editor.toPlainText(), imported)
            self._loading = True
            try:
                self.editor.setPlainText(new_text)
            finally:
                self._loading = False
            self._save()
            name = path.replace("\\", "/").rsplit(
                "/", 1)[-1]
            self.status.setText(
                "Imported note %s. Notes saved in the "
                "scene." % name)
            return True
        except Exception as exc:
            traceback.print_exc()
            QMessageBox.warning(self, PLUGIN_NAME, str(exc))
            return False

    # -- exporting -------------------------------------

    def _export_note(self):
        try:
            self._sync_scene()
            path, _filter = QFileDialog.getSaveFileName(
                self, "Export note", "notes.txt",
                "Text (*.txt);;Markdown (*.md);;"
                "All files (*)")
            if not path:
                return False
            if "." not in path.replace(
                    "\\", "/").rsplit("/", 1)[-1]:
                path += ".txt"
            write_note_file(
                path, self.editor.toPlainText())
            name = path.replace("\\", "/").rsplit(
                "/", 1)[-1]
            self.status.setText(
                "Exported note %s." % name)
            return True
        except Exception as exc:
            traceback.print_exc()
            QMessageBox.warning(self, PLUGIN_NAME, str(exc))
            return False

    # -- running ---------------------------------------

    def _run(self):
        try:
            self._sync_scene()
            started = time.time()
            text = self.editor.toPlainText()
            new_text, stats = run_notes(
                text, self._namespace)
            if new_text != text:
                cursor = self.editor.textCursor()
                position = cursor.position()
                self._loading = True
                try:
                    self.editor.setPlainText(new_text)
                    cursor.setPosition(
                        min(position, len(new_text)))
                    self.editor.setTextCursor(cursor)
                finally:
                    self._loading = False
            self._save()
            elapsed = time.time() - started
            self.status.setText(
                "Ran %d expression(s), %d assignment(s), "
                "%d statement(s), %d error(s), in %.2f s. "
                "Notes saved in the scene."
                % (stats["expressions"],
                   stats["assignments"],
                   stats["statements"], stats["errors"],
                   elapsed))
        except Exception as exc:
            traceback.print_exc()
            QMessageBox.warning(self, PLUGIN_NAME, str(exc))


_APP = None
_PANEL = None


def setup(app):
    """Pin the panel in the plugins window from the start."""
    global _APP, _PANEL
    _APP = app
    try:
        panel = CalculationsAndNotesPanel(app)
        _PANEL = panel
        try:
            dock = app.add_panel(PLUGIN_NAME, panel,
                                 name="calculations_and_notes")
            panel._dock = dock
        except Exception:
            panel._dock = None
        return panel
    except Exception:
        traceback.print_exc()
        _PANEL = None
        return None


class CalculationsAndNotesTool(Tool):
    """Extensions menu entry: bring the panel forward."""

    name = PLUGIN_NAME
    description = (
        "Calculations and notes. Notes save in the "
        "scene.")
    uses_snap = False
    allow_inferences = False

    def on_activate(self, viewport):
        global _APP, _PANEL
        if _PANEL is None and ExtensionApp is not None:
            try:
                window = viewport.window()
                app = ExtensionApp(window, "calculations_and_notes")
                _APP = app
                setup(app)
            except Exception:
                traceback.print_exc()
        if _PANEL is not None:
            try:
                if _APP is not None and getattr(
                        _PANEL, "_dock", None) is not None:
                    _APP.show_panel(_PANEL._dock)
                _PANEL._sync_scene()
                _PANEL.show()
                _PANEL.raise_()
            except Exception:
                pass
