"""Host path flavour detection.

The backend always runs inside a Linux container, so ``os.name`` describes the
container and never the machine the workspace is bind-mounted from: it is
``"posix"`` whether the host is Windows, macOS or Linux. The only evidence of
the host's path flavour is the value of ``AGENT_WORKSPACE_HOST_ROOT``, which
Compose copies from ``AGENT_WORKSPACE_ROOT``. Every host-path decision below is
therefore derived from that string rather than from the running interpreter.
"""

from __future__ import annotations

import re
from pathlib import PurePath, PurePosixPath, PureWindowsPath


# Drive-letter roots (``C:\`` or ``C:/``) and UNC shares (``\\server\share``).
_WINDOWS_ROOT = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\[^\\/]+)")


def host_is_windows(host_root: str) -> bool:
    """True when the mounted host root is a Windows path."""
    return bool(_WINDOWS_ROOT.match(host_root.strip()))


def host_pure_path(value: str, *, windows: bool) -> PurePath:
    return PureWindowsPath(value) if windows else PurePosixPath(value)


def host_relative_parts(raw_path: str, host_root: str) -> tuple[str, ...] | None:
    """Parts of *raw_path* below *host_root*, or ``None`` when it is not below it.

    Both sides are read with the host root's flavour, so separator and case
    rules follow the machine the folder actually lives on: ``PureWindowsPath``
    accepts either slash and compares case-insensitively, ``PurePosixPath``
    keeps backslashes as ordinary filename characters and compares exactly.
    An empty tuple means *raw_path* is the mount root itself.
    """
    host_root = host_root.strip()
    if not host_root:
        return None
    windows = host_is_windows(host_root)
    supplied = host_pure_path(raw_path.strip(), windows=windows)
    root = host_pure_path(host_root, windows=windows)
    if not supplied.is_absolute() or not root.is_absolute():
        return None
    try:
        return supplied.relative_to(root).parts
    except ValueError:
        return None
