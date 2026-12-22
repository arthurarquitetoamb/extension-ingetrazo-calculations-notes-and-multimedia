# Calculations and Notes

An IngeTrazo plugin: a notepad inside IngeTrazo that accepts, besides
notes, calculations in Python.

<img width="424" height="284" alt="cal" src="https://github.com/user-attachments/assets/c14d9dac-5703-491d-9449-b560cf735eb9" />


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

**Import note** loads a text, Markdown or Python file (`.txt`, `.md`,
`.py`) into the notes, appending below what is already there, or
filling the field directly when it is blank.

**Export note** writes the current notes to a text or Markdown file
(`.txt` or `.md`) chosen in the save dialog.

## Installation

Copy `calculations_and_notes.py` into one of the IngeTrazo plugin
folders:

- `C:\Program Files\IngeTrazo\_internal\plugins`
- `C:\Users\User\AppData\Roaming\ingetrazo\plugins`

The panel is pinned in the plugins window from startup, and
**Calculations and Notes** also appears as a tool entry.

## License

GPL-3.0-or-later.
