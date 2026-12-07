"""app.hardware.devices — mapping a configured drive path to the sg/nst node
that's current *now*, so a reboot that renumbers /dev/sg* needs no .env edit.

Built against a fake /dev + /sys tree mirroring the archive VM's layout after
the 2026-12-07 reboot: drives on sg1/sg3, changer on sg2, an enclosure on sg4.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.hardware import devices
from app.hardware.base import HardwareError


@pytest.fixture
def tree(tmp_path: Path):
    dev, sys_root = tmp_path / "dev", tmp_path / "sys"
    (dev / "tape" / "by-id").mkdir(parents=True)

    def add_sg(n: int, scsi_type: int) -> Path:
        (dev / f"sg{n}").touch()
        d = sys_root / "class" / "scsi_generic" / f"sg{n}" / "device"
        d.mkdir(parents=True)
        (d / "type").write_text(f"{scsi_type}\n")
        return d

    def add_drive(st: int, sg: int, serial: str) -> None:
        sg_dev = add_sg(sg, 1)
        for name in (f"st{st}", f"nst{st}", f"st{st}a", f"nst{st}a"):
            (dev / name).touch()
            (sg_dev / "scsi_tape" / name).mkdir(parents=True)
        st_dev = sys_root / "class" / "scsi_tape" / f"st{st}" / "device" / "scsi_generic"
        (st_dev / f"sg{sg}").mkdir(parents=True)
        (dev / "tape" / "by-id" / f"scsi-{serial}").symlink_to(f"../../st{st}")
        (dev / "tape" / "by-id" / f"scsi-{serial}-nst").symlink_to(f"../../nst{st}")

    add_drive(0, 1, "AAA")
    add_sg(2, 8)       # medium changer
    add_drive(1, 3, "BBB")
    add_sg(4, 13)      # enclosure
    return dev, sys_root


def test_by_id_symlink_resolves_to_the_drives_current_sg_node(tree):
    dev, sys_root = tree
    assert devices.sg_device(str(dev / "tape/by-id/scsi-AAA"), sys_root=sys_root) == "/dev/sg1"
    assert devices.sg_device(str(dev / "tape/by-id/scsi-BBB-nst"), sys_root=sys_root) == "/dev/sg3"


def test_plain_st_and_nst_nodes_resolve_too(tree):
    dev, sys_root = tree
    assert devices.sg_device(str(dev / "nst1"), sys_root=sys_root) == "/dev/sg3"
    assert devices.sg_device(str(dev / "st0a"), sys_root=sys_root) == "/dev/sg1"


def test_sg_node_that_is_a_tape_drive_passes_through_unchanged(tree):
    dev, sys_root = tree
    assert devices.sg_device(str(dev / "sg3"), sys_root=sys_root) == str(dev / "sg3")


@pytest.mark.parametrize("stale", ["sg2", "sg4"])  # the job-74 misconfiguration
def test_stale_sg_number_pointing_at_a_non_drive_is_refused(tree, stale):
    dev, sys_root = tree
    with pytest.raises(HardwareError, match="is not a tape drive"):
        devices.sg_device(str(dev / stale), sys_root=sys_root)


def test_missing_device_is_reported_clearly(tree):
    dev, sys_root = tree
    with pytest.raises(HardwareError, match="does not exist"):
        devices.sg_device(str(dev / "tape/by-id/scsi-GONE"), sys_root=sys_root)


def test_st_device_is_derived_from_either_kind_of_entry(tree):
    dev, sys_root = tree
    assert devices.st_device(str(dev / "tape/by-id/scsi-BBB"), sys_root=sys_root) == "/dev/nst1"
    assert devices.st_device(str(dev / "sg1"), sys_root=sys_root) == "/dev/nst0"
    with pytest.raises(HardwareError, match="st-driver node"):
        devices.st_device(str(dev / "sg2"), sys_root=sys_root)
