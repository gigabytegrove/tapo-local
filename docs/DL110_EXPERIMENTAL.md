# DL110 experimental qualification

Tapo Local 0.7.11-beta is a nightly development build combining DL130 support and experimental DL110 qualification. It is not a stable release. There has been no DL110 physical validation yet.

## Scope

- Discovery requires SMART.TAPOLOCK, DL110 (including regional suffixes), and explicit DLKLAP over HTTP port 80. HTTPS/AES and ambiguous advertisements are not accepted.
- Setup attempts the existing owner-account DLKLAP authorization. TP-Link cloud access may be required for initial setup and session renewal.
- Normal polling uses the local network. Battery and low-battery sensors are attempted; the diagnostic Raw lock status sensor reports bounded numeric codes or recognized status strings without interpreting them as verified physical positions.
- DL110 does not expose a controllable lock entity. The backend also rejects write methods. Do not use it for security automations or rely on raw status as proof that a door is secured.

## Test installation

1. Use a separate test Home Assistant instance if possible. Back up Home Assistant and its existing custom integration before changing code. Do not pair the same physical lock to two instances simultaneously; doing so can invalidate sessions.
2. Once published, select v0.7.11-beta in the HACS Tapo Local repository's Redownload version selector. If not visible, refresh repository information and check prerelease versions. Alternatively, download the source archive from the dev branch at https://github.com/gigabytegrove/tapo-local/archive/refs/heads/dev.zip .
3. For manual installation only, replace custom_components/tapo_local with the matching directory from the archive. Preserve existing config entries and private storage. Restart Home Assistant after either installation method.
4. Add the DL110 by its LAN IP through Tapo Local. Select only the matching DL110 on the owner account. If it cannot be discovered or authorization fails, stop and report the stage.
5. Keep the door open and operate the bolt physically using the thumbturn. Record the raw diagnostic sensor value when fully locked and fully unlocked, after allowing polling to refresh. Repeat each observation twice. Do not force a jam or send network write commands.
6. Record battery percentage, whether the raw sensor updates, and whether the integration recovers after a normal Home Assistant restart. Do not force session expiration or remove working lock entries.

## Report to issue #8

https://github.com/gigabytegrove/tapo-local/issues/8

Include the exact hardware revision, firmware, Home Assistant version, experimental commit or archive version, discovery result, authorization stage if it failed, raw code for each manually observed position, battery reading and restart behavior. If possible include sanitized discovery metadata: device_model, device_type, encrypt_type, http_port and is_support_https.

Never post passwords, email addresses, tokens, cookies, control keys, complete session dumps, full cloud responses, serial numbers or device IDs.

## Reverting

Remove only the experimental DL110 config entry before reverting to a stable integration that lacks the experimental write guard. Redownload the previous stable version in HACS or restore the previous integration files, then restart Home Assistant. Preserve other devices and their saved sessions. If you encounter unexpected behavior, stop testing and use the physical lock normally.
