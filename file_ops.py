"""File operations with safety guards for Mio."""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path
from typing import Final

log = logging.getLogger("mio")

USER_HOME: Final[Path] = Path.home()

KNOWN_LOCATIONS: Final[dict[str, Path]] = {
    "desktop": USER_HOME / "Desktop",
    "documents": USER_HOME / "Documents",
    "downloads": USER_HOME / "Downloads",
    "pictures": USER_HOME / "Pictures",
    "music": USER_HOME / "Music",
    "videos": USER_HOME / "Videos",
}


def resolve_location(location: str) -> Path:
    """Resolve a spoken location name to a filesystem path."""
    key = location.lower().strip()
    if key in KNOWN_LOCATIONS:
        return KNOWN_LOCATIONS[key]
    path = Path(location)
    if path.is_absolute() and path.exists():
        return path
    return KNOWN_LOCATIONS["desktop"]


def _is_safe_path(path: Path) -> bool:
    """Check that path is within the user's home directory."""
    try:
        path.resolve().relative_to(USER_HOME)
        return True
    except ValueError:
        return False


def create_folder(name: str, location: str = "desktop") -> str:
    """Create a new folder."""
    target = resolve_location(location) / name
    if not _is_safe_path(target):
        return "I can't create folders outside your user directory."
    if target.exists():
        return f"A folder called {name} already exists there."
    try:
        target.mkdir(parents=True)
        return f"Created folder {name} on your {location}!"
    except OSError as e:
        log.error("create_folder error: %s", e)
        return f"Something went wrong creating that folder."


def create_file(name: str, location: str = "desktop", content: str = "") -> str:
    """Create a new file with optional content."""
    target = resolve_location(location) / name
    if not _is_safe_path(target):
        return "I can't create files outside your user directory."
    if target.exists():
        return f"A file called {name} already exists there."
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"Created {name} on your {location}!"
    except OSError as e:
        log.error("create_file error: %s", e)
        return f"Something went wrong creating that file."


def delete_path(name: str, location: str = "desktop") -> str:
    """Delete a file or folder."""
    target = resolve_location(location) / name
    if not _is_safe_path(target):
        return "I can't delete things outside your user directory."
    if not target.exists():
        return f"I couldn't find {name} there."
    try:
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
        return f"Deleted {name}!"
    except OSError as e:
        log.error("delete_path error: %s", e)
        return f"I couldn't delete {name}. It might be in use."


def rename_path(old_name: str, new_name: str, location: str = "desktop") -> str:
    """Rename a file or folder."""
    base = resolve_location(location)
    source = base / old_name
    dest = base / new_name
    if not _is_safe_path(source):
        return "I can't rename things outside your user directory."
    if not source.exists():
        return f"I couldn't find {old_name} there."
    if dest.exists():
        return f"Something called {new_name} already exists there."
    try:
        source.rename(dest)
        return f"Renamed {old_name} to {new_name}!"
    except OSError as e:
        log.error("rename_path error: %s", e)
        return f"I couldn't rename that."


def move_path(name: str, from_loc: str, to_loc: str) -> str:
    """Move a file or folder to a new location."""
    source = resolve_location(from_loc) / name
    dest_dir = resolve_location(to_loc)
    dest = dest_dir / name
    if not _is_safe_path(source) or not _is_safe_path(dest):
        return "I can only move things within your user directory."
    if not source.exists():
        return f"I couldn't find {name} in {from_loc}."
    try:
        shutil.move(str(source), str(dest))
        return f"Moved {name} from {from_loc} to {to_loc}!"
    except OSError as e:
        log.error("move_path error: %s", e)
        return f"I couldn't move that."


def copy_path(name: str, from_loc: str, to_loc: str) -> str:
    """Copy a file or folder to a new location."""
    source = resolve_location(from_loc) / name
    dest_dir = resolve_location(to_loc)
    dest = dest_dir / name
    if not _is_safe_path(source) or not _is_safe_path(dest):
        return "I can only copy things within your user directory."
    if not source.exists():
        return f"I couldn't find {name} in {from_loc}."
    try:
        if source.is_dir():
            shutil.copytree(str(source), str(dest))
        else:
            shutil.copy2(str(source), str(dest))
        return f"Copied {name} to {to_loc}!"
    except OSError as e:
        log.error("copy_path error: %s", e)
        return f"I couldn't copy that."


def list_directory(location: str = "desktop") -> str:
    """List contents of a directory."""
    target = resolve_location(location)
    if not target.exists():
        return "I couldn't find that location."
    items = sorted(target.iterdir())
    if not items:
        return f"The {location} folder is empty."
    folders = [i.name for i in items if i.is_dir()]
    files = [i.name for i in items if i.is_file()]
    parts = []
    if folders:
        folder_list = ", ".join(folders[:10])
        parts.append(f"{len(folders)} folders including {folder_list}")
    if files:
        file_list = ", ".join(files[:10])
        parts.append(f"{len(files)} files including {file_list}")
    return f"On your {location} I found {' and '.join(parts)}!"


def open_file(name: str, location: str = "desktop") -> str:
    """Open a file with its default application."""
    target = resolve_location(location) / name
    if not target.exists():
        return f"I couldn't find {name} there."
    try:
        os.startfile(str(target))
        return f"Opening {name}!"
    except OSError as e:
        log.error("open_file error: %s", e)
        return f"I couldn't open {name}."
