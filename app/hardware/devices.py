"""Resolve a configured tape-drive device path to the node a tool needs.

``/dev/sg*`` numbering is not stable across a reboot on this passthrough HBA,
and udev publishes no ``/dev/tape/by-id/`` symlink for a drive's sg node --
only for its st/nst nodes, which mkltfs/ltfs can't use. So ``DRIVE_DEVICES``
may name a drive by its stable by-id st symlink, and this module follows the
kernel's own sysfs links from there to whichever sg node the drive has *right
now*. Resolution happens on every call, never cached, so it is always current.

Plain ``/dev/sg*`` entries still work (passed through unchanged) but are
checked to really be a tape drive, so a stale number fails with a clear
message instead of handing the changer or an enclosure to mkltfs/ltfs.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from app.hardware.base import HardwareError

SYS_ROOT = Path("/sys")

_ST_RE = re.compile(r"^n?(st\d+)[alm]?$")
_SG_RE = re.compile(r"^sg\d+$")
_SCSI_TYPE_TAPE = "1"  # "Sequential-Access" in the SCSI peripheral device type table
_HINT = "check DRIVE_DEVICES in .env against `lsscsi -g` and `ls -la /dev/tape/by-id/`"


def _real_name(configured: str) -> str:
    """Basename of the node ``configured`` points at, following symlinks."""
    if not os.path.exists(configured):
        raise HardwareError(f"drive device {configured} does not exist — {_HINT}")
    return Path(os.path.realpath(configured)).name


def _only_child(directory: Path, pattern: re.Pattern[str]) -> str | None:
    try:
        names = sorted(p.name for p in directory.iterdir() if pattern.match(p.name))
    except OSError:
        return None
    return names[0] if names else None


def sg_device(configured: str, *, sys_root: Path | None = None) -> str:
    """The SCSI-generic node (``/dev/sgN``) for a configured drive device."""
    sys_root = sys_root or SYS_ROOT
    name = _real_name(configured)
    st = _ST_RE.match(name)
    if st:
        sg = _only_child(sys_root / "class" / "scsi_tape" / st.group(1) / "device" / "scsi_generic",
                         _SG_RE)
        if sg is None:
            raise HardwareError(
                f"cannot find the SCSI-generic node for {configured} (-> {name}) in sysfs — "
                "is the sg kernel module loaded?"
            )
        return f"/dev/{sg}"
    if _SG_RE.match(name):
        type_file = sys_root / "class" / "scsi_generic" / name / "device" / "type"
        try:
            scsi_type = type_file.read_text().strip()
        except OSError:
            scsi_type = None  # can't tell (no sysfs) — let the tool report it
        if scsi_type is not None and scsi_type != _SCSI_TYPE_TAPE:
            raise HardwareError(
                f"{configured} is not a tape drive (SCSI device type {scsi_type}) — "
                f"/dev/sg* numbers move across reboots; {_HINT}. Naming each drive by its "
                "/dev/tape/by-id/ symlink avoids this."
            )
    return configured


def st_device(configured: str, *, sys_root: Path | None = None) -> str:
    """The non-rewinding st node (``/dev/nstN``) for a configured drive device."""
    sys_root = sys_root or SYS_ROOT
    name = _real_name(configured)
    st = _ST_RE.match(name)
    if st:
        return f"/dev/n{st.group(1)}"
    if _SG_RE.match(name):
        found = _only_child(sys_root / "class" / "scsi_generic" / name / "device" / "scsi_tape",
                            re.compile(r"^st\d+$"))
        if found:
            return f"/dev/n{found}"
    raise HardwareError(
        f"cannot find the st-driver node for {configured} — {_HINT}, or set DRIVE_ST_DEVICES"
    )
