# SPDX-License-Identifier: GPL-3.0-or-later
"""Calculations, Notes and Multimedia.

IngeTrazo plugin.
"""

from __future__ import annotations

import base64
import contextlib
import io
import os
import math
import json
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
import traceback
import copy
import uuid
import unicodedata
import urllib.parse

from PySide6.QtCore import (
    QBuffer, QByteArray, QEvent, QIODevice, QRectF,
    QSettings, QSize, Qt, QTimer, QUrl,
)
from PySide6.QtGui import (
    QBrush, QColor, QDesktopServices, QFont, QIcon,
    QImage, QMovie, QPainter, QPen, QPixmap,
    QTextCursor,
    QTextCharFormat,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog,
    QFileDialog, QHBoxLayout, QInputDialog, QLabel,
    QGraphicsRectItem,
    QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox,
    QPlainTextEdit, QPushButton, QScrollArea, QSlider,
    QSplitter,
    QTextEdit,
    QTabBar,
    QVBoxLayout, QWidget,
)

try:
    from PySide6.QtPdf import QPdfDocument
except Exception:  # QtPdf may not ship with the host
    QPdfDocument = None

try:
    from PySide6.QtMultimedia import (
        QAudioOutput, QMediaPlayer, QVideoSink)
    from PySide6.QtMultimediaWidgets import QVideoWidget
except Exception:  # QtMultimedia may not ship
    QAudioOutput = QMediaPlayer = QVideoSink = None
    QVideoWidget = None

try:
    from PySide6.QtWebEngineWidgets import QWebEngineView
except Exception:  # QtWebEngine may not ship
    QWebEngineView = None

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

PLUGIN_NAME = "Calculations, Notes and Multimedia"
PLUGIN_DATA_KEY = "calculations_notes_multimedia"
LEGACY_PLUGIN_DATA_KEYS = (
    "calculations_and_notes", "side_notes",
    "python_notes")

# Movable, retractable horizontal divisions between
# the panel fields, in reading order: the editor
# directly under the block tabs, the multimedia
# strip, the action buttons (Run calculations to
# Export note), and only then search with its
# results and zoom preview side by side. Reading a
# block never jumps over the search group.
SPLITTER_SECTION_NAMES = (
    "editor", "multimedia", "actions",
    "search and zoom preview")
SPLITTER_DEFAULT_SIZES = (340, 220, 36, 260)
SPLITTER_MINIMUM_SIZES = (90, 64, 32, 80)
ACTIONS_SECTION_INDEX = SPLITTER_SECTION_NAMES.index(
    "actions")
SEARCH_SECTION_INDEX = SPLITTER_SECTION_NAMES.index(
    "search and zoom preview")
# The two columns inside the search section: the
# occurrence list and the zoom preview, side by side
# across a movable vertical division.
SEARCH_COLUMN_NAMES = ("occurrences", "zoom preview")
SEARCH_COLUMN_DEFAULT_SIZES = (260, 260)
SEARCH_COLUMN_MINIMUM_SIZES = (90, 90)


def occurrence_summary(counts, total):
    """Occurrence count line above the result list."""
    viewport = sum(counts.get(kind, 0) for kind in
                   ("group", "layer", "text", "label"))
    return ("Occurrences: %d (%d notes, %d viewport, "
            "%d sheet composer)"
            % (total, counts.get("note", 0), viewport,
               counts.get("sheet", 0)))


def _clean_splitter_sizes(sizes, count):
    if isinstance(sizes, str):
        sizes = sizes.split(",")
    if not isinstance(sizes, (list, tuple)):
        return None
    if len(sizes) != count:
        return None
    cleaned = []
    for value in sizes:
        try:
            value = int(round(float(value)))
        except (TypeError, ValueError):
            return None
        if value < 0:
            return None
        cleaned.append(value)
    if sum(cleaned) <= 0:
        return None
    return cleaned


def normalize_splitter_sizes(sizes):
    """Saved division sizes in the current order.

    Editor, multimedia, actions, search/preview.
    A zero size is a retracted section and is kept.
    """
    return _clean_splitter_sizes(
        sizes, len(SPLITTER_DEFAULT_SIZES))


def normalize_legacy_splitter_sizes(sizes):
    """Migrate sizes saved before the search group
    moved below the action buttons.

    The previous order was search/preview, editor,
    multimedia; before that, search and zoom preview
    were stacked sections of their own. Both become
    editor, multimedia, actions, search/preview,
    keeping every height the user had chosen.
    """
    if isinstance(sizes, str):
        sizes = sizes.split(",")
    if not isinstance(sizes, (list, tuple)):
        return None
    if len(sizes) == 4:
        cleaned = _clean_splitter_sizes(sizes, 4)
        if cleaned is None:
            return None
        search = cleaned[0] + cleaned[1]
        editor, multimedia = cleaned[2], cleaned[3]
    elif len(sizes) == 3:
        cleaned = _clean_splitter_sizes(sizes, 3)
        if cleaned is None:
            return None
        search, editor, multimedia = cleaned
    else:
        return None
    return [editor, multimedia,
            SPLITTER_DEFAULT_SIZES[ACTIONS_SECTION_INDEX],
            search]


def toggle_splitter_section(sizes, index, previous):
    """Collapse or expand one splitter section.

    Returns (new_sizes, new_previous). Collapsing
    gives the freed height to the editor (or to the
    next open section when the editor itself is
    collapsed); expanding takes it back from the
    same place, never below that section minimum.
    ``previous`` remembers the size each section
    had before it was retracted.
    """
    sizes = list(sizes)
    previous = dict(previous or {})
    count = len(sizes)
    if not 0 <= index < count:
        return sizes, previous
    if index == ACTIONS_SECTION_INDEX:
        # The action buttons never retract.
        return sizes, previous
    editor = SPLITTER_SECTION_NAMES.index("editor")

    def donor():
        order = [editor] + [i for i in range(count)
                            if i != editor]
        for i in order:
            if i != index \
                    and i != ACTIONS_SECTION_INDEX \
                    and sizes[i] > \
                    SPLITTER_MINIMUM_SIZES[i]:
                return i
        return None

    if sizes[index] > 0:
        previous[index] = sizes[index]
        freed = sizes[index]
        sizes[index] = 0
        target = donor()
        if target is None:
            target = (editor if index != editor
                      else SPLITTER_SECTION_NAMES.index(
                          "multimedia"))
        sizes[target] += freed
    else:
        wanted = previous.get(
            index, SPLITTER_DEFAULT_SIZES[index])
        wanted = max(wanted,
                     SPLITTER_MINIMUM_SIZES[index])
        source = donor()
        if source is not None:
            take = min(wanted, sizes[source] -
                       SPLITTER_MINIMUM_SIZES[source])
            take = max(take, 0)
            sizes[source] -= take
            sizes[index] = take
        if sizes[index] < SPLITTER_MINIMUM_SIZES[index]:
            # No section can spare the height (small
            # panel): still reopen at the minimum and
            # let Qt rebalance the total.
            sizes[index] = SPLITTER_MINIMUM_SIZES[index]
    return sizes, previous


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
_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
_IMAGE_EXTS = {
    ".png": "image/png", ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg", ".gif": "image/gif",
    ".bmp": "image/bmp", ".webp": "image/webp",
    ".svg": "image/svg+xml",
}
_PDF_EXTS = {".pdf": "application/pdf"}
_VIDEO_EXTS = {
    ".mp4": "video/mp4", ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
}
_ATTACHMENT_EXTS = dict(_IMAGE_EXTS, **_PDF_EXTS)
_ATTACHMENT_EXTS.update(_VIDEO_EXTS)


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




# -- note blocks ---------------------------------------
# One file (scene) holds several independent note
# blocks. Each block owns its text, its embedded
# media/web entries and, in the panel session, its
# own calculation namespace. The saved form is
# {"blocks": [...], "active_block": id} plus a
# text/images mirror of the active block, so the
# previous single-block version still reads it.
# Older saves without "blocks" migrate losslessly:
# their text and media become the first block.

_BLOCK_MARKER_RE = re.compile(
    r"^<!--\s*calculations-notes-block:\s*(.*?)\s*-->\s*$",
    re.M)


def make_note_block(name="Block 1", text="",
                    images=None, block_id=None):
    return {
        "id": str(block_id or uuid.uuid4().hex[:12]),
        "name": str(name or "Block 1"),
        "text": text or "",
        "images": copy.deepcopy(images or {}),
    }


def unique_block_name(blocks, base="Block"):
    names = {str(b.get("name", "")) for b in blocks}
    if base not in names:
        return base
    number = 2
    while "%s %d" % (base, number) in names:
        number += 1
    return "%s %d" % (base, number)


def normalize_note_blocks(raw_blocks, fallback_text=None,
                          fallback_images=None,
                          active_id=None):
    """Sanitize saved blocks; always at least one."""
    blocks = []
    seen_ids = set()
    if isinstance(raw_blocks, list):
        for raw in raw_blocks:
            if not isinstance(raw, dict):
                continue
            block = make_note_block(
                raw.get("name") or
                "Block %d" % (len(blocks) + 1),
                raw.get("text") if isinstance(
                    raw.get("text"), str) else "",
                raw.get("images") if isinstance(
                    raw.get("images"), dict) else {},
                raw.get("id"))
            if block["id"] in seen_ids:
                block["id"] = uuid.uuid4().hex[:12]
            seen_ids.add(block["id"])
            blocks.append(block)
    if not blocks:
        blocks = [make_note_block(
            "Block 1", fallback_text or "",
            fallback_images or {})]
    active = None
    for block in blocks:
        if block["id"] == active_id:
            active = block["id"]
            break
    return blocks, active or blocks[0]["id"]


def blocks_from_plugin_data(data):
    """(blocks, active_id) merged across plugin names.

    The newest entry carrying "blocks" wins. Without
    blocks anywhere, text/media merged across the
    legacy keys (blank new text never shadows older
    notes) become the first block, losslessly.
    """
    if not isinstance(data, dict):
        return normalize_note_blocks(None)
    keys = list(reversed(LEGACY_PLUGIN_DATA_KEYS))
    keys.append(PLUGIN_DATA_KEY)
    text = None
    images = {}
    raw_blocks = None
    active_id = None
    for key in keys:
        saved = data.get(key)
        if isinstance(saved, dict):
            if isinstance(saved.get("blocks"), list) \
                    and saved["blocks"]:
                raw_blocks = saved["blocks"]
                active_id = saved.get("active_block")
            value = saved.get("text")
            if isinstance(value, str) and value.strip():
                text = value
            elif text is None and isinstance(value, str):
                text = value
            if isinstance(saved.get("images"), dict):
                for media_id, entry in \
                        saved["images"].items():
                    if isinstance(entry, dict):
                        images[str(media_id)] = dict(entry)
        elif isinstance(saved, str) and saved.strip():
            text = saved
    return normalize_note_blocks(
        raw_blocks, text, images, active_id)


def duplicate_note_block(block, blocks):
    clone = make_note_block(
        unique_block_name(
            blocks, str(block.get("name", "Block"))
            + " copy"),
        block.get("text", ""), block.get("images", {}))
    return clone


def export_blocks_text(blocks):
    """All blocks in one Markdown text, media inline."""
    parts = []
    for block in blocks:
        name = str(block.get("name", "Block")).replace(
            "-->", "").strip() or "Block"
        parts.append(
            "<!-- calculations-notes-block: %s -->\n\n%s"
            % (name, export_text(
                block.get("text", ""),
                block.get("images", {}))))
    return "\n\n".join(parts) + "\n"


def parse_blocks_text(text):
    """[(name, raw_text)] from an all-blocks export.

    Returns None when the text carries no block
    marker, so a plain note imports as before.
    """
    matches = list(_BLOCK_MARKER_RE.finditer(text or ""))
    if not matches:
        return None
    parsed = []
    head = text[:matches[0].start()].strip()
    if head:
        parsed.append(("Block 1", head))
    for index, match in enumerate(matches):
        end = (matches[index + 1].start()
               if index + 1 < len(matches) else len(text))
        parsed.append((
            match.group(1).strip() or
            "Block %d" % (len(parsed) + 1),
            text[match.end():end].strip("\n")))
    return parsed


def image_refs(text):
    """Markdown image references: (alt, target) pairs."""
    return _IMAGE_RE.findall(text or "")


def make_image_entry(name, raw):
    ext = os.path.splitext(name or "")[1].lower()
    return {"name": name or "image.png",
            "mime": _ATTACHMENT_EXTS.get(ext, "image/png"),
            "data": base64.b64encode(raw).decode("ascii")}


def is_pdf_entry(entry):
    return bool(entry) and (
        entry.get("mime") == "application/pdf"
        or str(entry.get("name", "")).lower().endswith(".pdf"))


def is_video_entry(entry):
    return bool(entry) and (
        str(entry.get("mime", "")).startswith("video/")
        or os.path.splitext(
            str(entry.get("name", "")))[1].lower()
        in _VIDEO_EXTS)


def is_gif_entry(entry, raw=None):
    if raw:
        return raw[:6] in (b"GIF87a", b"GIF89a")
    return bool(entry) and (
        entry.get("mime") == "image/gif"
        or str(entry.get("name", "")).lower().endswith(".gif"))


def is_web_entry(entry):
    return bool(entry) and bool(entry.get("url"))


def normalize_web_url(value):
    value = (value or "").strip().strip("<>\"'")
    if not value or any(c.isspace() for c in value) \
            or any(c in value for c in "[]()"):
        return ""
    if "://" not in value:
        value = "https://" + value
    try:
        parsed = urllib.parse.urlparse(value)
    except Exception:
        return ""
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    return value


def make_web_entry(url, title="", icon_raw=None):
    host = urllib.parse.urlparse(url).netloc
    entry = {"name": title or host or url,
             "mime": "text/html", "url": url, "data": ""}
    if icon_raw:
        entry["icon"] = base64.b64encode(icon_raw).decode("ascii")
    return entry


