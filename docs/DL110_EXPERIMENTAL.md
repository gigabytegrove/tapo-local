# DL105 and DL110 experimental qualification

## WARNING — TESTING ONLY

The 0.7.11-beta.3 development build contains experimental support
for DL105 and DL110.

Neither model is production supported by this implementation.
Do not rely on Home Assistant status or commands as proof that
a door is secured. Do not use these locks in security-critical
automations until hardware qualification is complete.

## Scope

- Explicit SMART.TAPOLOCK / DLKLAP over HTTP port 80 discovery.
- Unique device ID or MAC matching against the Tapo owner account.
- Local encrypted polling and battery reporting.
- Owner-confirmed physical bolt-state calibration.
- Optional experimental lock and unlock commands.
- Authenticated response and device identity verification.
- Bounded post-command status verification.
- No automatic experimental command replay.
- Existing local session persistence and read-side recovery.

Automatic IP recovery remains restricted to DL100 and DL130.

## Installation

1. Back up Home Assistant.
2. Use the 0.7.11-beta.3 prerelease.
3. Prefer a separate test installation and a non-critical door.
4. Never authorize the same physical lock from two active
   Tapo Local installations simultaneously.
5. Preserve existing working device entries and private storage.

## Calibration

Keep the door open throughout testing.

During setup, or afterward through Configure, observe:

1. Fully locked.
2. Fully unlocked.
3. Fully locked again.

Tapo Local reads each position twice. A different or inconsistent
reading prevents calibration from completing.

Calibration does not enable control automatically.

For this initial test implementation, commands require confirmed
locked=0 and unlocked=1. Other mappings may be displayed as
read-only status but are not authorized for commands.

## Experimental control

Open Configure and enable:

**Enable experimental lock/unlock — TESTING ONLY**

After the integration reloads, a controllable lock entity will
be available when the required calibration and identity are valid.

With the door open:

1. Verify the initial physical bolt position.
2. Send one lock or unlock command.
3. Observe the physical bolt and the reported state.
4. Repeat in the opposite direction.
5. Stop immediately if the reported and physical states differ.

Commands require authenticated response signatures and a matching
device identity. Some firmware variants may not supply compatible
evidence. If verification fails, report the error rather than
bypassing the guard.

A command that has an uncertain outcome is never automatically
replayed. Check the bolt physically before attempting another
command.

## Session recovery tests

Normal read-side polling can attempt existing session recovery.
Report whether the lock continues to operate after a normal
Home Assistant restart or natural session expiration.

Do not deliberately corrupt the saved session or publish its
contents. Controlled forced-expiration testing should be coordinated
with the maintainer.

## Report all errors

Report to:

https://github.com/gigabytegrove/tapo-local/issues/8

Include:

- Device model and regional variant.
- Firmware and hardware revision.
- Home Assistant Core version.
- Tapo Local version.
- Discovery and authentication outcome.
- Physical locked and unlocked raw codes.
- Whether calibration completed.
- Whether experimental control was enabled.
- The requested command and actual physical result.
- Exact sanitized error messages.
- Battery and restart behavior.
- Sanitized lock diagnostics, after inspecting them locally.

Never include passwords, account email addresses, MAC addresses,
device IDs, serial numbers, cookies, control keys, tokens, or
session files.

## Reverting

Disable experimental control through Configure first.

Before returning to a release without experimental write protection,
remove only the experimental DL105/DL110 entry. Preserve verified
devices and their saved sessions.

## Attribution

Thanks to @momoz for the DL105/DL110 reference implementation,
calibration approach, and DL110 hardware observations in issue #8.

Thanks to @psilves1 for identifying the missing authenticated DL110
`get_device_info` identity response and physically testing the correction
on firmware 1.0.26 Build 251107 Rel.181526. Session recovery and sustained
reliability remain unqualified.
