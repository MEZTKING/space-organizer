# Space Organizer

Find out what is filling your disk, get rid of duplicate files, and tidy messy folders.
Works on Windows, macOS and Linux. It only needs Python 3.8 or newer (free from python.org).

## Get the .exe (Windows, no Python needed afterwards)
1. Install Python once from python.org (tick "Add python.exe to PATH").
2. Double-click **`Build EXE (Windows).bat`**. After 1-3 minutes a `release` folder opens with:
   - `SpaceOrganizer.exe` - one file, just double-click it. Copy it anywhere.
   - `SpaceOrganizer-Portable\` (and `.zip`) - portable version for a USB stick. Because of the
     `portable.txt` file inside, it keeps its reports and undo logs in `SpaceOrganizer-data` next to itself
     instead of on the PC.
3. You can uninstall Python afterwards; the .exe doesn't need it.

Windows SmartScreen may say "Windows protected your PC" because the exe isn't code-signed:
click *More info* > *Run anyway*. (Alternatively, put this folder on GitHub and run the included
"Build Windows exe" action to have GitHub build it.)

## Or run it directly
- **Windows:** double-click `Start (Windows).bat`
- **Mac:** right-click `Start (Mac).command` > Open
- **Any OS:** `python space_organizer.py`

A menu appears:

1. **Scan my files** - quick scan of your user folder
2. **Scan ALL drives** - every drive on the PC (C:, D:, USB drives...). Run as Administrator on Windows to see more.
3. **Choose which drive(s) to scan** - shows every drive with used / free space; pick one (`2`),
   several (`1,3`), or all (`A`). On Windows you can also type the letter (`D`).
4. **Scan a specific folder**
5. **Organize a messy folder** - sorts files into Images / Videos / Audio / PDFs / Documents /
   Spreadsheets / Presentations / Archives / Installers / Code / ... (photos and videos go into year folders)
6. **Find & remove duplicates** (your home folder, chosen folders, or type `D` to pick drives) - extra copies go into a `Duplicate_Quarantine` folder on the same drive
7. **Fix file paths that are too long for Windows** - Windows (Explorer, copying, zipping, backups,
   OneDrive) breaks on full paths over 260 characters. This finds paths over 250 and shortens them to
   230 by trimming file names and, if needed, very long folder names - fairly, at word boundaries,
   e.g. `Project Documents for the Quarterly Business Review Meeting with All...` -> `Project Documents for the`.
   You see every rename first; code projects and app folders are never renamed.
8. **Undo** any previous organize, duplicate clean-up or rename
9. **Empty duplicate quarantine** - the only permanent action; frees the space (see Safety)

Scans open an interactive report in your browser with these tabs:
- **Overview**: a capacity bar for each drive (used / free), plus space used per file type and per area (your files / apps / system / caches / trash)
- **Free up space**: ranked suggestions (duplicates, caches, Recycle Bin, old installers,
  old archives, big files untouched for a year, node_modules, old Windows installs)
- **Folders**: an expandable tree of folders sorted by size
- **Largest files**: filter by type or name
- **Duplicates**: every set of identical files, with the copy to keep marked

## Safety - nothing moves on its own, everything can be undone
- **Nothing is moved automatically.** Every change shows a full preview first and only happens after you
  type `yes`. There is no "skip confirmation" option.
- **Everything can be undone** (menu option 8). Every move/rename is written to an undo log *before* it
  happens, so even a crash or power cut mid-way can be reversed. Undo never overwrites anything: if a new
  file now has the old name, the original comes back as `name (restored)`. Undo can be repeated safely.
- **Moves are verified.** On the same drive a move is an instant rename. Between drives, the file is copied,
  the copy is checked byte for byte, and only then is the original removed. Existing files are never overwritten.
- **Files that changed after the preview are skipped**, not moved.
- **The only permanent action is "Empty duplicate quarantine"** (menu option 9), and you have to type `DELETE`.
  Even then, each copy is only deleted after its original is re-read and confirmed identical byte for byte;
  if an original is missing or different, that copy is kept (it may be your last copy) and can still be undone.
- A copy of the undo information is also kept inside each quarantine folder (`UNDO-INFO.jsonl`):
  `undo "<quarantine folder>"` works even if the app's own logs were lost.
- Duplicates are matched on actual file content (a hash), not on name, so near-identical files are not flagged.
- Only files in your own folders are touched. System, program, app-data, hidden, other users',
  game libraries (Steam, Epic...), Python/conda environments, photo libraries and code projects are only
  *reported*, never changed. Organize refuses to run on such folders or on a whole drive.
- The same folder reached two ways (shortcut, different capitalisation) is only counted once, and
  hard links are never treated as duplicates.
- OneDrive "online-only" files are skipped, so nothing gets downloaded.
- When choosing which copy to keep, it prefers the one that isn't named "copy"/"(1)", isn't in
  Downloads or Temp, and is the oldest.

## Command line
```
python space_organizer.py scan                     # home folder
python space_organizer.py drives                   # list drives with used/free space
python space_organizer.py scan --all               # every drive
python space_organizer.py scan --pick              # choose drives from a list
python space_organizer.py scan D:\                 # just one drive
python space_organizer.py scan D:\ E:\ --no-dups   # faster, no duplicate check
python space_organizer.py organize ~/Downloads     # preview
python space_organizer.py organize ~/Downloads --apply
python space_organizer.py organize ~/Desktop --recursive --apply
python space_organizer.py dedupe ~ D:\Photos       # preview
python space_organizer.py dedupe ~ D:\Photos --apply
python space_organizer.py shorten ~ D:\                 # preview fixes for too-long paths
python space_organizer.py shorten ~ --apply
python space_organizer.py undo
python space_organizer.py empty-quarantine
```