def fetch_web_metadata(url, timeout=3):
    """Best-effort (title, favicon bytes); never raises."""
    title, icon = "", None
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "CalculationsNotesMultimedia/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(262144)
        match = re.search(rb"<title[^>]*>(.*?)</title>", raw,
                          re.I | re.S)
        if match:
            import html as _html
            title = _html.unescape(match.group(1).decode(
                "utf-8", "ignore")).strip()
            title = re.sub(r"\s+", " ", title)[:120]
    except Exception:
        pass
    try:
        parsed = urllib.parse.urlparse(url)
        icon_url = "%s://%s/favicon.ico" % (parsed.scheme, parsed.netloc)
        req = urllib.request.Request(
            icon_url, headers={"User-Agent": "CalculationsNotesMultimedia/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            icon = resp.read(65536) or None
    except Exception:
        icon = None
    return title, icon


def add_web_entry(images, url, title="", icon_raw=None):
    url = normalize_web_url(url)
    if not url:
        return None
    for existing_id, existing in images.items():
        if isinstance(existing, dict) and existing.get("url") == url:
            return existing_id
    number = 1
    while "web%d" % number in images:
        number += 1
    web_id = "web%d" % number
    images[web_id] = make_web_entry(url, title, icon_raw)
    return web_id


def mime_web_urls(mime):
    urls = []
    if mime is None:
        return urls
    try:
        for url in (mime.urls() if mime.hasUrls() else []) or []:
            text = url.toString()
            if text.lower().startswith(("http://", "https://")) \
                    and text not in urls:
                urls.append(text)
    except Exception:
        pass
    if urls:
        return urls
    try:
        text = mime.text() if mime.hasText() else ""
    except Exception:
        text = ""
    lines = [line.strip() for line in (text or "").splitlines()
             if line.strip()]
    if lines and all(normalize_web_url(line)
                     and "://" in line for line in lines):
        return [normalize_web_url(line) for line in lines]
    return urls


def _attachment_prefix(name):
    lower = (name or "").lower()
    if lower.endswith(".pdf"):
        return "pdf"
    if os.path.splitext(lower)[1] in _VIDEO_EXTS:
        return "vid"
    return "img"


def embed_image_file(path, images):
    """Read an image file into the store; return its id."""
    with open(path, "rb") as handle:
        raw = handle.read()
    name = os.path.basename(path)
    prefix = _attachment_prefix(name)
    number = 1
    while "%s%d" % (prefix, number) in images:
        number += 1
    image_id = "%s%d" % (prefix, number)
    images[image_id] = make_image_entry(name, raw)
    return image_id


def export_text(text, images):
    """Notes text with stored images as data URIs."""
    def replace(match):
        alt, target = match.group(1), match.group(2).strip()
        if target.startswith(("image:", "img:", "pdf:", "video:", "web:")):
            entry = (images or {}).get(
                target.split(":", 1)[1])
            if entry and entry.get("url"):
                return "[%s](%s)" % (alt or entry.get("name", "Web page"),
                                      entry["url"])
            if entry:
                return "![%s](data:%s;base64,%s)" % (
                    alt, entry.get("mime", "image/png"),
                    entry.get("data", ""))
        return match.group(0)
    return _IMAGE_RE.sub(replace, text or "")


def import_text_images(text, images, base_dir=""):
    """Embed data-URI and local-path images of imported text."""
    def replace(match):
        alt, target = match.group(1), match.group(2).strip()
        raw = None
        name = alt or "image.png"
        if target.startswith("data:") and ";base64," in target:
            header, payload = target[5:].split(";base64,", 1)
            try:
                raw = base64.b64decode(payload)
            except Exception:
                return match.group(0)
            for ext, mime in _ATTACHMENT_EXTS.items():
                if mime == header:
                    base = alt or "image"
                    name = (base if base.lower()
                            .endswith(ext) else base + ext)
                    break
        elif not target.startswith(("image:", "img:",
                                    "pdf:", "video:",
                                    "http://",
                                    "https://")):
            path = _path_from_uri(target)
            if base_dir and not os.path.isabs(path) \
                    and not re.match(r"^[A-Za-z]:[\\/]", path):
                path = os.path.join(base_dir, path)
            if os.path.splitext(path)[1].lower() \
                    in _ATTACHMENT_EXTS \
                    and os.path.isfile(path):
                name = os.path.basename(path)
                with open(path, "rb") as handle:
                    raw = handle.read()
        if raw is None:
            return match.group(0)
        prefix = _attachment_prefix(name)
        number = 1
        while "%s%d" % (prefix, number) in images:
            number += 1
        image_id = "%s%d" % (prefix, number)
        images[image_id] = make_image_entry(name, raw)
        scheme = {"img": "image", "pdf": "pdf",
                  "vid": "video"}[prefix]
        return "![%s](%s:%s)" % (alt, scheme, image_id)
    converted = _IMAGE_RE.sub(replace, text or "")
    def replace_link(match):
        title, url = match.group(1), normalize_web_url(match.group(2))
        if not url:
            return match.group(0)
        web_id = add_web_entry(images, url, title)
        return "![%s](web:%s)" % (title or url, web_id)
    converted = re.sub(
        r"(?<!\!)\[([^\]]*)\]\((https?://[^)\s]+)\)",
        replace_link, converted)
    converted, _count = normalize_bare_media_refs(
        converted, images, base_dir)
    return converted


def _is_image_path(path):
    return (isinstance(path, str)
            and os.path.splitext(path)[1].lower()
            in _ATTACHMENT_EXTS)


def _is_pdf_path(path):
    return (isinstance(path, str)
            and os.path.splitext(path)[1].lower() == ".pdf")


def _is_video_path(path):
    return (isinstance(path, str)
            and os.path.splitext(path)[1].lower()
            in _VIDEO_EXTS)


def _path_from_uri(value):
    """Local path from a file URI or plain path text."""
    value = (value or "").strip().strip('"').strip("'")
    if not value or value.startswith("#"):
        return ""
    if value.lower().startswith("file:"):
        parsed = urllib.parse.urlparse(value)
        path = urllib.parse.unquote(parsed.path or "")
        netloc = urllib.parse.unquote(parsed.netloc or "")
        if re.match(r"^[A-Za-z]:$", netloc):
            # file://C:/... (two slashes, drive as host).
            path = netloc + path
        elif netloc and netloc.lower() != "localhost":
            path = "//" + netloc + path
        # file:///C:/... on Windows.
        if len(path) >= 3 and path[0] == "/" \
                and path[2] == ":":
            path = path[1:]
        return path
    return value


def mime_image_paths(mime):
    """Image file paths carried by drag/drop mime data.

    Reads the URL list first, then a text/uri-list or
    plain-text payload, which some file managers and
    browsers send instead of proper URLs.
    """
    paths = []
    if mime is None:
        return paths
    try:
        urls = mime.urls() if mime.hasUrls() else []
    except Exception:
        urls = []
    for url in urls or []:
        try:
            path = (url.toLocalFile()
                    if url.isLocalFile() else "")
        except Exception:
            path = ""
        if not path:
            try:
                path = _path_from_uri(url.toString())
            except Exception:
                path = ""
        if _is_image_path(path) and path not in paths:
            paths.append(path)
    if paths:
        return paths
    text = ""
    try:
        if mime.hasText():
            text = mime.text() or ""
    except Exception:
        text = ""
    for line in text.replace("\r", "\n").split("\n"):
        path = _path_from_uri(line)
        if _is_image_path(path) and path not in paths:
            paths.append(path)
    return paths


def mime_has_image(mime):
    """True when a drag carries an insertable image."""
    if mime is None:
        return False
    if mime_image_paths(mime):
        return True
    try:
        if mime.hasImage():
            return True
    except Exception:
        pass
    try:
        return any(str(fmt).lower().startswith(
                       ("image/", "video/"))
                   or str(fmt).lower() == "application/pdf"
                   for fmt in mime.formats())
    except Exception:
        return False


def _bare_media_path(line):
    """Media path when a whole line is a bare reference.

    Recognises a file:// URL (percent-encoded or with
    literal accented characters) and a local path --
    Windows drive, UNC, POSIX or relative -- naming an
    image, PDF or video file. Anything else, including
    a Markdown reference or a sentence mentioning a
    file, returns "".
    """
    candidate = (line or "").strip()
    if not candidate or candidate.startswith(
            ("![", "=", ">>>")):
        return ""
    if len(candidate) >= 2 and (
            (candidate[0] == "<" and candidate[-1] == ">")
            or (candidate[0] == candidate[-1]
                and candidate[0] in "\"'")):
        candidate = candidate[1:-1].strip()
    # Sentence punctuation after a pasted path.
    while candidate and candidate[-1] in ".,;":
        trimmed = candidate[:-1]
        if os.path.splitext(
                _path_from_uri(trimmed))[1].lower() \
                in _ATTACHMENT_EXTS:
            candidate = trimmed
        else:
            break
    path = _path_from_uri(candidate)
    if os.path.splitext(path)[1].lower() \
            not in _ATTACHMENT_EXTS:
        return ""
    if candidate.lower().startswith("file:"):
        return path
    if re.match(r"^[A-Za-z]:[\\/]", candidate) \
            or candidate.startswith("\\\\") \
            or "/" in candidate or "\\" in candidate:
        return path
    # A lone file name, resolved against the notes
    # folder or the working directory by the caller.
    if candidate == os.path.basename(candidate):
        return path
    return ""


def bare_media_refs(text):
    """Bare media paths standing alone in the notes."""
    refs = []
    for line in (text or "").split("\n"):
        path = _bare_media_path(line)
        if path:
            refs.append(path)
        elif "://" in line.strip() and normalize_web_url(line.strip()):
            refs.append(line.strip())
    return refs


def normalize_bare_media_refs(text, images,
                              base_dir=""):
    """Embed bare media lines; return (text, count).

    A line holding only a file:// URL or a local path
    to an image, PDF or video -- as a drop or paste
    into the notes field can leave behind -- is read,
    embedded in the media store and rewritten as the
    usual Markdown reference, so the preview shows it
    and saving the file keeps it. A line whose file
    cannot be read is left untouched.
    """
    if images is None:
        images = {}
    out = []
    count = 0
    for line in (text or "").split("\n"):
        web_url = normalize_web_url(line.strip())
        if web_url and "://" in line.strip() \
                and not line.strip().startswith("!["):
            web_id = add_web_entry(images, web_url)
            entry = images[web_id]
            indent = line[:len(line) - len(line.lstrip())]
            alt = str(entry.get("name", web_url)).replace("[", "").replace("]", "")
            out.append("%s![%s](web:%s)" % (indent, alt, web_id))
            count += 1
            continue
        path = _bare_media_path(line)
        if not path:
            out.append(line)
            continue
        resolved = path
        if base_dir and not os.path.isabs(resolved) \
                and not re.match(
                    r"^[A-Za-z]:[\\/]", resolved) \
                and not resolved.startswith("\\\\"):
            resolved = os.path.join(base_dir, resolved)
        try:
            if not os.path.isfile(resolved):
                out.append(line)
                continue
            with open(resolved, "rb") as handle:
                raw = handle.read()
        except OSError:
            out.append(line)
            continue
        name = os.path.basename(
            resolved.replace("\\", "/"))
        entry = make_image_entry(name, raw)
        image_id = None
        for existing_id, existing in images.items():
            if isinstance(existing, dict) \
                    and existing.get("name") == name \
                    and existing.get("data") \
                    == entry["data"]:
                image_id = existing_id
                break
        if image_id is None:
            prefix = _attachment_prefix(name)
            number = 1
            while "%s%d" % (prefix, number) in images:
                number += 1
            image_id = "%s%d" % (prefix, number)
            images[image_id] = entry
        prefix = _attachment_prefix(name)
        scheme = {"img": "image", "pdf": "pdf",
                  "vid": "video"}[prefix]
        alt = os.path.splitext(name)[0] or prefix
        alt = alt.replace("[", "").replace("]", "")
        indent = line[:len(line) - len(line.lstrip())]
        out.append("%s![%s](%s:%s)" % (
            indent, alt, scheme, image_id))
        count += 1
    return "\n".join(out), count


def mime_file_paths(mime):
    """Every local file path drag/drop mime data carries."""
    paths = []
    if mime is None:
        return paths
    try:
        urls = mime.urls() if mime.hasUrls() else []
    except Exception:
        urls = []
    for url in urls or []:
        try:
            path = (url.toLocalFile()
                    if url.isLocalFile() else "")
        except Exception:
            path = ""
        if not path:
            try:
                path = _path_from_uri(url.toString())
            except Exception:
                path = ""
        if path and path not in paths:
            paths.append(path)
    if paths:
        return paths
    text = ""
    try:
        if mime.hasText():
            text = mime.text() or ""
    except Exception:
        text = ""
    for line in text.replace("\r", "\n").split("\n"):
        if line.strip().startswith("#"):
            continue
        path = _path_from_uri(line)
        if path and (line.strip().lower().startswith(
                "file:")
                or re.match(r"^[A-Za-z]:[\\/]",
                            line.strip())
                or line.strip().startswith("\\\\")) \
                and path not in paths:
            paths.append(path)
    return paths


def mime_carries_file_url(mime):
    """True when a drag carries file URLs, not plain text.

    Such a drop must never fall through to the notes
    editor, which would insert the URL as plain text.
    """
    if mime is None:
        return False
    try:
        if mime.hasUrls() and mime.urls():
            return True
    except Exception:
        pass
    try:
        if any(str(fmt).lower() == "text/uri-list"
               for fmt in mime.formats()):
            return True
    except Exception:
        pass
    if mime_file_paths(mime):
        return True
    try:
        text = mime.text() if mime.hasText() else ""
    except Exception:
        text = ""
    lines = [line for line in
             (text or "").replace("\r", "\n").split("\n")
             if line.strip()]
    return bool(lines) and all(
        _bare_media_path(line) for line in lines)


# -- self-installing PDF renderer --------------------
# The host build ships no QtPdf/PyMuPDF. Like the
# Filament installer, the plugin can fetch the
# PyMuPDF wheel for this Python/platform from PyPI
# and unpack it per user: no pip, no administrator
# rights, no environment variable.

_VENDOR_NAME = "calculations_notes_multimedia_vendor"
_LEGACY_VENDOR_NAME = "calculations_and_notes_vendor"
_fitz_module = None
_fitz_checked = False


def pdf_vendor_dir():
    """Per-user folder holding the unpacked wheel."""
    base = os.environ.get("APPDATA")
    if not base:
        if sys.platform.startswith("win"):
            base = os.path.join(os.path.expanduser("~"),
                                "AppData", "Roaming")
        else:
            base = os.path.join(os.path.expanduser("~"),
                                ".local", "share")
    return os.path.join(base, _VENDOR_NAME)


def _ensure_vendor_path():
    vendor = pdf_vendor_dir()
    # A renderer installed under the former plugin
    # name is reused, not downloaded again.
    legacy = os.path.join(os.path.dirname(vendor),
                          _LEGACY_VENDOR_NAME)
    for folder in (legacy, vendor):
        if os.path.isdir(folder) \
                and folder not in sys.path:
            sys.path.insert(0, folder)
    return vendor


def import_fitz(force=False):
    """Imported PyMuPDF module, or None.

    Checks the host first, then the per-user vendor
    folder cached from a previous install.
    """
    global _fitz_module, _fitz_checked
    if _fitz_checked and not force:
        return _fitz_module
    _fitz_checked = True
    for _attempt in (0, 1):
        if _attempt:
            _ensure_vendor_path()
        for name in ("pymupdf", "fitz"):
            try:
                module = __import__(name)
                _fitz_module = module
                return module
            except Exception:
                continue
    _fitz_module = None
    return None


def pdf_renderer_available():
    return import_fitz() is not None \
        or QPdfDocument is not None


def _platform_tags():
    machine = platform.machine().lower()
    if sys.platform.startswith("win"):
        return ("win_amd64",) if machine in (
            "amd64", "x86_64", "") else ("win32",)
    if sys.platform == "darwin":
        arch = "arm64" if machine == "arm64" else "x86_64"
        return ("macosx_10_9_" + arch,
                "macosx_11_0_" + arch,
                "macosx_10_9_universal2",
                "macosx_11_0_universal2")
    arch = machine or "x86_64"
    return ("manylinux2014_" + arch,
            "manylinux_2_17_" + arch,
            "manylinux_2_28_" + arch,
            "linux_" + arch)


def select_pymupdf_wheel(metadata):
    """Best wheel (filename, url) from PyPI JSON.

    Matches the running CPython (exact tag or abi3)
    and platform; returns None when nothing fits.
    """
    py_tag = "cp%d%d" % sys.version_info[:2]
    platforms = _platform_tags()
    best = None
    for entry in metadata.get("urls", []):
        filename = entry.get("filename", "")
        if not filename.endswith(".whl"):
            continue
        parts = filename[:-4].split("-")
        if len(parts) < 5:
            continue
        py_tags = parts[-3].split(".")
        abi_tags = parts[-2].split(".")
        plat_tags = parts[-1].split(".")
        if py_tag not in py_tags:
            # abi3 wheels load on their base CPython
            # and later (cp311-abi3 on 3.12, not 3.10).
            abi_ok = False
            if "abi3" in abi_tags:
                for tag in py_tags:
                    if tag.startswith("cp3") \
                            and tag[3:].isdigit():
                        base = (3, int(tag[3:]))
                        if base <= sys.version_info[:2]:
                            abi_ok = True
            if not abi_ok:
                continue
        score = None
        for rank, wanted in enumerate(platforms):
            if wanted in plat_tags:
                score = rank
                break
            # manylinux wheels carry several tags;
            # accept any manylinux for this machine.
            arch = ("x86_64" if wanted.endswith("x86_64")
                    else wanted.rsplit("_", 1)[-1])
            if wanted.startswith("manylinux") and any(
                    tag.startswith("manylinux")
                    and tag.endswith("_" + arch)
                    for tag in plat_tags):
                score = rank + 10
                break
        if score is None:
            continue
        if py_tag in py_tags:
            score -= 100
        if best is None or score < best[0]:
            best = (score, filename, entry.get("url", ""))
    if best is None or not best[2]:
        return None
    return best[1], best[2]


def _fetch(url, progress=None):
    request = urllib.request.Request(
        url, headers={"User-Agent":
                      "CalculationsNotesMultimedia/1.0"})
    chunks = []
    done = 0
    with urllib.request.urlopen(request,
                                timeout=60) as response:
        total = 0
        try:
            total = int(response.headers.get(
                "Content-Length") or 0)
        except Exception:
            total = 0
        while True:
            chunk = response.read(262144)
            if not chunk:
                break
            chunks.append(chunk)
            done += len(chunk)
            if progress is not None:
                progress(done, total)
    return b"".join(chunks)


def install_pdf_renderer(progress=None):
    """Download and unpack PyMuPDF per user.

    Returns (True, message) on success. progress,
    when given, receives (stage, done, total).
    """
    global _fitz_module, _fitz_checked
    if import_fitz() is not None:
        return True, "PDF renderer already installed."
    try:
        if progress is not None:
            progress("Checking PyPI for PyMuPDF...", 0, 0)
        metadata = json.loads(_fetch(
            "https://pypi.org/pypi/PyMuPDF/json")
            .decode("utf-8"))
        selected = select_pymupdf_wheel(metadata)
        if selected is None:
            return False, (
                "No PyMuPDF wheel matches this Python "
                "(%s) and platform (%s)."
                % (".".join(str(v) for v in
                            sys.version_info[:3]),
                   sys.platform))
        filename, url = selected
        if progress is not None:
            progress("Downloading " + filename, 0, 0)
        data = _fetch(
            url,
            progress=(lambda done, total:
                      progress("Downloading " + filename,
                               done, total))
            if progress is not None else None)
        if progress is not None:
            progress("Unpacking PDF renderer...",
                     len(data), len(data))
        vendor = pdf_vendor_dir()
        parent = os.path.dirname(vendor)
        os.makedirs(parent, exist_ok=True)
        staging = tempfile.mkdtemp(
            prefix="calculations_notes_multimedia_",
            dir=parent)
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                root = os.path.realpath(staging)
                for member in zf.namelist():
                    target = os.path.realpath(
                        os.path.join(staging, member))
                    if target != root and not target.startswith(
                            root + os.sep):
                        return False, (
                            "Downloaded wheel contains an "
                            "unsafe path; nothing installed.")
                zf.extractall(staging)
            if os.path.isdir(vendor):
                shutil.rmtree(vendor)
            os.replace(staging, vendor)
            staging = None
        finally:
            if staging and os.path.isdir(staging):
                shutil.rmtree(staging, ignore_errors=True)
        _ensure_vendor_path()
        _fitz_checked = False
        _fitz_module = None
        if import_fitz(force=True) is None:
            return False, (
                "PyMuPDF was unpacked to %s but could "
                "not be imported." % vendor)
        return True, (
            "PDF renderer installed in %s. PDF pages "
            "now render in the notes." % vendor)
    except Exception as exc:
        return False, (
            "PDF renderer install failed: %s: %s"
            % (type(exc).__name__, exc))


class _PdfRenderer:
    """PDF page renderer over embedded bytes.

    Prefers the self-installed PyMuPDF (fitz),
    falls back to QtPdf when the host ships it.

    The buffer is kept alive with the document, as
    Any failure leaves page_count at 0, which
    the panel reports while keeping the embedded PDF.
    """

    def __init__(self, raw):
        self._document = None
        self._buffer = None
        self._fitz_document = None
        self.page_count = 0
        if not raw:
            return
        fitz = import_fitz()
        if fitz is not None:
            try:
                document = fitz.open(
                    stream=raw, filetype="pdf")
                count = len(document)
                if count:
                    self._fitz_document = document
                    self.page_count = int(count)
                    return
            except Exception:
                self._fitz_document = None
                self.page_count = 0
        if QPdfDocument is None:
            return
        try:
            document = QPdfDocument()
            buffer = QBuffer(QByteArray(raw))
            buffer.open(QIODevice.ReadOnly)
            result = document.load(buffer)
            # Qt returns an Error enum; None/0 is success
            # in the bindings and in test doubles alike.
            if result not in (None, 0) and str(result) \
                    not in ("Error.None_", "0"):
                try:
                    if int(result) != 0:
                        return
                except Exception:
                    pass
            count = document.pageCount()
            if not count:
                return
            self._document = document
            self._buffer = buffer
            self.page_count = int(count)
        except Exception:
            self._document = None
            self._buffer = None
            self.page_count = 0

    @property
    def available(self):
        return (self._document is not None
                or self._fitz_document is not None) \
            and self.page_count > 0

    @property
    def searchable(self):
        """True when text/image extraction is possible."""
        return self._fitz_document is not None \
            and self.page_count > 0

    def _fitz_page(self, page):
        if not self.searchable:
            return None
        page = max(0, min(int(page),
                          self.page_count - 1))
        try:
            return self._fitz_document[page]
        except Exception:
            return None

    @staticmethod
    def _rect_tuple(rect):
        try:
            return (float(rect.x0), float(rect.y0),
                    float(rect.x1), float(rect.y1))
        except Exception:
            try:
                values = tuple(float(v) for v in rect)
                return values[:4] if len(values) >= 4 \
                    else None
            except Exception:
                return None

    def search(self, term):
        """All matches as {page, rect} in reading order."""
        term = (term or "").strip()
        if not term or not self.searchable:
            return []
        matches = []
        for page_number in range(self.page_count):
            page = self._fitz_page(page_number)
            if page is None:
                continue
            try:
                rects = page.search_for(term)
            except Exception:
                continue
            for rect in rects or []:
                values = self._rect_tuple(rect)
                if values is not None:
                    matches.append({
                        "page": page_number,
                        "rect": values,
                    })
        return matches

    def page_text_blocks(self, page):
        """Selectable text blocks of one page."""
        fitz_page = self._fitz_page(page)
        if fitz_page is None:
            return []
        blocks = []
        try:
            raw_blocks = fitz_page.get_text("blocks")
        except Exception:
            raw_blocks = []
        for block in raw_blocks or []:
            try:
                # (x0, y0, x1, y1, text, block_no, type)
                if len(block) >= 7 and int(block[6]) != 0:
                    continue
                text = str(block[4]).strip()
            except Exception:
                continue
            if text:
                blocks.append(text)
        if blocks:
            return blocks
        # Some PDFs expose words but no useful blocks.
        # Group words by their block/line numbers so the
        # list stays readable instead of one word a row.
        lines = {}
        try:
            words = fitz_page.get_text("words")
        except Exception:
            words = []
        for word in words or []:
            try:
                # (x0, y0, x1, y1, word, block, line, no)
                key = (int(word[5]), int(word[6]))
                lines.setdefault(key, []).append(
                    str(word[4]))
            except Exception:
                continue
        return [" ".join(lines[key])
                for key in sorted(lines)
                if lines[key]]

    def page_images(self, page):
        """Extracted images of one page.

        Each item is {xref, name, raw, ext, width,
        height}; repeated xrefs appear once.
        """
        fitz_page = self._fitz_page(page)
        if fitz_page is None:
            return []
        try:
            infos = fitz_page.get_images(full=True)
        except Exception:
            return []
        images = []
        seen = set()
        for info in infos or []:
            try:
                xref = int(info[0])
            except Exception:
                continue
            if not xref or xref in seen:
                continue
            seen.add(xref)
            try:
                extracted = self._fitz_document \
                    .extract_image(xref)
            except Exception:
                continue
            if not extracted:
                continue
            raw = extracted.get("image") or b""
            if not raw:
                continue
            ext = str(extracted.get("ext") or "png") \
                .lower().lstrip(".")
            if ext == "jpg":
                ext = "jpeg"
            images.append({
                "xref": xref,
                "name": "pdf-page-%d-image-%d.%s" % (
                    int(page) + 1, len(images) + 1,
                    "jpg" if ext == "jpeg" else ext),
                "raw": raw,
                "ext": ext,
                "width": int(extracted.get("width") or 0),
                "height": int(
                    extracted.get("height") or 0),
            })
        return images

    def _draw_highlights(self, image, page, rects):
        if image is None or not rects:
            return image
        fitz_page = self._fitz_page(page)
        if fitz_page is None:
            return image
        try:
            page_rect = fitz_page.rect
            page_width = float(page_rect.width)
            page_height = float(page_rect.height)
            origin_x = float(page_rect.x0)
            origin_y = float(page_rect.y0)
            scale_x = image.width() / page_width
            scale_y = image.height() / page_height
            painter = QPainter(image)
            try:
                painter.setPen(QPen(
                    QColor(220, 40, 40), 3))
                painter.setBrush(QColor(255, 220, 0, 90))
                for rect in rects:
                    x0, y0, x1, y1 = rect
                    painter.drawRect(
                        int((x0 - origin_x) * scale_x),
                        int((y0 - origin_y) * scale_y),
                        max(2, int((x1 - x0) * scale_x)),
                        max(2, int((y1 - y0) * scale_y)))
            finally:
                painter.end()
        except Exception:
            pass
        return image

    def render_page(self, page, max_width=1000,
                    max_height=800, highlights=None):
        """QImage of one page fitted in the given box.

        ``highlights`` are rectangles in PDF page
        coordinates, drawn over the rendered page.
        """
        if not self.available:
            return None
        page = max(0, min(page, self.page_count - 1))
        if self._fitz_document is not None:
            try:
                fitz_page = self._fitz_document[page]
                rect = fitz_page.rect
                width = float(rect.width)
                height = float(rect.height)
                if width <= 0 or height <= 0:
                    width, height = 612.0, 792.0
                scale = min(max_width / width,
                            max_height / height)
                fitz = import_fitz()
                matrix = fitz.Matrix(scale, scale)
                pixmap = fitz_page.get_pixmap(
                    matrix=matrix, alpha=False)
                image = QImage.fromData(
                    pixmap.tobytes("png"), "PNG")
                if image is None or image.isNull():
                    return None
                return self._draw_highlights(
                    image, page, highlights)
            except Exception:
                return None
        try:
            size = self._document.pageSize(page)
            width = float(size.width())
            height = float(size.height())
            if width <= 0 or height <= 0:
                width, height = 612.0, 792.0
            scale = min(max_width / width,
                        max_height / height)
            target = QSize(max(1, int(width * scale)),
                           max(1, int(height * scale)))
            image = self._document.render(page, target)
            if image is None or image.isNull():
                return None
            return image
        except Exception:
            return None



# -- search: notes, viewport scene, sheet composer --

def fold_search_text(value):
    """Case/accent-insensitive fold, index preserving.

    Each input character maps to exactly one output
    character, so a match position in the folded text
    is the same position in the original.
    """
    out = []
    for char in str(value or ""):
        decomposed = unicodedata.normalize("NFD", char)
        base = "".join(c for c in decomposed
                       if not unicodedata.combining(c))
        out.append((base[:1] or char).lower())
    return "".join(out)


def find_search_matches(text, query):
    """All (start, end) matches, accent/case free."""
    folded = fold_search_text(text)
    needle = fold_search_text(query).strip()
    if not needle:
        return []
    matches = []
    start = folded.find(needle)
    while start >= 0:
        matches.append((start, start + len(needle)))
        start = folded.find(needle, start + 1)
    return matches


def _search_snippet(text, start, end, width=42):
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    if line_end < 0:
        line_end = len(text)
    line = text[line_start:line_end].strip()
    if len(line) > width:
        cut = max(0, start - line_start - 12)
        line = ("..." if cut else "") + line[cut:cut + width]
    return line


def search_note_blocks(blocks, query):
    """Matches in block names and text, every block."""
    results = []
    for block in blocks or []:
        name = block.get("name", "Block")
        text = block.get("text", "") or ""
        if find_search_matches(name, query):
            results.append({
                "kind": "note", "block_id": block.get("id"),
                "start": 0, "end": 0,
                "label": 'Notes / %s (block name)' % name,
                "detail": name})
        for start, end in find_search_matches(text, query):
            results.append({
                "kind": "note", "block_id": block.get("id"),
                "start": start, "end": end,
                "label": "Notes / %s: %s" % (
                    name, _search_snippet(text, start, end)),
                "detail": text[start:end]})
    return results


_TEXT_ATTRS = ("name", "title", "text", "label",
               "caption", "annotation", "value",
               "title_text", "title_subtitle",
               "title_number", "title_sheet",
               "list_name", "heading", "content")


def _string_values(obj):
    """Readable text carried by an object, defensively."""
    values = []
    if isinstance(obj, str):
        return [obj] if obj.strip() else []
    if isinstance(obj, dict):
        for key in _TEXT_ATTRS:
            value = obj.get(key)
            if isinstance(value, str) and value.strip():
                values.append(value)
        return values
    for attr in _TEXT_ATTRS:
        try:
            value = getattr(obj, attr, None)
        except Exception:
            value = None
        if callable(value):
            try:
                value = value()
            except Exception:
                value = None
        if isinstance(value, str) and value.strip():
            values.append(value)
    attrs = getattr(obj, "attrs", None)
    if isinstance(attrs, dict):
        for key in _TEXT_ATTRS + ("layer",):
            value = attrs.get(key)
            if isinstance(value, str) and value.strip():
                values.append(value)
    return values


def _walk_objects(root, max_depth=4, limit=4000):
    """Yield reachable objects once, bounded, no cycles."""
    seen = set()
    stack = [(root, 0)]
    count = 0
    while stack and count < limit:
        obj, depth = stack.pop()
        if obj is None or isinstance(
                obj, (str, int, float, bool, bytes)):
            continue
        if id(obj) in seen:
            continue
        seen.add(id(obj))
        count += 1
        yield obj
        if depth >= max_depth:
            continue
        children = []
        if isinstance(obj, dict):
            children = list(obj.values())
        elif isinstance(obj, (list, tuple, set)):
            children = list(obj)
        else:
            for attr in ("groups", "children", "items",
                         "frames", "sheets", "pages",
                         "frame_line_groups", "mesh",
                         "faces", "edges", "loose_mesh",
                         "layers", "selection"):
                try:
                    value = getattr(obj, attr, None)
                except Exception:
                    value = None
                if value is not None and not callable(value):
                    children.append(value)
        for child in children:
            stack.append((child, depth + 1))



def _own_matrix(group):
    """Object UCS frame of a group, or None.

    A placed group (3D text included) keeps its mesh
    in its own X/Y/Z; group_frame is that frame in
    the parent coordinates, xform the fallback.
    Reading raw vertices as world points misplaces
    the zoom/marker/preview by that frame.
    """
    try:
        from core.group import group_frame
        frame = group_frame(group)
        if frame is not None:
            return frame
    except Exception:
        pass
    return getattr(group, "xform", None)


def _compose_matrix(parent, own):
    if parent is None:
        return own
    if own is None:
        return parent
    try:
        return parent * own
    except Exception:
        return own


def _map_xyz(point, matrix):
    q = _xyz(point)
    if q is None or matrix is None:
        return q
    try:
        from PySide6.QtGui import QVector3D
        return _xyz(matrix.map(QVector3D(*q)))
    except Exception:
        pass
    try:
        return _xyz(matrix.map(q))
    except Exception:
        pass
    try:
        return _xyz(matrix(q))
    except Exception:
        return q


def _group_children(group):
    for attr in ("groups", "children", "items"):
        value = getattr(group, attr, None)
        if isinstance(value, (list, tuple)):
            return list(value)
    return []


def search_scene(scene, query):
    """Groups, layers and text entities in the viewport."""
    results = []
    if scene is None:
        return results
    # Layers: plain names or objects with a name.
    layers = getattr(scene, "layers", None)
    layer_items = []
    if isinstance(layers, dict):
        layer_items = list(layers.keys())
    elif isinstance(layers, (list, tuple)):
        layer_items = list(layers)
    for layer in layer_items:
        for value in _string_values(layer) or (
                [layer] if isinstance(layer, str) else []):
            if find_search_matches(value, query):
                results.append({
                    "kind": "layer", "ref": layer,
                    "label": "Viewport / layer: %s" % value,
                    "detail": value})
                break
    # Groups, nested included, plus text in face attrs.
    stack = [(g, None) for g in
             (getattr(scene, "groups", None) or [])]
    seen_groups = set()
    while stack:
        group, parent_matrix = stack.pop()
        if id(group) in seen_groups:
            continue
        seen_groups.add(id(group))
        world_matrix = _compose_matrix(
            parent_matrix, _own_matrix(group))
        for child in _group_children(group):
            stack.append((child, world_matrix))
        name = getattr(group, "name", None)
        if isinstance(name, str) and find_search_matches(
                name, query):
            results.append({
                "kind": "group", "ref": group,
                "parent_matrix": parent_matrix,
                "label": "Viewport / group: %s" % name,
                "detail": name})
        layer_name = getattr(group, "layer", None)
        mesh = getattr(group, "mesh", None)
        for face in getattr(mesh, "faces", None) or []:
            for value in _string_values(face):
                if value == name:
                    continue
                if find_search_matches(value, query):
                    results.append({
                        "kind": "text", "ref": group,
                        "parent_matrix": parent_matrix,
                        "label": "Viewport / text in %s: %s"
                                 % (name or "group", value),
                        "detail": value})
                    break
    # 2D viewport text labels (scene.text_labels).
    for label_obj in getattr(scene, "text_labels", None) or []:
        text = getattr(label_obj, "text", None)
        if isinstance(text, str) and find_search_matches(text, query):
            layer_name = getattr(label_obj, "layer", None)
            suffix = " (layer %s)" % layer_name if layer_name else ""
            results.append({
                "kind": "label", "ref": label_obj,
                "label": "Viewport / text: %s%s" % (text, suffix),
                "detail": text})
    # Loose mesh text entities (annotations, 3D text).
    loose = getattr(scene, "loose_mesh", None)
    for face in getattr(loose, "faces", None) or []:
        for value in _string_values(face):
            if find_search_matches(value, query):
                results.append({
                    "kind": "text", "ref": None,
                    "label": "Viewport / loose text: %s"
                             % value,
                    "detail": value})
                break
    return results


def _sheet_texts(obj, depth=0, seen=None):
    """(value, owner) text pairs inside a composition.

    Walks every collection a sheet carries -- texts
    (TextoItem), etiquetas, leyendas, llamadas,
    cajetin, indices, niveles, frames and the rest --
    recursively through lists, dicts and object
    attributes, reading text/title/name-like fields.
    """
    if seen is None:
        seen = set()
    if obj is None or depth > 6 or id(obj) in seen:
        return
    if isinstance(obj, (str, int, float, bool, bytes)):
        return
    seen.add(id(obj))
    for value in _string_values(obj):
        yield value, obj
    children = []
    if isinstance(obj, dict):
        children = list(obj.values())
    elif isinstance(obj, (list, tuple, set)):
        children = list(obj)
    else:
        data = getattr(obj, "__dict__", None)
        if isinstance(data, dict):
            children = list(data.values())
        else:
            for attr in ("texts", "etiquetas", "leyendas",
                         "llamadas", "cajetin", "indices",
                         "niveles", "frames", "cotas",
                         "cotas_ang", "cotas_rad",
                         "perfiles", "scalebars", "nortes",
                         "shapes", "images", "bim_tables",
                         "items", "rows", "cells", "children"):
                try:
                    value = getattr(obj, attr, None)
                except Exception:
                    value = None
                if value is not None and not callable(value):
                    children.append(value)
    for child in children:
        for pair in _sheet_texts(child, depth + 1, seen):
            yield pair


def search_sheet(window, query, scene=None):
    """Sheet composer: scene.compositions, all of it.

    A sheet (Composicion) carries its written text in
    collections such as texts (TextoItem with a text
    field), etiquetas, leyendas, llamadas, cajetin,
    indices and niveles, besides frame title fields.
    All are searched whether or not the composer
    window is open; the open composer is also walked
    defensively for any other text.
    """
    results = []
    seen_labels = set()
    def add(label, detail, ref=None, composition=None, index=None):
        if label in seen_labels:
            return
        seen_labels.add(label)
        results.append({
            "kind": "sheet", "ref": ref,
            "composition": composition, "index": index,
            "composer": getattr(window, "_composer", None)
                        if window is not None else None,
            "label": label, "detail": detail})
    compositions = getattr(scene, "compositions", None) or []
    for index, composition in enumerate(compositions):
        name = getattr(composition, "name", None)
        sheet_name = name if isinstance(name, str) and name \
            else "sheet"
        for value, owner in _sheet_texts(composition):
            if find_search_matches(value, query):
                if owner is composition and value == name:
                    add("Sheet composer / sheet: %s" % value,
                        value, composition, composition, index)
                else:
                    add("Sheet composer / %s: %s"
                        % (sheet_name, value),
                        value, owner, composition, index)
    composer = getattr(window, "_composer", None) \
        if window is not None else None
    if composer is not None and not compositions:
        for obj in _walk_objects(composer):
            for value in _string_values(obj):
                if find_search_matches(value, query):
                    add("Sheet composer: %s" % value, value, obj)
    return results



def _group_edges(group, seen=None):
    """All mesh edges of a group and its children."""
    if seen is None:
        seen = set()
    if group is None or id(group) in seen:
        return []
    seen.add(id(group))
    edges = []
    mesh = getattr(group, "mesh", None)
    for edge in getattr(mesh, "edges", None) or []:
        edges.append(edge)
    for child in _group_children(group):
        edges.extend(_group_edges(child, seen))
    return edges


def _points_center(points):
    pts = []
    for point in points or []:
        try:
            pts.append((float(point.x()), float(point.y()),
                        float(point.z())))
        except Exception:
            try:
                pts.append((float(point[0]), float(point[1]),
                            float(point[2])))
            except Exception:
                pass
    if not pts:
        return None
    return tuple(
        (min(p[i] for p in pts) + max(p[i] for p in pts)) / 2.0
        for i in range(3))


def _group_center(group, seen=None, parent_matrix=None):
    """World centre: object UCS mapped to world."""
    return _points_center(
        _group_points(group, parent_matrix=parent_matrix))


def fit_distance(radius, fov_degrees=45.0):
    """Camera distance framing a sphere of radius."""
    import math as _math
    radius = max(float(radius or 0.0), 0.35)
    fov = float(fov_degrees or 45.0)
    fov = min(max(fov, 10.0), 120.0)
    return radius / _math.tan(_math.radians(fov) / 2.0) * 1.6


def _points_radius(points, center):
    import math as _math
    radius = 0.0
    for point in points or []:
        q = _xyz(point) if not isinstance(point, tuple) else point
        if q is None or center is None:
            continue
        radius = max(radius, _math.dist(q, center))
    return radius


def _zoom_camera(viewport, center, radius=1.0):
    """Centre and zoom the camera to frame center.

    The temporary marker proved inoperative in the
    real program, so the jump itself must frame the
    found text: target on the text, distance fitted
    to its bounds.
    """
    if viewport is None or center is None:
        return False
    camera = getattr(viewport, "camera", None)
    fov = 45.0
    if camera is not None:
        raw = getattr(camera, "fov", None)
        try:
            fov = float(raw() if callable(raw) else raw)
        except Exception:
            pass
    distance = fit_distance(radius, fov)
    # Native framing helpers first, with distance.
    try:
        from PySide6.QtGui import QVector3D
        point = QVector3D(*center)
    except Exception:
        point = center
    for name in ("zoom_to", "frame_point", "center_on",
                 "centre_on", "look_at", "focus_on"):
        fn = getattr(viewport, name, None)
        if callable(fn):
            for args in ((point, distance), (point,)):
                try:
                    fn(*args)
                    if len(args) == 2:
                        return True
                    break
                except Exception:
                    continue
    if camera is None:
        return False
    moved = False
    # Set target, then distance; eye follows target
    # along the current view direction.
    eye = None
    target = None
    try:
        eye = camera.eye() if callable(
            getattr(camera, "eye", None)) else getattr(
                camera, "eye", None)
        target = getattr(camera, "target", None)
        if callable(target):
            target = target()
    except Exception:
        pass
    for name in ("set_target", "look_at", "center_on"):
        fn = getattr(camera, name, None)
        if callable(fn):
            try:
                fn(point)
                moved = True
                break
            except Exception:
                pass
    if not moved and hasattr(camera, "target") and \
            not callable(getattr(camera, "target")):
        try:
            camera.target = point
            moved = True
        except Exception:
            pass
    # Distance: setter, attribute, or move the eye.
    dist_done = False
    for name in ("set_distance", "zoom_to"):
        fn = getattr(camera, name, None)
        if callable(fn):
            try:
                fn(distance)
                dist_done = True
                break
            except Exception:
                pass
    if not dist_done and hasattr(camera, "distance") and \
            not callable(getattr(camera, "distance")):
        try:
            camera.distance = distance
            dist_done = True
        except Exception:
            pass
    if not dist_done and eye is not None and target is not None:
        try:
            import math as _math
            direction = [float(eye.x()) - float(target.x()),
                         float(eye.y()) - float(target.y()),
                         float(eye.z()) - float(target.z())]
            length = _math.sqrt(sum(d * d for d in direction))
            if length > 1e-9:
                from PySide6.QtGui import QVector3D
                new_eye = QVector3D(*(
                    center[i] + direction[i] / length * distance
                    for i in range(3)))
                setter = getattr(camera, "set_eye", None)
                if callable(setter):
                    setter(new_eye)
                    dist_done = True
                elif hasattr(camera, "eye") and not callable(
                        getattr(camera, "eye")):
                    camera.eye = new_eye
                    dist_done = True
        except Exception:
            pass
    return moved or dist_done


def sheet_fit_rect(rect, pad_factor=0.35):
    """Expand a sheet item rect (x, y, w, h) for fit."""
    x, y, w, h = [float(v) for v in rect]
    pad_x = max(w * pad_factor, 10.0)
    pad_y = max(h * pad_factor, 10.0)
    return (x - pad_x, y - pad_y,
            w + 2 * pad_x, h + 2 * pad_y)



def _center_camera(viewport, center):
    """Centre the viewport camera on a point, defensively."""
    if viewport is None or center is None:
        return False
    try:
        from PySide6.QtGui import QVector3D
        point = QVector3D(*center)
    except Exception:
        point = center
    for name in ("center_on", "centre_on", "look_at",
                 "frame_point", "zoom_to", "focus_on"):
        fn = getattr(viewport, name, None)
        if callable(fn):
            try:
                fn(point)
                return True
            except Exception:
                pass
    camera = getattr(viewport, "camera", None)
    if camera is None:
        return False
    for name in ("set_target", "look_at", "center_on",
                 "centre_on", "focus_on"):
        fn = getattr(camera, name, None)
        if callable(fn):
            try:
                fn(point)
                return True
            except Exception:
                pass
    # Move eye and target together, keeping the offset.
    try:
        eye = camera.eye() if callable(
            getattr(camera, "eye", None)) else None
        target = getattr(camera, "target", None)
        if callable(target):
            target = target()
        if eye is not None and target is not None:
            offset = (float(eye.x()) - float(target.x()),
                      float(eye.y()) - float(target.y()),
                      float(eye.z()) - float(target.z()))
            from PySide6.QtGui import QVector3D
            new_eye = QVector3D(center[0] + offset[0],
                                center[1] + offset[1],
                                center[2] + offset[2])
            moved = False
            for attr, value in (("target", point),
                                ("eye", new_eye)):
                setter = getattr(camera, "set_" + attr, None)
                if callable(setter):
                    setter(value)
                    moved = True
                elif hasattr(camera, attr) and not callable(
                        getattr(camera, attr)):
                    setattr(camera, attr, value)
                    moved = True
            return moved
    except Exception:
        pass
    return False


# -- visible search markers -------------------------

def _xyz(point):
    try:
        return (float(point.x()), float(point.y()),
                float(point.z()))
    except Exception:
        try:
            return (float(point[0]), float(point[1]),
                    float(point[2]))
        except Exception:
            return None


def _bounds_corners(points):
    pts = [q for q in (_xyz(p) for p in points or [])
           if q is not None]
    if not pts:
        return []
    lo = [min(p[i] for p in pts) for i in range(3)]
    hi = [max(p[i] for p in pts) for i in range(3)]
    return [(x, y, z) for x in (lo[0], hi[0])
            for y in (lo[1], hi[1])
            for z in (lo[2], hi[2])]


def _group_points(group, seen=None, parent_matrix=None):
    """World points of a group and its children.

    Each level's own frame (group_frame/xform, the
    object UCS) is composed onto the parent frame
    before mapping vertices, so a rotated/translated
    3D text word is located where it is drawn, not
    at its local coordinates. Nested placements
    accumulate the same way.
    """
    if group is None:
        return []
    if parent_matrix is None:
        try:
            from core.group import iter_placements
            points = []
            for placement, matrix in iter_placements(group):
                mesh = getattr(placement, "mesh", None)
                raw = []
                for vertex in getattr(mesh, "vertices",
                                      None) or []:
                    raw.append(getattr(vertex, "position",
                                       vertex))
                for face in getattr(mesh, "faces",
                                    None) or []:
                    raw.extend(getattr(face, "vertices",
                                       None) or [])
                for point in raw:
                    q = _map_xyz(point, matrix)
                    if q is not None:
                        points.append(q)
            if points:
                return points
        except Exception:
            pass
    if seen is None:
        seen = set()
    if id(group) in seen:
        return []
    seen.add(id(group))
    world_matrix = _compose_matrix(
        parent_matrix, _own_matrix(group))
    points = []
    mesh = getattr(group, "mesh", None)
    raw = []
    for vertex in getattr(mesh, "vertices", None) or []:
        raw.append(getattr(vertex, "position", vertex))
    for face in getattr(mesh, "faces", None) or []:
        raw.extend(getattr(face, "vertices", None) or [])
    for point in raw:
        q = _map_xyz(point, world_matrix)
        if q is not None:
            points.append(q)
    for child in _group_children(group):
        points.extend(_group_points(
            child, seen, parent_matrix=world_matrix))
    return points


def _project_points(viewport, points):
    """World points to viewport pixels, defensively.

    IngeTrazo world_to_pixels takes an (N, 3) array;
    other shapes are tried for other hosts. Returns
    a list of (x, y) pixel pairs, possibly empty.
    """
    pts = [q for q in (_xyz(p) for p in points or [])
           if q is not None]
    fn = getattr(viewport, "world_to_pixels", None)
    if not pts or not callable(fn):
        return []
    attempts = []
    try:
        import numpy
        attempts.append(lambda: fn(numpy.array(pts, dtype=float)))
    except Exception:
        pass
    attempts.append(lambda: fn([list(p) for p in pts]))
    attempts.append(lambda: fn(pts))
    out = None
    for attempt in attempts:
        try:
            out = attempt()
            break
        except Exception:
            out = None
    if out is None:
        # One point at a time, last resort.
        singles = []
        for point in pts:
            try:
                value = fn(point)
                singles.append(value[0] if hasattr(
                    value, "__len__") and len(value)
                    and hasattr(value[0], "__len__")
                    else value)
            except Exception:
                return []
        out = singles
    # IngeTrazo returns (xs, ys, visible) arrays.
    try:
        if isinstance(out, tuple) and len(out) >= 2:
            xs = out[0].tolist() if hasattr(out[0], "tolist") else list(out[0])
            ys = out[1].tolist() if hasattr(out[1], "tolist") else list(out[1])
            pixels = [(float(x), float(y)) for x, y in zip(xs, ys)]
            return pixels if len(pixels) == len(pts) else []
    except Exception:
        pass
    pixels = []
    try:
        rows = out.tolist() if hasattr(out, "tolist") else out
        for row in rows:
            pixels.append((float(row[0]), float(row[1])))
    except Exception:
        return []
    return pixels if len(pixels) == len(pts) else []


def marker_rect(pixel_points, pad=14.0, min_size=44.0):
    """Padded pixel rectangle around projected points."""
    pts = [(float(x), float(y)) for x, y in pixel_points or []]
    if not pts:
        return None
    x0 = min(p[0] for p in pts) - pad
    x1 = max(p[0] for p in pts) + pad
    y0 = min(p[1] for p in pts) - pad
    y1 = max(p[1] for p in pts) + pad
    if x1 - x0 < min_size:
        mid = (x0 + x1) / 2.0
        x0, x1 = mid - min_size / 2.0, mid + min_size / 2.0
    if y1 - y0 < min_size:
        mid = (y0 + y1) / 2.0
        y0, y1 = mid - min_size / 2.0, mid + min_size / 2.0
    return (x0, y0, x1 - x0, y1 - y0)


def sheet_item_rect_mm(item):
    """(x, y, w, h) in sheet millimetres, or None."""
    if item is None:
        return None
    def num(*names):
        for name in names:
            value = getattr(item, name, None)
            if isinstance(value, (int, float)):
                return float(value)
        return None
    x = num("x_mm", "x")
    y = num("y_mm", "y")
    if x is None or y is None:
        return None
    width = num("w_mm", "width_mm", "w", "width") or 40.0
    height = num("h_mm", "height_mm", "h", "height")
    if not height:
        size_pt = num("size_pt", "font_size", "size")
        height = (size_pt * 25.4 / 72.0 * 1.4
                  if size_pt else 8.0)
    return (x, y, max(width, 5.0), max(height, 3.0))


def sheet_marker_rect(item, scale, offset=(0.0, 0.0),
                      pad=8.0):
    rect = sheet_item_rect_mm(item)
    if rect is None or not scale:
        return None
    x, y, width, height = rect
    return (offset[0] + x * scale - pad,
            offset[1] + y * scale - pad,
            width * scale + 2 * pad,
            height * scale + 2 * pad)


def _number_attr(obj, names, low, high):
    for name in names:
        try:
            value = getattr(obj, name, None)
        except Exception:
            value = None
        if callable(value):
            try:
                value = value()
            except Exception:
                value = None
        if isinstance(value, (int, float)) \
                and low <= float(value) <= high:
            return float(value)
    return None


def _offset_attr(obj):
    for name in ("page_offset", "canvas_offset", "offset",
                 "origin", "pan", "_offset", "_origin",
                 "_pan", "scroll_offset"):
        try:
            value = getattr(obj, name, None)
        except Exception:
            value = None
        if callable(value):
            try:
                value = value()
            except Exception:
                value = None
        if value is None:
            continue
        try:
            return (float(value.x()), float(value.y()))
        except Exception:
            pass
        try:
            return (float(value[0]), float(value[1]))
        except Exception:
            pass
    return (0.0, 0.0)


def discover_sheet_transform(composer, composition=None):
    """(canvas widget, px-per-mm, offset) for a sheet.

    Scale and offset are read from the composer or
    its canvas when exposed; otherwise the page is
    fitted into the canvas, which is how a composer
    normally presents a sheet. Returns None when no
    canvas geometry is available at all.
    """
    if composer is None:
        return None
    canvas = None
    for name in ("canvas", "_canvas", "view", "_view",
                 "page", "_page", "scene_widget",
                 "centralWidget"):
        value = getattr(composer, name, None)
        if callable(value):
            try:
                value = value()
            except Exception:
                value = None
        if value is not None and hasattr(value, "width"):
            canvas = value
            break
    if canvas is None:
        canvas = composer
    try:
        width = float(canvas.width())
        height = float(canvas.height())
    except Exception:
        return None
    if width < 50 or height < 50:
        return None
    scale = None
    for obj in (canvas, composer):
        scale = _number_attr(
            obj, ("px_per_mm", "pixels_per_mm",
                  "mm_to_px", "_px_per_mm", "scale",
                  "_scale", "zoom", "_zoom",
                  "view_scale", "_view_scale"),
            0.05, 40.0)
        if scale:
            break
    offset = _offset_attr(canvas)
    if offset == (0.0, 0.0):
        offset = _offset_attr(composer)
    if not scale:
        page_w, page_h = 297.0, 210.0
        if composition is not None:
            page_w = _number_attr(
                composition, ("paper_w_mm",), 50, 2000) \
                or page_w
            page_h = _number_attr(
                composition, ("paper_h_mm",), 50, 2000) \
                or page_h
            if not getattr(composition, "landscape", True) \
                    and page_w > page_h:
                page_w, page_h = page_h, page_w
        scale = min(width / page_w, height / page_h) * 0.96
        offset = ((width - page_w * scale) / 2.0,
                  (height - page_h * scale) / 2.0)
    return canvas, scale, offset


class _SearchMarkerOverlay(QWidget):
    """Pulsing rectangle over viewport or composer.

    Transparent and mouse-transparent; a timer keeps
    it glued to its target while the camera moves
    and removes it after a timeout.
    """

    def __init__(self, parent, rect_provider,
                 timeout_ms=15000):
        super().__init__(parent)
        self._rect_provider = rect_provider
        self._phase = 0
        self._elapsed = 0
        try:
            self.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents,
                True)
            self.setAttribute(
                Qt.WidgetAttribute.WA_TranslucentBackground,
                True)
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        except Exception:
            pass
        self._resize_to_parent()
        self.show()
        try:
            self.raise_()
        except Exception:
            pass
        self._timer = QTimer(self)
        self._timer.setInterval(60)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self._timeout_ms = timeout_ms

    def _resize_to_parent(self):
        parent = self.parentWidget()
        if parent is not None:
            try:
                self.setGeometry(parent.rect())
            except Exception:
                pass

    def _tick(self):
        self._phase = (self._phase + 1) % 20
        self._elapsed += 60
        if self._elapsed >= self._timeout_ms:
            self.dismiss()
            return
        self._resize_to_parent()
        self.update()

    def dismiss(self):
        try:
            self._timer.stop()
        except Exception:
            pass
        try:
            self.hide()
            self.deleteLater()
        except Exception:
            pass

    def paintEvent(self, _event):
        try:
            rect = self._rect_provider()
        except Exception:
            rect = None
        if not rect:
            return
        pulse = abs(self._phase - 10) / 10.0
        grow = 3.0 * pulse
        x, y, width, height = rect
        box = QRectF(x - grow, y - grow,
                     width + 2 * grow,
                     height + 2 * grow)
        painter = QPainter(self)
        try:
            painter.setRenderHint(
                QPainter.RenderHint.Antialiasing, True)
            painter.setBrush(QBrush(
                QColor(255, 200, 0, 45)))
            painter.setPen(QPen(
                QColor(255, 140, 0), 3))
            painter.drawRoundedRect(box, 8, 8)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(
                QColor(255, 60, 0), 1.5))
            painter.drawEllipse(box)
        finally:
            painter.end()



