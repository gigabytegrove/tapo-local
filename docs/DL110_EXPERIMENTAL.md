# DL105 and DL110 qualification

DL110 physical lock and unlock were confirmed by @psilves1 on firmware
1.0.26 Build 251107 Rel.181526 with the device-info correction. Corrected
beta.3 operation was subsequently confirmed by @psilves1 and @mballoni.
DL105 physical operation and additional firmware variants need hardware testing.

## Installation

Update to `0.8.0` through HACS and restart Home Assistant.
Keep your existing integration entry, calibration, and private session.
There is no separate experimental-control checkbox.

## Calibration and control

For a new lock, follow setup to confirm Locked, Unlocked, then Locked again.
Each observation reads the device twice; no bolt command is sent during
calibration. Existing entries with valid calibration immediately expose
their normal lock entity. If calibration was skipped, complete it through
Configure. Recalibration is available there as well.

The hardware-tested command encoding is locked=0 and unlocked=1.
An alternate status mapping can be displayed but has not established a
compatible command encoding. Report other mappings in issue #8.

The command path verifies the authenticated device identity, using
`get_device_info` on DL110 and as needed on DL105, then sends the requested
operation once and polls signed bolt status to confirm the result.
An expired session can renew during the initial read. An uncertain physical
command is not automatically replayed.

## Address recovery and restart

Normal read-side polling can renew expired sessions using the privately
stored owner credentials. Optional automatic address recovery is available
under Configure for all four supported DLKLAP models. See
[the recovery guide](LOCK_ADDRESS_RECOVERY.md). A verified address change
preserves the calibration tied to the existing device identity.

## Test results

Test with physical access to the lock and report firmware, Home Assistant
version, calibration, lock/unlock, battery, restart, session renewal and
address recovery outcomes in [issue #8](https://github.com/gigabytegrove/tapo-local/issues/8).
Do not post passwords, session files, keys, tokens, serial numbers, full
device IDs or MAC addresses.

Thanks to @momoz for the reference implementation and @psilves1 for the
hardware-tested DL110 device-info correction.
