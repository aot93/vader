# Vader — Operations Runbook

This tool sits untouched for ~11 months at a time. This file is the thing to
read when the annual run comes around again. Keep it next to the code.

---

## 0. Before the run — dry run on the VM

Follow `docs/LTO-Archive-VM-Setup.md` §6 first (scratch tape, both drives, changer
addressing). Only once `mtx status`, `mkltfs`, `ltfs` and `mt` all work by hand
should you point Vader at the real hardware.

## 1. Versions / dependencies

- Python 3.11+ (3.12 recommended; tested on 3.12–3.14).
- Install **`requirements.lock.txt`** (fully pinned), not `requirements.txt`:
  ```bash
  python3 -m venv .venv
  .venv/bin/pip install -r requirements.lock.txt
  ```
- The tape toolchain on the VM: `sudo apt install -y mt-st mtx sg3-utils ltfs lsscsi`.
  Also install `sudo apt install -y cifs-utils` if you'll use [Connections](user-manual/connections.md)
  to reach Windows SMB shares (needed for the real CIFS mount below).
  **Note:** this installs the distro's open-source `ltfs` package, not IBM's LTFS
  Single/Library Edition. `mkltfs`'s format step doubles as LTO's media-optimize
  pass (it always re-optimizes on IBM LTFS 2.4.4.0, which is what LTO-9 requires;
  2.4.5+ is faster on LTO-9). Check `mkltfs -V` / whatever the distro package
  reports before relying on batch-format timing for LTO-9 tapes — if it's not a
  reasonably current IBM build, install IBM's LTFS SDE instead.
- Do **not** bump dependencies right before a run. If you must, re-run `pytest`
  and re-do the §0 dry run, then re-freeze: `.venv/bin/pip freeze > requirements.lock.txt`.

## 2. Configuration (`.env`)

Copy `.env.example` → `.env`. Key values for a real run:

| Variable | Value |
|---|---|
| `DATABASE_URL` | `postgresql+psycopg://vader:PASS@localhost:5432/vader` |
| `HARDWARE_BACKEND` | `real` |
| `CHANGER_DEVICE` | the changer's `/dev/tape/by-id/*-changer` symlink |
| `DRIVE_DEVICES` | each drive's `/dev/tape/by-id/` symlink, comma-separated, in bay order (resolved to the current `/dev/sg*` automatically) |
| `LTFS_MOUNT_BASE` | e.g. `/mnt/ltfs` (must be writable; the app makes `driveN` subdirs) |
| `DATA_DIR` | app working dir — manifests, exports, restores land here |
| `BACKUP_DIR` | **a path on the network share**, not local disk (see §7) |
| `SESSION_SECRET` | any long random string |
| `AUTH_TOKEN` | leave blank if the VM is network-isolated; else a shared token |
| `REVERIFY_MONTHS` | default 12 — how stale "last verified" may get before a reminder |
| `SMB_BACKEND` | `real` — **separate setting from `HARDWARE_BACKEND`, easy to miss.** Defaults to `simulator`, which silently fakes every [Connection](user-manual/connections.md) as an empty local directory instead of a real CIFS mount — it still reports "healthy", but a write job pointed at it fails with "source path not found" |

Device nodes can move across reboots — prefer `/dev/tape/by-id/...` where
populated, or add udev rules (VM-setup doc §6.1).

## 3. Start / stop

```bash
.venv/bin/alembic upgrade head                       # apply any schema changes
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Run it under `systemd` or `tmux` for the duration of the run. There is one
background worker thread inside the process; stopping uvicorn stops it cleanly.
Any job left `running` when the process dies is marked **interrupted** on the
next start — re-run it from the job page (write and verify are idempotent).

**Run it as root.** This is intentional, not an oversight — leave `User=`
unset in the unit below. `mtx` (via `/dev/sg*`) works fine for any account in
the `tape` group (see VM-setup doc §6.1), but `mkltfs`/`ltfs` issue `SG_IO`
through the `st` driver on `/dev/nst*`, which the kernel gates on
`CAP_SYS_RAWIO` regardless of device-node permissions — only root has it. The
alternative (`setcap cap_sys_rawio+ep` on those binaries) is fragile: any
`apt upgrade` of the tape toolchain silently wipes the capability and the next
format job fails with a cryptic `Cannot open device: inquiry failed` deep in
the `mkltfs` log. Root sidesteps the whole class of problem, and this VM is
single-purpose and network-isolated, so the privilege cost is low.

A `systemd` unit is fine and simple:

```ini
[Unit]
Description=Vader tape archive control
After=network-online.target

[Service]
WorkingDirectory=/opt/vader
EnvironmentFile=/opt/vader/.env
ExecStart=/opt/vader/.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
Restart=on-failure
# No User= — must run as root; see note above.