class _SheetSceneMarker:
    """Temporary rect item in the composer canvas scene.

    The composer canvas is a QGraphicsScene in sheet
    millimetres, so the marker lives in scene
    coordinates and follows zoom/pan for free. It is
    never part of the composition and is removed on
    dismiss; nothing is saved.
    """

    def __init__(self, canvas, rect, timeout_ms=15000):
        self._canvas = canvas
        self._phase = 0
        self._elapsed = 0
        self._timeout_ms = timeout_ms
        x, y, width, height = rect
        self._item = QGraphicsRectItem(
            QRectF(x, y, width, height))
        pen = QPen(QColor(255, 140, 0), 1.2)
        try:
            pen.setCosmetic(True)
        except Exception:
            pass
        self._item.setPen(pen)
        self._item.setBrush(QBrush(QColor(255, 200, 0, 45)))
        try:
            self._item.setZValue(1e6)
        except Exception:
            pass
        canvas.addItem(self._item)
        self._timer = QTimer()
        self._timer.setInterval(60)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _tick(self):
        self._phase = (self._phase + 1) % 20
        self._elapsed += 60
        if self._elapsed >= self._timeout_ms:
            self.dismiss()
            return
        pulse = abs(self._phase - 10) / 10.0
        pen = QPen(QColor(255, int(90 + 90 * pulse), 0),
                   1.0 + 1.5 * pulse)
        try:
            pen.setCosmetic(True)
        except Exception:
            pass
        try:
            self._item.setPen(pen)
        except Exception:
            pass

    def dismiss(self):
        try:
            self._timer.stop()
        except Exception:
            pass
        try:
            self._canvas.removeItem(self._item)
        except Exception:
            pass


