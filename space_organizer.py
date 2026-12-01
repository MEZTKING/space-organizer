#!/usr/bin/env python3
"""
Space Organizer - see what is eating your disk, find duplicate files,
and tidy messy folders. Works on Windows, macOS and Linux.
Needs only Python 3.8+ (no extra packages).

  python space_organizer.py                      # friendly menu (or double-click)
  python space_organizer.py scan                 # scan your home folder -> HTML report
  python space_organizer.py scan --all           # scan every drive on the PC
  python space_organizer.py organize ~/Downloads             # preview only
  python space_organizer.py organize ~/Downloads --apply     # actually move files
  python space_organizer.py dedupe ~             # preview duplicate clean-up
  python space_organizer.py dedupe ~ --apply     # move extra copies to a quarantine folder
  python space_organizer.py undo                 # undo a previous organize/dedupe

Nothing is ever deleted. "organize" and "dedupe" only MOVE files, always show a
preview first, and record every move so it can be undone.
"""
import argparse
import datetime as dt
import hashlib
import heapq
import json
import os
import re
import shutil
import stat
import sys
import time
import webbrowser
from pathlib import Path

VERSION = "1.0"
IS_WIN = os.name == "nt"
FROZEN = bool(getattr(sys, "frozen", False))   # running as SpaceOrganizer.exe
IS_MAC = sys.platform == "darwin"
HOME = os.path.expanduser("~")
APP_BASE = os.path.dirname(os.path.abspath(sys.executable if FROZEN else __file__))
# Portable mode: a "portable.txt" next to the app keeps reports and undo logs beside it.
PORTABLE = os.path.exists(os.path.join(APP_BASE, "portable.txt"))
APP_DIR = os.path.join(APP_BASE, "SpaceOrganizer-data") if PORTABLE else os.path.join(HOME, ".space_organizer")
OWN_FILES = {"space_organizer.py", "start (windows).bat", "start (mac).command", "build exe (windows).bat",
             "readme.md", "portable.txt", "spaceorganizer.exe", "spaceorganizer"}
LOG_DIR = os.path.join(APP_DIR, "logs")
REPORT_DIR = os.path.join(APP_DIR, "reports")

REPARSE_POINT = 0x400
HIDDEN_OR_SYSTEM = 0x2 | 0x4
TAG_MOUNT_POINT = 0xA0000003      # junctions
TAG_SYMLINK = 0xA000000C
TAG_CLOUD = 0x9000001A            # OneDrive etc. (masked with 0xFFFF0FFF)

# Never crash because a file name can't be shown in this console.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="backslashreplace")
    except Exception:
        pass
# OneDrive / cloud placeholders: reading them would trigger a download.
CLOUD_ATTRS = 0x1000 | 0x40000 | 0x400000

# --------------------------------------------------------------------------
# File categories
# --------------------------------------------------------------------------
CATEGORIES = {
    "Images": "jpg jpeg jpe jfif png gif bmp tif tiff webp heic heif avif raw cr2 cr3 nef arw dng orf rw2 raf svg ico psd xcf",
    "Videos": "mp4 mkv avi mov wmv flv webm m4v mpg mpeg 3gp ts mts m2ts vob",
    "Audio": "mp3 wav flac aac ogg oga m4a wma opus aiff aif alac mid midi amr",
    "PDFs": "pdf",
    "Documents": "doc docx docm odt rtf txt md pages tex wpd wps xps oxps",
    "Spreadsheets": "xls xlsx xlsm xlsb ods csv tsv numbers",
    "Presentations": "ppt pptx pptm odp key pps ppsx",
    "Ebooks": "epub mobi azw azw3 djvu fb2 cbz cbr",
    "Archives": "zip rar 7z tar gz tgz bz2 xz zst lz lzma cab",
    "Installers": "exe msi dmg pkg deb rpm apk appimage msix msixbundle appx flatpakref",
    "Disk Images": "iso img vhd vhdx vmdk vdi qcow2 wim esd",
    "Code": "py js mjs cjs ts jsx tsx java c cc cpp h hpp cs go rs rb php html htm css scss sass less json xml yaml yml toml ini cfg sh bash zsh bat cmd ps1 sql ipynb kt swift lua r pl vue",
    "Design & 3D": "ai indd sketch fig xd blend obj fbx stl 3ds max c4d dwg dxf skp afdesign afphoto",
    "Fonts": "ttf otf woff woff2 fon",
    "Databases": "db sqlite sqlite3 mdb accdb dbf",
    "System & Libraries": "dll sys so dylib lib a o obj pyc pyd class jar drv mui cat dat bin efi",
    "Temp & Logs": "tmp temp log bak old dmp crdownload part partial download cache swp etl",
}
EXT_MAP = {e: c for c, exts in CATEGORIES.items() for e in exts.split()}
ALL_CATEGORIES = list(CATEGORIES) + ["Other"]
INSTALLER_EXTS = set(CATEGORIES["Installers"].split())
BULKY_DOWNLOAD_EXTS = set(CATEGORIES["Archives"].split()) | set(CATEGORIES["Disk Images"].split())


def category_of(name):
    i = name.rfind(".")
    if i <= 0:
        return "Other", ""
    ext = name[i + 1:].lower()
    if len(ext) > 10:
        return "Other", ""
    return EXT_MAP.get(ext, "Other"), ext


# --------------------------------------------------------------------------
# Where a folder lives (your files vs. system vs. app caches ...)
# --------------------------------------------------------------------------
AREA_USER = "Your files"
AREA_OS = "Operating system"
AREA_APPS = "Installed apps"
AREA_APPDATA = "App data & caches"
AREA_TRASH = "Recycle Bin / Trash"
AREA_OTHER = "Other"

AREA_OTHER_USERS = "Other users' files"

# Folders whose contents must never be moved by organize/dedupe (only reported).
UNSAFE_PARTS = {"node_modules", "site-packages", "dist-packages", ".git", "venv", ".venv",
                "__pycache__", "duplicate_quarantine", ".space_organizer", "spaceorganizer-data",
                "windows", "windows.old", "program files", "program files (x86)", "programdata",
                "appdata", "$recycle.bin", "system volume information", "recovery", "windowsapps",
                "anaconda3", "miniconda3", "miniforge3", "mambaforge", "conda-meta", "envs",
                "steamapps", "steamlibrary", "steam", "epic games", "gog games", "riot games",
                "xboxgames", "origin games", "ea games", "ubisoft game launcher", "battle.net"}
if IS_MAC:
    UNSAFE_PARTS |= {"library", "applications", "system"}
# Bundles that look like folders but are really one document/app.
UNSAFE_SUFFIXES = (".app", ".photoslibrary", ".bundle", ".framework", ".lrdata", ".lrlibrary",
                   ".musiclibrary", ".tvlibrary", ".fcpbundle", ".imovielibrary", ".plugin", ".pkg")
# A folder containing any of these is a project / app / environment: treat it as one unit.
PROJECT_MARKERS = {".git", ".hg", ".svn", "pyvenv.cfg", "conda-meta", "package.json", "cargo.toml",
                   "pom.xml", "build.gradle", "go.mod", "composer.json", "gemfile", "steam_api.dll",
                   "steam_api64.dll", "unins000.exe", "uninstall.exe"}


def part_is_unsafe(x):
    return x in UNSAFE_PARTS or x.endswith(UNSAFE_SUFFIXES)


def _norm_dir(path):
    p = os.path.abspath(path).replace("\\", "/").lower().rstrip("/") + "/"
    if IS_WIN and len(p) > 1 and p[1] == ":":
        p = p[2:]
    return p


_HOME_NORM = _norm_dir(HOME)
_USER_BASES = [_HOME_NORM] + [_norm_dir(x) for x in ("/media", "/mnt", "/Volumes") if not IS_WIN]


def set_user_roots(roots):
    """Folders the user explicitly asked to scan count as their own files."""
    for r in roots:
        n = _norm_dir(r)
        if n != "/" and classify_dir(r)[0] == AREA_OTHER and n not in _USER_BASES:
            _USER_BASES.append(n)


def classify_dir(path):
    """Return (area, safe_for_changes, in_downloads) for a directory."""
    p = path.replace("\\", "/").lower().rstrip("/") + "/"
    other_drive = False
    if IS_WIN and len(p) > 1 and p[1] == ":":
        other_drive = p[:2] != os.environ.get("SystemDrive", "C:").lower()
        p = p[2:]
    parts = [x for x in p.split("/") if x]
    downloads = "downloads" in parts
    hidden = any(x.startswith(".") for x in parts)
    area = AREA_OTHER
    if IS_WIN:
        if p.startswith("/$recycle.bin/"):
            area = AREA_TRASH
        elif p.startswith(("/windows/", "/windows.old/", "/$windows.~bt/", "/$windows.~ws/",
                           "/system volume information/", "/recovery/", "/$winreagent/")):
            area = AREA_OS
        elif p.startswith(("/program files/", "/program files (x86)/")):
            area = AREA_APPS
        elif p.startswith("/programdata/"):
            area = AREA_APPDATA
        elif p.startswith("/users/"):
            if not (p.startswith(_HOME_NORM) or other_drive):
                area = AREA_OTHER_USERS
            else:
                area = AREA_APPDATA if ("/appdata/" in p or hidden) else AREA_USER
        elif other_drive and not hidden:
            area = AREA_USER   # data drives like D:\ hold your own files
    elif IS_MAC:
        if p.startswith("/users/") and not p.startswith(_HOME_NORM):
            area = AREA_OTHER_USERS
        elif p.startswith("/users/"):
            if "/.trash/" in p:
                area = AREA_TRASH
            elif "/library/" in p or hidden:
                area = AREA_APPDATA
            else:
                area = AREA_USER
        elif p.startswith("/applications/"):
            area = AREA_APPS
        elif p.startswith(("/system/", "/library/", "/private/", "/usr/", "/bin/", "/sbin/", "/cores/")):
            area = AREA_OS
        elif p.startswith("/opt/"):
            area = AREA_APPS
    else:
        if p.startswith(("/home/", "/root/")) and not p.startswith(_HOME_NORM):
            area = AREA_OTHER_USERS
        elif p.startswith(("/home/", "/root/")):
            if "/.local/share/trash/" in p:
                area = AREA_TRASH
            elif hidden:
                area = AREA_APPDATA
            else:
                area = AREA_USER
        elif p.startswith(("/usr/", "/bin/", "/sbin/", "/lib/", "/lib32/", "/lib64/", "/boot/",
                           "/etc/", "/var/", "/snap/")):
            area = AREA_OS
        elif p.startswith("/opt/"):
            area = AREA_APPS
    # Anything under your home folder, or a folder you pointed us at directly
    # (e.g. a USB drive), counts as your files unless it's app data.
    if area == AREA_OTHER:
        for base in _USER_BASES:
            if p.startswith(base):
                rel = p[len(base):]
                if any(x.startswith(".") for x in rel.split("/") if x) or "/appdata/" in "/" + rel \
                        or (IS_MAC and rel.startswith("library/")):
                    area = AREA_APPDATA
                else:
                    area = AREA_USER
                break
    if area == AREA_USER:
        hidden = False
        for base in _USER_BASES:
            if p.startswith(base):
                hidden = any(x.startswith(".") for x in p[len(base):].split("/") if x)
                break
        else:
            hidden = any(x.startswith(".") for x in parts[2:])
    safe = area == AREA_USER and not hidden and not any(part_is_unsafe(x) for x in parts)
    return area, safe, downloads


