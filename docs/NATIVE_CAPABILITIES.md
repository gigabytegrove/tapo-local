# Native capabilities in 0.9.0 (development)

Tapo Local creates entities using initialized python-kasa capability modules, not guessed model support. No separate service or global patch is required.

- **Siren:** On compatible hubs, use Home Assistant's native siren actions to play and stop device-supported sounds. Select a tone, duration and normalized volume when the device reports those settings. Existing alarm entities remain.
- **Climate:** Compatible hub-connected thermostats expose heat/off, current and target temperatures, heating activity and device-reported range. Set heat mode explicitly before changing a target if the valve is off. Targets are whole degrees in the device's reported unit. Existing generic entities are retained.
- **Lighting effects:** The existing light entity exposes the device's built-in effect list and effect selection. Existing effect selects are preserved for automations.
- **Diagnostics:** Download diagnostics or enable the optional Connection status, Last successful poll, Poll duration and Consecutive failed polls diagnostic sensors. No extra device polling is performed. A stale cached lock state is distinguishable from a successful state read.
- **Lock history:** Configure 10–3600 seconds, default 120. History reads occur as part of normal state polling when due. They cannot exceed state-poll cadence and failed reads back off at least ten minutes.
- **Lock DHCP recovery:** A MAC is registered only from fresh, signed state matching the saved lock's identity and model. A registered MAC's DHCP update can be remembered for 15 minutes, then verified after repeated misses through the existing authenticated relocation path. It is not proof of identity and never triggers a separate scan or cloud login. The existing optional bounded network search remains unchanged. Locks that do not expose a verified MAC still use the existing recovery/reconfigure paths.
- **TPAP:** Unsupported advertised TPAP is identified explicitly. No experimental transport is installed or credentials transmitted through TPAP.

## Hardware checklist

Test siren tone, volume, bounded duration and stop; verify thermostat mode, limits, temperature unit and safe target changes; test supported light effects and ordinary brightness/on/off; move a lock with registered MAC to a different private address and confirm its original entities and session survive. Do not factory-reset or delete a working configuration for this test. Record the exact model, hardware and firmware versions, and redact credentials and full identities. Automated test results alone do not establish physical compatibility.
