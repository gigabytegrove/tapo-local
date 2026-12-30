# Changelog

## 0.9.0

### Added

- Device customization: polling presets, optional failure backoff, compatible-device preference copying, safe preference reset, optional entity visibility, and collapsed advanced settings.
- Filter and sort discovery by model, name, address, family, or advertised transport; select up to 32 devices for sequential setup with optional AES/KLAP credential reuse and an onboarding summary.
- Optional gated connection-test button, confirmed restart through Configure where supported, connection protocol and lock recovery diagnostic sensors, and native lock access device triggers.
- English and Spanish setup, options, error, repair, trigger, and new diagnostic entity translations. Dynamic feature names retain their upstream labels.
- Optional 15-minute, bounded, in-memory troubleshooting trace captures normal poll timing and outcomes without device payloads or extra network requests.
- Persistent communication failures create a Home Assistant Repair that clears on recovery. Generic writable controls reject invalid values before communication; public diagnostic downloads use bounded metadata and capability IDs rather than raw device state.
- Native Home Assistant siren control for devices that expose python-kasa's Alarm module, including supported hubs. Select a supported sound, volume or duration and start or stop it locally.
- Native climate entities for thermostats that expose the public Thermostat module through a supported hub. Heating, current and target temperature, mode and device-reported limits are available without additional polling.
- Built-in lighting effects are available directly through supported Light entities. Existing select entities and IDs are retained.
- Configurable lock access-history interval from 10–3600 seconds (default 120). Reads remain part of the normal state poll; failed history reads back off at least 600 seconds.
- Cached connection health diagnostics and optional disabled-by-default diagnostic sensors for last successful poll, result, duration and consecutive failures. A retained last-known lock state is marked stale in the health data.

- Native camera live view and cached snapshots for direct-connected devices exposing an RTSP endpoint; configure a separate local camera account through the integration's options. Supported privacy control uses the local Camera module.
- Native vacuum entities for devices exposing the Clean module, including supported start, pause, return to dock, fan speed and status.
- Explicit energy-history import for devices exposing daily consumption statistics, using a separate Recorder statistic and completed calendar-day totals. Repeated imports update the same statistic without adding duplicate consumption.

### Fixed

- Lock recovery now retains DHCP hints across entry reloads and accepts matching known MAC discovery hints when a device ID is absent. Scans default to enabled unless previously disabled, are scoped to a real adapter or configured private /24 or smaller and back off from five minutes to one hour. An authenticated exact owner lookup is available after relevant incomplete discovery or a signed identity read; an owner MAC is a hint, not signed proof.
- On a uniquely matched relocation candidate, explicit HTTP 403 may trigger owner-authorized session renewal when saved authorization is available. A signed read of the exact lock and model must succeed before the new session and address are adopted. Invalid signatures never authorize renewal.
- Add a native local TPAP account-password transport, with SPAKE2+ device confirmation, authenticated AES-CCM requests, bounded password derivation and no automatic replay of failed writes. Existing supported SMART devices can use native entities through the same python-kasa capability layer. TLS uses normal certificate validation or an explicitly supplied certificate fingerprint.
- Negotiate AES-256-CCM and ChaCha20-Poly1305 in addition to AES-128-CCM; support explicitly selected, user-supplied setup passcodes and shared tokens where advertised. Mixed PAKE advertisements no longer block account-password login.
- Admit chime, sensor and thermostat device types when the existing local protocol and capability modules support them; discover SMART.TAPOCHIME.
- Existing SMART entries that move to TPAP can reauthorize in place; device identity, history and automations are preserved. TPAP owner authorization is kept in private storage rather than ordinary configuration entry data.
- Reciprocal DHCP or exact discovery hints permit signed lock address swaps; an occupied address cannot trigger session renewal. Missing saved sessions can be recovered at a uniquely matched address using the saved owner account, only committing the address after signed verification. Exact authenticated owner MAC records can populate a missing registry MAC after a signed identity read.

### Upgrade notes

Existing entries, sessions, calibration, entity identities and the ten-second polling floor are preserved. Generic feature entities remain alongside native entities to avoid breaking automations.

### Known limitations