# Folders that are pure junk / regenerable. Value = suggestion kind.
JUNK_DIRS = {
    "cache": "cache", "caches": "cache", ".cache": "cache", "cache2": "cache", "code cache": "cache",
    "gpucache": "cache", "shadercache": "cache", "inetcache": "cache", "d3dscache": "cache",
    "temp": "cache", "tmp": "cache", "crashdumps": "cache", "crashpad": "cache", "__pycache__": "cache",
    ".pytest_cache": "cache", "softwaredistribution": "cache", "deliveryoptimization": "cache",
    "$recycle.bin": "trash", ".trash": "trash", "trash": "trash",
    "node_modules": "dev", ".gradle": "dev", ".npm": "dev", ".m2": "dev", ".nuget": "dev",
    "deriveddata": "dev", ".cargo": "dev",
    "windows.old": "oldos", "$windows.~bt": "oldos", "$windows.~ws": "oldos",
}
# Generic names a person might also use for their own folders (e.g. D:\Photos\Temp):
# only flagged as junk outside your own files.
GENERIC_JUNK = {"cache", "caches", "temp", "tmp", "trash"}


def canon(path):
    return os.path.realpath(os.path.abspath(os.path.expanduser(path)))


def ncase(path):
    return os.path.normcase(path)


# Windows' classic limit is 260 characters for a full path. Explorer, copying, zipping,
# backups and OneDrive sync start failing around there.
WIN_MAX_PATH = 259
LONG_PATH_FLAG = 250          # report paths longer than this
LONG_PATH_TARGET = 230        # shorten to at most this, leaving room to copy into sub-folders
MIN_NAME_STEM = 20            # never shorten a file name below this (plus extension)
MIN_FOLDER_NAME = 15


def lp(path):
    """Long-path form for Windows API calls, so the app itself can handle >260-char paths."""
    if not IS_WIN or path.startswith("\\\\?\\"):
        return path
    p = os.path.abspath(path)
    if len(p) < 240:
        return p
    if p.startswith("\\\\"):
        return "\\\\?\\UNC\\" + p[2:]
    return "\\\\?\\" + p


def trim_name(name, max_len, is_dir=False):
    """Shorten a file/folder name to max_len characters, keeping the extension."""
    if len(name) <= max_len:
        return name
    stem, ext = ("", "") if is_dir else os.path.splitext(name)
    if is_dir or len(ext) > 12:
        stem, ext = name, ""
    floor = MIN_FOLDER_NAME if is_dir else MIN_NAME_STEM
    keep = max(floor, max_len - len(ext))
    cut = stem[:keep]
    sp = cut.rfind(" ")
    if sp >= max(floor, int(keep * 0.7)):      # end on a whole word when that loses little
        cut = cut[:sp]
    new = cut.rstrip(" ._-,(") or stem[:keep]
    return new + ext


def volume_root(path):
    if IS_WIN:
        drive = os.path.splitdrive(path)[0]
        return drive + "\\" if drive else os.path.abspath(os.sep)
    p = os.path.abspath(path)
    while not os.path.ismount(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return p


def default_excludes():
    if IS_WIN:
        return set()
    ex = {"/proc", "/sys", "/dev", "/run", "/snap", "/System/Volumes", "/private/var/vm/sleepimage"}
    return ex


REAL_FS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "vfat", "exfat", "ntfs", "ntfs3", "fuseblk",
           "zfs", "f2fs", "hfsplus", "apfs", "msdos", "reiserfs", "jfs", "9p", "virtiofs", "drvfs"}


def _win_drive_info(root):
    label, kind = "", ""
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        t = k32.GetDriveTypeW(root)
        kind = {2: "USB / removable", 3: "", 4: "Network drive", 5: "CD/DVD", 6: "RAM disk"}.get(t, "")
        buf = ctypes.create_unicode_buffer(261)
        if k32.GetVolumeInformationW(root, buf, 261, None, None, None, None, 0):
            label = buf.value
    except Exception:
        pass
    return label, kind


def list_drives():
    """Every drive / volume on this computer: dicts with path, label, total, used, free."""
    found = []
    if IS_WIN:
        import string
        for d in string.ascii_uppercase:
            root = f"{d}:\\"
            if os.path.exists(root):
                label, kind = _win_drive_info(root)
                found.append((root, label or kind or "Local Disk", kind))
    elif IS_MAC:
        found.append(("/", "Macintosh HD", ""))
        try:
            for e in os.scandir("/Volumes"):
                if not e.is_symlink() and e.is_dir() and os.path.ismount(e.path):
                    found.append((e.path, e.name, "External / other volume"))
        except OSError:
            pass
    else:
        seen = set()
        try:
            with open("/proc/mounts") as f:
                mounts = [l.split() for l in f]
        except OSError:
            mounts = [["/", "/", "ext4"]]
        for m in mounts:
            if len(m) < 3:
                continue
            dev, mp, fs = m[0], m[1].replace("\\040", " "), m[2]
            if fs not in REAL_FS or mp.startswith(("/proc", "/sys", "/dev", "/run", "/snap", "/boot/efi")):
                continue
            if (dev, mp) in seen:
                continue
            seen.add((dev, mp))
            name = "System drive" if mp == "/" else os.path.basename(mp) or mp
            found.append((mp, name, ""))
        if not any(f[0] == "/" for f in found):
            found.insert(0, ("/", "System drive", ""))
    drives = []
    for path, label, kind in found:
        try:
            u = shutil.disk_usage(path)
        except OSError:
            continue
        drives.append({"path": path, "label": label, "kind": kind,
                       "total": u.total, "used": u.used, "free": u.free})
    return drives


def all_roots():
    return [d["path"] for d in list_drives()] or (["C:\\"] if IS_WIN else ["/"])


def print_drives(drives):
    print(f"\n   {'#':>3}  {'Drive':<28}{'Used':>10}{'Free':>10}{'Size':>10}")
    for i, d in enumerate(drives, 1):
        pct = d["used"] / d["total"] * 100 if d["total"] else 0
        name = f"{d['path']}  {d['label']}"[:27]
        print(f"   {i:>3}  {name:<28}{human(d['used']):>10}{human(d['free']):>10}{human(d['total']):>10}  ({pct:.0f}% full)")


def pick_drives():
    drives = list_drives()
    if not drives:
        print("  No drives found.")
        return []
    print_drives(drives)
    print("\n   Enter one number (e.g. 2), several (e.g. 1,3), or A for all drives.")
    v = ask("Drives to scan", "A").strip().lower()
    if v in ("a", "all", "*"):
        return [d["path"] for d in drives]
    chosen = []
    for part in re.split(r"[,\s;]+", v):
        if part.isdigit() and 1 <= int(part) <= len(drives):
            chosen.append(drives[int(part) - 1]["path"])
        elif len(part) == 1 and part.isalpha() and IS_WIN:   # typed a drive letter
            chosen += [d["path"] for d in drives if d["path"].lower().startswith(part)]
    if not chosen:
        print("  Nothing selected.")
    return chosen


