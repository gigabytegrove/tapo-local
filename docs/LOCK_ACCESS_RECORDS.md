# Lock access-record qualification — 0.8.7

Install the published 0.8.7 stable release. Keep the existing working integration entry, calibration and session. No new switch or re-pairing is required.

## Research evidence
- Issue [#8](https://github.com/gigabytegrove/tapo-local/issues/8) confirms DL110 status and identity reads and corrected beta.3 physical operation. Its reported last_onoff_time is not proof of an unlock method or access record.
- Unmerged [python-kasa PR #1646](https://github.com/python-kasa/python-kasa/pull/1646) proposes getLockLogs and getLockLogCount and explicit last_unlock fields. The fixture advertises HTTPS, not DLKLAP. The candidate only tries the read methods over the existing local authenticated session. It does not assume they are implemented on a given firmware.

- Issue [#31](https://github.com/gigabytegrove/tapo-local/issues/31) supplies a DL105 native getDoorlockRecords implementation with signed local reads and decoded friendly labels. The integration prefers this protocol and preserves the older candidates as fallback.

## Behavior
DL100, DL105, DL110, DL130 and DLW10 are eligible for automatic access polling; capabilities are determined by recognized device responses, not assumed from the model. The optional access poll runs every 120 seconds when recognized, otherwise retries after 600 seconds. Rejected or failed access reads do not invalidate bolt state, battery or existing control. No new writes, credentials, biometric templates or PINs are requested. Unsupported or stale history entities remain unavailable. Native record types include lock, unlock and alarm; wrong_try_type 0 identifies a failed fingerprint attempt and 1 identifies too many failed keypad-code attempts, not necessarily an individual PIN failure. Both emit the existing access_failed event; other alarm codes remain generic. Last alarm provides the latest recognized or generic alarm within the bounded returned scan, including its timestamp and available numeric codes. History and events retain the alarm description. Last access result reports the most recent known result in that scan. The recent-history sensor exposes at most 25 normalized records and a reported total if available; this is not a complete paginated export. Native events are based on newly seen history, not a guessed bolt transition. Startup history is a baseline and is not fired as new access. Polling may miss records beyond the returned window, and timestamps depend on the device clock. User labels and records remain in local Home Assistant and may be retained by its recorder.

## Hardware qualification
Using a door open with physical access, confirm normal control and battery first. Test the available access methods on the model: PIN, manual operation and app control on DL100; on fingerprint-equipped models, also test already-enrolled fingerprints. Test palm-vein access on models with that capability. Compare each method, reported user, timestamp, and recent history with the Tapo app. Try a normal failed access only within the manufacturer's wrong-try limits; do not intentionally lock yourself out. Confirm that restarting HA does not replay old history, and verify that a new access event appears after polling. Check that basic operation remains unchanged if history is rejected. Report model, hardware and firmware version and sanitized HA integration diagnostics to issue #31. Never post names, PINs, fingerprint data, raw response payloads, IDs, session files, or keys.

## DL105 doorbell press qualification (issue #31)

The DL105 (US) hardware report in [#31](https://github.com/gigabytegrove/tapo-local/issues/31#issuecomment-8175427370) identifies five physical ring records with the exact integer pair `task_type: 3`, `fetch_type: 4`. These contain only the record index, timestamp and numeric types. The normal signed history request uses fetch type 7 and returned all five records; the diagnostic-only comparison using 15 returned zero. Normal polling remains on 7. The numeric mapping is limited to DL105; explicit ring labels still work as before. Unknown numeric pairs remain unknown.

The existing Access event entity emits `doorbell_ring` for new matching records, Recent access records includes them, and Last doorbell ring reports the newest matching timestamp. Rings are not access results or alarms. Record index and timestamp distinguish separate presses in the same second. Startup history is not replayed.

1. Install 0.8.7 and restart Home Assistant without removing the entry.
2. Press the doorbell twice and allow at least 120 seconds for polling; confirm both distinct events, recent history and the timestamp sensor.
3. Repeat a poll without pressing and confirm no duplicate event. Confirm unlock and alarm reporting remains unchanged.
4. If needed, share only the sanitized `access_research.doorbell_probe` summary (including record fetch types), model and firmware. Never share raw records or private credentials.

The existing diagnostic-only comparison remains isolated from normal polling and lock control. Physical Home Assistant retesting of the corrected DL105 ring recognition was confirmed by [@nemws1](https://github.com/gigabytegrove/tapo-local/issues/31#issuecomment-8188435796). Other model and firmware combinations remain unconfirmed.

## Scope
Enrollment, credential management and biometric template retrieval are out of scope. Use the Tapo app for enrollment and management.