New native platforms, energy import and recovery changes need physical hardware qualification. Camera streaming requires a model that exposes RTSP and separate local credentials; hub-child video and proprietary camera events are not supported. Energy history requires actual daily statistics, an hourly-aligned device time zone and Home Assistant Recorder; hourly consumption is not reconstructed. The statistic is separate from live consumption; do not count both as the same energy source. TPAP supports account passwords plus explicitly supplied setup passcodes and shared tokens on compatible wire implementations; it does not provision Wi-Fi or issue tokens. These new modes need physical firmware qualification. Device-attestation-certificate modes are not implemented. A private TLS certificate needs an independently verified fingerprint. TPAP, reciprocal swaps and missing-session recovery require physical model/firmware qualification. Ambiguous or unsigned lock candidates still require manual repair.

## 0.8.8

### Added

- Per-device polling can be configured from 10 to 300 seconds. The ordinary device default is now 10 seconds; locks retain their 30-second default. Existing shorter intervals are clamped. Scheduled and manually requested state refreshes share a per-device rate limiter, including after a config-entry reload; failed polls also observe the minimum.
- Legacy Kasa motion switches now expose Motion inactivity timeout in milliseconds (5000–1800000), when the device reports the native PIR timeout. It controls the switch's hardware lighting behavior, not the Home Assistant motion binary sensor.
- Safe restart restarts a supported PIR switch, waits for it to return, verifies its identity and rearms the PIR only if it was enabled before restart. The ordinary Restart button is unchanged.
- An optional per-device Recycle legacy PIR connection after polling setting closes the XOR TCP socket after successful polls without discarding cached features. Off by default; not applied to non-PIR, KLAP or lock devices.

### Fixed

- Preserve child outlet registration on Home Assistant versions that still use the older identifier-based parent-link API, while retaining the registry-ID API on newer versions. Existing device and entity identities are unchanged.

### Upgrade notes

Update through HACS and restart Home Assistant. Existing configuration, sessions and entity identities are retained. To try connection recycling, open the motion switch's Tapo Local configuration options and enable it explicitly.

### Known limitations

The new maintenance behavior requires physical confirmation on each affected model and firmware. Connection recycling is experimental and may worsen stability; it is not a verified cure for ES20M or KS220M lockups. The Kasa app's Smart Control rules may reset the hardware timeout. A failed safe restart reports an error; check the switch and restore PIR manually if necessary.