[Install]
WantedBy=multi-user.target
```

## 4. Typical annual run

1. **Library** page → **Refresh inventory**. Confirm the slot map matches reality.
   New barcodes are auto-registered as `scratch`.
2. Register/replenish **scratch** tapes if short — the write job needs enough
   blank tapes in the library to span onto. Format any that report a non-scratch
   status via **Library → Utilities → Format** (scratch-guarded; `force` to repurpose).
3. **Jobs → + Write job** for the general project archive:
   - Source path = the mounted share / directory to archive.
   - Mode **standard** (pack tapes fully, automatic spanning).
   - Set *backup category* = `project_archive`.
4. **Jobs → + Write job** per machine-drive pull:
   - Mode **greedy**, *greedy source* = the machine name, category = `machine_drive_backup`.
   - Greedy keeps that machine's data on its own tapes — a clean single-machine
     recovery unit — at the cost of some tape space.
5. Watch progress on the job page. The write pipeline does, per unit:
   scan → allocate tape(s) → copy to LTFS → SHA256 → **read back and re-hash** →
   write catalog rows. A read-back mismatch is flagged in the job result and the
   tape's notes immediately.
6. When done, run **Jobs → Run catalog backup + CSV export** (see §7).
7. Spot-check: **Search** for a couple of known shots, open one, **Prepare
   restore** to a scratch path, run it, eyeball the files.

## 5. Verifying tapes (recovery insurance)

- The **dashboard** surfaces tapes whose "last verified" is older than
  `REVERIFY_MONTHS` (or never). Pull those and queue a verify even if you are not
  writing to them this year.
- **Tape page → Queue verify**, or **Jobs → new verify**. `full=true` re-reads
  everything; otherwise it samples `DEFAULT_VERIFY_SAMPLE_FRACTION` (10%).
- Verify re-reads from LTFS and compares to the stored SHA256 — it never needs
  the original source. Checksum mismatches show in the job result; genuine
  SCSI/LTFS read errors are logged to the tape's **read-error history** so a
  degrading tape becomes a visible trend.
- A tape with mismatches is **not** auto-marked damaged — review it, then set the
  status manually on the tape page and, if you still have a live source,
  re-archive.

## 6. Restores

1. **Search** with any combination of project / shot / video / source machine /
   date / backup category / tape barcode.
2. Tick the rows, set a **destination path**, **Prepare restore**.
3. The restore page shows the tapes in load order, a per-file plan, and a
   command preview. If a required tape is **offsite / missing / damaged** you get
   a blocking warning — fetch it first.
4. **Run restore**. It loads each tape in turn, copies only real content back
   into the original directory structure, reassembles any byte-split files, and
   checksums the result. Sidecar manifests (`_manifests/`, `_catalog/`) are
   **never** written into restore output.

## 7. Catalog durability — do not skip

The catalog outlives this app. Protect it:

- `scripts/backup.sh` writes a DB dump **and** the full-catalog CSV to
  `BACKUP_DIR`. Put it on cron on the VM:
  ```
  0 3 * * 0  cd /opt/vader && ./scripts/backup.sh >> /var/log/vader-backup.log 2>&1
  ```
- Run it (or the **backup job** in the UI) at the **end of every annual run** and
  confirm the files landed on the share.
- The full-catalog CSV has every checksum — it is a usable integrity manifest on
  its own, no database or app required.
- Each written tape also carries `/_catalog/<barcode>.csv` on the tape itself.

Postgres restore test (do this once so you know it works):
```bash
pg_dump ... > /share/vader/backups/vader-YYYY....sql        # produced by backup.sh
createdb vader_restore_test && psql vader_restore_test < that_file
```

## 8. Troubleshooting

| Symptom | Check |
|---|---|
| Dashboard: "Library unreachable" | `HARDWARE_BACKEND`, `CHANGER_DEVICE`; run `sudo mtx -f $CHANGER_DEVICE status` by hand; device node moved? |
| `mkltfs` / `ltfs` "not found" | tape toolchain not installed in the app's `PATH` |
| `mkltfs` fails deep in its log with `SG_IO ioctl` / `Cannot open device: inquiry failed` even though `mtx` works fine | the Vader process isn't running as root (see §3) — `mkltfs`/`ltfs` need `CAP_SYS_RAWIO` for `/dev/nst*`, which plain file permissions don't grant; confirm with `ps -eo user,cmd \| grep uvicorn` |
| Write job fails "source path not found" for a path under a Connection's mount | `SMB_BACKEND` is `simulator` (the default) — a Connection can show "healthy" while being a fake local directory. Set `SMB_BACKEND=real`, restart, delete and re-add the connection |
| Write job fails "out of scratch tapes" | load more blank tapes, Refresh inventory, re-run the job (idempotent) |
| Batch format job fails "no free drives available" | a drive is already loaded/mounted from another action — unload it from the Library page, or wait for it to finish, then retry |
| Job stuck `running` after a crash | restart the app; it becomes `interrupted`; re-run it |
| "database is locked" (SQLite) | expected only under heavy concurrent use — move to Postgres for the real run |
| Restore blocked | a required tape is not in the library — the plan lists which barcode and its last known location |
| Verify shows read errors | tape page → read-error history; if recurring, retire the tape and re-archive from source while you still can |

## 9. Returning the HBA to the host

When the run is over and you want the HBA back on the Windows host, follow
`docs/LTO-Archive-VM-Setup.md` §4.6. Stop Vader and shut the VM down first.
