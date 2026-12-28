# Lock access-record qualification — 0.8.7-beta

Install only a published release or the reviewed candidate from the dev branch. Keep the existing working integration entry, calibration and session. No new switch or re-pairing is required.

## Research evidence
- Issue [#8](https://github.com/gigabytegrove/tapo-local/issues/8) confirms DL110 status and identity reads and corrected beta.3 physical operation. Its reported last_onoff_time is not proof of an unlock method or access record.
- Unmerged [python-kasa PR #1646](https://github.com/python-kasa/python-kasa/pull/1646) proposes getLockLogs and getLockLogCount and explicit last_unlock fields. The fixture advertises HTTPS, not DLKLAP. The candidate only tries the read methods over the existing local authenticated session. It does not assume they are implemented on a given firmware.

- Issue [#31](https://github.com/gigabytegrove/tapo-local/issues/31) supplies a DL105 native getDoorlockRecords implementation with signed local reads and decoded friendly labels. The beta prefers this protocol and preserves the older candidates as fallback.

## Behavior
DL100, DL105, DL110, DL130 and DLW10 are eligible for automatic access polling; capabilities are determined by recognized device responses, not assumed from the model. The optional access poll runs every 120 seconds when recognized, otherwise retries after 600 seconds. Rejected or failed access reads do not invalidate bolt state, battery or existing control. No new writes, credentials, biometric templates or PINs are requested. Unsupported or stale history entities remain unavailable. Native record types include lock, unlock and alarm; wrong_try_type 1 identifies a keypad wrong-try alarm, not necessarily an individual failed attempt. Other failure codes are not assumed. The recent-history sensor exposes at most 25 normalized records and a reported total if available; this is not a complete paginated export. Native events are based on newly seen history, not a guessed bolt transition. Startup history is a baseline and is not fired as new access. Polling may miss records beyond the returned window, and timestamps depend on the device clock. User labels and records remain in local Home Assistant and may be retained by its recorder.

## Hardware qualification
Using a door open with physical access, confirm normal control and battery first. Test the available access methods on the model: PIN, manual operation and app control on DL100; on fingerprint-equipped models, also test already-enrolled fingerprints. Test palm-vein access on models with that capability. Compare each method, reported user, timestamp, and recent history with the Tapo app. Try a normal failed access only within the manufacturer's wrong-try limits; do not intentionally lock yourself out. Confirm that restarting HA does not replay old history, and verify that a new access event appears after polling. Check that basic operation remains unchanged if history is rejected. Report model, hardware and firmware version and sanitized HA integration diagnostics to issue #31. Never post names, PINs, fingerprint data, raw response payloads, IDs, session files, or keys.

## Scope
Enrollment, credential management and biometric template retrieval are out of scope. Use the Tapo app for enrollment and management.
