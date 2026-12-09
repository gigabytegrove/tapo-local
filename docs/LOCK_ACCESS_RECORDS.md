# Beta.4 lock access-record qualification

Install only a published release or the reviewed candidate from the feature branch. Keep the existing working integration entry, calibration and session. No new switch or re-pairing is required.

## Research evidence
- Issue [#8](https://github.com/gigabytegrove/tapo-local/issues/8) confirms DL110 status and identity reads and corrected beta.3 physical operation. Its reported last_onoff_time is not proof of an unlock method or access record.
- Unmerged [python-kasa PR #1646](https://github.com/python-kasa/python-kasa/pull/1646) proposes getLockLogs and getLockLogCount and explicit last_unlock fields. The fixture advertises HTTPS, not DLKLAP. The candidate only tries the read methods over the existing local authenticated session. It does not assume they are implemented on a given firmware.

## Behavior
The optional access poll runs every 120 seconds when recognized, otherwise retries after 600 seconds. Rejected or failed access reads do not invalidate bolt state, battery or existing control. No new writes, credentials, biometric templates or PINs are requested. Unsupported entities remain unavailable. The recent-history sensor exposes at most 25 normalized records and a reported total if available; this is not a complete paginated export. Native events are based on newly seen history, not a guessed bolt transition. Startup history is a baseline and is not fired as new access. Polling may miss records beyond the returned window, and timestamps depend on the device clock. User labels and records remain in local Home Assistant and may be retained by its recorder.

## Hardware qualification
Using a door open with physical access, confirm normal control and battery first. Unlock via one already-enrolled fingerprint, then another enrolled fingerprint, then a PIN and the app. Compare each method, reported user, timestamp, and recent history with the Tapo app. Try a normal failed access only within the manufacturer's wrong-try limits; do not intentionally lock yourself out. Confirm that restarting HA does not replay old history, and verify that a new access event appears after polling. Check that basic operation remains unchanged if history is rejected. Report model, hardware and firmware version and sanitized HA integration diagnostics to issue #8. Never post names, PINs, fingerprint data, raw response payloads, IDs, session files, or keys.

## Enrollment
The device's existing Tapo app supports enrollment but no authenticated DLKLAP enrollment transaction has been established. Do not invent enrollment calls or request biometric data. Enrollment will require evidence of the complete device-mediated enrollment flow, cancellation and confirmation before implementing a native workflow.