def sheet_canvas_marker_rect(canvas, item, pad=2.0):
    """Scene rect around the canvas item matching item.

    Matching is by position: the TextoItem x_mm/y_mm
    is the canvas TextItem pos in scene millimetres.
    Falls back to the item mm rect itself.
    """
    rect_mm = sheet_item_rect_mm(item)
    if canvas is not None and rect_mm is not None:
        best = None
        try:
            items = canvas.items()
        except Exception:
            items = []
        for candidate in items:
            try:
                pos = candidate.pos()
                dx = abs(float(pos.x()) - rect_mm[0])
                dy = abs(float(pos.y()) - rect_mm[1])
            except Exception:
                continue
            if dx < 0.01 and dy < 0.01:
                best = candidate
                break
        if best is not None:
            try:
                bounds = best.sceneBoundingRect()
                rect = (float(bounds.x()) - pad,
                        float(bounds.y()) - pad,
                        float(bounds.width()) + 2 * pad,
                        float(bounds.height()) + 2 * pad)
            except Exception:
                rect = None
            if rect is not None:
                try:
                    best.setSelected(True)
                except Exception:
                    pass
                return rect
    if rect_mm is None:
        return None
    x, y, width, height = rect_mm
    return (x - pad, y - pad,
            width + 2 * pad, height + 2 * pad)


# -- zoom preview thumbnail in the panel ------------

def preview_crop_rect(center, image_size, target_rect=None,
                      min_crop=(200.0, 130.0), margin=2.2):
    """Crop (x, y, w, h) around center, clamped to image.

    The crop is at least min_crop, grows to frame
    target_rect (x, y, w, h) with margin, and never
    leaves the image. A centre outside the image
    still crops the nearest edge, so the preview
    shows where the text lies relative to the view.
    """
    width, height = float(image_size[0]), float(image_size[1])
    if width < 8 or height < 8 or center is None:
        return None
    crop_w = min(float(min_crop[0]), width)
    crop_h = min(float(min_crop[1]), height)
    if target_rect is not None:
        crop_w = max(crop_w, min(width,
                                 float(target_rect[2]) * margin))
        crop_h = max(crop_h, min(height,
                                 float(target_rect[3]) * margin))
    cx, cy = float(center[0]), float(center[1])
    x = min(max(cx - crop_w / 2.0, 0.0), width - crop_w)
    y = min(max(cy - crop_h / 2.0, 0.0), height - crop_h)
    return (x, y, crop_w, crop_h)


def preview_marker_point(center, crop):
    """Centre in crop coordinates, clamped to the crop.

    Returns (x, y, inside): inside is False when the
    text is off-view and the cross sits on the crop
    edge pointing the way.
    """
    if center is None or crop is None:
        return None
    x = float(center[0]) - float(crop[0])
    y = float(center[1]) - float(crop[1])
    inside = 0.0 <= x <= crop[2] and 0.0 <= y <= crop[3]
    return (min(max(x, 0.0), float(crop[2])),
            min(max(y, 0.0), float(crop[3])), inside)


def preview_upscale(crop_size, thumb_width=520.0,
                    max_height=270.0, min_scale=2.0,
                    max_scale=3.0):
    """Scale enlarging a crop into the thumbnail.

    A small crop is enlarged 2-3x; a crop already
    wider than the thumbnail is only fitted down.
    """
    crop_w, crop_h = float(crop_size[0]), float(crop_size[1])
    if crop_w <= 0 or crop_h <= 0:
        return 1.0
    fit = min(float(thumb_width) / crop_w,
              float(max_height) / crop_h)
    if fit >= 1.0:
        return min(max(fit, min_scale), max_scale) \
            if fit >= min_scale else fit
    return fit


def sheet_scene_to_view(point_mm, scale, offset=(0.0, 0.0)):
    """Sheet millimetres to composer view pixels."""
    return (float(offset[0]) + float(point_mm[0]) * float(scale),
            float(offset[1]) + float(point_mm[1]) * float(scale))