Thanks to [CrazyCoder](https://github.com/CrazyCoder/hass-tplink-pir-patch) for documenting the restart and polling behavior. Tapo Local implements these independently without modifying Home Assistant or python-kasa globally.

## 0.8.7

### Added

- Signed local door lock history through getDoorlockRecords, reported working on DL105 (US) firmware 1.0.12 by [@nemws1](https://github.com/nemws1) in [#31](https://github.com/gigabytegrove/tapo-local/issues/31). Includes fingerprint and credential labels, keypad, app, manual and Alexa activity where reported.
- Last unlock credential, last lock time and last lock activity sensors; access events include the reported credential label and record index.
- [@nemws1](https://github.com/nemws1) confirmed failed fingerprint attempts (wrong-try code 0) in [#31](https://github.com/gigabytegrove/tapo-local/issues/31). Fingerprint failures and keypad wrong-try alarms (code 1) appear as failed access; unknown alarms remain generic.
- New Last alarm sensor reports the latest alarm description and available timestamp, record index, method, result and alarm codes. Recent history and access events include alarm details. Last access result shows the most recent known result; unknown alarms do not fabricate a success or failure.
- DL105 doorbell history: [@nemws1](https://github.com/nemws1) confirmed five records with task type 3 and record fetch type 4 in [#31](https://github.com/gigabytegrove/tapo-local/issues/31). The normal signed fetch type 7 read already returns these. This release maps this exact DL105 pair to the existing doorbell event, Last doorbell ring timestamp and recent history; other numeric pairs remain unknown. Diagnostic summaries include the record fetch type.

### Changed

- All supported DLKLAP locks try the native signed read automatically, retaining the previous candidate methods as fallback. History errors cannot renew the session or interrupt bolt control. Stale history entities become unavailable until a successful read.
- Recent history is bounded to 25 records; no startup event replay. Repeated records are deduplicated by device record index and timestamp where available.

### Validation

- The final beta passed 666 automated test executions across three supported python-kasa versions, as reported in [#31](https://github.com/gigabytegrove/tapo-local/issues/31#issuecomment-8175753840).
- Community hardware confirmation of the corrected DL105 doorbell recognition completed issue #31.

### Upgrade notes

Update to 0.8.7 through HACS and restart Home Assistant. Existing stable and beta users can upgrade without re-pairing or additional permission. Existing entries, entity IDs and lock control safety policies are retained.

### Known limitations

DL105 (US) firmware 1.0.12 access history and corrected doorbell recognition were confirmed on physical hardware by [@nemws1](https://github.com/gigabytegrove/tapo-local/issues/31#issuecomment-8188435796). Other DLKLAP models may reject the history request. Polling is every two minutes when supported and may miss records outside the device's returned window. The keypad alarm indicates too many failed attempts, not individual PIN failures. Other models and unknown task/alarm codes are not inferred as a visitor press. Friendly credential labels can be stored by Home Assistant Recorder; PINs and biometric templates are not requested.

## 0.8.6

### Fixed

- Updated child device registration to use the Home Assistant
  parent device registry ID instead of deprecated via_device.
- Explicitly restricted child-specific entity identity prefixes
  to child devices, preserving canonical parent entity keys.

### Compatibility

- HS300 hardware 2.0 community confirmation: existing XOR
  entries recover over KLAP and fresh installation works.
- Added regression coverage for supported KLAP protocol families.
- Reviewed existing capability-driven support for KS240,
  KP200 and KL400. Physical KLAP qualification remains pending.
- Legacy XOR support and existing lock transports are retained.

### Upgrade notes

Update through HACS and restart Home Assistant. Do not remove
or re-add existing devices solely to change their transport.

Existing duplicate parent entities require further registry
identity confirmation before automatic reconciliation can
be performed safely. No entity or recorder history is deleted.

## 0.8.5

- Added standard Tapo DLW10 smart lock support through the existing DLKLAP backend (#29).
- Extended model recognition and access-record eligibility.
- Physical DLW10 hardware confirmation remains pending.

Release notes tell you what changed, what to do after updating, and what is still limited. New releases use their matching changelog section as GitHub release notes. [See all public releases](https://github.com/gigabytegrove/tapo-local/releases).

## 0.8.4

This release strengthens lock security, asks you to sign in again when your TP-Link password changes, and makes energy readings usable in the Energy dashboard.

### Security

- The request that obtains a lock's control key now verifies TP-Link's certificate. Earlier versions did not, so someone able to intercept that connection could have read your account token and the lock's key. TP-Link uses its own private certificate authority for this service; Tapo Local now includes that one certificate and trusts it only there.
- Once a lock has sent a correctly signed reply, unsigned or altered replies from it are refused, including after a restart. Previously only experimental locks were checked.
- Removing a device now deletes its saved TP-Link credentials and local session.

### Fixed

- When TP-Link refuses the saved account, Home Assistant asks you to sign in again. Locks no longer retry a refused password on every poll, which could lock your account. Plugs, switches and lights that use authenticated local control also ask again.
- After any other failed lock renewal, Tapo Local waits 1 to 15 minutes before trying TP-Link again.
- Lock polling no longer writes to disk twice per poll. Progress is saved at most every 15 minutes, and always when Home Assistant stops or the entry unloads.
- A truncated reply from a lock is treated as a missed poll instead of an unexpected error.
- Power, energy, voltage and current sensors now have the correct type, so energy sensors can be selected in the Energy dashboard.
- Light transitions requested by automations are now passed to the light. Some Tapo lights ignore them.

### Upgrade notes

Update through HACS and restart Home Assistant. No device needs to be removed or added again, and entity IDs do not change. Home Assistant may show a one-time notice that the state class of an energy sensor changed; follow its prompt.

If you removed a lock in an earlier version, its saved credentials may still be in your configuration folder as `.storage/tapo_local.dl100_session.*`. Delete files there that do not belong to a lock you still use, with Home Assistant stopped.

### Known limitations

- The certificate check was tested against TP-Link's live service. The other lock changes were tested with simulated locks and still need confirmation on physical locks.
- If a DL100 or DL130 never sends a correctly signed reply, it keeps working as before and one warning is logged. Please report it.
- After a power failure, a lock may need one automatic renewal through TP-Link's service.

## 0.8.3

This release restores Kasa plugs and power strips, such as the HS300, that stop accepting the older local protocol and keep only authenticated local control (KLAP). Existing entries are repaired in place, so you do not need to remove and re-add the device.

### Fixed

- When a device closes its legacy interface (TCP 9999) but still offers KLAP, Tapo Local now updates the existing entry instead of retrying a refused connection forever. Entity IDs, names, history and automations are kept, and each outlet remains individually controllable.
- If another of your devices is already authorized over KLAP with the same TP-Link account, the change happens automatically using that saved authorization. Otherwise, Home Assistant asks for your TP-Link account credentials.
- **Reconfigure**, or adding the device again by its address, now repairs the existing entry instead of failing or creating a duplicate.
- An entry no longer controls a different Kasa device that has taken over its old IP address.
- Diagnostics can now be downloaded for an entry that failed to set up.

### Changed

- Setup now gives separate messages for an unsupported device family, a supported device without a usable local protocol, and a different device at the address.
- Plugs, switches, lights and strips now store their MAC address and register it with Home Assistant. When Home Assistant sees the device at a new IP address, Tapo Local verifies it and updates the entry. Existing entries gain this after their next successful connection. Lock behavior is unchanged.
- Setup errors and diagnostics show the last four digits of the MAC address so that identical devices can be told apart. The full address appears on the device page but is kept out of files you may share publicly.
- Devices that report no stable identity are no longer added using only their IP address.

### Upgrade notes

Update through HACS and restart Home Assistant. No device needs to be removed or added again. If an affected strip asks for attention, open **Settings → Devices & services**, select the Tapo Local prompt, and enter the TP-Link account that owns the device. The password is used only for local verification and is not stored.

### Known limitations

- This was tested with a simulated HS300 in Home Assistant. Confirmation on physical HS300 hardware is still needed.
- If a device was already deleted from Home Assistant, add it again by IP address.

Thanks to [@KelleyAB](https://github.com/KelleyAB) for the detailed report in [#24](https://github.com/gigabytegrove/tapo-local/issues/24).

## 0.8.2

### Fixed

- Allow Kasa plugs and power strips that report the `IOT.SMARTPLUGSWITCH` family to be added over KLAP ([#24](https://github.com/gigabytegrove/tapo-local/issues/24)).

### Upgrade notes

Update through HACS and restart Home Assistant. Existing entries that still use the older local protocol are not converted by this version; use 0.8.3 or later.

## 0.8.1

This maintenance release fixes static entity icons that could make a device appear to be on or locked even when its actual state was different.

### Fixed

- Allow Home Assistant to choose state-dependent icons for lights, switches, fans and locks rather than overriding them with fixed icons.
- Prevent inherited python-kasa feature icons from overriding native state icons for switches (including child outlets) and binary sensors (including motion). Diagnostic and other non-binary feature icons are retained.
- Thanks to [@nemws1](https://github.com/nemws1) for reporting and isolating the issue in [#20](https://github.com/gigabytegrove/tapo-local/issues/20).

### Upgrade notes

Update through HACS and restart Home Assistant. Existing entities, automations, configuration, saved sessions and lock calibration remain unchanged. No re-pairing is required. If you manually customized an entity icon in Home Assistant, remove that customization to use the native icon.

## 0.8.0

This release expands Tapo Local's smart-lock support, improves local connection reliability, and introduces a new framework for retrieving lock access records directly through Home Assistant.

### New device support

- Added support for the Tapo DL130.
- Added DL105 and DL110 lock integration, with community-confirmed physical operation on the DL110.
- Added guided lock-state calibration for models that require it.
- Removed the separate experimental lock-control authorization requirement.

### Access records and history

Added automatic local access-record polling for the DL100, DL105, DL110 and DL130.

Where supported by the device and firmware, Tapo Local can expose:

- Last unlock method and associated user.
- Last unlock timestamp.
- Successful and failed access attempts.
- Fingerprint, keypad, manual, app and palm-vein access methods.
- Up to 25 recent access records.
- Native Home Assistant access events for automations.

The new access-record capabilities still require hardware confirmation across supported models and firmware versions. Unsupported access records remain unavailable rather than being fabricated. Fingerprint enrollment and credential management remain in the Tapo app.

### Reliability improvements

- Improved automatic local-session renewal.
- Added optional automatic IP address recovery for all four supported lock models.
- Improved authenticated device identity verification.
- Improved physical lock-state verification following commands.
- Preserved existing lock calibration when a device changes its IP address.
- Expanded privacy-safe diagnostics and access-record handling.
- Improved device-name decoding during account selection.
- Extended the bounded python-kasa dependency range to include 0.13.x, which Home Assistant 2026.12 uses.
- Renamed the shared lock backend and authorization modules to reflect the DLKLAP protocol used by DL100, DL105, DL110 and DL130. Existing configuration, stored credentials, session keys and entity identities remain unchanged.

### Upgrade notes

Existing stable and beta users can update through HACS normally and restart Home Assistant.

- Keep existing configuration entries, device identities, saved sessions and calibration.
- HACS users update and restart normally. Manual upgrades must replace the complete integration code directory rather than merge files; do not modify `.storage`.
- Previously calibrated locks do not require re-pairing or recalibration.
- DL105 physical operation, session renewal and automatic address recovery still need additional hardware confirmation.
- See [access-record qualification](https://github.com/gigabytegrove/tapo-local/blob/main/docs/LOCK_ACCESS_RECORDS.md) for supported data and limitations.

### Community contributions

Special thanks to [@bissli82](https://github.com/bissli82), [@momoz](https://github.com/momoz), [@psilves1](https://github.com/psilves1) and [@mballoni](https://github.com/mballoni) for their contributions, hardware testing and feedback.

Please continue reporting device compatibility and issues through [GitHub Issues](https://github.com/gigabytegrove/tapo-local/issues).

Thank you for supporting Tapo Local and local-first Home Assistant integrations!

## 0.7.11-beta.3

I previously released Beta 3, noticed an error in the build, and pulled it back. This is the corrected Beta 3 release, published again under the same version number. If you installed the original Beta 3, redownload this release manually through HACS and restart Home Assistant.

### WARNING — DEVELOPMENT / TESTING ONLY

DL105 and DL110 lock support is experimental and intended for development and testing only. It is not production-ready. Test lock and unlock with the door open and physical access to the lock. Do not rely on these devices in security-critical automations. Report all issues in [issue #8](https://github.com/gigabytegrove/tapo-local/issues/8).

### Fixed
- A calibrated DL105/DL110 exposes its normal lock entity without a second experimental-control opt-in. Existing saved calibration and sessions remain usable, including entries with the old option set to false.
- Preserve @psilves1's authenticated DL110 device-info correction; use the same identity read for DL105 when its status responses lack evidence. Check identity before the requested command, then verify its physical result using signed status reads without repeating the entire preflight.
- Renew an expired local session on the initial command read when the existing owner credentials are available. Never automatically replay an uncertain physical command.
- Expose the existing optional automatic IP recovery to DL105/DL110. Require a verified saved-session device identity before changing the address; keep calibration tied to the device ID/model rather than its IP.
- Remove the obsolete experimental-control checkbox and contradictory help text. Keep DL100/DL130 control behavior unchanged.

### Upgrade notes
- Redownload `v0.7.11-beta.3` in HACS and restart. Keep existing entries and private sessions. Previously calibrated locks require no second authorization or recalibration. Complete calibration through Configure if it was skipped.
- DL105 and DL110 remain experimental; DL110 physical operation was verified with the contributor patch, not this complete build. Hardware qualification of session renewal and automatic recovery remains outstanding. Report results in issue #8.

### Community contributions
- Thanks to [@psilves1](https://github.com/psilves1) for the hardware-tested identity correction and [@momoz](https://github.com/momoz) for the original reference implementation.

## 0.7.11-beta.2

### Added
- Opt-in experimental DL105/DL110 lock and unlock commands, with identity checks, authenticated responses, bounded physical-state verification and no automatic command replay.
- Initial-setup calibration and stricter owner-account ID/MAC matching.
- Privacy-safe experimental lock diagnostics and hardware testing instructions.
- Experimental DL105 discovery and read-only polling on the shared DLKLAP backend.
- Owner-confirmed DL105/DL110 lock status calibration through Configure, with repeatable physical observations and identity-bound persistence.
- A normal calibrated lock status sensor and fresh-only raw bolt status reporting for experimental locks.
- Opt-in automatic lock address recovery for DL100 and DL130. After three connection failures during normal polling, or a connection failure at startup, the integration can look for the same saved device ID within a bounded private IPv4 network.
- A new recovery network option accepts an explicit private /24 or smaller CIDR for routed IoT networks. Leaving it blank uses an eligible Home Assistant adapter containing the old address. No large network sweeps or legacy TCP probes occur during automatic recovery.
- Recovery verifies a candidate with the existing local session, authenticated response signatures and an exact device ID before updating the existing entry. The candidate path never sends bolt commands or starts cloud authorization.

### Changed
- Use Home Assistant's options-flow reload mechanism instead of an entry-wide update listener. Automatic address changes do not require recreating or reloading the entry; manual reconfiguration continues to use the existing explicit reload flow.

### Safety and limitations
- Experimental and disabled by default. Real DL100/DL130 identity and response signature compatibility have not yet been verified for this path. Missing or ambiguous discovery IDs, missing authenticated IDs, invalid signatures, expired sessions, or unavailable candidates leave the address unchanged.
- Existing transient connection grace behavior is unchanged. DL105 and DL110 default to read-only and are excluded from automatic recovery. Experimental bolt control is opt-in and not production supported. Calibration alone never enables commands. Other Tapo and Kasa devices retain manual reconfiguration.
- Automatic recovery does not currently run after protocol/authentication errors, and does not renew a session at an unverified new address.

### Upgrade notes
- Preserve existing config entries and saved sessions. Back up Home Assistant before testing the nightly, then enable automatic recovery for a test lock in its integration options.
- See [automatic address recovery testing](docs/LOCK_ADDRESS_RECOVERY.md). Use manual Reconfigure if verification fails.

### Community contributions
- Thanks to [@momoz](https://github.com/momoz) for the DL110/DL105 reference patches and hardware observations in [issue #8](https://github.com/gigabytegrove/tapo-local/issues/8).

## 0.7.11-beta

### Added
- Nightly development build combining the DL130 contribution and experimental DL110 qualification.
- DL130 uses the existing DLKLAP backend for discovery, account selection, session setup, polling and lock/unlock. Preserve the configured model when running info omits it.
- DL110 discovery requires explicit DLKLAP over HTTP port 80. Setup attempts existing owner-account authorization; read-only polling exposes raw lock status and attempts battery reporting.

### Fixed
- Decode readable base64 lock names in the owner-account picker.
- Preserve existing DL100 behavior and saved sessions; separate experimental and verified models in account selection.

### Changed
- Remove legacy GitHub Actions workflows and their update configuration. Validate and publish locally.

### Safety and limitations
- DL130 physical setup, polling and bolt control were verified by the contributor; session renewal and independent hardware regression remain outstanding.
- DL110 is not yet physically verified. Bolt commands are disabled at the entity and backend layers; raw codes are not verified physical positions. HTTPS/AES variants are not supported by this experiment.
- Initial authorization and session renewal may require TP-Link cloud access.

### Community contributions
- Thanks to [@bissli82](https://github.com/bissli82) for the DL130 implementation and testing in [PR #13](https://github.com/gigabytegrove/tapo-local/pull/13).

### Upgrade notes
- Nightly testing only; back up Home Assistant, retain existing entries and sessions, and restart after updating.
- Select this prerelease in HACS once published. Add the DL130 or experimental DL110 by IP.
- See [DL110 qualification instructions](docs/DL110_EXPERIMENTAL.md) and [issue #8](https://github.com/gigabytegrove/tapo-local/issues/8). Remove only the experimental DL110 entry before returning to a version without the write guard.

## 0.7.10

### Security
- Remove raw exception contents from DL100 cloud owner reauthentication and session restoration error surfaces; preserve previous session state.
- Keep DL100 secrets in Home Assistant private storage; no device re-pairing or identity migration.
- Constrain python-kasa to the 0.11.x and 0.12.x families, avoiding uncontrolled future protocol upgrades.
- Add CodeQL and security-contract regression tests. Restrict privileged release workflows to successful first-party main pushes.

### Compatibility
- Add a Home Assistant Core 2026.11.1 import qualification job. Real hardware control and cloud provisioning require owner verification.

### Upgrade notes
- Use HACS to upgrade and restart Home Assistant. Preserve existing DL100 and switch entries; do not delete working locks.

## 0.7.9

### Fixed

- **Adding a second DL100:** The setup screen now finds the locks owned by your Tapo account before requesting a new encrypted connection. It no longer assumes an account contains only one lock.
- When the lock cannot be identified automatically, you can select it by its name and the ending of its device ID.
- Locks already registered in Tapo Local are hidden from the choices. Setup checks the chosen lock again before authorization.

### Upgrade notes

- Update through HACS and restart Home Assistant.
- **Do not delete a working DL100 entry.** Add the second lock using its own IP address and choose the correct lock when prompted.
- Your existing entries, saved local lock sessions, and entity IDs are not migrated or reset.

### Known limitations

- Creating a new DL100 encrypted session still requires TP-Link's owner-account authorization service. Automated tests do not prove that the cloud service accepts every firmware or account.

## 0.7.8

### Fixed

- Blocked setup attempts that would add an already registered lock or switch a second time.
- Added a clearer error for control-key code 15033, which can mean an owner-account mismatch or a handshake challenge that is no longer valid.

### Security

- Checks malformed control-key replies without printing passwords, tokens, or full cloud responses in the logs.

### Upgrade notes

- Keep your existing entries. Use **Reconfigure** if a device's IP address changes.

## 0.7.7

### Added

- Finds Home Assistant's enabled network addresses and subnet masks automatically when the discovery field is empty.
- Lets you scan another private network such as 172.20.0.0/16. You do not enter a subnet mask separately.
- Uses an additional TCP port 9999 check for legacy Kasa switches that do not answer UDP discovery.

### Fixed

- No longer uses a DL100's IP address as a substitute for its TP-Link cloud device ID.
- Makes DL100 errors more specific: login, finding the lock, obtaining a control key, or completing the local encrypted connection.
- Added a brief wake check for sleeping DL100 locks before starting a handshake.

### Known limitations

- Scanning a large network takes several minutes, and router/firewall rules may still block discovery. Enter the device IP address manually when necessary.

## 0.7.6

### Added

- Allowed private IP ranges such as 172.20.0.0/16 in the network discovery field.
- Added scan progress, bounded request rates, and a limit on devices kept from one scan.

### Fixed

- Hides devices that are already configured by their stored address or device ID.
- Keeps manual IP setup available.

## 0.7.5

### Added

- Added on-demand discovery for compatible devices on the local broadcast network.
- Shows found devices by name, model, and IP address, and skips devices already registered.

### Known limitations

- The first broadcast scan could miss devices on separate VLANs. Later releases added CIDR and adapter-based scanning.


## 0.7.4

### DL100 IP changes and expired-session recovery

- Fixed Reconfigure failing permanently when a DL100 rejects an expired saved DLKLAP session at its new IP address.
- Reuse the existing privately saved owner account and authorized device ID to refresh the encrypted LAN session at the **new** address; never attempt cloud provisioning for a simple connection timeout.
- Add a dedicated owner-reauthorization step when credentials were not retained or automatic renewal fails.
- Keep the previous IP and private session untouched if the new device cannot be verified, credentials fail, or the device ID does not match the original entry.
- Recover old in-progress DL100 session-import flows by offering fresh authorized credentials instead of stranding users on a rejected import.
- Expand simulated regressions for expired sessions, missing credentials, failed renewal, mismatched identity, unchanged settings and connection errors.

## 0.7.3

### Reconfiguration and Home Assistant compatibility

- Added a native Reconfigure screen for updating a configured device's IP address or hostname without deleting its Home Assistant entry or recreating entities.
- Preserved polling options, existing local protocol parameters, stored credential hashes, and private DL100 sessions.
- Verified the new device's identity before accepting a changed address; unreachable, unsupported or mismatched devices do not overwrite the original host.
- Added regression coverage for XOR, SMART/KLAP and DL100 address changes, IPv4/IPv6 input, authentication and failed connections.
- Set python-kasa minimum version to 0.11.0.1 for Home Assistant compatibility and future Home Assistant-managed upgrades; removed the redundant explicit cryptography requirement from the manifest.

## 0.7.1

### UI clarification

- Clarified that the Tapo DL100 does not provide a fully local method to create its DLKLAP session.
- The setup UI now explains that the owner account credentials are entered once and stored privately in Home Assistant so the user is not prompted again.
- The UI now explicitly states that normal status, lock, and unlock actions are sent directly from Home Assistant to the lock over the local network.
- The UI also explains that Home Assistant may briefly use the stored credentials in the background if the DL100 later invalidates its session and a fresh session must be created.


## 0.7.0

### DL100 automatic session provisioning

- Replaced the manual-session workflow with automatic DLKLAP provisioning for normal DL100 setup.
- DL100 setup now asks once for the TP-Link/Tapo owner account credentials and creates the authorized session itself.
- Owner credentials, device ID, terminal UUID, and DLKLAP session material are moved into Home Assistant private storage.
- HTTP 403 or an unusable encrypted session automatically triggers one serialized fresh-session provisioning attempt and retries the original operation.
- Normal DL100 status, lock, and unlock traffic remains direct LAN traffic.
- TP-Link cloud access is used only to obtain the token/account information and per-session control key required by the verified DLKLAP protocol.
- A successful fresh setup deletes any legacy manual session-import file left by older releases.


## 0.6.4

### DL100 local recovery

- HTTP 403 now triggers a bounded, LAN-only DLKLAP sequence resynchronization sweep before Tapo Local gives up on the session.
- Sequence probes use exponentially increasing candidates so stale sessions can catch up without thousands of requests.
- Failed network requests and rejected sequence probes are no longer persisted as known-good state.
- Only a response that is accepted by the lock and successfully decrypted is checkpointed.
- No TP-Link cloud account, token, or control-key API is used by this recovery path.


## 0.6.3

### Changed

- Removed the cloud-assisted DL100 authentication path introduced in 0.6.1.
- Tapo Local remains local-only and does not request or store TP-Link/Tapo cloud account credentials.
- DL100 persistent local reauthentication remains a release-blocking issue until a durable local authorization artifact can be derived or recovered without TP-Link cloud access.


## 0.6.0

### DL100 reliability overhaul

- Added native DLKLAP session provisioning for Tapo DL100.
- DL100 setup now accepts the owner Tapo account credentials and creates a fresh authorized session automatically.
- Owner credentials, terminal UUID, device ID, and session material are moved into Home Assistant private storage after setup.
- HTTP 403 and DLKLAP decryption/session failures automatically trigger one serialized fresh-session reauthentication and retry.
- Normal lock/unlock and status requests remain local after the session handshake completes.
- Removed the requirement to manually maintain a session-import JSON file for normal DL100 setup.
- Changed sequence persistence so an uncertain transport failure is not checkpointed as a known-good sequence state.


## 0.5.5

### Fixed

- Re-adding a previously configured DL100 now automatically searches Tapo Local's orphaned private Home Assistant session stores.
- Each recovered DLKLAP session is cryptographically verified against the supplied lock before reuse.
- A verified orphaned session is migrated into the new config entry and the obsolete private store is removed.
- Manual `tapo_local_dl100_session_import.json` is now only required when no reusable prior Tapo Local session exists.


## 0.5.4

### Fixed

- DL100 transient LAN poll failures no longer make the entire device immediately unavailable after a single missed request.
- Tapo Local retains the DL100's last-known-good state for up to two consecutive connection failures, then marks it unavailable on the third consecutive miss.
- DL100 protocol/session failures still mark the device unavailable immediately rather than being masked as transient connectivity.
- Added explicit warning, error, and recovery logging for DL100 local polling so intermittent failures are visible in Home Assistant logs.
- Corrected the coordinator display name to Tapo Local.


## 0.5.3

- Corrected the product name capitalization throughout the repository and Home Assistant metadata from `TAPO Local` to `Tapo Local`.


## 0.5.0

### Added

- Expanded legacy Kasa IOT/XOR support beyond KS200/KS200M to compatible plugs, wall switches, dimmers, power strips, bulbs, and light strips supported by python-kasa 0.10.2.
- Added authenticated local SMART support for supported Kasa/Tapo plug, switch, bulb, and hub families using exact targeted-TDP transport metadata.
- Added one-time local credential verification for SMART devices.
- Added private Home Assistant storage for reusable python-kasa credential hashes; plaintext passwords are not retained.
- Added native Home Assistant light entities for compatible bulbs, light strips, and dimmers.
- Added native Home Assistant fan entities for fan-capable devices such as KS240.
- Added child-device/entity support for multi-outlet power strips.
- Added H100/KH100/H200 hub support with child sensor entity mapping.
- Added motion, contact, water-leak, battery, temperature, and humidity device-class mappings for common hub children.
- Added SUPPORTED_DEVICES.md.

### Changed

- Product branding is now consistently **Tapo Local** in Home Assistant, HACS metadata, and repository documentation.
- Existing integration domain remains tapo_local for upgrade compatibility.
- Device support is capability/transport driven rather than a KS200/KS200M model whitelist.
- Diagnostics now redact credential hashes and DL100 session/authentication material.

### Preserved

- KS200 and KS200M existing behavior and entity identities.
- DL100 local DLKLAP runtime, persistent private session storage, and physically verified lock/unlock support.
- Deterministic local transport policy with no cloud-control fallback.

### Not yet advertised

- Cameras and doorbells
- Robot vacuums
- Thermostat/climate devices
- S200B/S200D live button-press event streams

## 0.4.6

- Added verified DL100 physical lock/unlock write handling with post-command state verification.
- Preserved and advanced the persistent private DLKLAP session sequence.
