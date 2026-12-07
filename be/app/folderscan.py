"""Find the folder a browser picked, by the nonce file the browser wrote into it.

Browsers never reveal absolute paths, so the engine looks for the folder that holds the
marker file. On a bind mount every directory access is a round trip, so the search reads
a whole level of directories concurrently and tries likely places before everything else.
"""
from __future__ import annotations

import os
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

_LATE_NAMES = {"appdata", "application data", "local settings"}
_PRIORITY, _NORMAL, _LATE = 0, 1, 2


def find_marked_folder(
    roots: Sequence[Path] | Path,
    name: str,
    token: str,
    marker: str,
    first: Iterable[Path] = (),
    skipped: frozenset[str] | set[str] = frozenset(),
    workers: int = 16,
) -> dict[str, str] | None:
    """Return {"path", "label"} for the folder named `name` that holds `marker`, or None.

    `first` are directories worth searching before the rest (folders opened earlier and
    their parents: a new project usually sits beside an old one). Directories named in
    `skipped` (and AppData) are never entered; a folder inside one is opened by typing
    its absolute path.
    """
    # Every mounted root is searched together, so a folder on a second drive is not
    # found only after the whole first root has been read.
    roots = [roots] if isinstance(roots, Path) else list(roots)
    root_set = set(roots)
    wanted = name.casefold()
    expected = token.encode("ascii")

    def check_inside(resolved: Path) -> None:
        if not any(resolved == root or resolved.is_relative_to(root) for root in roots):
            raise ValueError("outside the mounted roots")

    def match(directory: Path) -> dict[str, str] | None:
        try:
            resolved = directory.resolve(strict=True)
            check_inside(resolved)
            probe = resolved / marker
            if not probe.is_symlink() and probe.is_file():
                with probe.open("rb") as source:
                    if source.read(len(expected) + 1) == expected:
                        return {"path": str(resolved), "label": directory.name}
        except (OSError, ValueError):
            pass
        return None

    def visit(directory: Path) -> tuple[dict[str, str] | None, list[tuple[Path, int]]]:
        try:
            resolved = directory.resolve(strict=True)
            check_inside(resolved)
            if directory in root_set or directory.name.casefold() == wanted:
                hit = match(resolved)
                if hit:
                    return hit, []
            children: list[tuple[Path, int]] = []
            with os.scandir(resolved) as entries:
                for entry in entries:
                    if not entry.is_dir(follow_symlinks=False) or entry.is_symlink():
                        continue
                    child = Path(entry.path)
                    if entry.name.casefold() == wanted:
                        hit = match(child)
                        if hit:
                            return hit, []
                        children.append((child, _PRIORITY))
                    elif entry.name.lower() in skipped or entry.name.casefold() in _LATE_NAMES:
                        # node_modules, .git, .venv, AppData...: huge, and the agent cannot
                        # use files below them anyway. Scanning them is what turned a
                        # folder that is not mounted into minutes of searching, so skip.
                        continue
                    elif entry.name.startswith("."):
                        children.append((child, _LATE))
                    else:
                        children.append((child, _NORMAL))
            return None, children
        except (OSError, ValueError):
            return None, []

    seen: set[Path] = set()
    level: list[Path] = []
    for candidate in (*first, *roots):
        if candidate not in level:
            level.append(candidate)
    late: list[Path] = []
    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        while level or late:
            batch = level if level else late
            if level:
                level = []
            else:
                late = []
            batch = [directory for directory in batch if directory not in seen]
            seen.update(batch)
            priority: list[Path] = []
            normal: list[Path] = []
            deferred: list[Path] = []
            for hit, children in pool.map(visit, batch):
                if hit:
                    return hit
                for child, kind in children:
                    (priority, normal, deferred)[kind].append(child)
            level = priority + normal
            late = late + deferred
        return None
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