class CalculationsNotesMultimediaPanel(QWidget):
    """Pinned panel: notes, calculations, multimedia."""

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
        self._images = {}
        self._last_saved_images = {}
        self._drop_targets = set()
        self._normalizing_media = False
        self._status_before_drag = None
        self._poster_jobs = []
        self._movies = []
        # Several independent blocks per file. The
        # editor, _images and _namespace always show
        # the active block; the others wait in _blocks
        # with their own namespace in _namespaces.
        self._blocks = [make_note_block()]
        self._active_block_id = self._blocks[0]["id"]
        self._namespaces = {}
        self._last_saved_blocks = None
        self._loading_blocks = False
        self._search_results = []
        self._search_index = -1
        self._search_marker = None
        self._search_activating = False
        self._search_signal_row = -1
        self._search_signal_at = 0.0
        self._splitter = None
        self._splitter_previous = {}
        self._search_splitter = None
        self._search_column_previous = {}
        self._layout_from_settings = False
        self._layout_save_timer = None

        layout = QVBoxLayout(self)
        # No panel title: the plugin name already says it.
        block_row = QHBoxLayout()
        self.block_tabs = QTabBar()
        self.block_tabs.setExpanding(False)
        try:
            self.block_tabs.setMovable(True)
            self.block_tabs.tabMoved.connect(
                self._block_moved)
            self.block_tabs.tabBarDoubleClicked.connect(
                lambda _i: self._rename_block())
        except Exception:
            pass
        self.block_tabs.currentChanged.connect(
            self._switch_block)
        block_row.addWidget(self.block_tabs, 1)
        self.add_block_button = QPushButton("Add block")
        self.add_block_button.clicked.connect(
            self._add_block)
        block_row.addWidget(self.add_block_button)
        self.rename_block_button = QPushButton("Rename")
        self.rename_block_button.clicked.connect(
            self._rename_block)
        block_row.addWidget(self.rename_block_button)
        self.duplicate_block_button = QPushButton(
            "Duplicate")
        self.duplicate_block_button.clicked.connect(
            self._duplicate_block)
        block_row.addWidget(self.duplicate_block_button)
        self.delete_block_button = QPushButton(
            "Delete block")
        self.delete_block_button.clicked.connect(
            self._delete_block)
        block_row.addWidget(self.delete_block_button)
        layout.addLayout(block_row)
        self._refresh_block_tabs()

        search_row = QHBoxLayout()
        self.search_field = QLineEdit()
        try:
            self.search_field.setPlaceholderText(
                "Search notes, viewport and sheet...")
            self.search_field.setClearButtonEnabled(True)
        except Exception:
            pass
        self.search_field.returnPressed.connect(
            self._run_search)
        search_row.addWidget(self.search_field, 1)
        self.search_button = QPushButton("Search")
        self.search_button.clicked.connect(
            self._run_search)
        search_row.addWidget(self.search_button)
        self.search_prev_button = QPushButton("Previous")
        self.search_prev_button.clicked.connect(
            lambda: self._step_search(-1))
        search_row.addWidget(self.search_prev_button)
        self.search_next_button = QPushButton("Next")
        self.search_next_button.clicked.connect(
            lambda: self._step_search(1))
        search_row.addWidget(self.search_next_button)
        search_section = QWidget()
        search_layout = QVBoxLayout(search_section)
        search_layout.setContentsMargins(0, 0, 0, 0)
        search_layout.addLayout(search_row)
        self.search_occurrence_label = QLabel(
            occurrence_summary({}, 0))
        self.search_occurrence_label.setWordWrap(True)
        self.search_results_list = QListWidget()
        self.search_results_list.itemClicked.connect(
            self._search_item_clicked)
        # Keyboard navigation and programmatic row
        # changes do not emit itemClicked; both
        # signals route to the same jump/preview.
        self.search_results_list.currentRowChanged.connect(
            self._search_current_row_changed)
        results_column = QWidget()
        results_layout = QVBoxLayout(results_column)
        results_layout.setContentsMargins(0, 0, 0, 0)
        results_layout.addWidget(
            self.search_occurrence_label)
        results_layout.addWidget(
            self.search_results_list, 1)
        # Zoom preview thumbnail: a cropped, enlarged
        # grab of the viewport or sheet around the
        # found text, inside the notes panel itself,
        # so the text can be located even when camera
        # zoom or group access fails in the host.
        zoom_section = QWidget()
        zoom_layout = QVBoxLayout(zoom_section)
        zoom_layout.setContentsMargins(0, 0, 0, 0)
        self.search_preview_caption = QLabel(
            "Zoom preview: click a search result.")
        self.search_preview_caption.setWordWrap(True)
        self.search_preview_caption.setVisible(True)
        zoom_layout.addWidget(self.search_preview_caption)
        self.search_preview = QLabel(
            "Zoom preview")
        self.search_preview.setAlignment(
            Qt.AlignmentFlag.AlignCenter)
        self.search_preview.setMinimumHeight(30)
        self.search_preview.setScaledContents(False)
        try:
            self.search_preview.setStyleSheet(
                "border: 1px solid #888;")
        except Exception:
            pass
        self.search_preview.setVisible(True)
        zoom_layout.addWidget(self.search_preview, 1)
        # Occurrences in one column, zoom preview in
        # the other, side by side across a movable
        # vertical division; double-click retracts or
        # reopens the occurrences column.
        self._search_splitter = QSplitter(
            Qt.Orientation.Horizontal)
        self._search_splitter.setHandleWidth(7)
        self._search_splitter.setChildrenCollapsible(True)
        try:
            self._search_splitter.setOpaqueResize(True)
        except Exception:
            pass
        for index, column in enumerate(
                (results_column, zoom_section)):
            column.setMinimumWidth(
                SEARCH_COLUMN_MINIMUM_SIZES[index])
            self._search_splitter.addWidget(column)
            self._search_splitter.setStretchFactor(index, 1)
            self._search_splitter.setCollapsible(index, True)
        self._search_splitter.setSizes(
            list(SEARCH_COLUMN_DEFAULT_SIZES))
        handle = self._search_splitter.handle(1)
        if handle is not None:
            handle.setToolTip(
                "Drag to resize the occurrences and "
                "zoom preview columns; double-click to "
                "retract or reopen the occurrences "
                "column.")
            handle.installEventFilter(self)
        self._search_splitter.splitterMoved.connect(
            self._splitter_moved)
        search_layout.addWidget(self._search_splitter, 1)

        self.editor = QPlainTextEdit()
        self.editor.setPlainText("")  # blank by default
        try:
            self.editor.setPlaceholderText(
                "Write notes and calculations, add "
                "multimedia...")
        except Exception:
            pass
        try:
            font = QFont("Consolas")
            font.setStyleHint(QFont.Monospace)
            self.editor.setFont(font)
        except Exception:
            pass

        self._preview_scroll = QScrollArea()
        self._preview_scroll.setWidgetResizable(True)
        self._preview_scroll.setMinimumHeight(40)
        self._preview_host = QWidget()
        self._preview_layout = QHBoxLayout(self._preview_host)
        self._preview_scroll.setWidget(self._preview_host)
        # The multimedia preview strip is always
        # visible, even before any media is inserted.
        self._preview_scroll.setVisible(True)
        # Action buttons, from Run calculations to
        # Export note. They sit below the editor and
        # the multimedia strip, and the whole search
        # group sits below them.
        actions_section = QWidget()
        actions_section.setMinimumHeight(
            SPLITTER_MINIMUM_SIZES[
                ACTIONS_SECTION_INDEX])
        actions_section.setMaximumHeight(48)
        actions_layout = QHBoxLayout()
        self.run_button = QPushButton("Run calculations")
        self.run_button.clicked.connect(self._run)
        actions_layout.addWidget(self.run_button)
        self.save_button = QPushButton("Save notes")
        self.save_button.clicked.connect(
            lambda: self._save(report=True))
        actions_layout.addWidget(self.save_button)
        self.insert_image_button = QPushButton(
            "Insert image / PDF / video")
        self.insert_image_button.clicked.connect(
            self._insert_image)
        actions_layout.addWidget(self.insert_image_button)
        self.insert_web_button = QPushButton("Insert web page")
        self.insert_web_button.clicked.connect(self._insert_web_page)
        actions_layout.addWidget(self.insert_web_button)
        self.import_button = QPushButton("Import note")
        self.import_button.clicked.connect(
            self._import_note)
        actions_layout.addWidget(self.import_button)
        self.export_button = QPushButton("Export note")
        self.export_button.clicked.connect(
            self._export_note)
        actions_layout.addWidget(self.export_button)
        actions_layout.setContentsMargins(0, 0, 0, 0)
        actions_section.setLayout(actions_layout)

        # Movable, retractable horizontal divisions
        # in reading order: editor under the block
        # tabs, multimedia strip, action buttons,
        # then search/preview below the buttons, so
        # reading a block has no jump. Drag a
        # division to move it; double-click it to
        # retract or reopen the section above it
        # (the division above search/preview toggles
        # search/preview itself; the buttons never
        # retract).
        self._splitter = QSplitter(Qt.Orientation.Vertical)
        self._splitter.setHandleWidth(7)
        self._splitter.setChildrenCollapsible(True)
        try:
            self._splitter.setOpaqueResize(True)
        except Exception:
            pass
        sections = (self.editor, self._preview_scroll,
                    actions_section, search_section)
        for index, section in enumerate(sections):
            section.setMinimumHeight(
                SPLITTER_MINIMUM_SIZES[index])
            self._splitter.addWidget(section)
            self._splitter.setStretchFactor(
                index,
                1 if SPLITTER_SECTION_NAMES[index]
                == "editor" else 0)
            self._splitter.setCollapsible(
                index, index != ACTIONS_SECTION_INDEX)
        self._splitter.setSizes(
            list(SPLITTER_DEFAULT_SIZES))
        for index in range(1, len(sections)):
            handle = self._splitter.handle(index)
            if handle is not None:
                toggled = (
                    SEARCH_SECTION_INDEX
                    if index == SEARCH_SECTION_INDEX
                    else index - 1)
                handle.setToolTip(
                    "Drag to resize; double-click to "
                    "retract or reopen the %s section."
                    % SPLITTER_SECTION_NAMES[toggled])
                handle.installEventFilter(self)
        self._splitter.splitterMoved.connect(
            self._splitter_moved)
        layout.addWidget(self._splitter, 1)
        self._restore_splitter_sizes()


        self.install_pdf_button = QPushButton(
            "Install PDF renderer")
        self.install_pdf_button.clicked.connect(
            self._install_pdf_renderer)
        self.install_pdf_button.hide()
        layout.addWidget(self.install_pdf_button)

        self.status = QLabel(
            "Write notes and calculations, add multimedia, "
            "then run.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        # Images can be dropped anywhere on the panel:
        # the notes field, the thumbnail strip and the
        # panel itself. QPlainTextEdit and QScrollArea
        # receive drops on their viewport child, so the
        # filter must sit there too, not only on the
        # outer widget.
        self._install_drop_targets()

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


    # -- movable panel divisions ---------------------

    def _layout_settings(self):
        try:
            return QSettings(
                "IngeTrazo",
                "CalculationsNotesMultimedia")
        except Exception:
            return None

    def _restore_splitter_sizes(self):
        """Saved division sizes: settings, else scene."""
        if self._splitter is None:
            return
        sizes = None
        settings = self._layout_settings()
        if settings is not None:
            try:
                sizes = normalize_splitter_sizes(
                    settings.value(
                        "splitter_sizes_below_actions"))
                if sizes is None:
                    sizes = \
                        normalize_legacy_splitter_sizes(
                            settings.value(
                                "splitter_sizes"))
            except Exception:
                sizes = None
        if sizes is not None:
            self._layout_from_settings = True
        else:
            scene = getattr(self._app, "scene", None)
            data = getattr(scene, "plugin_data", None)
            if isinstance(data, dict):
                saved = data.get(PLUGIN_DATA_KEY)
                if isinstance(saved, dict):
                    sizes = normalize_splitter_sizes(
                        saved.get(
                            "splitter_sizes_below_actions"))
                    if sizes is None:
                        sizes = \
                            normalize_legacy_splitter_sizes(
                                saved.get(
                                    "splitter_sizes"))
        if sizes is not None:
            try:
                self._splitter.setSizes(sizes)
            except Exception:
                pass
        if settings is not None and \
                self._search_splitter is not None:
            try:
                raw = settings.value(
                    "search_column_sizes")
                if isinstance(raw, str):
                    raw = raw.split(",")
                columns = [int(round(float(v)))
                           for v in raw]
                if len(columns) == 2 and \
                        sum(columns) > 0 and \
                        min(columns) >= 0:
                    self._search_splitter.setSizes(columns)
            except Exception:
                pass

    def _persist_splitter_sizes(self):
        if self._splitter is None:
            return
        try:
            sizes = [int(v) for v in
                     self._splitter.sizes()]
        except Exception:
            return
        if normalize_splitter_sizes(sizes) is None:
            return
        settings = self._layout_settings()
        if settings is not None:
            try:
                settings.setValue(
                    "splitter_sizes_below_actions",
                    ",".join(str(v) for v in sizes))
                if self._search_splitter is not None:
                    settings.setValue(
                        "search_column_sizes",
                        ",".join(
                            str(int(v)) for v in
                            self._search_splitter.sizes()))
                settings.sync()
                self._layout_from_settings = True
            except Exception:
                pass

    def _splitter_moved(self, _pos=None, _index=None):
        # Debounce: one write after dragging pauses.
        if self._layout_save_timer is None:
            self._layout_save_timer = QTimer(self)
            self._layout_save_timer.setSingleShot(True)
            self._layout_save_timer.setInterval(500)
            self._layout_save_timer.timeout.connect(
                self._persist_splitter_sizes)
        self._layout_save_timer.start()

    def _toggle_splitter_section(self, index):
        if self._splitter is None:
            return
        sizes, self._splitter_previous = \
            toggle_splitter_section(
                self._splitter.sizes(), index,
                self._splitter_previous)
        self._splitter.setSizes(sizes)
        self._splitter_moved()
        state = ("retracted" if sizes[index] == 0
                 else "reopened")
        try:
            self.status.setText(
                "%s section %s. Drag a division to "
                "resize; double-click it to retract "
                "or reopen."
                % (SPLITTER_SECTION_NAMES[index]
                   .capitalize(), state))
        except Exception:
            pass

    def _toggle_search_column(self):
        """Retract or reopen the occurrences column."""
        splitter = getattr(self, "_search_splitter", None)
        if splitter is None:
            return
        sizes = list(splitter.sizes())
        if len(sizes) != 2:
            return
        if sizes[0] > 0:
            self._search_column_previous[0] = sizes[0]
            splitter.setSizes([0, sum(sizes)])
            state = "retracted"
        else:
            wanted = max(
                self._search_column_previous.get(
                    0, SEARCH_COLUMN_DEFAULT_SIZES[0]),
                SEARCH_COLUMN_MINIMUM_SIZES[0])
            splitter.setSizes(
                [wanted, max(sum(sizes) - wanted,
                             SEARCH_COLUMN_MINIMUM_SIZES[1])])
            state = "reopened"
        self._splitter_moved()
        try:
            self.status.setText(
                "Occurrences column %s. Drag the "
                "division between occurrences and zoom "
                "preview to resize." % state)
        except Exception:
            pass

    # -- search ----------------------------------------

    def _window(self):
        window = getattr(self._app, "window", None)
        if callable(window):
            try:
                return window()
            except Exception:
                return None
        return window

    def _clear_search_marker(self):
        marker = getattr(self, '_search_marker', None)
        self._search_marker = None
        if marker is not None:
            try:
                marker.dismiss()
            except Exception:
                pass

    def keyPressEvent(self, event):
        try:
            if event.key() == Qt.Key.Key_Escape:
                self._clear_search_marker()
                return
        except Exception:
            pass
        super().keyPressEvent(event)

    def _show_marker(self, parent, provider):
        self._clear_search_marker()
        if parent is None or not hasattr(parent, 'rect'):
            return False
        try:
            self._search_marker = _SearchMarkerOverlay(
                parent, provider)
            return True
        except Exception:
            self._search_marker = None
            return False

    # -- zoom preview thumbnail ----------------------

    def _hide_search_preview(self):
        # The zoom preview area stays always visible
        # at fixed height; clearing only restores the
        # placeholder, never hides the area.
        try:
            self.search_preview.clear()
            self.search_preview.setText("Zoom preview")
            self.search_preview.setVisible(True)
            self.search_preview_caption.setText(
                "Zoom preview: click a search result.")
            self.search_preview_caption.setVisible(True)
        except Exception:
            pass

    def _show_search_preview(self, pixmap, caption):
        if pixmap is None:
            return False
        try:
            if pixmap.isNull():
                return False
        except Exception:
            pass
        if self._splitter is not None:
            sizes = self._splitter.sizes()
            if len(sizes) > SEARCH_SECTION_INDEX \
                    and sizes[SEARCH_SECTION_INDEX] < 140:
                # A retracted search/preview section
                # reopens so the preview is seen.
                self._splitter_previous[
                    SEARCH_SECTION_INDEX] = max(
                        sizes[SEARCH_SECTION_INDEX], 260)
                zeroed = list(sizes)
                zeroed[SEARCH_SECTION_INDEX] = 0
                sizes, self._splitter_previous = \
                    toggle_splitter_section(
                        zeroed, SEARCH_SECTION_INDEX,
                        self._splitter_previous)
                self._splitter.setSizes(sizes)
        self.search_preview.setPixmap(pixmap)
        self.search_preview_caption.setText(caption)
        self.search_preview_caption.setVisible(True)
        self.search_preview.setVisible(True)
        try:
            self.search_preview.raise_()
            self.search_preview.updateGeometry()
            parent = self.search_preview.parentWidget()
            while parent is not None:
                ensure = getattr(parent, "ensureWidgetVisible", None)
                if callable(ensure):
                    ensure(self.search_preview)
                    break
                parent = parent.parentWidget()
        except Exception:
            pass
        try:
            self.status.setText(
                "Zoom preview shown: %dx%d. %s"
                % (pixmap.width(), pixmap.height(), caption))
        except Exception:
            pass
        return True

    def _preview_card(self, title, lines):
        """Fallback card: text and coordinates, drawn."""
        try:
            pixmap = QPixmap(520, 200)
            pixmap.fill(QColor(250, 248, 240))
            painter = QPainter(pixmap)
            try:
                painter.setPen(QPen(QColor(255, 140, 0), 3))
                painter.drawRect(4, 4, 512, 192)
                painter.setPen(QColor(30, 30, 30))
                font = QFont()
                font.setPointSize(15)
                font.setBold(True)
                painter.setFont(font)
                painter.drawText(20, 44, str(title)[:48])
                font.setPointSize(11)
                font.setBold(False)
                painter.setFont(font)
                y = 76
                for line in lines:
                    painter.drawText(20, y, str(line)[:72])
                    y += 24
            finally:
                painter.end()
            return pixmap
        except Exception:
            return None

    def _preview_from_grab(self, widget, center_px,
                           rect_px, caption, fallback):
        """Crop a widget grab around center, enlarge.

        center_px/rect_px are widget pixels; the grab
        may carry a device pixel ratio, scaled here.
        A cross and rectangle mark the found text.
        """
        pixmap = None
        try:
            grab = getattr(widget, "grab", None)
            if callable(grab):
                pixmap = grab()
        except Exception:
            pixmap = None
        if pixmap is None or center_px is None:
            return self._show_search_preview(
                self._preview_card(*fallback), caption)
        try:
            if pixmap.isNull() or pixmap.width() < 8:
                raise ValueError("empty grab")
            ratio = 1.0
            try:
                if widget.width():
                    ratio = pixmap.width() / float(
                        widget.width())
            except Exception:
                pass
            center = (center_px[0] * ratio,
                      center_px[1] * ratio)
            rect = None
            if rect_px is not None:
                rect = tuple(v * ratio for v in rect_px)
            crop = preview_crop_rect(
                center,
                (pixmap.width(), pixmap.height()), rect)
            if crop is None:
                raise ValueError("no crop")
            from PySide6.QtCore import QRect
            piece = pixmap.copy(QRect(
                int(crop[0]), int(crop[1]),
                int(crop[2]), int(crop[3])))
            scale = preview_upscale(crop[2:])
            thumb = piece.scaled(
                max(1, int(crop[2] * scale)),
                max(1, int(crop[3] * scale)),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
            marker = preview_marker_point(center, crop)
            painter = QPainter(thumb)
            try:
                painter.setRenderHint(
                    QPainter.RenderHint.Antialiasing, True)
                if rect is not None:
                    box = QRectF(
                        (rect[0] - crop[0]) * scale,
                        (rect[1] - crop[1]) * scale,
                        rect[2] * scale, rect[3] * scale)
                    painter.setPen(QPen(
                        QColor(255, 140, 0), 2.5))
                    painter.setBrush(QBrush(
                        QColor(255, 200, 0, 40)))
                    painter.drawRect(box)
                if marker is not None:
                    mx, my = marker[0] * scale, \
                        marker[1] * scale
                    arm = 14.0
                    painter.setPen(QPen(
                        QColor(255, 60, 0), 2.5))
                    painter.drawLine(
                        int(mx - arm), int(my),
                        int(mx + arm), int(my))
                    painter.drawLine(
                        int(mx), int(my - arm),
                        int(mx), int(my + arm))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawEllipse(
                        QRectF(mx - 10, my - 10, 20, 20))
            finally:
                painter.end()
            return self._show_search_preview(thumb, caption)
        except Exception:
            return self._show_search_preview(
                self._preview_card(*fallback), caption)

    def _run_search(self):
        self._clear_search_marker()
        self._hide_search_preview()
        query = self.search_field.text().strip()
        self._capture_active_block()
        results = search_note_blocks(self._blocks, query)
        scene = self._scene()
        results += search_scene(scene, query)
        results += search_sheet(self._window(), query, scene)
        self._search_results = results
        self._search_index = -1
        self.search_results_list.clear()
        for result in results:
            self.search_results_list.addItem(
                result["label"])
        self.search_results_list.setVisible(True)
        if results and self._splitter is not None:
            sizes = self._splitter.sizes()
            if len(sizes) > SEARCH_SECTION_INDEX \
                    and sizes[SEARCH_SECTION_INDEX] < 150:
                # Results must be visible even when the
                # search section was retracted.
                self._splitter_previous[
                    SEARCH_SECTION_INDEX] = max(
                        sizes[SEARCH_SECTION_INDEX], 260)
                zeroed = list(sizes)
                zeroed[SEARCH_SECTION_INDEX] = 0
                sizes, self._splitter_previous = \
                    toggle_splitter_section(
                        zeroed, SEARCH_SECTION_INDEX,
                        self._splitter_previous)
                self._splitter.setSizes(sizes)
        counts = {}
        for result in results:
            counts[result["kind"]] = \
                counts.get(result["kind"], 0) + 1
        try:
            self.search_occurrence_label.setText(
                occurrence_summary(counts, len(results)))
        except Exception:
            pass
        if not query:
            self.status.setText(
                "Type a word to search notes, viewport "
                "and sheet composer.")
        elif results:
            self.status.setText(
                "%d result(s) for \"%s\": %d in notes, "
                "%d in viewport, %d in sheet composer. "
                "Click a result, or Next/Previous."
                % (len(results), query,
                   counts.get("note", 0),
                   counts.get("group", 0)
                   + counts.get("layer", 0)
                   + counts.get("text", 0)
                   + counts.get("label", 0),
                   counts.get("sheet", 0)))
            self._step_search(1)
        else:
            self.status.setText(
                'No result for "%s" in notes, viewport '
                "or sheet composer." % query)

    def _step_search(self, delta):
        if not self._search_results:
            return
        self._search_index = (
            self._search_index + delta) % len(
                self._search_results)
        self._activate_search_result(
            self._search_index)

    def _search_item_clicked(self, item):
        row = self.search_results_list.row(item)
        self._search_signal_activate(row)

    def _search_current_row_changed(self, row):
        self._search_signal_activate(row)

    def _search_signal_activate(self, row):
        # One mouse click emits currentRowChanged and
        # then itemClicked for the same row; run the
        # jump/preview once. A later click on the
        # already-current row still re-runs it.
        if self._search_activating:
            return
        now = time.monotonic()
        if row == self._search_signal_row and \
                now - self._search_signal_at < 0.35:
            return
        if 0 <= row < len(self._search_results):
            self._search_signal_row = row
            self._search_signal_at = now
            self._activate_search_result(row)

    def _activate_search_result(self, index):
        if self._search_activating or not (
                0 <= index < len(self._search_results)):
            return
        result = self._search_results[index]
        total = len(self._search_results)
        self._search_index = index
        self._search_activating = True
        try:
            try:
                self.search_results_list.setCurrentRow(index)
            except Exception:
                pass
            kind = result["kind"]
            if kind == "note":
                self._goto_note_result(result)
            elif kind in ("group", "text", "layer",
                          "label"):
                self._goto_scene_result(result)
            elif kind == "sheet":
                self._goto_sheet_result(result)
        finally:
            self._search_activating = False
        # The count is the search's own total, taken
        # before the jump: loading another note block
        # during the jump must not shrink it to 0.
        self.status.setText(
            "Result %d of %d: %s"
            % (index + 1, total, result["label"]))

    def _goto_note_result(self, result):
        self._hide_search_preview()
        if result.get("block_id") != \
                self._active_block_id:
            self._capture_active_block()
            self._load_block(result["block_id"])
        start, end = result["start"], result["end"]
        try:
            cursor = self.editor.textCursor()
            cursor.setPosition(start)
            cursor.setPosition(
                end, QTextCursor.MoveMode.KeepAnchor)
            self.editor.setTextCursor(cursor)
            self.editor.ensureCursorVisible()
            self.editor.setFocus()
            selection = QTextEdit.ExtraSelection()
            selection.cursor = cursor
            fmt = QTextCharFormat()
            fmt.setBackground(QColor(255, 235, 120))
            selection.format = fmt
            self.editor.setExtraSelections([selection])
        except Exception:
            pass

    def _goto_scene_result(self, result):
        """Select the result so it is visible.

        scene.select takes edges only, so a group (3D
        text included) is selected through its mesh
        edges; a 2D text label is added to the
        selection when possible and the camera is
        centred on it either way.
        """
        scene = self._scene()
        if scene is None:
            return
        targets = []
        if result["kind"] == "layer":
            layer = result.get("ref")
            layer_name = layer if isinstance(
                layer, str) else getattr(
                    layer, "name", None)
            for group in getattr(scene, "groups",
                                 None) or []:
                if getattr(group, "layer", None) == \
                        layer_name:
                    targets.append(group)
            try:
                scene.active_layer = layer_name
            except Exception:
                pass
        elif result.get("ref") is not None:
            targets = [result["ref"]]
        selection = getattr(scene, "selection", None)
        edges = []
        for target in targets:
            edges.extend(_group_edges(target))
        selected = False
        select = getattr(scene, "select", None)
        if edges and callable(select):
            try:
                select(edges)
                selected = True
            except Exception:
                pass
        if targets and selection is not None:
            try:
                if not selected:
                    selection.clear()
                for target in targets:
                    selection.add(target)
                selected = True
            except Exception:
                pass
        center = None
        if result["kind"] == "label" and targets:
            label = targets[0]
            anchor = getattr(label, "anchor", None)
            position = getattr(label, "position", None)
            offset = getattr(label, "offset", None)
            points = [p for p in (anchor, position) if p]
            center = _points_center(points)
            if center is None and anchor is not None \
                    and offset is not None:
                try:
                    center = (float(anchor.x())
                              + float(offset.x()),
                              float(anchor.y())
                              + float(offset.y()),
                              float(anchor.z())
                              + float(offset.z()))
                except Exception:
                    center = None
        elif targets:
            centers = [_group_center(t, parent_matrix=result.get('parent_matrix') if len(targets)==1 else None) for t in targets]
            centers = [c for c in centers if c]
            if centers:
                center = tuple(
                    sum(c[i] for c in centers) / len(centers)
                    for i in range(3))
        viewport = getattr(self._app, "viewport", None)
        if callable(viewport):
            try:
                viewport = viewport()
            except Exception:
                viewport = None
        if viewport is not None:
            radius = 1.0
            if result["kind"] == "label" and targets:
                label = targets[0]
                text = str(getattr(label, "text", "") or "")
                radius = max(0.8, len(text) * 0.18)
            elif targets:
                pts = []
                for target in targets:
                    pts.extend(_group_points(target, parent_matrix=result.get('parent_matrix') if len(targets)==1 else None))
                radius = max(0.8, _points_radius(pts, center))
            _zoom_camera(viewport, center, radius)
            flash = getattr(viewport, "flash_status",
                            None)
            if callable(flash):
                try:
                    flash(result["label"], 4000)
                except Exception:
                    pass
            update = getattr(viewport, "update", None)
            if callable(update):
                try:
                    update()
                except Exception:
                    pass
            # Visible pulsing marker: selection alone
            # is not visible on text. The provider
            # reprojects on every tick, so the marker
            # follows the camera.
            points = []
            if result["kind"] == "label" and targets:
                label = targets[0]
                anchor = _xyz(getattr(label, "anchor", None))
                offset = _xyz(getattr(label, "offset", None))
                position = _xyz(
                    getattr(label, "position", None))
                if anchor and offset:
                    points.append(tuple(
                        anchor[i] + offset[i]
                        for i in range(3)))
                if position:
                    points.append(position)
                if anchor:
                    points.append(anchor)
            else:
                for target in targets:
                    points.extend(_bounds_corners(
                        _group_points(target, parent_matrix=result.get('parent_matrix') if len(targets)==1 else None)))
            if points:
                def provider(viewport=viewport,
                             points=list(points)):
                    return marker_rect(_project_points(
                        viewport, points))
                parent = viewport
                if not hasattr(parent, "rect"):
                    parent = getattr(
                        viewport, "widget", None)
                    if callable(parent):
                        parent = parent()
                self._show_marker(parent, provider)
            # Zoom preview thumbnail in the panel:
            # grab the viewport as it is and crop
            # around the projected text, enlarged.
            # This locates the text even when the
            # camera zoom or entering the group fails.
            pixels = _project_points(viewport, points) \
                if points else []
            rect_px = marker_rect(pixels) if pixels else None
            center_px = None
            if rect_px is not None:
                center_px = (rect_px[0] + rect_px[2] / 2.0,
                             rect_px[1] + rect_px[3] / 2.0)
            widget = viewport
            if not hasattr(widget, "grab"):
                widget = getattr(viewport, "widget", None)
                if callable(widget):
                    widget = widget()
            where = ""
            if center is not None:
                where = "at (%.2f, %.2f, %.2f)" % center
            self._preview_from_grab(
                widget, center_px, rect_px,
                "Zoom preview: %s %s"
                % (result["label"], where),
                (result.get("detail") or result["label"],
                 [result["label"], where,
                  "Viewport grab unavailable; "
                  "coordinates above."]))

    def _goto_sheet_result(self, result):
        window = self._window()
        composition = result.get("composition")
        index = result.get("index")
        opened = False
        if window is not None:
            attempts = []
            show_sheet = getattr(window, "_show_sheet", None)
            if callable(show_sheet):
                if composition is not None:
                    attempts.append(lambda: show_sheet(composition))
                if index is not None:
                    attempts.append(lambda: show_sheet(index))
            for name in ("_on_open_composer", "_ensure_composer"):
                fn = getattr(window, name, None)
                if callable(fn):
                    attempts.append(fn)
            for attempt in attempts:
                try:
                    attempt()
                    opened = True
                    break
                except Exception:
                    pass
        composer = result.get("composer") or (
            getattr(window, "_composer", None)
            if window is not None else None)
        if composer is not None:
            for method in ("show", "raise_", "activateWindow"):
                fn = getattr(composer, method, None)
                if callable(fn):
                    try:
                        fn()
                        opened = True
                    except Exception:
                        pass
        # Visible marker over the sheet item. The
        # transform is rediscovered on every tick,
        # so zooming or panning keeps it in place.
        item = result.get("ref")
        marked = False
        canvas = getattr(composer, "canvas", None) \
            if composer is not None else None
        if canvas is not None and \
                hasattr(canvas, "addItem"):
            rect = sheet_canvas_marker_rect(canvas, item)
            if rect is not None:
                self._clear_search_marker()
                try:
                    self._search_marker = \
                        _SheetSceneMarker(canvas, rect)
                    marked = True
                except Exception:
                    self._search_marker = None
        # Zoom the sheet view onto the found item:
        # centre it and fit a padded rect around it.
        view = getattr(composer, "_view", None) \
            if composer is not None else None
        if view is not None and item is not None:
            try:
                from PySide6.QtCore import QRectF, Qt
                rect = None
                # Match the graphics item by position.
                if canvas is not None:
                    for graphics in canvas.items():
                        pos = graphics.pos()
                        if abs(pos.x() - float(
                                getattr(item, "x_mm", 1e18))) < 0.01 \
                                and abs(pos.y() - float(
                                    getattr(item, "y_mm",
                                            1e18))) < 0.01:
                            bounds = graphics.sceneBoundingRect() \
                                if hasattr(graphics,
                                           "sceneBoundingRect") \
                                else graphics.boundingRect()
                            rect = (bounds.x(), bounds.y(),
                                    bounds.width(),
                                    bounds.height())
                            try:
                                graphics.setSelected(True)
                            except Exception:
                                pass
                            break
                if rect is None:
                    rect = (float(getattr(item, "x_mm", 0.0)),
                            float(getattr(item, "y_mm", 0.0)),
                            float(getattr(item, "w_mm", 80.0)
                                  or 80.0),
                            float(getattr(item, "h_mm", 0.0)
                                  or 12.0))
                fit = sheet_fit_rect(rect)
                view.fitInView(
                    QRectF(*fit),
                    Qt.AspectRatioMode.KeepAspectRatio)
                view.centerOn(rect[0] + rect[2] / 2.0,
                              rect[1] + rect[3] / 2.0)
                opened = True
            except Exception:
                pass
        # Zoom preview thumbnail in the panel: grab
        # the composer view and crop around the item
        # mapped scene -> view, enlarged. Falls back
        # to a card with the item coordinates.
        rect_mm = sheet_item_rect_mm(item)
        center_px = None
        rect_px = None
        grab_widget = None
        if view is not None and rect_mm is not None:
            try:
                from PySide6.QtCore import QPointF
                corners = [
                    view.mapFromScene(QPointF(
                        rect_mm[0], rect_mm[1])),
                    view.mapFromScene(QPointF(
                        rect_mm[0] + rect_mm[2],
                        rect_mm[1] + rect_mm[3]))]
                xs = [float(p.x()) for p in corners]
                ys = [float(p.y()) for p in corners]
                rect_px = (min(xs), min(ys),
                           max(xs) - min(xs),
                           max(ys) - min(ys))
                center_px = (rect_px[0] + rect_px[2] / 2.0,
                             rect_px[1] + rect_px[3] / 2.0)
                grab_widget = view.viewport() \
                    if hasattr(view, "viewport") else view
            except Exception:
                center_px = None
                rect_px = None
                grab_widget = None
        where = ""
        if rect_mm is not None:
            where = "at (%.1f mm, %.1f mm)" % (
                rect_mm[0], rect_mm[1])
        self._preview_from_grab(
            grab_widget, center_px, rect_px,
            "Zoom preview: %s %s" % (result["label"], where),
            (result.get("detail") or result["label"],
             [result["label"], where,
              "Sheet grab unavailable; "
              "coordinates above."]))
        if not opened and not marked:
            self.status.setText(
                "Found in the sheet composer: %s. "
                "Open the composer to see it."
                % result["detail"])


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
    def _saved_data(scene):
        """Notes and media merged across plugin names.

        A blank entry under the new name must never
        shadow notes/media saved under a former name:
        media from every key is merged (newest wins
        per id) and blank text falls back to the
        former text. Saving removes the legacy keys,
        so a later intentional blank stays blank.
        """
        data = getattr(scene, "plugin_data", None)
        if not isinstance(data, dict):
            return None, {}
        keys = list(reversed(LEGACY_PLUGIN_DATA_KEYS))
        keys.append(PLUGIN_DATA_KEY)
        text = None
        images = {}
        for key in keys:
            saved = data.get(key)
            if isinstance(saved, dict):
                value = saved.get("text")
                if isinstance(value, str) and value.strip():
                    text = value
                elif text is None and isinstance(value, str):
                    text = value
                if isinstance(saved.get("images"), dict):
                    for media_id, entry in \
                            saved["images"].items():
                        if isinstance(entry, dict):
                            images[str(media_id)] = \
                                dict(entry)
            elif isinstance(saved, str) and saved.strip():
                text = saved
        return text, images

    @staticmethod
    def _saved_text(scene):
        return CalculationsNotesMultimediaPanel \
            ._saved_data(scene)[0]

    @staticmethod
    def _saved_blocks(scene):
        data = getattr(scene, "plugin_data", None)
        return blocks_from_plugin_data(
            data if isinstance(data, dict) else None)

    def _set_editor_text(self, text):
        self._loading = True
        try:
            self.editor.setPlainText(text)
        finally:
            self._loading = False


    # -- note blocks -----------------------------------

    def _active_block(self):
        for block in self._blocks:
            if block["id"] == self._active_block_id:
                return block
        return self._blocks[0]

    def _capture_active_block(self):
        """Fold the editor/media/namespace into its block."""
        block = self._active_block()
        block["text"] = self.editor.toPlainText()
        block["images"] = copy.deepcopy(self._images)
        self._namespaces[block["id"]] = self._namespace
        return block

    def _refresh_block_tabs(self):
        self._loading_blocks = True
        try:
            while self.block_tabs.count():
                self.block_tabs.removeTab(0)
            for block in self._blocks:
                self.block_tabs.addTab(block["name"])
            for index, block in enumerate(self._blocks):
                if block["id"] == self._active_block_id:
                    self.block_tabs.setCurrentIndex(index)
                    break
        finally:
            self._loading_blocks = False
        # Search results survive a block-tab refresh:
        # jumping to a note in another block loads
        # that block through here, and clearing the
        # results mid-jump left the list showing
        # rows the panel no longer knew (clicks did
        # nothing, count read "Result 2 of 0").
        try:
            self.delete_block_button.setEnabled(
                len(self._blocks) > 1)
        except Exception:
            pass

    def _load_block(self, block_id):
        """Show one block: text, media, calc variables."""
        for block in self._blocks:
            if block["id"] == block_id:
                break
        else:
            block = self._blocks[0]
        self._active_block_id = block["id"]
        self._images = copy.deepcopy(block["images"])
        self._namespace = self._namespaces.setdefault(
            block["id"], new_namespace())
        self._set_editor_text(block["text"])
        self._refresh_block_tabs()
        self._refresh_previews()

    def _switch_block(self, index):
        if self._loading_blocks or index < 0 \
                or index >= len(self._blocks):
            return
        target = self._blocks[index]
        if target["id"] == self._active_block_id:
            return
        self._save_timer.stop()
        self._capture_active_block()
        self._load_block(target["id"])
        embedded = self._normalize_bare_media()
        if embedded:
            self._capture_active_block()
        self._save()
        self.status.setText(
            "Block \"%s\" (%d of %d in this file)."
            % (target["name"], index + 1,
               len(self._blocks)))

    def _block_moved(self, from_index, to_index):
        if self._loading_blocks:
            return
        self._capture_active_block()
        block = self._blocks.pop(from_index)
        self._blocks.insert(to_index, block)
        self._refresh_block_tabs()
        self._save()

    def _add_block(self):
        self._sync_scene()
        self._capture_active_block()
        block = make_note_block(unique_block_name(
            self._blocks,
            "Block %d" % (len(self._blocks) + 1)))
        self._blocks.append(block)
        self._load_block(block["id"])
        self._save()
        self.status.setText(
            "Block \"%s\" added; %d block(s) in this "
            "file." % (block["name"], len(self._blocks)))
        return block

    def _rename_block(self):
        block = self._active_block()
        name, ok = QInputDialog.getText(
            self, PLUGIN_NAME, "Block name:",
            QLineEdit.EchoMode.Normal, block["name"])
        name = (name or "").strip()
        if not ok or not name:
            return False
        block["name"] = name
        self._refresh_block_tabs()
        self._save()
        self.status.setText(
            "Block renamed to \"%s\"." % name)
        return True

    def _duplicate_block(self):
        self._sync_scene()
        self._capture_active_block()
        clone = duplicate_note_block(
            self._active_block(), self._blocks)
        index = self._blocks.index(self._active_block())
        self._blocks.insert(index + 1, clone)
        self._load_block(clone["id"])
        self._save()
        self.status.setText(
            "Block duplicated as \"%s\"." % clone["name"])
        return clone

    def _delete_block(self):
        if len(self._blocks) <= 1:
            self.status.setText(
                "A file keeps at least one note block.")
            return False
        self._capture_active_block()
        block = self._active_block()
        if block["text"].strip() or block["images"]:
            answer = QMessageBox.question(
                self, PLUGIN_NAME,
                "Delete block \"%s\" and its notes and "
                "multimedia?" % block["name"])
            if answer != QMessageBox.StandardButton.Yes:
                return False
        index = self._blocks.index(block)
        self._blocks.remove(block)
        self._namespaces.pop(block["id"], None)
        neighbour = self._blocks[
            min(index, len(self._blocks) - 1)]
        self._load_block(neighbour["id"])
        self._save()
        self.status.setText(
            "Block \"%s\" deleted; %d block(s) left."
            % (block["name"], len(self._blocks)))
        return True

    def _notes_base_dir(self):
        label = self._file_label(self._bound_scene) \
            if self._bound_scene is not None else ""
        if label and ("/" in label or "\\" in label):
            return os.path.dirname(label)
        return ""

    def _normalize_bare_media(self):
        """Embed bare file URL / local path media lines.

        A drop or paste can leave a line such as a
        file:/// URL in the notes instead of a Markdown
        reference; such a line is read, embedded and
        rewritten, so the preview shows the media and
        saving keeps it with the file. Returns how many
        references were embedded.
        """
        if self._normalizing_media:
            return 0
        text = self.editor.toPlainText()
        if not bare_media_refs(text) and not any(
                target.strip().startswith("data:")
                or (os.path.splitext(
                        _path_from_uri(target))[1].lower()
                    in _ATTACHMENT_EXTS
                    and not target.strip().startswith(
                        ("image:", "img:", "pdf:", "video:",
                         "http://", "https://")))
                for _alt, target in image_refs(text)):
            return 0
        self._normalizing_media = True
        try:
            converted = import_text_images(
                text, self._images,
                self._notes_base_dir())
            converted, count = normalize_bare_media_refs(
                converted, self._images,
                self._notes_base_dir())
            if converted == text:
                return 0
            cursor = self.editor.textCursor()
            position = cursor.position()
            self._loading = True
            try:
                self.editor.setPlainText(converted)
                cursor.setPosition(
                    min(position, len(converted)))
                self.editor.setTextCursor(cursor)
            finally:
                self._loading = False
            return max(count, 1)
        except Exception:
            traceback.print_exc()
            return 0
        finally:
            self._normalizing_media = False

    def _bind_and_load(self, scene):
        """Bind the editor to a scene and show its blocks."""
        # A different file: its search starts empty.
        # (A block switch inside one file keeps the
        # results; see _refresh_block_tabs.)
        self._search_results = []
        self._search_index = -1
        self._search_signal_row = -1
        self._clear_search_marker()
        try:
            self.search_results_list.clear()
            self.search_results_list.setVisible(True)
            self.search_occurrence_label.setText(
                occurrence_summary({}, 0))
            self._hide_search_preview()
        except Exception:
            pass
        self._bound_scene = scene
        self._bound_identity = self._scene_identity(scene)
        self._blocks, active_id = self._saved_blocks(scene)
        self._namespaces = {}
        self._load_block(active_id)
        active = self._active_block()
        self._last_saved_text = active["text"]
        self._last_saved_images = copy.deepcopy(
            active["images"])
        self._last_saved_blocks = copy.deepcopy(
            self._blocks)
        embedded = self._normalize_bare_media()
        if embedded:
            # Persist the embedded media under the
            # current name, replacing the bare line.
            self._capture_active_block()
            self._save_to(scene)
        self._refresh_previews()
        missing = bare_media_refs(
            self.editor.toPlainText())
        if embedded:
            self.status.setText(
                "%d multimedia file reference(s) "
                "embedded in the notes." % embedded)
        elif missing:
            self.status.setText(
                "Multimedia file not found: %s"
                % missing[0])
        elif active["text"] or len(self._blocks) > 1:
            self.status.setText(
                "Notes reloaded from the scene: "
                "%d block(s), \"%s\" active."
                % (len(self._blocks), active["name"]))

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
                saved, saved_images = self._saved_data(scene)
                saved_blocks, _active = \
                    self._saved_blocks(scene)
                if ((saved != self._last_saved_text
                        or saved_images
                        != self._last_saved_images
                        or saved_blocks
                        != self._last_saved_blocks)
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
                if self._saved_data(scene) == (
                        self._last_saved_text,
                        self._last_saved_images) and \
                        self._saved_blocks(scene)[0] == \
                        self._last_saved_blocks:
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
        """Write every block of this file into one scene."""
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
        self._normalize_bare_media()
        active = self._capture_active_block()
        data[PLUGIN_DATA_KEY] = {
            "blocks": copy.deepcopy(self._blocks),
            "active_block": self._active_block_id,
            # Mirror of the active block, so the
            # previous single-block version still
            # reads these notes.
            "text": active["text"],
            "images": copy.deepcopy(active["images"]),
            # Division sizes ride along as a fallback
            # when no user settings are available.
            "splitter_sizes_below_actions": (
                [int(v) for v in self._splitter.sizes()]
                if self._splitter is not None else
                list(SPLITTER_DEFAULT_SIZES)),
        }
        for legacy_key in LEGACY_PLUGIN_DATA_KEYS:
            data.pop(legacy_key, None)
        if scene is self._bound_scene:
            self._last_saved_text = active["text"]
            self._last_saved_images = copy.deepcopy(
                active["images"])
            self._last_saved_blocks = copy.deepcopy(
                self._blocks)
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
            embedded = self._normalize_bare_media()
            if embedded:
                self.status.setText(
                    "%d multimedia file reference(s) "
                    "embedded in the notes." % embedded)
            self._save_timer.start()
            self._refresh_previews()

    def showEvent(self, event):
        # Reopening the panel on another scene reloads
        # that scene's notes.
        self._install_drop_targets()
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
                "Notes, PDF and video (*.txt *.md *.py "
                "*.pdf *.mp4 *.webm *.mov *.mkv *.avi);;"
                "Text (*.txt);;Markdown (*.md);;"
                "Python (*.py);;PDF (*.pdf);;"
                "Video (*.mp4 *.webm *.mov *.mkv *.avi);;"
                "All files (*)")
            if not path:
                return False
            if _is_pdf_path(path) or _is_video_path(path):
                with open(path, "rb") as handle:
                    raw = handle.read()
                self._add_image_bytes(
                    os.path.basename(path), raw)
                return True
            raw_text = read_note_file(path)
            parsed = parse_blocks_text(raw_text)
            if parsed:
                return self._import_blocks(
                    parsed, os.path.dirname(path), path)
            imported = import_text_images(
                raw_text, self._images,
                os.path.dirname(path))
            new_text = append_note_text(
                self.editor.toPlainText(), imported)
            self._loading = True
            try:
                self.editor.setPlainText(new_text)
            finally:
                self._loading = False
            self._refresh_previews()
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

    def _import_blocks(self, parsed, base_dir, path):
        """Import an all-blocks export, scope explicit."""
        choice, ok = QInputDialog.getItem(
            self, PLUGIN_NAME,
            "This file holds %d note block(s). Import as:"
            % len(parsed),
            ["Add as new blocks",
             "Replace all blocks in this file",
             "Append to the current block"],
            0, False)
        if not ok:
            return False
        self._capture_active_block()
        if choice.startswith("Append"):
            joined = "\n\n".join(
                text for _name, text in parsed)
            imported = import_text_images(
                joined, self._images, base_dir)
            self._set_editor_text(append_note_text(
                self.editor.toPlainText(), imported))
            self._capture_active_block()
            self._refresh_previews()
            self._save()
            self.status.setText(
                "%d block(s) appended to \"%s\"."
                % (len(parsed),
                   self._active_block()["name"]))
            return True
        new_blocks = []
        for name, raw in parsed:
            images = {}
            text = import_text_images(raw, images, base_dir)
            new_blocks.append(make_note_block(
                name, text, images))
        if choice.startswith("Replace"):
            self._blocks = new_blocks
            self._namespaces = {}
        else:
            for block in new_blocks:
                block["name"] = unique_block_name(
                    self._blocks, block["name"])
                self._blocks.append(block)
        self._load_block(new_blocks[0]["id"])
        self._save()
        self.status.setText(
            "Imported %d block(s); %d block(s) in this "
            "file." % (len(new_blocks), len(self._blocks)))
        return True

    # -- exporting -------------------------------------

    def _export_note(self):
        try:
            self._sync_scene()
            self._capture_active_block()
            scope = "Current block"
            if len(self._blocks) > 1:
                scope, ok = QInputDialog.getItem(
                    self, PLUGIN_NAME, "Export:",
                    ["Current block", "All blocks"],
                    0, False)
                if not ok:
                    return False
            default = ("notes_all_blocks.md"
                       if scope == "All blocks"
                       else "notes.txt")
            path, _filter = QFileDialog.getSaveFileName(
                self, "Export note", default,
                "Text (*.txt);;Markdown (*.md);;"
                "All files (*)")
            if not path:
                return False
            if "." not in path.replace(
                    "\\", "/").rsplit("/", 1)[-1]:
                path += ".txt"
            if scope == "All blocks":
                text = export_blocks_text(self._blocks)
            else:
                text = export_text(
                    self.editor.toPlainText(),
                    self._images)
            write_note_file(path, text)
            name = path.replace("\\", "/").rsplit(
                "/", 1)[-1]
            self.status.setText(
                "Exported %s (%s) to %s."
                % (scope.lower(),
                   "%d block(s)" % len(self._blocks)
                   if scope == "All blocks"
                   else "\"%s\"" % self._active_block()["name"],
                   name))
            return True
        except Exception as exc:
            traceback.print_exc()
            QMessageBox.warning(self, PLUGIN_NAME, str(exc))
            return False


    # -- images ----------------------------------------

    def _entry_for(self, target):
        target = (target or "").strip()
        if target.startswith(("image:", "img:", "pdf:", "video:", "web:")):
            return self._images.get(target.split(":", 1)[1])
        return None

    def _raw_for(self, target):
        target = (target or "").strip()
        entry = self._entry_for(target)
        if entry:
            try:
                return base64.b64decode(entry.get("data", ""))
            except Exception:
                return None
        if target.startswith("data:") and ";base64," in target:
            try:
                return base64.b64decode(
                    target.split(";base64,", 1)[1])
            except Exception:
                return None
        if os.path.isfile(target):
            try:
                with open(target, "rb") as handle:
                    return handle.read()
            except Exception:
                return None
        return None

    def _is_pdf_target(self, target):
        target = (target or "").strip()
        if target.startswith("pdf:"):
            return True
        if is_pdf_entry(self._entry_for(target)):
            return True
        if target.startswith("data:application/pdf"):
            return True
        return _is_pdf_path(target)

    def _is_video_target(self, target):
        target = (target or "").strip()
        if target.startswith("video:"):
            return True
        if is_video_entry(self._entry_for(target)):
            return True
        if target.startswith("data:video/"):
            return True
        return _is_video_path(target)

    def _pixmap_for(self, target):
        if self._is_video_target(target):
            return None
        raw = self._raw_for(target)
        if not raw:
            return None
        if self._is_pdf_target(target):
            renderer = _PdfRenderer(raw)
            image = renderer.render_page(0, 384, 336)
            if image is None:
                return None
            try:
                return QPixmap.fromImage(image)
            except Exception:
                return None
        pixmap = QPixmap()
        try:
            if pixmap.loadFromData(raw):
                return pixmap
        except Exception:
            pass
        return None

    def _is_gif_target(self, target):
        return is_gif_entry(self._entry_for(target),
                            self._raw_for(target))

    def _is_web_target(self, target):
        return (target or "").strip().startswith("web:") \
            or is_web_entry(self._entry_for(target))

    def _movie_for(self, target, size=None):
        raw = self._raw_for(target)
        if not raw or not is_gif_entry(self._entry_for(target), raw):
            return None
        buffer = QBuffer()
        buffer.setData(QByteArray(raw))
        if not buffer.open(QIODevice.ReadOnly):
            return None
        movie = QMovie(buffer, QByteArray(b"gif"))
        if not movie.isValid():
            return None
        movie.setCacheMode(QMovie.CacheAll)
        if size is not None:
            movie.setScaledSize(size)
        self._movies.append((movie, buffer))
        return movie

    def _stop_movies(self):
        for movie, _buffer in self._movies:
            try:
                movie.stop()
            except Exception:
                pass
        self._movies = []

    def _refresh_previews(self):
        try:
            self._normalize_bare_media()
            self._stop_movies()
            while self._preview_layout.count():
                item = self._preview_layout.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.deleteLater()
            refs = image_refs(self.editor.toPlainText())
            # Embedded media whose reference line was
            # lost still previews, by stored id.
            referenced = {target.split(":", 1)[1]
                          for _alt, target in refs
                          if ":" in target}
            for media_id, entry in self._images.items():
                if media_id not in referenced:
                    prefix = ("web" if is_web_entry(entry)
                              else "video" if is_video_entry(entry)
                              else "pdf" if is_pdf_entry(entry)
                              else "img")
                    refs.append((entry.get("name", media_id),
                                 "%s:%s" % (prefix, media_id)))
            if not refs:
                placeholder = QLabel("Multimedia")
                self._preview_layout.addWidget(placeholder)
            for alt, target in refs:
                button = QPushButton()
                if self._is_web_target(target):
                    entry = self._entry_for(target) or {}
                    url = entry.get("url", "")
                    host = urllib.parse.urlparse(url).netloc
                    button.setText("Web: %s\n%s" % (
                        entry.get("name") or alt or "Web page", host))
                    icon_raw = None
                    try:
                        icon_raw = base64.b64decode(entry.get("icon", ""))
                    except Exception:
                        icon_raw = None
                    if icon_raw:
                        icon_pix = QPixmap()
                        if icon_pix.loadFromData(icon_raw):
                            button.setIcon(QIcon(icon_pix.scaled(
                                32, 32, Qt.KeepAspectRatio,
                                Qt.SmoothTransformation)))
                    button.setToolTip(url)
                    button.clicked.connect(
                        lambda _c=False, t=target, a=alt:
                        self._show_web(t, a))
                    self._install_drop_target(button)
                    self._preview_layout.addWidget(button)
                    continue
                pixmap = self._pixmap_for(target)
                if pixmap is not None and not pixmap.isNull():
                    from PySide6.QtGui import QIcon
                    thumb = pixmap.scaled(
                        192, 168, Qt.KeepAspectRatio,
                        Qt.SmoothTransformation)
                    button.setIcon(QIcon(thumb))
                    button.setIconSize(thumb.size())
                    if self._is_pdf_target(target):
                        button.setText("PDF")
                    if self._is_gif_target(target):
                        movie = self._movie_for(target, thumb.size())
                        if movie is not None:
                            def on_frame(_n, b=button, m=movie):
                                frame = m.currentPixmap()
                                if frame is not None and not frame.isNull():
                                    b.setIcon(QIcon(frame))
                                    b.setIconSize(frame.size())
                            movie.frameChanged.connect(on_frame)
                            movie.start()
                else:
                    entry = self._entry_for(target)
                    name = (entry or {}).get("name") or alt
                    if self._is_video_target(target):
                        # Play placeholder until (unless)
                        # a poster frame is grabbed.
                        button.setText(
                            "> Video: " + (name or "video"))
                        self._request_video_poster(
                            button, target)
                    elif self._is_pdf_target(target):
                        button.setText("PDF: " + name)
                    else:
                        button.setText(alt or "image")
                button.clicked.connect(
                    lambda _c=False, t=target, a=alt:
                    self._show_image(t, a))
                self._install_drop_target(button)
                self._preview_layout.addWidget(button)
            self._preview_layout.addStretch(1)
            self._preview_scroll.setVisible(True)
            self._update_install_button(refs)
        except Exception:
            traceback.print_exc()
            try:
                self._preview_scroll.setVisible(True)
            except Exception:
                pass

    def _update_install_button(self, refs=None):
        if refs is None:
            refs = image_refs(self.editor.toPlainText())
        has_pdf = any(self._is_pdf_target(target)
                      for _alt, target in refs)
        self.install_pdf_button.setVisible(
            bool(has_pdf)
            and not pdf_renderer_available())

    def _install_pdf_renderer(self):
        self.install_pdf_button.setEnabled(False)
        try:
            def progress(stage, done, total):
                if total:
                    self.status.setText(
                        "%s %d%%" % (
                            stage,
                            int(100 * done / total)))
                else:
                    self.status.setText(stage)
                try:
                    QApplication.processEvents()
                except Exception:
                    pass
            ok, message = install_pdf_renderer(progress)
            self.status.setText(message)
            if ok:
                self._refresh_previews()
            self._update_install_button()
            return ok
        finally:
            self.install_pdf_button.setEnabled(True)


    def _insert_text_into_notes(self, text):
        text = (text or "").strip()
        if not text:
            return False
        self._sync_scene()
        current = self.editor.toPlainText()
        self._loading = True
        try:
            self.editor.setPlainText(
                append_note_text(current, text))
        finally:
            self._loading = False
        self._refresh_previews()
        self._save()
        self.status.setText(
            "Text inserted into the notes. "
            "Notes saved in the scene.")
        return True

    def _show_image(self, target, alt=""):
        if self._is_web_target(target):
            return self._show_web(target, alt)
        if self._is_video_target(target):
            return self._show_video(target, alt)
        if self._is_pdf_target(target):
            return self._show_pdf(target, alt)
        pixmap = self._pixmap_for(target)
        dialog = QDialog(self)
        dialog.setWindowTitle(alt or "Image")
        layout = QVBoxLayout(dialog)
        label = QLabel(alt or "Image")
        movie = self._movie_for(target) if self._is_gif_target(target) else None
        if movie is not None:
            if pixmap is not None and not pixmap.isNull():
                movie.setScaledSize(pixmap.scaled(
                    1000, 800, Qt.KeepAspectRatio).size())
            label.setMovie(movie)
            movie.start()
            toggle = QPushButton("Pause")
            def toggle_movie(_c=False, m=movie, b=toggle):
                if m.state() == QMovie.Running:
                    m.setPaused(True); b.setText("Play")
                else:
                    m.setPaused(False); m.start(); b.setText("Pause")
            toggle.clicked.connect(toggle_movie)
            layout.addWidget(label)
            layout.addWidget(toggle)
            dialog.finished.connect(lambda _r=0, m=movie: m.stop())
        elif pixmap is not None and not pixmap.isNull():
            label.setPixmap(pixmap.scaled(
                1000, 800, Qt.KeepAspectRatio,
                Qt.SmoothTransformation))
            layout.addWidget(label)
        else:
            layout.addWidget(label)
        dialog.resize(720, 560)
        dialog.exec()
        return dialog

    # -- video -----------------------------------------

    @staticmethod
    def _write_temp_media(name, raw):
        ext = os.path.splitext(name or "")[1].lower()
        if ext not in _ATTACHMENT_EXTS:
            ext = ".mp4"
        handle = tempfile.NamedTemporaryFile(
            prefix="calculations_notes_multimedia_",
            suffix=ext, delete=False)
        try:
            handle.write(raw or b"")
        finally:
            handle.close()
        return handle.name

    def _request_video_poster(self, button, target):
        """Grab a poster frame via QtMultimedia, if any.

        Asynchronous and defensive: the play placeholder
        stays when QtMultimedia or the codec is missing.
        """
        if QMediaPlayer is None or QVideoSink is None:
            return False
        raw = self._raw_for(target)
        if not raw:
            return False
        entry = self._entry_for(target)
        name = (entry or {}).get("name") or "video.mp4"
        try:
            path = self._write_temp_media(name, raw)
            player = QMediaPlayer(self)
            sink = QVideoSink(self)
            job = {"player": player, "sink": sink,
                   "path": path, "button": button}
            self._poster_jobs.append(job)

            def cleanup():
                if job in self._poster_jobs:
                    self._poster_jobs.remove(job)
                try:
                    player.stop()
                except Exception:
                    pass
                try:
                    os.unlink(path)
                except OSError:
                    pass

            def on_frame(frame):
                try:
                    image = frame.toImage()
                    if image is None or image.isNull():
                        return
                    thumb = QPixmap.fromImage(image).scaled(
                        192, 168, Qt.KeepAspectRatio,
                        Qt.SmoothTransformation)
                    button.setIcon(QIcon(thumb))
                    button.setIconSize(thumb.size())
                    button.setText("> Video")
                except Exception:
                    pass
                cleanup()

            sink.videoFrameChanged.connect(on_frame)
            player.setVideoOutput(sink)
            player.setSource(QUrl.fromLocalFile(path))
            try:
                player.setPosition(0)
            except Exception:
                pass
            player.play()
            QTimer.singleShot(4000, cleanup)
            return True
        except Exception:
            traceback.print_exc()
            return False

    def _open_video_externally(self, name, raw):
        """Write a temp copy and open the system player."""
        path = self._write_temp_media(name, raw)
        opened = False
        try:
            opened = bool(QDesktopServices.openUrl(
                QUrl.fromLocalFile(path)))
        except Exception:
            opened = False
        if not opened:
            try:
                if sys.platform.startswith("win"):
                    os.startfile(path)  # noqa: S606
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", path])
                else:
                    subprocess.Popen(["xdg-open", path])
                opened = True
            except Exception:
                traceback.print_exc()
        self.status.setText(
            "Video opened in the system player."
            if opened else
            "The video could not be opened externally; "
            "it stays embedded in the scene.")
        return path if opened else None

    def _show_video(self, target, alt=""):
        entry = self._entry_for(target)
        title = (entry or {}).get("name") or alt or "Video"
        raw = self._raw_for(target) or b""
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        layout = QVBoxLayout(dialog)
        player = None
        audio = None
        temp_path = None
        play_button = None
        seek = None
        volume = None
        time_label = QLabel("")
        if (QMediaPlayer is not None
                and QVideoWidget is not None and raw):
            try:
                temp_path = self._write_temp_media(
                    title, raw)
                video_widget = QVideoWidget()
                try:
                    video_widget.setMinimumSize(640, 360)
                except Exception:
                    pass
                layout.addWidget(video_widget, 1)
                player = QMediaPlayer(dialog)
                if QAudioOutput is not None:
                    audio = QAudioOutput(dialog)
                    player.setAudioOutput(audio)
                player.setVideoOutput(video_widget)
                player.setSource(
                    QUrl.fromLocalFile(temp_path))

                controls = QHBoxLayout()
                play_button = QPushButton("Pause")
                controls.addWidget(play_button)
                seek = QSlider(Qt.Horizontal)
                seek.setRange(0, 0)
                controls.addWidget(seek, 1)
                controls.addWidget(time_label)
                volume_label = QLabel("Volume")
                controls.addWidget(volume_label)
                volume = QSlider(Qt.Horizontal)
                volume.setRange(0, 100)
                volume.setValue(80)
                try:
                    volume.setMaximumWidth(110)
                except Exception:
                    pass
                controls.addWidget(volume)
                layout.addLayout(controls)

                def fmt(ms):
                    seconds = max(0, int(ms or 0) // 1000)
                    return "%d:%02d" % (
                        seconds // 60, seconds % 60)

                def toggle(_checked=False):
                    try:
                        playing = (
                            player.playbackState()
                            == QMediaPlayer.PlayingState)
                    except Exception:
                        playing = (
                            play_button.text() == "Pause")
                    if playing:
                        player.pause()
                        play_button.setText("Play")
                    else:
                        player.play()
                        play_button.setText("Pause")

                def on_duration(duration):
                    seek.setRange(0, max(0, int(duration)))
                    time_label.setText(
                        "%s / %s" % (
                            fmt(player.position()),
                            fmt(duration)))

                def on_position(position):
                    if not seek.isSliderDown():
                        seek.setValue(int(position))
                    time_label.setText(
                        "%s / %s" % (
                            fmt(position),
                            fmt(player.duration())))

                def on_seek(position):
                    player.setPosition(int(position))

                def on_volume(value):
                    if audio is not None:
                        try:
                            audio.setVolume(value / 100.0)
                        except Exception:
                            pass

                play_button.clicked.connect(toggle)
                seek.sliderMoved.connect(on_seek)
                volume.valueChanged.connect(on_volume)
                on_volume(volume.value())
                try:
                    player.durationChanged.connect(
                        on_duration)
                    player.positionChanged.connect(
                        on_position)
                except Exception:
                    pass
                dialog._video_toggle = toggle
                player.play()
            except Exception:
                traceback.print_exc()
                player = None
        if player is None:
            label = QLabel(
                "Video playback is not available in this "
                "IngeTrazo build (QtMultimedia missing or "
                "codec unsupported). The video stays "
                "embedded in the scene with the notes; "
                "open it in the system player instead.")
            label.setWordWrap(True)
            layout.addWidget(label)
            self.status.setText(
                "Video playback is not available here; "
                "use Open externally. The video stays "
                "embedded in the scene.")
        open_button = QPushButton("Open externally")
        open_button.clicked.connect(
            lambda _c=False: self._open_video_externally(
                title, raw))
        layout.addWidget(open_button)
        dialog._video_player = player
        dialog._video_audio = audio
        dialog._video_play_button = play_button
        dialog._video_seek = seek
        dialog._video_volume = volume
        dialog._video_time_label = time_label
        dialog._video_open_external = open_button
        dialog._video_temp_path = temp_path

        def cleanup(_result=0):
            if player is not None:
                try:
                    player.stop()
                except Exception:
                    pass
            if temp_path:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass
        try:
            dialog.finished.connect(cleanup)
        except Exception:
            pass
        dialog._video_cleanup = cleanup
        dialog.resize(760, 560)
        dialog.exec()
        return dialog


    def _show_pdf(self, target, alt=""):
        entry = self._entry_for(target)
        title = (entry or {}).get("name") or alt or "PDF"
        raw = self._raw_for(target)
        renderer = _PdfRenderer(raw or b"")
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        layout = QVBoxLayout(dialog)

        search_row = QHBoxLayout()
        search_field = QLineEdit()
        try:
            search_field.setPlaceholderText(
                "Search word in PDF...")
        except Exception:
            pass
        find_next_button = QPushButton("Find next")
        search_status = QLabel()
        search_row.addWidget(search_field, 1)
        search_row.addWidget(find_next_button)
        search_row.addWidget(search_status)
        layout.addLayout(search_row)

        label = QLabel()
        layout.addWidget(label, 1)
        row = QHBoxLayout()
        previous = QPushButton("Previous")
        page_label = QLabel()
        following = QPushButton("Next")
        row.addWidget(previous)
        row.addWidget(page_label)
        row.addWidget(following)
        layout.addLayout(row)

        layout.addWidget(QLabel(
            "Text on this page (select one or more):"))
        text_list = QListWidget()
        try:
            text_list.setSelectionMode(
                QAbstractItemView.ExtendedSelection)
        except Exception:
            pass
        text_list.setMaximumHeight(150)
        layout.addWidget(text_list)
        text_row = QHBoxLayout()
        copy_text_button = QPushButton(
            "Copy selected text")
        insert_text_button = QPushButton(
            "Insert selected text into notes")
        text_row.addWidget(copy_text_button)
        text_row.addWidget(insert_text_button)
        layout.addLayout(text_row)

        layout.addWidget(QLabel(
            "Images on this page (click to select):"))
        image_list = QListWidget()
        try:
            image_list.setViewMode(
                QListWidget.IconMode)
            image_list.setIconSize(QSize(96, 84))
        except Exception:
            pass
        image_list.setMaximumHeight(130)
        layout.addWidget(image_list)
        insert_image_button = QPushButton(
            "Insert selected image into notes")
        layout.addWidget(insert_image_button)

        state = {
            "page": 0,
            "term": "",
            "matches": [],
            "match_index": -1,
            "images": [],
        }

        def selected_text():
            texts = []
            try:
                items = text_list.selectedItems()
            except Exception:
                items = []
            for item in items or []:
                try:
                    texts.append(item.text())
                except Exception:
                    pass
            return "\n\n".join(
                text.strip() for text in texts
                if text and text.strip())

        def refresh_page_content():
            page = state["page"]
            text_list.clear()
            for block in renderer.page_text_blocks(page):
                text_list.addItem(QListWidgetItem(block))
            state["images"] = renderer.page_images(page)
            image_list.clear()
            for info in state["images"]:
                item = QListWidgetItem(info["name"])
                pixmap = QPixmap()
                try:
                    if pixmap.loadFromData(info["raw"]) \
                            and not pixmap.isNull():
                        thumb = pixmap.scaled(
                            96, 84, Qt.KeepAspectRatio,
                            Qt.SmoothTransformation)
                        item.setIcon(QIcon(thumb))
                except Exception:
                    pass
                image_list.addItem(item)
            if state["images"]:
                try:
                    image_list.setCurrentRow(0)
                except Exception:
                    pass
            copy_text_button.setEnabled(
                renderer.searchable)
            insert_text_button.setEnabled(
                renderer.searchable)
            insert_image_button.setEnabled(
                bool(state["images"]))

        def show_page():
            page = state["page"]
            highlights = [
                match["rect"]
                for match in state["matches"]
                if match["page"] == page]
            image = renderer.render_page(
                page, 1000, 800,
                highlights=highlights)
            if image is not None:
                try:
                    label.setPixmap(QPixmap.fromImage(image))
                except Exception:
                    label.setText("PDF page could not "
                                  "be rendered.")
            else:
                label.setText(
                    "PDF rendering is not available yet. "
                    "Use Install PDF renderer in the "
                    "panel; the PDF stays embedded in "
                    "the scene with the notes.")
            page_label.setText(
                "Page %d / %d" % (page + 1,
                                  renderer.page_count)
                if renderer.page_count else "Page - / -")
            previous.setEnabled(
                renderer.available and page > 0)
            following.setEnabled(
                renderer.available
                and page < renderer.page_count - 1)
            find_next_button.setEnabled(
                renderer.searchable)
            search_field.setEnabled(renderer.searchable)
            refresh_page_content()

        def move(step):
            state["page"] = max(
                0, min(state["page"] + step,
                       max(0, renderer.page_count - 1)))
            show_page()

        def find_next(_checked=False):
            term = search_field.text().strip()
            if not term:
                search_status.setText("")
                return False
            if term != state["term"]:
                state["term"] = term
                state["matches"] = renderer.search(term)
                state["match_index"] = -1
            if not state["matches"]:
                search_status.setText("No matches.")
                show_page()
                return False
            state["match_index"] = (
                state["match_index"] + 1) \
                % len(state["matches"])
            match = state["matches"][
                state["match_index"]]
            state["page"] = match["page"]
            search_status.setText(
                "Match %d / %d" % (
                    state["match_index"] + 1,
                    len(state["matches"])))
            show_page()
            return True

        def copy_text(_checked=False):
            text = selected_text()
            if not text:
                search_status.setText(
                    "Select text first.")
                return False
            try:
                QApplication.clipboard().setText(text)
            except Exception:
                return False
            search_status.setText("Text copied.")
            return True

        def insert_text(_checked=False):
            text = selected_text()
            if not text:
                search_status.setText(
                    "Select text first.")
                return False
            if self._insert_text_into_notes(text):
                search_status.setText(
                    "Text inserted into the notes.")
                return True
            return False

        def insert_image(_checked=False):
            try:
                index = image_list.currentRow()
            except Exception:
                index = -1
            if index < 0 or index >= len(state["images"]):
                search_status.setText(
                    "Select an image first.")
                return False
            info = state["images"][index]
            self._add_image_bytes(
                info["name"], info["raw"])
            search_status.setText(
                "Image inserted into the notes.")
            return True

        previous.clicked.connect(
            lambda _checked=False: move(-1))
        following.clicked.connect(
            lambda _checked=False: move(1))
        find_next_button.clicked.connect(find_next)
        try:
            search_field.returnPressed.connect(
                lambda: find_next())
        except Exception:
            pass
        copy_text_button.clicked.connect(copy_text)
        insert_text_button.clicked.connect(insert_text)
        insert_image_button.clicked.connect(insert_image)
        try:
            image_list.itemDoubleClicked.connect(
                lambda _item=None: insert_image())
        except Exception:
            pass
        # Kept for tests and for the dialog lifetime.
        dialog._pdf_renderer = renderer
        dialog._pdf_state = state
        dialog._pdf_page_label = page_label
        dialog._pdf_previous = previous
        dialog._pdf_next = following
        dialog._pdf_show_page = show_page
        dialog._pdf_search_field = search_field
        dialog._pdf_find_next = find_next_button
        dialog._pdf_find_next_action = find_next
        dialog._pdf_search_status = search_status
        dialog._pdf_text_list = text_list
        dialog._pdf_copy_text = copy_text_button
        dialog._pdf_insert_text = insert_text_button
        dialog._pdf_image_list = image_list
        dialog._pdf_insert_image = insert_image_button
        if not renderer.available:
            self.status.setText(
                "PDF rendering is not available yet. "
                "Use Install PDF renderer in the panel; "
                "the PDF stays embedded in the scene "
                "with the notes.")
        show_page()
        dialog.resize(820, 980)
        dialog.exec()
        return dialog

    def _add_web_page(self, url, title="", fetch=True):
        url = normalize_web_url(url)
        if not url:
            self.status.setText("Enter a valid web address.")
            return None
        self._sync_scene()
        icon_raw = None
        if fetch and not title:
            title, icon_raw = fetch_web_metadata(url)
        web_id = add_web_entry(self._images, url, title, icon_raw)
        entry = self._images[web_id]
        alt = str(entry.get("name", url)).replace("[", "").replace("]", "")
        line = "![%s](web:%s)" % (alt, web_id)
        if line not in self.editor.toPlainText():
            self._loading = True
            try:
                self.editor.setPlainText(append_note_text(
                    self.editor.toPlainText(), line))
            finally:
                self._loading = False
        self._refresh_previews()
        self._save()
        self.status.setText(
            "Web page inserted. Notes saved in the scene.")
        return web_id

    def _insert_web_page(self):
        try:
            text, ok = QInputDialog.getText(
                self, "Insert web page", "Web address (URL):")
            if ok and text.strip():
                return self._add_web_page(text.strip())
        except Exception as exc:
            traceback.print_exc()
            QMessageBox.warning(self, PLUGIN_NAME, str(exc))
        return None

    def _show_web(self, target, alt=""):
        entry = self._entry_for(target) or {}
        url = entry.get("url", "")
        if not url:
            return None
        if QWebEngineView is not None:
            try:
                dialog = QDialog(self)
                dialog.setWindowTitle(entry.get("name") or alt or url)
                layout = QVBoxLayout(dialog)
                view = QWebEngineView(dialog)
                view.load(QUrl(url))
                layout.addWidget(view)
                open_button = QPushButton("Open in browser")
                open_button.clicked.connect(
                    lambda _c=False, u=url:
                    QDesktopServices.openUrl(QUrl(u)))
                layout.addWidget(open_button)
                dialog.resize(900, 650)
                dialog.exec()
                return dialog
            except Exception:
                traceback.print_exc()
        QDesktopServices.openUrl(QUrl(url))
        self.status.setText(
            "QtWebEngine is not available in this IngeTrazo "
            "build; the page was opened in the browser.")
        return None

    def _add_image_bytes(self, name, raw):
        self._sync_scene()
        prefix = _attachment_prefix(name)
        number = 1
        while "%s%d" % (prefix, number) in self._images:
            number += 1
        image_id = "%s%d" % (prefix, number)
        self._images[image_id] = make_image_entry(name, raw)
        alt = os.path.splitext(name)[0] or prefix
        scheme = {"img": "image", "pdf": "pdf",
                  "vid": "video"}[prefix]
        line = "![%s](%s:%s)" % (alt, scheme, image_id)
        text = self.editor.toPlainText()
        self._loading = True
        try:
            self.editor.setPlainText(
                append_note_text(text, line))
        finally:
            self._loading = False
        self._refresh_previews()
        self._save()
        if prefix == "pdf" \
                and not pdf_renderer_available():
            self.status.setText(
                "PDF inserted. Use Install PDF "
                "renderer to view its pages; notes "
                "saved in the scene.")
        else:
            self.status.setText(
                "%s inserted. Notes saved in the scene."
                % ("PDF" if prefix == "pdf"
                   else "Video" if prefix == "vid"
                   else "Image"))
        return image_id

    def _insert_image(self):
        try:
            self._sync_scene()
            path, _filter = QFileDialog.getOpenFileName(
                self, "Insert image / PDF / video", "",
                "Images, PDF and video (*.png *.jpg "
                "*.jpeg *.gif *.bmp *.webp *.svg *.pdf "
                "*.mp4 *.webm *.mov *.mkv *.avi);;"
                "Images (*.png *.jpg *.jpeg *.gif *.bmp "
                "*.webp *.svg);;PDF (*.pdf);;"
                "Video (*.mp4 *.webm *.mov *.mkv *.avi);;"
                "All files (*)")
            if not path:
                return False
            with open(path, "rb") as handle:
                raw = handle.read()
            self._add_image_bytes(os.path.basename(path), raw)
            return True
        except Exception as exc:
            traceback.print_exc()
            QMessageBox.warning(self, PLUGIN_NAME, str(exc))
            return False

    def _insert_image_files(self, paths):
        inserted = 0
        for path in paths:
            if _is_image_path(path) \
                    and os.path.isfile(path):
                try:
                    with open(path, "rb") as handle:
                        raw = handle.read()
                except OSError:
                    continue
                self._add_image_bytes(
                    os.path.basename(path), raw)
                inserted += 1
        return inserted

    def _insert_note_files(self, paths):
        inserted = 0
        for path in paths:
            if os.path.splitext(path)[1].lower() \
                    not in (".txt", ".md", ".py") \
                    or not os.path.isfile(path):
                continue
            try:
                imported = import_text_images(
                    read_note_file(path), self._images,
                    os.path.dirname(path))
            except OSError:
                continue
            self._loading = True
            try:
                self.editor.setPlainText(
                    append_note_text(
                        self.editor.toPlainText(),
                        imported))
            finally:
                self._loading = False
            inserted += 1
        if inserted:
            self._refresh_previews()
            self._save()
        return inserted

    # -- drag and drop ---------------------------------

    def _install_drop_target(self, widget):
        if widget is None or id(widget) in \
                self._drop_targets:
            return
        self._drop_targets.add(id(widget))
        try:
            widget.setAcceptDrops(True)
        except Exception:
            pass
        if widget is not self:
            try:
                widget.installEventFilter(self)
            except Exception:
                pass

    def _install_drop_targets(self):
        self._install_drop_target(self)
        widgets = [self.editor, self._preview_scroll,
                   self._preview_host, self.status,
                   self.run_button, self.save_button,
                   self.insert_image_button,
                   self.insert_web_button,
                   self.import_button,
                   self.export_button]
        for widget in (self.editor,
                       self._preview_scroll):
            try:
                widgets.append(widget.viewport())
            except Exception:
                pass
        try:
            widgets.extend(self.findChildren(QWidget))
        except Exception:
            pass
        for widget in widgets:
            self._install_drop_target(widget)

    @staticmethod
    def _event_mime(event):
        try:
            return event.mimeData()
        except Exception:
            return None

    def _accept_image_drag(self, event):
        """Accept a file drag, with feedback.

        Any drag carrying file URLs is accepted here,
        media or not, so it can never fall through to
        the notes editor and be inserted as URL text.
        """
        mime = self._event_mime(event)
        if not mime_has_image(mime) \
                and not mime_carries_file_url(mime) \
                and not mime_web_urls(mime):
            return False
        if self._status_before_drag is None:
            self._status_before_drag = self.status.text()
        self.status.setText(
            "Release to insert the image / PDF / video / web page.")
        try:
            event.setDropAction(Qt.CopyAction)
        except Exception:
            pass
        try:
            event.acceptProposedAction()
        except Exception:
            try:
                event.accept()
            except Exception:
                pass
        return True

    def _image_bytes_from_mime(self, mime):
        """(name, raw) for image data with no file path."""
        if mime is None:
            return None
        # Raw encoded data first: it keeps the format
        # the source offered (PNG, JPEG, SVG, ...).
        try:
            formats = [str(fmt) for fmt in mime.formats()]
        except Exception:
            formats = []
        for fmt in formats:
            ext = None
            for candidate, known in \
                    _ATTACHMENT_EXTS.items():
                if known == fmt.lower():
                    ext = candidate
                    break
            if ext is None:
                continue
            try:
                raw = bytes(mime.data(fmt))
            except Exception:
                raw = b""
            if raw:
                return "dropped" + ext, raw
        # Decoded image (browser drag, screenshot):
        # re-encode as PNG.
        image = None
        try:
            if mime.hasImage():
                image = mime.imageData()
        except Exception:
            image = None
        if image is not None:
            try:
                if hasattr(image, "toImage"):
                    image = image.toImage()
                buffer = QBuffer()
                buffer.open(QIODevice.WriteOnly)
                if image.save(buffer, "PNG"):
                    raw = bytes(buffer.data())
                    if raw:
                        return "dropped.png", raw
            except Exception:
                pass
        return None

    def _drop_images(self, event):
        """Insert what a drop event carries.

        Returns True for every file-URL drop, even an
        unreadable or unsupported one: the drop is
        consumed here and never reaches the editor,
        which would insert the URL as plain text.
        """
        mime = self._event_mime(event)
        if not mime_has_image(mime) \
                and not mime_carries_file_url(mime) \
                and not mime_web_urls(mime):
            return False
        try:
            event.setDropAction(Qt.CopyAction)
        except Exception:
            pass
        try:
            event.acceptProposedAction()
        except Exception:
            try:
                event.accept()
            except Exception:
                pass
        self._status_before_drag = None
        web_urls = mime_web_urls(mime)
        if web_urls and not mime_image_paths(mime):
            for url in web_urls:
                self._add_web_page(url)
            return True
        inserted = self._insert_image_files(
            mime_image_paths(mime))
        if not inserted:
            carried = self._image_bytes_from_mime(mime)
            if carried is not None:
                self._add_image_bytes(*carried)
                inserted = 1
        if not inserted:
            inserted = self._insert_note_files(
                mime_file_paths(mime))
        if inserted:
            self.status.setText(
                "%d file(s) inserted. Notes saved in "
                "the scene." % inserted)
        else:
            self.status.setText(
                "The dropped file could not be read "
                "as image, PDF, video or note.")
        return True

    def _cancel_image_drag(self):
        if self._status_before_drag is not None:
            self.status.setText(
                self._status_before_drag)
            self._status_before_drag = None

    def dragEnterEvent(self, event):
        if not self._accept_image_drag(event):
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        # Without accepting the move, Qt refuses the
        # drop even after a successful drag enter.
        if not self._accept_image_drag(event):
            super().dragMoveEvent(event)

    def dragLeaveEvent(self, event):
        self._cancel_image_drag()
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        if not self._drop_images(event):
            super().dropEvent(event)

    def eventFilter(self, watched, event):
        try:
            kind = event.type()
            if kind == QEvent.Type.MouseButtonDblClick \
                    and self._splitter is not None:
                # Double-click on a division retracts
                # or reopens the section above it.
                for index in range(
                        1, self._splitter.count()):
                    if watched is \
                            self._splitter.handle(index):
                        # The division above the search
                        # group toggles search/preview
                        # itself, never the buttons.
                        self._toggle_splitter_section(
                            SEARCH_SECTION_INDEX
                            if index
                            == SEARCH_SECTION_INDEX
                            else index - 1)
                        return True
                search_splitter = getattr(
                    self, "_search_splitter", None)
                if search_splitter is not None and \
                        watched is \
                        search_splitter.handle(1):
                    self._toggle_search_column()
                    return True
            if kind in (QEvent.DragEnter,
                        QEvent.DragMove):
                if self._accept_image_drag(event):
                    return True
            elif kind == QEvent.DragLeave:
                self._cancel_image_drag()
            elif kind == QEvent.Drop:
                if self._drop_images(event):
                    return True
            elif kind == QEvent.KeyPress:
                modifiers = event.modifiers()
                if (event.key() == Qt.Key_V
                        and modifiers & Qt.ControlModifier):
                    clipboard = QApplication.clipboard()
                    mime = clipboard.mimeData()
                    if mime is not None and mime_web_urls(mime) \
                            and not mime_image_paths(mime):
                        for url in mime_web_urls(mime):
                            self._add_web_page(url)
                        return True
                    if mime is not None and (
                            mime_has_image(mime)
                            or mime_carries_file_url(mime)):
                        inserted = \
                            self._insert_image_files(
                                mime_image_paths(mime))
                        if not inserted:
                            carried = \
                                self._image_bytes_from_mime(
                                    mime)
                            if carried is not None:
                                self._add_image_bytes(
                                    *carried)
                                inserted = 1
                        if not inserted:
                            inserted = \
                                self._insert_note_files(
                                    mime_file_paths(mime))
                        # Consumed either way: a file URL
                        # is never pasted as plain text.
                        return True
        except Exception:
            traceback.print_exc()
        return super().eventFilter(watched, event)

    # -- running ---------------------------------------

    def _run(self):
        try:
            self._sync_scene()
            self._normalize_bare_media()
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
        panel = CalculationsNotesMultimediaPanel(app)
        _PANEL = panel
        try:
            dock = app.add_panel(PLUGIN_NAME, panel,
                                 name="calculations_notes_multimedia")
            panel._dock = dock
        except Exception:
            panel._dock = None
        return panel
    except Exception:
        traceback.print_exc()
        _PANEL = None
        return None


class CalculationsNotesMultimediaTool(Tool):
    """Extensions menu entry: bring the panel forward."""

    name = PLUGIN_NAME
    description = (
        "Calculations, notes and multimedia. Notes and "
        "media save in the scene.")
    uses_snap = False
    allow_inferences = False

    def on_activate(self, viewport):
        global _APP, _PANEL
        if _PANEL is None and ExtensionApp is not None:
            try:
                window = viewport.window()
                app = ExtensionApp(
                    window,
                    "calculations_notes_multimedia")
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