def human(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def stamp():
    return dt.datetime.now().strftime("%Y%m%d-%H%M%S")


# --------------------------------------------------------------------------
# Scanner
# --------------------------------------------------------------------------
class TopN:
    def __init__(self, n):
        self.n, self.h = n, []

    def add(self, size, item):
        if len(self.h) < self.n:
            heapq.heappush(self.h, (size, item))
        elif size > self.h[0][0]:
            heapq.heapreplace(self.h, (size, item))

    def sorted(self):
        return [it for _, it in sorted(self.h, key=lambda x: -x[0])]


class Scanner:
    def __init__(self, roots, min_dup=100 * 1024, find_dups=True, excludes=None, quiet=False):
        # Canonical paths (symlinks resolved, case-folded on Windows) so the same
        # folder reached two ways is never scanned twice.
        uniq, seen = [], set()
        for r in roots:
            c = canon(r)
            if ncase(c) not in seen:
                seen.add(ncase(c))
                uniq.append(c)
        self.roots = uniq
        set_user_roots(self.roots)
        self.min_dup = min_dup
        self.find_dups = find_dups
        self.excludes = {ncase(canon(x)) for x in (excludes or ())} | {ncase(x) for x in default_excludes()}
        # When one chosen root lives inside another (e.g. "C:\\" and "C:\\Users\\Me"),
        # scan it as its own entry and skip it inside the parent.
        for r in self.roots:
            if any(r != o and ncase(r).startswith(ncase(o).rstrip("\\/") + os.sep) for o in self.roots):
                self.excludes.add(ncase(r))
        self.visited = set()      # (dev, inode) of folders already walked
        self.long_paths = TopN(300)
        self.long_count = 0
        self.too_long_count = 0
        self.fileinfo = {}        # duplicate candidate -> (size, mtime) at scan time
        self.quiet = quiet
        self.now = time.time()
        self.total = 0
        self.files = 0
        self.errors = 0
        self.cloud_only = [0, 0]
        self.dirs = {}            # dir -> [size, count] (recursive after aggregate())
        self.cat = {c: [0, 0] for c in ALL_CATEGORIES}
        self.ext = {}             # (cat, ext) -> [size, count]
        self.area = {}
        self.largest = TopN(500)
        self.cat_largest = {c: TopN(60) for c in ALL_CATEGORIES}
        self.old_big = TopN(300)
        self.installers = []
        self.bulky_downloads = []
        self.empty_files = []
        self.junk_roots = []
        self.by_size = {}
        self.seen_inodes = set()
        self.dup_groups = []
        self._last = 0
        self._root_done = []

    def _progress(self, msg, force=False):
        if self.quiet:
            return
        t = time.time()
        if force or t - self._last > 0.5:
            self._last = t
            line = msg[:110]
            sys.stderr.write("\r" + line.ljust(112))
            sys.stderr.flush()

    def run(self):
        t0 = time.time()
        for root in self.roots:
            if not os.path.isdir(root):
                print(f"  ! Not a folder, skipped: {root}")
                continue
            self._walk(root)
            self._root_done.append(root)
        self._progress(f"Scanned {self.files:,} files, {human(self.total)}", force=True)
        if not self.quiet:
            sys.stderr.write("\n")
        self._aggregate()
        if self.find_dups:
            self._find_duplicates()
        self.duration = time.time() - t0
        return self

    def _walk(self, root):
        stack = [(root, None, False)]
        old_cutoff = self.now - 365 * 86400
        while stack:
            d, junk, locked = stack.pop()
            if d in self.dirs:
                continue
            try:
                dst = os.stat(lp(d))
                if dst.st_ino:
                    key = (dst.st_dev, dst.st_ino)
                    if key in self.visited:      # same folder via another path
                        continue
                    self.visited.add(key)
            except OSError:
                pass
            area, safe, in_dl = classify_dir(d)
            try:
                with os.scandir(lp(d)) as it:
                    entries = list(it)
            except OSError:
                self.errors += 1
                continue
            # Projects, app folders and environments are reported but never changed.
            if not locked and any(e.name.lower() in PROJECT_MARKERS for e in entries):
                locked = True
            safe = safe and not locked
            own = self.dirs.setdefault(d, [0, 0])
            for e in entries:
                    try:
                        if e.is_symlink():
                            continue
                        st = e.stat(follow_symlinks=False)
                        attrs = getattr(st, "st_file_attributes", 0)
                        if attrs & REPARSE_POINT:
                            tag = getattr(st, "st_reparse_tag", None)
                            if tag in (None, 0, TAG_SYMLINK, TAG_MOUNT_POINT):
                                continue
                            if stat.S_ISDIR(st.st_mode) and (tag & 0xFFFF0FFF) != TAG_CLOUD:
                                continue
                        if stat.S_ISDIR(st.st_mode):
                            sub = os.path.join(d, e.name)
                            if ncase(sub) in self.excludes:
                                continue
                            j = junk
                            if j is None:
                                name = e.name.lower()
                                kind = JUNK_DIRS.get(name)
                                if kind and not (name in GENERIC_JUNK and area == AREA_USER):
                                    self.junk_roots.append((sub, kind))
                                    j = kind
                            stack.append((sub, j, locked or bool(attrs & HIDDEN_OR_SYSTEM)))
                            continue
                        if not stat.S_ISREG(st.st_mode):
                            continue
                        logical = st.st_size
                        if attrs & CLOUD_ATTRS:
                            self.cloud_only[0] += logical
                            self.cloud_only[1] += 1
                            continue
                        size = logical
                        blocks = getattr(st, "st_blocks", None)
                        if blocks is not None:
                            size = min(size, blocks * 512)   # sparse files
                        if st.st_nlink > 1 and st.st_ino:
                            key = (st.st_dev, st.st_ino)
                            if key in self.seen_inodes:
                                continue
                            self.seen_inodes.add(key)
                        path = os.path.join(d, e.name)
                        if len(path) > LONG_PATH_FLAG and safe:
                            self.long_count += 1
                            if len(path) > WIN_MAX_PATH:
                                self.too_long_count += 1
                            self.long_paths.add(len(path), path)
                        cat, ext = category_of(e.name)
                        mtime = st.st_mtime
                        self.total += size
                        self.files += 1
                        own[0] += size
                        own[1] += 1
                        c = self.cat[cat]; c[0] += size; c[1] += 1
                        x = self.ext.setdefault((cat, ext), [0, 0]); x[0] += size; x[1] += 1
                        a = self.area.setdefault(area, [0, 0]); a[0] += size; a[1] += 1
                        item = (path, size, int(mtime), cat)
                        self.largest.add(size, item)
                        self.cat_largest[cat].add(size, item)
                        if safe and not attrs & HIDDEN_OR_SYSTEM:
                            if logical == 0:
                                if len(self.empty_files) < 500:
                                    self.empty_files.append((path, 0))
                            elif logical >= self.min_dup and self.find_dups:
                                self.by_size.setdefault(logical, []).append(path)
                                self.fileinfo[path] = (logical, mtime)
                            if size >= 100 * 1024 * 1024 and mtime < old_cutoff:
                                self.old_big.add(size, item)
                            if in_dl:
                                if ext in INSTALLER_EXTS:
                                    self.installers.append((path, size))
                                elif ext in BULKY_DOWNLOAD_EXTS and mtime < self.now - 30 * 86400:
                                    self.bulky_downloads.append((path, size))
                        if self.files % 2000 == 0:
                            self._progress(f"Scanning... {self.files:,} files, {human(self.total)}  {d}")
                    except OSError:
                        self.errors += 1

    def _aggregate(self):
        for d in sorted(self.dirs, key=len, reverse=True):
            parent = os.path.dirname(d)
            if parent != d and parent in self.dirs and d not in self.roots:
                p, c = self.dirs[parent], self.dirs[d]
                p[0] += c[0]
                p[1] += c[1]

    # ---- duplicates ------------------------------------------------------
    @staticmethod
    def _hash(path, size, partial):
        h = hashlib.blake2b(digest_size=20)
        with open(lp(path), "rb") as f:
            if partial and size > 256 * 1024:
                h.update(f.read(64 * 1024))
                f.seek(size // 2)
                h.update(f.read(64 * 1024))
                f.seek(-64 * 1024, os.SEEK_END)
                h.update(f.read(64 * 1024))
            else:
                while True:
                    b = f.read(1024 * 1024)
                    if not b:
                        break
                    h.update(b)
        return h.hexdigest()

    def _group(self, paths, size, partial):
        groups = {}
        for p in paths:
            try:
                groups.setdefault(self._hash(p, size, partial), []).append(p)
            except OSError:
                self.errors += 1
        return [g for g in groups.values() if len(g) > 1]

    def _find_duplicates(self):
        cands = [(s, ps) for s, ps in self.by_size.items() if len(ps) > 1]
        cands.sort(key=lambda x: -x[0])
        total = sum(len(ps) for _, ps in cands)
        done = 0
        result = []
        for size, paths in cands:
            done += len(paths)
            self._progress(f"Checking duplicates... {done:,}/{total:,} files")
            # Hard links are one file with several names: never "duplicates".
            # (os.stat, unlike scandir, gives real inode numbers on Windows.)
            uniq, inodes = [], set()
            for p in paths:
                try:
                    st = os.stat(lp(p))
                except OSError:
                    continue
                key = (st.st_dev, st.st_ino) if st.st_ino else ("path", ncase(p))
                if key not in inodes:
                    inodes.add(key)
                    uniq.append(p)
            if len(uniq) < 2:
                continue
            groups = self._group(uniq, size, partial=True)
            for g in groups:
                if size > 256 * 1024:
                    result.extend((size, gg) for gg in self._group(g, size, partial=False))
                else:
                    result.append((size, g))
        if not self.quiet and total:
            sys.stderr.write("\n")
        out = []
        for size, files in result:
            files = sorted(files, key=lambda f: keep_score(f, self.fileinfo.get(f, (0, 0))[1]))
            out.append({"size": size, "files": files, "wasted": size * (len(files) - 1)})
        out.sort(key=lambda g: -g["wasted"])
        self.dup_groups = out


COPY_RE = re.compile(r"(\(\d+\)|\bcopy\b|- copy|_copy|kopie|copie|\bduplicate\b|~\d)", re.I)


def keep_score(path, mtime=None):
    """Lower is better: which copy of a duplicate set we keep."""
    p = path.replace("\\", "/").lower()
    name = os.path.basename(p)
    penalty = 0
    if COPY_RE.search(name):
        penalty += 10
    if "/downloads/" in p:
        penalty += 3
    if "/temp/" in p or "/tmp/" in p:
        penalty += 5
    if "/desktop/" in p:
        penalty += 1
    if mtime is None:
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = 0
    return (penalty, mtime, len(path))


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------
def how_to(kind):
    if kind == "cache":
        if IS_WIN:
            return "Easiest: Settings > System > Storage > Temporary files (or run Disk Cleanup). Close apps first; they rebuild caches automatically."
        if IS_MAC:
            return "Quit the apps, then delete the contents of these folders (e.g. ~/Library/Caches). Apps rebuild them automatically."
        return "Safe to empty, e.g. rm -rf ~/.cache/*  - apps rebuild caches automatically."
    if kind == "trash":
        return "Empty the Recycle Bin / Trash." if IS_WIN else "Empty the Trash."
    if kind == "dev":
        return "Developer dependency folders (node_modules, package caches). Delete ones for projects you no longer work on; they can be re-downloaded."
    if kind == "oldos":
        return "Leftovers from a Windows upgrade. Remove via Settings > System > Storage > Temporary files > 'Previous Windows installation(s)'."
    return ""


def build_suggestions(sc):
    S = []

    def add(sid, title, items, desc, how="", review=False):
        items = sorted(items, key=lambda x: -x[1])
        savings = sum(s for _, s in items)
        if not items:
            return
        S.append({"id": sid, "title": title, "savings": savings, "count": len(items), "desc": desc,
                  "how": how, "review": review, "items": [[p, s] for p, s in items[:300]]})

    dup_items = [(p, g["size"]) for g in sc.dup_groups for p in g["files"][1:]]
    dup_set = {p for p, _ in dup_items}
    sc.installers = [i for i in sc.installers if i[0] not in dup_set]
    sc.bulky_downloads = [i for i in sc.bulky_downloads if i[0] not in dup_set]
    add("dups", "Duplicate files", dup_items,
        "Exact byte-for-byte copies (verified by content hash). One copy of each is kept; these are the extras.",
        "Run:  space_organizer.py dedupe <folders> --apply   - moves extras to a quarantine folder (undoable). Free the space later with 'Empty duplicate quarantine'.")
    for kind, title, desc in (
        ("cache", "Caches & temporary files", "Data apps store temporarily. Regenerated when needed."),
        ("trash", "Recycle Bin / Trash", "Files you already deleted but are still taking space."),
        ("oldos", "Old Windows installation", "Backup of your previous Windows version."),
        ("dev", "Developer dependency folders", "Downloaded packages that can be re-installed any time."),
    ):
        items = [(p, sc.dirs.get(p, [0])[0]) for p, k in sc.junk_roots if k == kind]
        add(kind, title, [i for i in items if i[1] >= 1024 * 1024], desc, how_to(kind))
    add("installers", "Installers in Downloads", sc.installers,
        "Setup files (.exe, .msi, .dmg, .pkg...) for apps you have most likely already installed.",
        "Delete the ones you've already installed - you can always download them again.")
    add("bulky", "Old archives & disk images in Downloads", sc.bulky_downloads,
        "ZIP/RAR/ISO files older than 30 days. Usually already extracted or used.",
        "If you've extracted them, the archive itself can go.", review=True)
    add("oldbig", "Big files untouched for over a year", [(i[0], i[1]) for i in sc.old_big.sorted()],
        "Files over 100 MB not modified in 12+ months.",
        "Move to an external drive or cloud storage, or delete if no longer needed.", review=True)
    S.sort(key=lambda s: -s["savings"])
    return S


def build_report(sc):
    total = sum(sc.dirs.get(r, [0])[0] for r in sc.roots)
    threshold = max(total * 0.0005, 1024 * 1024)
    cands = [(d, v) for d, v in sc.dirs.items() if v[0] >= threshold or d in sc.roots]
    cands.sort(key=lambda x: -x[1][0])
    cands = cands[:5000]
    index = {d: i for i, (d, _) in enumerate(cands)}
    tree = []
    for d, (size, count) in cands:
        parent = -1
        if d not in sc.roots:
            p = os.path.dirname(d)
            while p and p not in index:
                np_ = os.path.dirname(p)
                if np_ == p:
                    break
                p = np_
            parent = index.get(p, -1)
        tree.append([d, size, count, parent])

    exts = {}
    for (c, e), v in sc.ext.items():
        exts.setdefault(c, []).append([e or "(none)", v[0], v[1]])
    cats = []
    for c in ALL_CATEGORIES:
        s, n = sc.cat[c]
        if n:
            cats.append({"name": c, "size": s, "count": n,
                         "exts": sorted(exts.get(c, []), key=lambda x: -x[1])[:25]})
    cats.sort(key=lambda x: -x["size"])

    seen, files = set(), []
    for it in sc.largest.sorted() + [i for t in sc.cat_largest.values() for i in t.sorted()]:
        if it[0] not in seen:
            seen.add(it[0])
            files.append(list(it))
    files.sort(key=lambda x: -x[1])

    empty_dirs = []
    for d, (s, n) in sc.dirs.items():
        if n == 0 and d not in sc.roots:
            parent = os.path.dirname(d)
            if sc.dirs.get(parent, [0, 1])[1] > 0 and classify_dir(d)[1]:
                empty_dirs.append(d)
    empty_dirs.sort()

    suggestions = build_suggestions(sc)
    return {
        "meta": {
            "version": VERSION, "roots": sc.roots, "scanned": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
            "duration": round(sc.duration, 1), "total": total, "files": sc.files, "dirs": len(sc.dirs),
            "errors": sc.errors, "cloud_only": sc.cloud_only, "os": sys.platform,
            "min_dup": sc.min_dup, "dups_checked": sc.find_dups,
            "script": sys.executable if FROZEN else os.path.abspath(__file__),
            "frozen": FROZEN,
            "drives": drive_capacity(sc),
        },
        "areas": sorted([[a, v[0], v[1]] for a, v in sc.area.items()], key=lambda x: -x[1]),
        "cats": cats,
        "files": files,
        "tree": tree,
        "dups": [g for g in sc.dup_groups[:1500]],
        "long": {"count": sc.long_count, "over": sc.too_long_count, "flag": LONG_PATH_FLAG,
                 "items": [[p, len(p)] for p in sc.long_paths.sorted()]},
        "dup_total": [len(sc.dup_groups), sum(g["wasted"] for g in sc.dup_groups)],
        "suggestions": suggestions,
        "empty": {"files": [p for p, _ in sc.empty_files[:300]], "dirs": empty_dirs[:300],
                  "nfiles": len(sc.empty_files), "ndirs": len(empty_dirs)},
    }


def drive_capacity(sc):
    """Capacity of each scanned drive, plus how much of it the scan covered."""
    known = {d["path"]: d for d in list_drives()}
    out = []
    for r in sc.roots:
        if not (os.path.ismount(r) or r in known):
            continue
        d = known.get(r)
        if d is None:
            try:
                u = shutil.disk_usage(r)
            except OSError:
                continue
            d = {"path": r, "label": "", "kind": "", "total": u.total, "used": u.used, "free": u.free}
        out.append(dict(d, scanned=sc.dirs.get(r, [0])[0]))
    return out


def write_report(data, out=None):
    os.makedirs(REPORT_DIR, exist_ok=True)
    out = out or os.path.join(REPORT_DIR, f"space-report-{stamp()}.html")
    payload = json.dumps(data, separators=(",", ":")).replace("<", "\\u003c")
    html = REPORT_HTML.replace("/*__DATA__*/", payload)
    with open(out, "w", encoding="utf-8") as f:
        f.write(html)
    return out


# --------------------------------------------------------------------------
# Moving files (organize / dedupe) with undo log
# --------------------------------------------------------------------------
def unique_target(folder, name, planned):
    base, ext = os.path.splitext(name)
    cand, i = os.path.join(folder, name), 1
    while os.path.lexists(lp(cand)) or os.path.normcase(cand) in planned:
        cand = os.path.join(folder, f"{base} ({i}){ext}")
        i += 1
    planned.add(os.path.normcase(cand))
    return cand


def _open_new_log(kind):
    os.makedirs(LOG_DIR, exist_ok=True)
    base = os.path.join(LOG_DIR, f"{kind}-{stamp()}")
    for i in range(1000):
        path = base + (f"-{i}" if i else "") + ".jsonl"
        try:
            return path, open(path, "x", encoding="utf-8")
        except FileExistsError:
            continue
    raise OSError("could not create a new undo log")


def file_hash(path):
    h = hashlib.blake2b(digest_size=20)
    with open(lp(path), "rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


def same_volume(a_dir, b_dir):
    try:
        return os.stat(lp(a_dir)).st_dev == os.stat(lp(b_dir)).st_dev
    except OSError:
        return False


def safe_move(src, dst):
    """Move src to dst without ever losing data.
    Same drive: an atomic rename. Different drive: copy, verify the copy byte-for-byte,
    and only then remove the original."""
    if os.path.lexists(lp(dst)):
        raise OSError(f"destination already exists: {dst}")
    if same_volume(os.path.dirname(src), os.path.dirname(dst)):
        os.rename(lp(src), lp(dst))
        return
    if os.path.isdir(lp(src)):
        raise OSError("refusing to move a folder between drives")
    shutil.copy2(lp(src), lp(dst))
    try:
        ok = os.path.getsize(lp(src)) == os.path.getsize(lp(dst)) and file_hash(src) == file_hash(dst)
    except OSError:
        ok = False
    if not ok:
        try:
            os.remove(lp(dst))
        except OSError:
            pass
        raise OSError("the copy could not be verified, original left in place")
    os.remove(lp(src))


def unchanged(src, size, mtime):
    """Precaution: skip files that changed after the preview was shown."""
    try:
        st = os.stat(lp(src))
    except OSError as ex:
        return str(ex)
    if st.st_size != size or (mtime is not None and st.st_mtime != mtime):
        return "changed since the preview"
    return None


def verify_duplicate(src, keep, size, mtime):
    """Re-check right before moving that src is still an extra copy of keep."""
    try:
        if not os.path.isfile(lp(keep)):
            return "the copy we keep is gone"
        if os.path.samefile(lp(keep), lp(src)):
            return "same file"
        s1, s2 = os.stat(lp(src)), os.stat(lp(keep))
    except OSError as ex:
        return str(ex)
    if s1.st_size != size or s1.st_mtime != mtime or s2.st_size != size:
        return "changed since the scan"
    return None


def apply_moves(moves, kind, checks=None, extra=None):
    """Carry out moves with an undo log.
    moves: [(src, dst)]; checks: {src: fn() -> reason-to-skip or None};
    extra: {src: dict of info to keep in the log (e.g. which copy was kept)}."""
    log_path, log = _open_new_log(kind)
    done = failed = 0
    with log:
        log.write(json.dumps({"kind": kind, "time": dt.datetime.now().isoformat()}) + "\n")
        for i, (src, dst) in enumerate(moves, 1):
            try:
                if os.path.lexists(lp(dst)) or not os.path.lexists(lp(src)):
                    failed += 1
                    continue
                if checks and src in checks:
                    why = checks[src]()
                    if why:
                        failed += 1
                        print(f"\n  - Skipped {src}: {why}")
                        continue
                created, d = [], os.path.dirname(dst)
                while d and not os.path.isdir(lp(d)):
                    created.append(d)
                    parent = os.path.dirname(d)
                    if parent == d:
                        break
                    d = parent
                # Write the record BEFORE moving, so a crash can never leave an unlogged move.
                rec = {"src": src, "dst": dst, "mkdirs": created}
                rec.update((extra or {}).get(src, {}))
                log.write(json.dumps(rec) + "\n")
                log.flush()
                os.fsync(log.fileno())
                os.makedirs(lp(os.path.dirname(dst)), exist_ok=True)
                safe_move(src, dst)
                done += 1
            except OSError as ex:
                failed += 1
                print(f"\n  ! Could not move {src}: {ex}")
            if i % 50 == 0:
                sys.stderr.write(f"\r  Moved {done:,}/{len(moves):,}")
    sys.stderr.write(f"\r  Moved {done:,}/{len(moves):,}\n")
    if failed:
        print(f"  {failed} file(s) skipped for safety (missing, changed, locked or name already taken).")
    print(f"  Undo log: {log_path}")
    print("  Everything above can be reversed with Undo.")
    return log_path


def _attrs(path):
    try:
        return getattr(os.lstat(path), "st_file_attributes", 0)
    except OSError:
        return 0


def check_organize_source(source):
    if not os.path.isdir(source):
        raise Refused(f"Folder not found: {source}")
    area, safe, _ = classify_dir(source)
    if not safe or ncase(volume_root(source)) == ncase(source):
        raise Refused(f"For safety, Space Organizer only organizes your own folders (like Downloads, "
                      f"Desktop or a data folder), not system, program, app or whole-drive folders.\n"
                      f"  This folder was classed as: {area}")
    try:
        names = {n.lower() for n in os.listdir(source)}
    except OSError as ex:
        raise Refused(str(ex))
    if names & PROJECT_MARKERS:
        raise Refused("This folder looks like a program, game or code project. Moving its files "
                      "would break it, so it was not organized.")


def plan_organize(source, dest=None, recursive=False):
    source = canon(source)
    dest = canon(dest or source)
    check_organize_source(source)
    if dest != source and not classify_dir(dest)[1]:
        raise Refused(f"The destination must be one of your own folders: {dest}")
    own_exe = ncase(os.path.abspath(sys.executable)) if FROZEN else None
    cross_volume = ncase(volume_root(source)) != ncase(volume_root(dest))
    cat_dirs = {os.path.normcase(os.path.join(dest, c)) for c in ALL_CATEGORIES}
    skip_names = {"desktop.ini", ".ds_store", "thumbs.db", "icon\r"}
    partial = {"crdownload", "part", "partial", "download", "opdownload"}
    paths = []
    if recursive:
        for d, dirnames, filenames in os.walk(source):
            if d != source and ({n.lower() for n in dirnames + filenames} & PROJECT_MARKERS):
                dirnames[:] = []     # a project/app folder: leave it whole
                continue
            dirnames[:] = [x for x in dirnames if not x.startswith(".") and not part_is_unsafe(x.lower())
                           and ncase(os.path.join(d, x)) not in cat_dirs
                           and not os.path.islink(os.path.join(d, x))
                           and not _attrs(os.path.join(d, x)) & (REPARSE_POINT | HIDDEN_OR_SYSTEM)]
            paths.extend(os.path.join(d, f) for f in filenames)
    else:
        with os.scandir(source) as it:
            paths = [e.path for e in it if e.is_file(follow_symlinks=False)]
    planned, moves = set(), []
    for path in sorted(paths):
        name = os.path.basename(path)
        if name.startswith(".") or name.lower() in skip_names or os.path.islink(path):
            continue
        if ncase(os.path.dirname(path)) == ncase(APP_BASE) and name.lower() in OWN_FILES:
            continue      # don't tidy away this program itself
        if own_exe and ncase(path) == own_exe:
            continue
        cat, ext = category_of(name)
        if ext in partial:
            continue
        try:
            st = os.lstat(path)
        except OSError:
            continue
        attrs = getattr(st, "st_file_attributes", 0)
        if attrs & (HIDDEN_OR_SYSTEM | REPARSE_POINT) and not (attrs & CLOUD_ATTRS and not cross_volume):
            continue
        if attrs & CLOUD_ATTRS and cross_volume:
            continue      # would force a download of an online-only file
        folder = os.path.join(dest, cat)
        if cat in ("Images", "Videos"):
            try:
                folder = os.path.join(folder, str(dt.datetime.fromtimestamp(st.st_mtime).year))
            except (OSError, ValueError, OverflowError):
                pass
        if os.path.normcase(os.path.dirname(path)) == os.path.normcase(folder):
            continue
        if len(os.path.join(folder, name)) > LONG_PATH_TARGET:
            name = trim_name(name, max(LONG_PATH_TARGET - len(folder) - 1, 1))
        moves.append((path, unique_target(folder, name, planned), st.st_size, cat))
    return moves


class Refused(Exception):
    pass


def find_long_paths(roots, limit):
    """Walk your own folders and return (root, relative parts) of files with too-long paths."""
    found = []
    for root in roots:
        root = canon(root)
        if not os.path.isdir(lp(root)):
            print(f"  ! Not a folder, skipped: {root}")
            continue
        area, safe, _ = classify_dir(root)
        if not safe and ncase(root) != ncase(volume_root(root)):
            print(f"  ! Skipped (not one of your own folders: {area}): {root}")
            continue
        stack = [root]
        while stack:
            d = stack.pop()
            try:
                with os.scandir(lp(d)) as it:
                    entries = list(it)
            except OSError:
                continue
            if d != root and any(e.name.lower() in PROJECT_MARKERS for e in entries):
                continue          # renaming inside a project/app would break it
            for e in entries:
                try:
                    if e.is_symlink():
                        continue
                    st = e.stat(follow_symlinks=False)
                    attrs = getattr(st, "st_file_attributes", 0)
                    if attrs & (HIDDEN_OR_SYSTEM | REPARSE_POINT) or e.name.startswith("."):
                        continue
                    full = os.path.join(d, e.name)
                    if stat.S_ISDIR(st.st_mode):
                        if classify_dir(full)[1]:
                            stack.append(full)
                    elif stat.S_ISREG(st.st_mode) and len(full) > limit:
                        rel = os.path.relpath(full, root)
                        found.append((root, rel.split(os.sep)))
                except (OSError, ValueError):
                    continue
    return found


def plan_shorten(roots, limit=LONG_PATH_FLAG, target=LONG_PATH_TARGET):
    """Plan renames so every long path fits in `target` characters.
    Returns (moves, examples, unfixable). Folder renames come first, shallowest first."""
    long_files = find_long_paths(roots, limit)
    new_dir = {}              # original folder path -> new name
    dir_root = {}             # original folder path -> scan root it lives under
    taken = set()             # (original parent, new name lower) already planned

    def cur(root, parts):
        out, orig = root, root
        for x in parts:
            orig = os.path.join(orig, x)
            out = os.path.join(out, new_dir.get(orig, x))
        return out

    def free_name(orig_parent, name, wanted_len, is_dir):
        base = trim_name(name, wanted_len, is_dir)
        cand, i = base, 2
        while (os.path.lexists(lp(os.path.join(orig_parent, cand))) and cand.lower() != name.lower()) \
                or (ncase(orig_parent), cand.lower()) in taken:
            stem, ext = (cand, "") if is_dir else os.path.splitext(base)
            cand = f"{(base if is_dir else stem)[:max(len(base) - len(ext) - 4, 1)]}~{i}{ext}"
            i += 1
        taken.add((ncase(orig_parent), cand.lower()))
        return cand

    unfixable, file_new = [], []
    for root, parts in long_files:
        dirs, fname = parts[:-1], parts[-1]
        stem_len = min(len(fname), MIN_NAME_STEM + len(os.path.splitext(fname)[1]))
        # 1) If the folder path alone is too long for even a short file name, shorten folders.
        for _ in range(200):
            need = len(cur(root, dirs)) + 1 + stem_len - target
            if need <= 0:
                break
            # Share the cut fairly: trim the longest folder name(s) down toward the next longest.
            cands = []
            for i in range(len(dirs)):
                orig = os.path.join(root, *dirs[:i + 1])
                nm = new_dir.get(orig, dirs[i])
                if len(nm) > MIN_FOLDER_NAME:
                    cands.append((len(nm), i, orig))
            if not cands:
                break
            cands.sort(reverse=True)
            ln = cands[0][0]
            top = [c for c in cands if c[0] == ln]
            nxt = next((c[0] for c in cands if c[0] < ln), MIN_FOLDER_NAME)
            new_len = max(MIN_FOLDER_NAME, nxt, ln - -(-need // len(top)))
            if new_len >= ln:
                new_len = ln - 1
            for _, i, orig in top:
                prev = new_dir.get(orig)
                if prev:
                    taken.discard((ncase(os.path.dirname(orig)), prev.lower()))
                new_dir[orig] = free_name(os.path.dirname(orig), dirs[i], new_len, True)
                dir_root[orig] = (root, dirs[:i])
        # 2) Then shorten the file name itself if still needed.
        folder_now = cur(root, dirs)
        full_now = os.path.join(folder_now, fname)
        if len(full_now) > target:
            room = target - len(folder_now) - 1
            orig_dir = os.path.join(root, *dirs)
            nn = free_name(orig_dir, fname, room, False)
            full_now = os.path.join(folder_now, nn)
            file_new.append((root, dirs, fname, nn))
        if len(full_now) > target:
            unfixable.append(os.path.join(root, *parts))

    moves, examples = [], []
    for orig in sorted(new_dir, key=lambda x: x.count(os.sep)):   # parents before children
        root, parent_parts = dir_root[orig]
        parent_now = cur(root, parent_parts)
        src = os.path.join(parent_now, os.path.basename(orig))
        dst = os.path.join(parent_now, new_dir[orig])
        if src != dst:
            moves.append((src, dst))
            examples.append(("folder", os.path.basename(orig), new_dir[orig]))
    for root, dirs, fname, nn in file_new:
        folder_now = cur(root, dirs)
        moves.append((os.path.join(folder_now, fname), os.path.join(folder_now, nn)))
        examples.append(("file", fname, nn))
    return moves, examples, unfixable, len(long_files)


def cmd_shorten(args):
    roots = args.paths or [HOME]
    print(f"\n  Looking for paths longer than {args.limit} characters in: {', '.join(roots)}\n")
    moves, examples, unfixable, n = plan_shorten(roots, args.limit, args.target)
    if not n:
        print("  No paths are too long. Nothing to do.")
        return
    nf = sum(1 for e in examples if e[0] == "folder")
    print(f"  {n:,} file(s) have paths that are too long.")
    print(f"  Plan: rename {nf:,} folder(s) and {len(examples) - nf:,} file(s) so every path is "
          f"at most {args.target} characters.\n")
    print("  (Shortcuts or programs that point to these exact paths may need updating afterwards.)\n")
    for kind, old, new in examples[:15]:
        print(f"    {kind:<6} {old}\n           -> {new}")
    if len(examples) > 15:
        print(f"    ... and {len(examples) - 15:,} more")
    if unfixable:
        print(f"\n  {len(unfixable)} path(s) can't be shortened enough automatically (the folder they're in is "
              f"already very deep). Move them to a shallower folder by hand, e.g.:\n    {unfixable[0]}")
    if not moves:
        return
    if not getattr(args, "interactive", False) and not args.apply:
        print("\n  This was a PREVIEW. Nothing was renamed. Add --apply to do it.")
        return
    if not confirm_yes(f"\n  Rename these {len(moves):,} items? (You can Undo this later.)"):
        print("  Nothing was renamed.")
        return
    apply_moves(moves, "shorten")
    print("  Done. Use Undo to restore the original names if anything needs them.")


def quarantine_path(qdir, path):
    drive, rest = os.path.splitdrive(os.path.abspath(path))
    rel = (drive.replace(":", "").replace("\\", "_").strip("_") + os.sep + rest.lstrip("\\/")).lstrip("\\/")
    return os.path.join(qdir, rel)


def quarantine_for(path, run_stamp, override=None):
    """Quarantine on the SAME drive as the file, so moving is instant and never fills C:."""
    if override:
        return quarantine_path(os.path.abspath(os.path.expanduser(override)), path)
    vol = volume_root(path)
    if ncase(vol) == ncase(volume_root(HOME)):
        base, vol = os.path.join(HOME, "Duplicate_Quarantine", run_stamp), volume_root(HOME)
    else:
        base = os.path.join(vol, "Duplicate_Quarantine", run_stamp)
    dst = os.path.join(base, os.path.relpath(path, vol))
    if len(dst) > LONG_PATH_TARGET:
        # Too deep to mirror: keep it flat, with a tag so same-named files don't clash.
        tag = hashlib.blake2b(path.encode("utf-8", "surrogatepass"), digest_size=4).hexdigest()
        name = trim_name(os.path.basename(path), 80)
        dst = os.path.join(base, "_long_paths", f"{tag}-{name}")
    return dst


def read_log(log_path, with_purged=False):
    entries, purged = [], set()
    with open(log_path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue          # e.g. a half-written last line after a crash
            if isinstance(e, dict) and "purged" in e:
                purged.add(e["purged"])
            elif isinstance(e, dict) and "src" in e and "dst" in e:
                entries.append(e)
    return (entries, purged) if with_purged else entries


def log_kind(log_path):
    return os.path.basename(log_path).split("-")[0]


def undo(log_path):
    moves, purged = read_log(log_path, with_purged=True)
    back = skipped = gone = renamed = 0
    created = set()
    for e in reversed(moves):
        src, dst = e["src"], e["dst"]
        created.update(e.get("mkdirs") or [])
        if dst in purged:
            gone += 1
            continue
        if not os.path.lexists(lp(dst)):
            if not os.path.lexists(lp(src)):
                skipped += 1
                print(f"  - Can't find it any more (deleted or moved by hand?): {dst}")
            continue          # already back in its original place
        target = src
        if os.path.lexists(lp(src)):
            # Something new now sits at the original spot: restore next to it, never over it.
            base, ext = os.path.splitext(os.path.basename(src))
            if os.path.isdir(lp(dst)):
                base, ext = os.path.basename(src), ""
            target = unique_target(os.path.dirname(src), f"{base} (restored){ext}", set())
            renamed += 1
        try:
            os.makedirs(lp(os.path.dirname(target)), exist_ok=True)
            safe_move(dst, target)
            back += 1
        except OSError as ex:
            skipped += 1
            print(f"  ! {dst}: {ex}")
    # Remove only folders that the move itself created, and only if now empty.
    _cleanup_created(created, remove_info=skipped == 0)
    print(f"  Restored {back:,} item(s).")
    if renamed:
        print(f"  {renamed} were restored as '... (restored)' because a new file already had their name.")
    if gone:
        print(f"  {gone} had been permanently deleted with 'Empty quarantine' and can't come back.")
    if skipped:
        print(f"  {skipped} could not be restored - fix those (e.g. close the program using them) "
              f"and run Undo again; it's safe to repeat.")
    else:
        os.replace(log_path, log_path + ".undone")


def _cleanup_created(created, remove_info):
    """Remove folders this program created (only when empty) - plus, once nothing is
    left to restore, the UNDO-INFO copy kept inside a quarantine folder."""
    for d in sorted(created, key=len, reverse=True):
        if remove_info:
            info = os.path.join(d, "UNDO-INFO.jsonl")
            if os.path.isfile(lp(info)):
                try:
                    os.remove(lp(info))
                except OSError:
                    pass
        try:
            os.rmdir(lp(d))
        except OSError:
            pass


def purge_quarantine(log_path):
    """PERMANENTLY delete quarantined duplicates - only after proving, byte for byte,
    that the copy we kept still exists. Anything that can't be proven is kept."""
    moves, purged = read_log(log_path, with_purged=True)
    todo = [e for e in moves if e["dst"] not in purged and os.path.isfile(lp(e["dst"]))]
    deleted = kept = 0
    freed = 0
    with open(log_path, "a", encoding="utf-8") as log:
        for i, e in enumerate(todo, 1):
            q, keep = e["dst"], e.get("keep")
            why = None
            try:
                if not keep or not os.path.isfile(lp(keep)):
                    why = "the original it duplicated is missing"
                elif os.path.getsize(lp(keep)) != os.path.getsize(lp(q)):
                    why = "the original has changed"
                elif file_hash(keep) != file_hash(q):
                    why = "the original's content has changed"
            except OSError as ex:
                why = str(ex)
            if why:
                kept += 1
                print(f"\n  - Kept {q}: {why}")
                continue
            size = os.path.getsize(lp(q))
            log.write(json.dumps({"purged": q}) + "\n")
            log.flush()
            os.fsync(log.fileno())
            try:
                os.remove(lp(q))
                deleted += 1
                freed += size
            except OSError as ex:
                kept += 1
                print(f"\n  ! {q}: {ex}")
            if i % 50 == 0:
                sys.stderr.write(f"\r  Checked {i:,}/{len(todo):,}")
    created = set()
    for e in moves:
        created.update(e.get("mkdirs") or [])
    _cleanup_created(created, remove_info=kept == 0)
    if kept == 0:
        os.replace(log_path, log_path + ".emptied")   # nothing left to undo
    print(f"\n  Permanently deleted {deleted:,} duplicate copies, freeing {human(freed)}.")
    if kept:
        print(f"  {kept} were KEPT in quarantine because their original couldn't be verified - "
              f"you can still Undo those.")


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------
def print_summary(sc, data):
    print(f"\n  Scanned {sc.files:,} files ({human(data['meta']['total'])}) in {sc.duration:.0f}s")
    if sc.errors:
        print(f"  {sc.errors:,} items could not be read (no permission) - that's normal.")
    print("\n  Biggest categories:")
    for c in data["cats"][:8]:
        print(f"    {c['name']:<22}{human(c['size']):>10}   {c['count']:>9,} files")
    if sc.long_count:
        print(f"\n  ! {sc.long_count:,} file path(s) are too long for Windows - use 'shorten' (menu option 7) to fix.")
    if data["suggestions"]:
        print("\n  Ways to free space:")
        for s in data["suggestions"]:
            tag = " (review)" if s["review"] else ""
            print(f"    {human(s['savings']):>10}  {s['title']}{tag}")


def cmd_scan(args):
    if getattr(args, "pick", False):
        roots = pick_drives()
        if not roots:
            return
    else:
        roots = all_roots() if args.all else (args.paths or [HOME])
    print(f"\n  Scanning: {', '.join(roots)}")
    print("  (This can take a while for a whole PC. Press Ctrl+C to stop.)\n")
    sc = Scanner(roots, min_dup=int(args.min_dup_kb * 1024), find_dups=not args.no_dups,
                 excludes=[os.path.abspath(x) for x in (args.exclude or [])]).run()
    data = build_report(sc)
    out = write_report(data, args.out)
    print_summary(sc, data)
    print(f"\n  Full interactive report: {out}")
    if not args.no_open:
        try:
            webbrowser.open(Path(os.path.abspath(out)).as_uri())
        except Exception:
            pass
    return out


def confirm(prompt):
    try:
        return input(prompt).strip().lower() in ("y", "yes")
    except EOFError:
        return False


def confirm_yes(question):
    """Moves only ever happen after the person types 'yes' - never automatically."""
    try:
        return input(f"{question}\n  Type yes to continue, anything else to cancel: ").strip().lower() == "yes"
    except EOFError:
        return False


def show_rel(path, base):
    try:
        return os.path.relpath(path, base)
    except ValueError:
        return path


def cmd_organize(args):
    try:
        moves = plan_organize(args.source, args.dest, args.recursive)
    except Refused as ex:
        print(f"\n  Not organized: {ex}")
        return
    src_base = canon(args.source)
    dst_base = canon(args.dest or args.source)
    if not moves:
        print("  Nothing to organize - this folder already looks tidy.")
        return
    by_cat = {}
    for _, _, size, cat in moves:
        v = by_cat.setdefault(cat, [0, 0]); v[0] += 1; v[1] += size
    print(f"\n  Plan: move {len(moves):,} files into category folders\n")
    for cat, (n, s) in sorted(by_cat.items(), key=lambda x: -x[1][0]):
        print(f"    {cat:<22}{n:>7,} files  {human(s):>10}")
    print("\n  Examples:")
    for src, dst, _, _ in moves[:12]:
        print(f"    {show_rel(src, src_base)}  ->  {show_rel(dst, dst_base)}")
    if len(moves) > 12:
        print(f"    ... and {len(moves) - 12:,} more")
    dst_existing = dst_base
    while not os.path.isdir(lp(dst_existing)) and os.path.dirname(dst_existing) != dst_existing:
        dst_existing = os.path.dirname(dst_existing)
    if not same_volume(src_base, dst_existing):
        need = sum(m[2] for m in moves)
        try:
            free = shutil.disk_usage(dst_existing).free
        except OSError:
            free = 0
        if need * 1.05 + 100 * 1024 * 1024 > free:
            print(f"\n  Not enough free space on the destination drive ({human(free)} free, {human(need)} needed).")
            return
        print("\n  (Different drive: each file is copied, verified, and only then removed from the old place.)")
    if not getattr(args, "interactive", False) and not args.apply:
        print("\n  This was a PREVIEW. Nothing was moved. Add --apply to do it.")
        return
    if not confirm_yes(f"\n  Move these {len(moves):,} files? (You can Undo this later.)"):
        print("  Nothing was moved.")
        return
    checks = {}
    for src, _, _, _ in moves:
        try:
            st = os.stat(lp(src))
            checks[src] = (lambda s=src, z=st.st_size, m=st.st_mtime: unchanged(s, z, m))
        except OSError:
            pass
    apply_moves([(s, d) for s, d, _, _ in moves], "organize", checks=checks)


def cmd_dedupe(args):
    roots = args.paths or [HOME]
    print(f"\n  Looking for duplicates in: {', '.join(roots)}\n")
    sc = Scanner(roots, min_dup=int(args.min_size_kb * 1024), find_dups=True).run()
    groups = sc.dup_groups
    if not groups:
        print("  No duplicate files found.")
        return
    run = stamp()
    moves, checks, extra = [], {}, {}
    for g in groups:
        keep = g["files"][0]
        for p in g["files"][1:]:
            moves.append((p, quarantine_for(p, run, args.quarantine)))
            size, mtime = sc.fileinfo.get(p, (g["size"], None))
            checks[p] = (lambda p=p, k=keep, z=size, m=mtime: verify_duplicate(p, k, z, m))
            extra[p] = {"keep": keep}
    qdirs = sorted({d[:d.find("Duplicate_Quarantine") + len("Duplicate_Quarantine")] + os.sep + run
                    if "Duplicate_Quarantine" in d else os.path.abspath(args.quarantine)
                    for _, d in moves})
    wasted = sum(g["wasted"] for g in groups)
    print(f"  Found {len(groups):,} sets of duplicates - {len(moves):,} extra copies wasting {human(wasted)}\n")
    for g in groups[:8]:
        print(f"    {human(g['size'])} x {len(g['files'])}")
        print(f"      KEEP  {g['files'][0]}")
        for p in g["files"][1:4]:
            print(f"      move  {p}")
    where = "\n    ".join(qdirs)
    if not getattr(args, "interactive", False) and not args.apply:
        print("\n  This was a PREVIEW. Nothing was moved. Add --apply to move the extra copies to:")
        print(f"    {where}")
        return
    print(f"\n  The extra copies will be MOVED (not deleted) to:\n    {where}")
    if not confirm_yes(f"  Move {len(moves):,} extra copies to quarantine? (You can Undo this later.)"):
        print("  Nothing was moved.")
        return
    log_path = apply_moves(moves, "dedupe", checks=checks, extra=extra)
    for q in qdirs:   # keep a copy of the undo info inside each quarantine folder too
        if os.path.isdir(lp(q)):
            try:
                shutil.copy2(log_path, os.path.join(q, "UNDO-INFO.jsonl"))
            except OSError:
                pass
    print(f"\n  Extra copies are in:\n    {where}")
    print("  Nothing has been deleted. Check everything still works, then either:")
    print("   - Undo, to put them all back, or")
    print("   - 'Empty duplicate quarantine', to free the space permanently (originals are re-verified first).")


def _log_order(path):
    # kind-YYYYmmdd-HHMMSS[-n].jsonl  ->  sort by time, then by run number
    parts = os.path.basename(path).split(".")[0].split("-")
    n = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
    return ("-".join(parts[1:3]), n)


def recent_logs(kind=None):
    """Logs that can still be undone, newest first."""
    if not os.path.isdir(LOG_DIR):
        return []
    logs = [os.path.join(LOG_DIR, f) for f in os.listdir(LOG_DIR) if f.endswith(".jsonl")
            and (kind is None or f.startswith(kind + "-"))]
    return sorted(logs, key=_log_order, reverse=True)


def describe_log(path):
    moves = read_log(path)
    kinds = {"organize": "Organize", "dedupe": "Duplicate clean-up", "shorten": "Shorten long paths"}
    p = _log_order(path)[0]
    when = f"{p[:4]}-{p[4:6]}-{p[6:8]} {p[9:11]}:{p[11:13]}" if len(p) >= 13 else p
    return f"{kinds.get(log_kind(path), log_kind(path))} on {when}  ({len(moves):,} items)"


def choose_log(logs, question):
    for i, l in enumerate(logs[:15], 1):
        print(f"   {i}) {describe_log(l)}")
    try:
        choice = input(f"  {question} [1]: ").strip() or "1"
        return logs[int(choice) - 1]
    except (ValueError, IndexError, EOFError):
        print("  Cancelled.")
        return None


def cmd_undo(args):
    log = args.log
    if log and os.path.isdir(log):           # a quarantine folder holds its own copy of the log
        log = os.path.join(log, "UNDO-INFO.jsonl")
    if not log:
        logs = recent_logs()
        if not logs:
            print("  Nothing to undo.")
            return
        print("\n  Changes that can be undone (newest first):")
        log = choose_log(logs, "Which one to undo?")
        if not log:
            return
    if not os.path.isfile(log):
        print(f"  Undo log not found: {log}")
        return
    newer = [l for l in recent_logs() if _log_order(l) > _log_order(log)] if ncase(os.path.dirname(
        os.path.abspath(log))) == ncase(LOG_DIR) else []
    print(f"\n  Undo: {describe_log(log)}")
    if newer:
        print(f"  Note: {len(newer)} newer change(s) were made after this one. Undoing the newest first is "
              f"cleaner, but this is still safe: nothing is ever overwritten.")
    if not confirm_yes("  Put these files back where they were?"):
        print("  Nothing was changed.")
        return
    undo(log)


def cmd_purge(args):
    """Empty a duplicate quarantine - the ONLY permanent action in this program."""
    log = args.log
    if not log:
        logs = [l for l in recent_logs("dedupe") if any(os.path.isfile(lp(e["dst"])) for e in read_log(l))]
        if not logs:
            print("  There are no duplicate quarantines to empty.")
            return
        print("\n  Duplicate quarantines:")
        log = choose_log(logs, "Which one to empty?")
        if not log:
            return
    moves, purged = read_log(log, with_purged=True)
    waiting = [e for e in moves if e["dst"] not in purged and os.path.isfile(lp(e["dst"]))]
    total = sum(os.path.getsize(lp(e["dst"])) for e in waiting)
    print(f"""
  This PERMANENTLY deletes {len(waiting):,} quarantined duplicate copies ({human(total)}).
  This is the only action in Space Organizer that cannot be undone.

  Precaution: before deleting each copy, its original is re-read and compared byte for byte.
  If an original is missing or different, that copy is kept (and can still be restored).
""")
    try:
        answer = input("  Type DELETE (in capitals) to continue: ").strip()
    except EOFError:
        answer = ""
    if answer != "DELETE":
        print("  Nothing was deleted.")
        return
    purge_quarantine(log)


def ask(prompt, default=""):
    try:
        v = input(f"  {prompt}" + (f" [{default}]" if default else "") + ": ").strip()
    except EOFError:
        v = ""
    return os.path.expanduser(v.strip('"').strip("'")) if v else default


def menu():
    try:
        _menu()
    except KeyboardInterrupt:
        print("\n  Stopped.")
    except Exception as ex:      # keep the window open so the message can be read
        print(f"\n  Something went wrong: {ex!r}")
    try:
        input("\n  Press Enter to exit...")
    except (EOFError, KeyboardInterrupt):
        pass


def _menu():
    mode = "  [portable mode]" if PORTABLE else ""
    print(f"""
  ==============================================
   Space Organizer {VERSION}{mode}
  ==============================================
   1) Scan my files (home folder)       -> report
   2) Scan ALL drives (whole PC)        -> report
   3) Choose which drive(s) to scan     -> report
   4) Scan a specific folder            -> report
   5) Organize a messy folder (e.g. Downloads)
   6) Find & remove duplicate files (safe quarantine)
   7) Fix file paths that are too long for Windows
   8) Undo a previous change (organize / duplicates / rename)
   9) Empty duplicate quarantine (PERMANENT - frees the space)
   q) Quit
""")
    c = ask("Choose", "1").lower()
    ns = argparse.Namespace
    if c in ("1", "2", "3", "4"):
        paths = None
        if c == "2":
            print_drives(list_drives())
        if c == "3":
            paths = pick_drives()
            if not paths:
                return
        if c == "4":
            paths = [ask("Folder to scan", HOME)]
        cmd_scan(ns(all=c == "2", pick=False, paths=paths, min_dup_kb=100, no_dups=False, exclude=None,
                    out=None, no_open=False))
    elif c == "5":
        default = os.path.join(HOME, "Downloads")
        src = ask("Folder to organize", default)
        rec = ask("Also sort files inside sub-folders? (y/n)", "n").lower().startswith("y")
        cmd_organize(ns(source=src, dest=None, recursive=rec, apply=False, interactive=True))
    elif c == "6":
        print("\n   Where should I look? Press Enter for your home folder, type D to pick drives,")
        print("   or type folder(s) separated by ;")
        src = ask("Folders", HOME)
        paths = pick_drives() if src.strip().lower() in ("d", "drives") else \
            [os.path.expanduser(p.strip().strip('"').strip("'")) for p in src.split(";") if p.strip()]
        if not paths:
            return
        cmd_dedupe(ns(paths=paths, min_size_kb=100, quarantine=None, apply=False, interactive=True))
    elif c == "7":
        print("\n   Where should I look? Press Enter for your home folder, type D to pick drives,")
        print("   or type folder(s) separated by ;")
        src = ask("Folders", HOME)
        paths = pick_drives() if src.strip().lower() in ("d", "drives") else \
            [os.path.expanduser(p.strip().strip('"').strip("'")) for p in src.split(";") if p.strip()]
        if not paths:
            return
        cmd_shorten(ns(paths=paths, limit=LONG_PATH_FLAG, target=LONG_PATH_TARGET, apply=False,
                       interactive=True))
    elif c == "8":
        cmd_undo(ns(log=None))
    elif c == "9":
        cmd_purge(ns(log=None))


def main(argv=None):
    p = argparse.ArgumentParser(description="See what's using your disk, find duplicates, tidy folders.")
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("scan", help="scan and create an HTML report")
    s.add_argument("paths", nargs="*", help="folders/drives to scan (default: your home folder)")
    s.add_argument("--all", action="store_true", help="scan every drive on this PC")
    s.add_argument("--pick", action="store_true", help="choose drives from a list")
    s.add_argument("--exclude", action="append", help="folder to skip (repeatable)")
    s.add_argument("--min-dup-kb", type=float, default=100, help="ignore files smaller than this for duplicates")
    s.add_argument("--no-dups", action="store_true", help="skip duplicate detection (faster)")
    s.add_argument("--out", help="report file path")
    s.add_argument("--no-open", action="store_true", help="don't open the report in a browser")
    o = sub.add_parser("organize", help="sort a folder's files into category folders")
    o.add_argument("source")
    o.add_argument("--dest", help="where to create category folders (default: inside source)")
    o.add_argument("--recursive", action="store_true", help="also sort files inside sub-folders")
    o.add_argument("--apply", action="store_true", help="actually move files (default is preview)")
    d = sub.add_parser("dedupe", help="move duplicate copies to a quarantine folder")
    d.add_argument("paths", nargs="*")
    d.add_argument("--min-size-kb", type=float, default=100)
    d.add_argument("--quarantine", help="quarantine folder (default: ~/Duplicate_Quarantine/<date>)")
    d.add_argument("--apply", action="store_true")
    sh = sub.add_parser("shorten", help="rename files/folders whose full path is too long for Windows")
    sh.add_argument("paths", nargs="*")
    sh.add_argument("--limit", type=int, default=LONG_PATH_FLAG, help="fix paths longer than this")
    sh.add_argument("--target", type=int, default=LONG_PATH_TARGET, help="shorten paths to at most this")
    sh.add_argument("--apply", action="store_true")
    sub.add_parser("drives", help="list all drives with their size and free space")
    u = sub.add_parser("undo", help="undo a previous organize/dedupe")
    u.add_argument("log", nargs="?", help="log file or quarantine folder (default: choose from recent)")
    pg = sub.add_parser("empty-quarantine", help="PERMANENTLY delete quarantined duplicates (after re-verifying)")
    pg.add_argument("log", nargs="?", help="undo log of the duplicate clean-up (default: choose)")
    args = p.parse_args(argv)
    try:
        if args.cmd is None:
            menu()
        else:
            {"scan": cmd_scan, "organize": cmd_organize, "dedupe": cmd_dedupe, "undo": cmd_undo, "shorten": cmd_shorten,
             "empty-quarantine": cmd_purge,
             "drives": lambda a: print_drives(list_drives())}[args.cmd](args)
    except KeyboardInterrupt:
        print("\n  Stopped.")
        sys.exit(130)
    except Refused as ex:
        print(f"\n  {ex}")
        sys.exit(2)


# --------------------------------------------------------------------------
# HTML report template
# --------------------------------------------------------------------------
REPORT_HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Disk Space Report</title>
<style>
:root{--bg:#f6f6f3;--panel:#fff;--text:#1c1c1e;--muted:#6a6a70;--line:#e3e3de;--accent:#2a64d6;--soft:#e4ecfb;--good:#1d7f47;--warn:#a85d14;--warnsoft:#fbefe1}
@media (prefers-color-scheme:dark){:root{--bg:#131315;--panel:#1c1c1f;--text:#ececef;--muted:#9c9ca4;--line:#2d2d32;--accent:#7da6f6;--soft:#21304b;--good:#5fcb8d;--warn:#e7a462;--warnsoft:#3a2a18}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
.wrap{max-width:1100px;margin:auto;padding:0 16px}
header{padding:24px 0 8px}
h1{font-size:22px;margin:0 0 4px}
h2{font-size:16px;margin:0 0 12px}
.muted{color:var(--muted)}.small{font-size:12.5px}
nav{position:sticky;top:0;z-index:5;background:var(--bg);border-bottom:1px solid var(--line)}
nav .wrap{display:flex;gap:4px;overflow-x:auto;padding-top:8px;padding-bottom:8px}
nav button{border:0;background:none;color:var(--muted);font:inherit;padding:6px 12px;border-radius:8px;cursor:pointer;white-space:nowrap}
nav button.on{background:var(--soft);color:var(--accent);font-weight:600}
section{display:none;padding:16px 0 48px}section.on{display:block}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px}
.card,.panel{background:var(--panel);border:1px solid var(--line);border-radius:12px}
.card{padding:14px 16px}.card .v{font-size:22px;font-weight:650;font-variant-numeric:tabular-nums}
.card .l{font-size:12.5px;color:var(--muted)}.card.hi .v{color:var(--good)}
.panel{padding:16px;margin-top:16px}
.drv{padding:8px 0}.drv+.drv{border-top:1px solid var(--line)}
.drv .dh{display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}.drv .dh .num{margin-left:auto}
.bar.big{height:12px;margin:6px 0 4px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:16px}
@media (max-width:760px){.grid2{grid-template-columns:1fr}}
.bars .r{display:grid;grid-template-columns:minmax(0,150px) minmax(0,1fr) 76px;gap:10px;align-items:center;padding:4px 0}
.bars .nm{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.bar{height:9px;background:var(--soft);border-radius:5px;overflow:hidden}.bar i{display:block;height:100%;background:var(--accent);border-radius:5px}
.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
table{width:100%;border-collapse:collapse}
th,td{padding:7px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{font-size:12px;color:var(--muted);font-weight:600}
.path{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12.5px;word-break:break-all}
.tag{display:inline-block;font-size:11.5px;padding:1px 7px;border-radius:10px;background:var(--soft);color:var(--accent);white-space:nowrap}
.tag.keep{background:#d9f2e3;color:#13603a}.tag.warn{background:var(--warnsoft);color:var(--warn)}
@media (prefers-color-scheme:dark){.tag.keep{background:#173826;color:#7fdca5}}
.sug{border:1px solid var(--line);border-radius:12px;background:var(--panel);margin-top:12px;overflow:hidden}
.sug>summary{list-style:none;cursor:pointer;padding:14px 16px;display:grid;grid-template-columns:minmax(0,1fr) auto;gap:12px;align-items:center}
.sug>summary::-webkit-details-marker{display:none}
.sug .save{font-size:18px;font-weight:650;color:var(--good);font-variant-numeric:tabular-nums}
.sug .body{padding:0 16px 14px}
.how{background:var(--soft);border-radius:8px;padding:8px 12px;margin:4px 0 10px;font-size:13px}
.tools{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px}
input,select{font:inherit;padding:6px 10px;border:1px solid var(--line);border-radius:8px;background:var(--panel);color:var(--text);min-width:0}
input{flex:1 1 220px}
button.cp{border:1px solid var(--line);background:none;color:var(--muted);border-radius:6px;font-size:11.5px;padding:1px 6px;cursor:pointer}
.tree details{margin-left:14px}.tree>details{margin-left:0}
.tree summary{cursor:pointer;list-style:none;display:grid;grid-template-columns:14px minmax(0,1fr) minmax(60px,180px) 76px 86px;gap:8px;align-items:center;padding:4px 4px;border-radius:6px}
.tree summary:hover{background:var(--soft)}
.tree summary::-webkit-details-marker{display:none}
.tree .car{color:var(--muted);font-size:10px}.tree details[open]>summary .car{transform:rotate(90deg)}
.tree .nm{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
@media (max-width:640px){.tree summary{grid-template-columns:14px minmax(0,1fr) 70px}.tree .bar,.tree .fc{display:none}.bars .r{grid-template-columns:minmax(0,110px) minmax(0,1fr) 70px}}
.grp{border-top:1px solid var(--line);padding:10px 0}.grp:first-child{border-top:0}
.grp .files div{display:flex;gap:8px;align-items:baseline;margin-top:3px}
code{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12.5px;background:var(--soft);padding:1px 5px;border-radius:4px;word-break:break-all}
</style></head><body>
<header class="wrap"><h1>Disk Space Report</h1><div class="muted small" id="sub"></div></header>
<nav><div class="wrap" id="tabs"></div></nav>
<main class="wrap">
<section id="t-overview"></section>
<section id="t-save"></section>
<section id="t-folders"></section>
<section id="t-files"></section>
<section id="t-dups"></section>
<section id="t-types"></section>
<section id="t-help"></section>
</main>
<script id="data" type="application/json">/*__DATA__*/</script>
<script>
const D=JSON.parse(document.getElementById('data').textContent);
const M=D.meta;
const $=s=>document.querySelector(s);
function fmt(b){const u=['B','KB','MB','GB','TB'];let i=0;while(b>=1024&&i<4){b/=1024;i++}return i?b.toFixed(b<10?1:0)+' '+u[i]:b+' B'}
function esc(s){return String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
function day(t){return new Date(t*1000).toISOString().slice(0,10)}
function cp(p){return `<button class="cp" data-p="${esc(p)}">copy</button>`}
document.addEventListener('click',e=>{const b=e.target.closest('button.cp');if(!b)return;
  const t=b.dataset.p;(navigator.clipboard?navigator.clipboard.writeText(t):Promise.reject()).then(()=>{b.textContent='copied'},()=>{prompt('Copy path:',t)})});
function bars(rows,max){return '<div class="bars">'+rows.map(r=>`<div class="r"><div class="nm" title="${esc(r[0])}">${esc(r[0])}</div><div class="bar"><i style="width:${max?Math.max(.5,r[1]/max*100):0}%"></i></div><div class="num">${fmt(r[1])}</div></div>`).join('')+'</div>'}
const totalSave=D.suggestions.filter(s=>!s.review).reduce((a,s)=>a+s.savings,0);
const reviewSave=D.suggestions.filter(s=>s.review).reduce((a,s)=>a+s.savings,0);
$('#sub').innerHTML=`Scanned ${M.roots.map(esc).join(', ')} &middot; ${M.scanned} &middot; ${M.duration}s`+(M.errors?` &middot; ${M.errors.toLocaleString()} items unreadable (permissions)`:'');

const TABS=[['overview','Overview'],['save','Free up space'],['folders','Folders'],['files','Largest files'],['dups','Duplicates'],['types','File types'],['help','How to act']];
$('#tabs').innerHTML=TABS.map(t=>`<button data-t="${t[0]}">${t[1]}</button>`).join('');
function show(t){document.querySelectorAll('nav button').forEach(b=>b.classList.toggle('on',b.dataset.t===t));
  document.querySelectorAll('section').forEach(s=>s.classList.toggle('on',s.id==='t-'+t));
  try{localStorage.setItem('so-tab',t)}catch(e){}}
$('#tabs').addEventListener('click',e=>{const b=e.target.closest('button');if(b)show(b.dataset.t)});

// Overview
(function(){
  const cats=D.cats, areas=D.areas;
  let h=`<div class="cards">
   <div class="card"><div class="v">${fmt(M.total)}</div><div class="l">Total size scanned</div></div>
   <div class="card"><div class="v">${M.files.toLocaleString()}</div><div class="l">Files in ${M.dirs.toLocaleString()} folders</div></div>
   <div class="card hi"><div class="v">${fmt(totalSave)}</div><div class="l">Can be freed easily</div></div>
   <div class="card"><div class="v">${fmt(reviewSave)}</div><div class="l">More worth reviewing</div></div>
   <div class="card"><div class="v">${fmt(D.dup_total[1])}</div><div class="l">Wasted by ${D.dup_total[0].toLocaleString()} duplicate sets</div></div>
  </div>`;
  if(M.drives&&M.drives.length){
    h+=`<div class="panel"><h2>Drives</h2>`+M.drives.map(d=>{const pu=d.total?d.used/d.total*100:0;
      return `<div class="drv"><div class="dh"><b>${esc(d.path)}</b> <span class="muted">${esc(d.label||'')}</span><span class="num muted small">${fmt(d.free)} free of ${fmt(d.total)}</span></div>
      <div class="bar big"><i style="width:${pu}%;${pu>90?'background:var(--warn)':''}"></i></div>
      <div class="muted small">${pu.toFixed(0)}% full &middot; ${fmt(d.used)} used &middot; ${fmt(d.scanned)} of it was readable by this scan${d.used-d.scanned>d.used*0.1?' (the rest is system-protected; run as Administrator to see more)':''}</div></div>`}).join('')+`</div>`;
  }
  if(D.long&&D.long.count)h+=`<p class="small"><span class="tag warn">heads-up</span> ${D.long.count.toLocaleString()} file path(s) are too long for Windows - see <a href="#" onclick="show('save');return false">Free up space</a> to fix them.</p>`;
  if(M.cloud_only[1])h+=`<p class="muted small">${M.cloud_only[1].toLocaleString()} cloud-only files (${fmt(M.cloud_only[0])}) were skipped - they aren't stored on this PC.</p>`;
  h+=`<div class="grid2"><div class="panel"><h2>What kind of files</h2>${bars(cats.map(c=>[c.name,c.size]),cats[0]?cats[0].size:0)}</div>
  <div class="panel"><h2>Where the space is</h2>${bars(areas.map(a=>[a[0],a[1]]),areas[0]?areas[0][1]:0)}
  <p class="muted small">"Your files" are your documents, photos, downloads etc. "App data & caches" are settings and temporary data apps keep.</p></div></div>`;
  const top=D.suggestions.slice(0,4);
  if(top.length)h+=`<div class="panel"><h2>Quick wins</h2>${bars(top.map(s=>[s.title,s.savings]),top[0].savings)}<p class="small"><a href="#" onclick="show('save');return false">See details &rarr;</a></p></div>`;
  $('#t-overview').innerHTML=h;
})();

// Suggestions
(function(){
  let h='<h2>Ways to free up space</h2><p class="muted small">Sorted by how much space each one frees. Nothing has been changed on your PC.</p>';
  if(!D.suggestions.length)h+='<div class="panel">No obvious waste found. Nice and tidy!</div>';
  D.suggestions.forEach(s=>{
    h+=`<details class="sug"><summary><div><b>${esc(s.title)}</b> ${s.review?'<span class="tag warn">review first</span>':'<span class="tag">safe</span>'}<div class="muted small">${esc(s.desc)} &middot; ${s.count.toLocaleString()} item(s)</div></div><div class="save">${fmt(s.savings)}</div></summary>
    <div class="body">${s.how?`<div class="how">${esc(s.how)}</div>`:''}<table><tbody>${s.items.map(i=>`<tr><td class="path">${esc(i[0])} ${cp(i[0])}</td><td class="num">${fmt(i[1])}</td></tr>`).join('')}</tbody></table>${s.count>s.items.length?`<p class="muted small">+ ${(s.count-s.items.length).toLocaleString()} more</p>`:''}</div></details>`;
  });
  const L=D.long;
  if(L&&L.count){h+=`<details class="sug"><summary><div><b>File paths too long for Windows</b> <span class="tag warn">fix</span><div class="muted small">${L.count.toLocaleString()} file(s) have a full path over ${L.flag} characters${L.over?` (${L.over.toLocaleString()} already over Windows' 260 limit)`:''}. These can fail to open, copy, back up, zip or sync to OneDrive.</div></div><div class="save" style="color:var(--warn)">${L.count.toLocaleString()}</div></summary>
    <div class="body"><div class="how">Fix: run Space Organizer and choose "Fix file paths that are too long". It shows the new shorter names first, and Undo puts them back. Or: <code>${esc(M.frozen?'':'python ')}"${esc(M.script)}" shorten ${M.roots.map(r=>'"'+esc(r.replace(/\\$/,'\\\\'))+'"').join(' ')} --apply</code></div><table><tbody>${L.items.map(i=>`<tr><td class="path">${esc(i[0])} ${cp(i[0])}</td><td class="num">${i[1]} chars</td></tr>`).join('')}</tbody></table>${L.count>L.items.length?`<p class="muted small">+ ${(L.count-L.items.length).toLocaleString()} more</p>`:''}</div></details>`}
  const E=D.empty;
  if(E.nfiles||E.ndirs){h+=`<details class="sug"><summary><div><b>Empty files & folders</b> <span class="tag">clutter</span><div class="muted small">${E.nfiles.toLocaleString()} empty files, ${E.ndirs.toLocaleString()} empty folders. They use no space but add clutter.</div></div><div class="save">0 B</div></summary><div class="body"><table><tbody>${E.dirs.concat(E.files).map(p=>`<tr><td class="path">${esc(p)} ${cp(p)}</td></tr>`).join('')}</tbody></table></div></details>`}
  $('#t-save').innerHTML=h;
})();

// Folder tree
(function(){
  const T=D.tree,kids={};T.forEach((d,i)=>{(kids[d[3]]=kids[d[3]]||[]).push(i)});
  function name(p){const m=p.replace(/[\\/]+$/,'');const k=Math.max(m.lastIndexOf('/'),m.lastIndexOf('\\'));return k<0?p:(m.slice(k+1)||p)}
  function node(i,isRoot){const d=T[i],par=d[3]>=0?T[d[3]][1]:d[1],has=!!kids[i];
    const pct=par?d[1]/par*100:0;
    return `<details data-i="${i}"${isRoot?' open':''}><summary title="${esc(d[0])}"><span class="car">${has?'&#9654;':''}</span><span class="nm">${esc(isRoot?d[0]:name(d[0]))}</span><span class="bar"><i style="width:${Math.max(.5,pct)}%"></i></span><span class="num">${fmt(d[1])}</span><span class="num muted small fc">${d[2].toLocaleString()} files</span></summary>${isRoot?children(i):''}</details>`}
  function children(i){return (kids[i]||[]).map(k=>node(k,false)).join('')}
  $('#t-folders').innerHTML=`<h2>Folders by size</h2><p class="muted small">Click a folder to open it. Bars show the share of the parent folder. Only folders over ${fmt(Math.max(M.total*0.0005,1048576))} are listed.</p><div class="panel tree">${(kids[-1]||[]).map(i=>node(i,true)).join('')}</div>`;
  $('#t-folders').addEventListener('toggle',e=>{const el=e.target;if(el.open&&!el.dataset.f){el.dataset.f=1;const i=+el.dataset.i;if(!el.querySelector('details'))el.insertAdjacentHTML('beforeend',children(i))}},true);
})();

// Largest files
(function(){
  const cats=[...new Set(D.files.map(f=>f[3]))].sort();
  $('#t-files').innerHTML=`<h2>Largest files</h2><div class="tools"><select id="fc"><option value="">All types</option>${cats.map(c=>`<option>${esc(c)}</option>`).join('')}</select><input id="fq" placeholder="Filter by name or folder..."></div><div class="panel" style="padding:4px 8px"><table><thead><tr><th>File</th><th>Type</th><th class="num">Modified</th><th class="num">Size</th></tr></thead><tbody id="fb"></tbody></table></div>`;
  function draw(){const c=$('#fc').value,q=$('#fq').value.toLowerCase();
    const rows=D.files.filter(f=>(!c||f[3]===c)&&(!q||f[0].toLowerCase().includes(q))).slice(0,300);
    $('#fb').innerHTML=rows.map(f=>`<tr><td class="path">${esc(f[0])} ${cp(f[0])}</td><td><span class="tag">${esc(f[3])}</span></td><td class="num small">${day(f[2])}</td><td class="num">${fmt(f[1])}</td></tr>`).join('')||'<tr><td colspan="4" class="muted">No matches</td></tr>'}
  $('#fc').onchange=draw;$('#fq').oninput=draw;draw();
})();

// Duplicates
(function(){
  let h=`<h2>Duplicate files</h2>`;
  if(!M.dups_checked){h+='<div class="panel">Duplicate check was turned off for this scan.</div>'}
  else if(!D.dups.length){h+=`<div class="panel">No duplicates found (files over ${fmt(M.min_dup)} in your own folders were checked).</div>`}
  else{h+=`<p class="muted small">${D.dup_total[0].toLocaleString()} sets of identical files wasting ${fmt(D.dup_total[1])}. Only your own folders are checked (not system or app files). The copy marked <span class="tag keep">keep</span> is the original we'd keep: not named "copy"/"(1)", not in Downloads/Temp, oldest.</p>
  <div class="tools"><input id="dq" placeholder="Filter by name or folder..."></div><div class="panel" id="dl"></div>`}
  $('#t-dups').innerHTML=h;
  if(!D.dups.length)return;
  function draw(){const q=($('#dq').value||'').toLowerCase();
    const gs=D.dups.filter(g=>!q||g.files.some(f=>f.toLowerCase().includes(q))).slice(0,300);
    $('#dl').innerHTML=gs.map(g=>`<div class="grp"><b>${g.files.length} copies</b> &middot; ${fmt(g.size)} each &middot; <span style="color:var(--good)">${fmt(g.wasted)} wasted</span><div class="files">${g.files.map((f,i)=>`<div>${i?'<span class="tag warn">extra</span>':'<span class="tag keep">keep</span>'}<span class="path">${esc(f)}</span>${cp(f)}</div>`).join('')}</div></div>`).join('')||'<p class="muted">No matches</p>'}
  $('#dq').oninput=draw;draw();
})();

// File types
(function(){
  $('#t-types').innerHTML=`<h2>File types</h2><div class="panel" style="padding:4px 8px"><table><thead><tr><th>Category</th><th class="num">Files</th><th class="num">Size</th></tr></thead><tbody>${D.cats.map(c=>`<tr><td><details><summary style="cursor:pointer"><b>${esc(c.name)}</b></summary><div class="small muted" style="margin-top:6px">${c.exts.map(e=>`<div>.${esc(e[0])} &mdash; ${e[2].toLocaleString()} files, ${fmt(e[1])}</div>`).join('')}</div></details></td><td class="num">${c.count.toLocaleString()}</td><td class="num">${fmt(c.size)}</td></tr>`).join('')}</tbody></table></div>`;
})();

// Help
(function(){
  const py=M.frozen?'':(M.os==='win32'?'python ':'python3 '), s='"'+M.script+'"';
  $('#t-help').innerHTML=`<h2>How to act on this report</h2><div class="panel">
  <p><b>1. Free the easy space.</b> Open <i>Free up space</i> and work down the list - caches, Trash and installers are safe to remove.</p>
  <p><b>2. Remove duplicates safely.</b> This moves the extra copies into a quarantine folder (nothing is deleted, and Undo puts them back). When you're happy, use menu option 9 "Empty duplicate quarantine" - it re-checks every original byte for byte before permanently deleting the copy.</p>
  <p><code>${esc(py)}${esc(s)} dedupe ${M.roots.map(r=>'"'+esc(r.replace(/\\$/,'\\\\'))+'"').join(' ')} --apply</code></p>
  <p><b>3. Organize a messy folder</b> (Downloads, Desktop...) into Images / Videos / Documents / PDFs / Installers etc. Photos and videos get sorted by year. Run without <code>--apply</code> first to preview.</p>
  <p><code>${esc(py)}${esc(s)} organize "&lt;folder&gt;" --apply</code></p>
  <p><b>4. Changed your mind?</b> Nothing ever moves without a preview and you typing <i>yes</i>, and every move is logged so it can be undone: <code>${esc(py)}${esc(s)} undo</code></p>
  <p class="muted small">Or just run the program with no arguments for a simple menu.</p></div>`;
})();
let start='overview';try{start=localStorage.getItem('so-tab')||start}catch(e){}
show(TABS.some(t=>t[0]===start)?start:'overview');
</script></body></html>
"""

if __name__ == "__main__":
    main()
