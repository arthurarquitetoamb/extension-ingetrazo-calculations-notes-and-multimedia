# Calculations, notes and multimedia

An IngeTrazo plugin: a notepad inside IngeTrazo that accepts, besides
notes, calculations in Python and multimedia -- images, PDF
documents and video embedded with the notes.

<img width="752" height="677" alt="Notes" src="https://github.com/user-attachments/assets/03917e14-1d6b-4668-9161-95ca4881f211" />

## How it works

Write notes and calculations in the panel, then click **Run
calculations**.

- A plain line is a note and is never touched.
- An assignment line defines a variable for the lines below it.
  Variables persist across runs in the panel session.
- A line starting with `=` is a Python expression. Running appends
  ` = result` to the line; running again updates that result in
  place instead of appending a second one.
- A line starting with `>>>` is a Python statement. It is executed
  and what it prints is shown below the line, replaced on the next
  run.
- The usual math functions are available without importing: `sqrt`,
  `sin`, `cos`, `tan`, `asin`, `acos`, `atan`, `atan2`, `log`, `exp`,
  `floor`, `ceil`, `hypot`, `pi`, `e`, `radians` and `degrees`,
  among others.
- An error never stops the run and never crashes the panel: the
  failing line shows the error inline, and the remaining lines still
  run.

## Examples of Python calculations

```
Roof slope check
width = 3.5
height = 2.4
=width * height
=hypot(width, height)
=sqrt(width ** 2 + height ** 2)
rise = 1.8
run = 6.0
=rise / run
=degrees(atan(rise / run))
=100 * rise / run
radius = 2.0
=pi * radius ** 2
=2 * pi * radius
>>> print("area", width * height)
>>> for step in range(1, 6): print(step * 0.18)
```

After running, the expression lines gain their results, for example
`=width * height = 8.4`, and each `>>>` line shows what it printed
below it.

## Images, PDF and video

**Insert image / PDF / video** adds a picture (`.png`, `.jpg`,
`.jpeg`, `.gif`, `.bmp`, `.webp` or `.svg`), a PDF document
(`.pdf`) or a video (`.mp4`, `.webm`, `.mov`, `.mkv` or `.avi`)
to the notes. Image, PDF and video files can also be dragged and dropped
anywhere onto the panel -- the notes field, the always visible thumbnail strip or
the panel itself -- including an image dragged from a browser, and
an image copied to the clipboard can be pasted into it with Ctrl+V.
A Markdown image line such as `![roof](photo.png)` is recognised
too, as are `![specification](specification.pdf)` and
`![walkthrough](walkthrough.mp4)`. A line holding only a bare
`file://` URL or a local path to an image, PDF or video -- for
example one left in the notes by a drop or paste, accented and
percent-encoded names included -- is recognised as well: the
file is embedded and the line is rewritten as the Markdown
reference, so the preview shows it. Dropping files onto the
panel never leaves their URLs behind as plain text.

Inserted images appear as thumbnails below the notes field; a PDF
shows a thumbnail of its first page and a video shows a poster
frame when one can be grabbed, otherwise a play placeholder with
its name. Clicking a video thumbnail opens a player with
play/pause, a seek bar and volume when the IngeTrazo build ships
QtMultimedia; when it does not, or the codec is unsupported, the
player offers **Open externally**, which writes a temporary copy
and opens the system player. The video itself stays embedded in
the scene either way. Clicking an image thumbnail
opens the image in a larger view. Clicking a PDF thumbnail opens a
viewer with **Previous** and **Next** page buttons and the page
count. In the viewer, type a word in the search field and click
**Find next** (or press Enter) to jump from match to match across
the pages, with the matches highlighted on the rendered page and a
match count. The text of the current page is listed below it:
select one or more text blocks and use **Copy selected text** or
**Insert selected text into notes**. Images found on the current
page are shown as thumbnails; click one to select it and use
**Insert selected image into notes** (or double-click it) to embed
that image in the notes like any inserted image. Search, text and
image extraction need the PDF renderer below; a scanned PDF with
no text layer has no text to select. When the IngeTrazo build provides no PDF renderer, an
**Install PDF renderer** button appears while a PDF is in the
notes. It downloads the PyMuPDF wheel matching the running Python
and platform from PyPI and unpacks it into the per-user
`calculations_notes_multimedia_vendor` folder under the roaming
application data (a renderer installed by the former
Calculations and Notes name, in `calculations_and_notes_vendor`,
is still found and reused) -- no pip, no administrator
rights and no environment variable. The renderer is cached
there across sessions,
so it is installed once; until then the PDF stays embedded in the
scene with the notes.

