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
import urllib.parse

from PySide6.QtCore import (
    QBuffer, QByteArray, QEvent, QIODevice, QSize, Qt,
    QTimer, QUrl,
)
from PySide6.QtGui import (
    QColor, QDesktopServices, QFont, QIcon, QImage,
    QMovie, QPainter, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog,
    QFileDialog, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox,
    QPlainTextEdit, QPushButton, QScrollArea, QSlider,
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

        layout = QVBoxLayout(self)
        # No panel title: the plugin name already says it.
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
        layout.addWidget(self.editor, 1)

        self._preview_scroll = QScrollArea()
        self._preview_scroll.setWidgetResizable(True)
        self._preview_scroll.setMinimumHeight(220)
        self._preview_scroll.setMaximumHeight(220)
        self._preview_host = QWidget()
        self._preview_layout = QHBoxLayout(self._preview_host)
        self._preview_scroll.setWidget(self._preview_host)
        # The multimedia preview strip is always
        # visible, even before any media is inserted.
        self._preview_scroll.setVisible(True)
        layout.addWidget(self._preview_scroll)

        row = QHBoxLayout()
        self.run_button = QPushButton("Run calculations")
        self.run_button.clicked.connect(self._run)
        row.addWidget(self.run_button)
        self.save_button = QPushButton("Save notes")
        self.save_button.clicked.connect(
            lambda: self._save(report=True))
        row.addWidget(self.save_button)
        self.insert_image_button = QPushButton(
            "Insert image / PDF / video")
        self.insert_image_button.clicked.connect(
            self._insert_image)
        row.addWidget(self.insert_image_button)
        self.insert_web_button = QPushButton("Insert web page")
        self.insert_web_button.clicked.connect(self._insert_web_page)
        row.addWidget(self.insert_web_button)
        self.import_button = QPushButton("Import note")
        self.import_button.clicked.connect(
            self._import_note)
        row.addWidget(self.import_button)
        self.export_button = QPushButton("Export note")
        self.export_button.clicked.connect(
            self._export_note)
        row.addWidget(self.export_button)
        layout.addLayout(row)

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

    def _set_editor_text(self, text):
        self._loading = True
        try:
            self.editor.setPlainText(text)
        finally:
            self._loading = False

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
        """Bind the editor to a scene and show its notes."""
        self._bound_scene = scene
        self._bound_identity = self._scene_identity(scene)
        text, images = self._saved_data(scene)
        self._last_saved_text = text
        self._images = images
        self._last_saved_images = dict(images)
        self._namespace = new_namespace()
        self._set_editor_text(text or "")
        embedded = self._normalize_bare_media()
        if embedded:
            # Persist the embedded media under the
            # current name, replacing the bare line.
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
        elif text:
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
                saved, saved_images = self._saved_data(scene)
                if ((saved != self._last_saved_text
                        or saved_images
                        != self._last_saved_images)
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
                        self._last_saved_images):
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
        self._normalize_bare_media()
        text = self.editor.toPlainText()
        data[PLUGIN_DATA_KEY] = {
            "text": text, "images": dict(self._images)}
        for legacy_key in LEGACY_PLUGIN_DATA_KEYS:
            data.pop(legacy_key, None)
        if scene is self._bound_scene:
            self._last_saved_text = text
            self._last_saved_images = dict(self._images)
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
            imported = import_text_images(
                read_note_file(path), self._images,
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
            write_note_file(path, export_text(
                self.editor.toPlainText(), self._images))
            name = path.replace("\\", "/").rsplit(
                "/", 1)[-1]
            self.status.setText(
                "Exported note %s." % name)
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
