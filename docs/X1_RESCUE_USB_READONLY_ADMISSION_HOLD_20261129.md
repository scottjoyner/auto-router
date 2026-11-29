# x1 read-only rescue USB admission — fail-closed contract (2026-11-29)

**FACT — status: HOLD / NO-GO.** This note records behaviour that already exists
in `scripts/x1_rescue_usb_readonly.py`. It does not authorize device writes,
erasure, mounting, booting, or any live x1-370 rescue action.

## What the source actually does (FACT)

- `assess(snapshot, candidate)` is a pure function over an injected `lsblk`
  JSON snapshot and a candidate device path. It performs no I/O and opens no
  device node.
- It accepts an inventory only when `blockdevices` is a list of at most 256
  entries and exactly one dictionary matches `path == candidate` with
  `type == "disk"`. Anything else raises `ValueError` (invalid inventory) or
  accumulates a rejection reason.
- Rejection reasons: `NO_EXPLICIT_SELECTED_DISK`, `INVALID_DISK_PATH`,
  `UNIQUE_BLOCK_DISK_IDENTITY_NOT_VERIFIED`, `NOT_REMOVABLE_USB`,
  `READONLY_OR_UNKNOWN_DEVICE_STATE`, `INSUFFICIENT_OR_UNVERIFIED_CAPACITY`,
  `EXISTING_FILESYSTEM_SIGNATURE`, `DISK_MOUNTED_OR_UNVERIFIABLE`,
  `EXISTING_PARTITIONS_OR_CHILD_DEVICES`, `UNVERIFIABLE_CHILDREN`.
- Even a physically plausible, blank, removable USB (`tran=usb`, `rm=true`,
  `ro=false`, >= 8,000,000,000 bytes, `fstype=null`, `mountpoints=[null]`,
  `children=null`) still receives
  `PHYSICAL_OWNER_EMPTY_MEDIA_APPROVAL_MISSING`.
- The result always fixes `device_write_attempted=false`,
  `block_device_opened=false`, `approved_for_erasure=false`,
  `ready_for_boot=false`, `gate="HOLD"`.
- `main()` runs two bounded `lsblk` reads and compares them; a difference,
  command failure, timeout or parse error yields `INVENTORY_UNVERIFIED` with
  the same HOLD/no-write fields. It prints JSON to stdout and returns exit
  status **2 on every path**, including a clean-looking assessment, so a shell
  `0` can never be read as approval.

## Verification actually performed (FACT — static only)

- This slice ran no builds, no test execution, no services and no fleet
  commands. Checks were limited to `git diff --check`, Python `py_compile`
  and read-back of the edited file.
- The existing fixture-only suite `tests/test_x1_rescue_usb_readonly.py`
  exercises `assess()` with synthetic device metadata (no real USB, mounts or
  fleet). It was **not executed** in this slice.
- No production code was changed; this note is documentation only.

## NO_DATA — explicitly not established

- No physical USB device was attached, selected, read, mounted or erased.
- No block device was opened and no real `lsblk` inventory was captured here.
- No mount table, filesystem signature, partition table or boot path on any
  fleet host was inspected or changed.
- No physical-owner approval for empty media, independent custody, or
  owner-authorized maintenance window exists. Erasure, formatting and boot
  preparation remain HOLD.
- Exit-2 / HOLD in a synthetic assessment is not proof of a usable rescue path.