The image, PDF and video data is embedded in the scene together
with the notes, so saving the file saves them, reopening shows
them again, and each file tab keeps its own images, PDFs and
videos. Exporting writes them into the exported Markdown as data
URIs, and importing a Markdown file embeds its data-URI and
local-path images, PDFs and videos into the scene. **Import note**
also accepts a `.pdf` or video file directly. Note that embedding
a large video makes the saved file grow by roughly its size.

Animated GIFs play in the preview strip and in the enlarged view, with a Pause/Play button. Use **Insert web page** to add an internet page by URL: it appears as a card with its title and site icon when they can be fetched, is saved with the notes of that file tab, and opens in an embedded viewer when QtWebEngine is available in the IngeTrazo build, otherwise in the system browser. Dropping or pasting a web address creates the same card; exported notes carry it as a Markdown link, and importing that link restores the card.

## Panel layout

Search results and the zoom preview sit side by side
in two columns under the search field: occurrences in
the left column, headed by the occurrence count with
its breakdown over notes, viewport and sheet composer,
and the zoom preview in the right column. The vertical
division between the columns can be dragged to give
one column more width and the other less, and
double-clicking it retracts or reopens the occurrences
column. The horizontal divisions between the
search/preview section, the notes editor and the
multimedia strip can likewise be moved: drag a
division up or down, or double-click it to retract or
reopen the section above it. Each section and column
keeps a minimum size while dragging, the editor takes
the height freed by a retracted section, and all
division sizes are remembered between sessions.
Searching and clicking a result reopen the
search/preview section when it was retracted, so it
never stays hidden when it has something to show.

## Searching

The search field above the notes looks for a word in three
places at once: every note block of the current file (block
names and text), the viewport scene (group names, layer
names, 2D text labels and text carried by faces or
annotations, including 3D text groups), and the sheet
composer (sheet names, the written text items on the
sheet, labels, legends, callouts, title block, indices,
levels and frame title fields, searched whether or not
the composer is open). Matching ignores case and accents, so
`sao` finds `Sao` with a tilde. Results are listed with
their origin; clicking one jumps to it -- a note result
switches to its block and highlights the word in the
editor, a viewport result selects the group or 3D text
through its edges and zooms the camera onto it,
framing its bounds -- a 2D text label is selected
when possible and framed either way, a layer result selects the groups on that
layer -- and a sheet result opens that sheet in the
composer and zooms the sheet view onto the found
item, centred with room around it. A pulsing orange
marker is also drawn over the found text; it clears
on a new search, on Escape, or after a few seconds.
Clicking a viewport or sheet result also shows a zoom
preview thumbnail inside the notes panel: a cropped,
enlarged grab of the viewport around the projected
text, or of the sheet view around the found item,
with a cross and rectangle marking it. The preview
locates the text even when camera zoom or entering
its group fails; when no grab is available it falls
back to a card with the text and its coordinates. **Next** and
**Previous** walk through the results, and the status line
counts how many were found in each place.

Group and 3D text bounds are mapped from the object coordinate system (its own X/Y/Z frame, nested placements included) to world coordinates before zooming, marking and previewing, so a rotated or moved word is framed where it is drawn.

## Saving, importing and exporting

The notes are saved in the scene when the calculations run, when the
text is edited (after a short pause) and from the **Save notes**
button. Saving the file therefore saves the notes, and reopening the
file shows them again in the panel.

Notes belong to the file, not to the program. With several files
open in tabs, switching tabs swaps the panel to that file's own
notes, blank when the file has none yet, and switching back restores
the notes of the file you left. Editing in one tab never writes into
another file.

**Import note** loads a text, Markdown, Python, PDF or video file
(`.txt`, `.md`, `.py`, `.pdf`, `.mp4`, `.webm`, `.mov`, `.mkv`,
`.avi`) into the notes, appending below what is already there, or
filling the field directly when it is blank.

**Export note** writes the current notes to a text or Markdown file
(`.txt` or `.md`) chosen in the save dialog.

## Installation

Copy `calculations_notes_multimedia.py` into one of the
IngeTrazo plugin folders:

- `C:\Program Files\IngeTrazo\_internal\plugins`
- `C:\Users\User\AppData\Roaming\ingetrazo\plugins`

The panel is pinned in the plugins window from startup, and
**Calculations, Notes and Multimedia** also appears as a tool
entry. Notes and media saved by the former Calculations and
Notes name are read and carried over.


- **IngeTrazo** 0.6.6
- **PyMuPDF** -- PDF rendering, search, text and image extraction.
  PyMuPDF is distributed under the GNU AGPL v3, with a commercial
  license also available from Artifex; this plugin downloads it
  from PyPI on demand and does not bundle it.
- **Qt / PySide6** -- the user interface toolkit behind the panel.

## License

GPL-3.0-or-later.
