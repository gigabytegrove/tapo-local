# Device customization and onboarding (0.9.0)

Open **Settings → Devices & services → Tapo Local → Configure** for the device you want to customize. Existing entries retain their identities, sessions, calibration and entity registry records.

## Polling and preferences

| Preset | Interval |
|---|---:|
| Responsive | 10 seconds |
| Balanced | 30 seconds |
| Battery Saver | 120 seconds |
| Custom | 10–300 seconds |

These are selectable presets, not automatic changes to existing schedules. All scheduled and requested state polls continue to share the ten-second quiet-period gate, including across configuration reloads. Optional failure backoff increases that quiet period up to five minutes after failed polls. Home Assistant's coordinator debounces requested updates and staggers scheduled refreshes; hub children share their parent coordinator.

Restore default preferences clears the poll, supported history, recovery and legacy PIR preferences without deleting device credentials, registry identities, calibration, or customizations. Copy preferences is available only between different entries reporting the same model, device type, family and transport. It copies the polling interval and applicable history/PIR preferences, never credentials, addresses, recovery scope, or calibration. Recovery and transport-specific settings appear under Advanced settings.

Use **Visible configuration and diagnostic entities** to hide or show optional entities without deleting or disabling them. This preserves automations. To activate a diagnostic entity that is disabled by default, enable it in Home Assistant's entity registry.

## Add multiple devices

Scan a verified private LAN or configured routed subnet. Filter by name, model, IP address, advertised family/type or advertised transport. Already configured devices are excluded by address or stable identity. A discovery result is a candidate, not proof of identity.

Select one device or up to 32 devices for sequential setup. Optionally enter your TP-Link account credentials once for compatible AES/KLAP devices. Those credentials are reused only during that requested batch, not saved as a global account. Individual normal setup still verifies device identity and authorization. TPAP passcodes, certificate pins and lock owner authorization remain device-specific. Any devices that need further input appear as pending discovery flows in Devices & services. The batch reports added, pending and skipped counts; it does not overwrite an existing configuration or retry failed passwords on the same device.

## Device controls

Supported features are mapped to native switches, numbers, selects, buttons, sensors, binary sensors and light, fan, lock, siren, climate, vacuum and camera platforms. The device-reported feature inventory controls which settings appear; no model-name guess creates an unsupported control. Existing generic entities are preserved.

Examples, **only when the device and local backend expose the feature**:

- Power-on behavior, LED and dimming settings, electrical and energy readings.
- PIR state, sensitivity, inactivity timeout and supported PIR maintenance.
- Lighting effects and color/brightness controls.
- Hub alarm tone, duration and volume; thermostat mode and temperature limits.
- Vacuum modes, supported fan speed and other exposed maintenance features.
- Firmware and hardware revision on the device page when reported; firmware availability/check actions where exposed by python-kasa.

Numerical controls refuse non-finite or out-of-range values, choices must be advertised, and generic read-only features cannot be written. Identify actions are not fabricated: an identify button appears only if the backend exposes that action. Lock configuration commands such as auto-lock delay and sound are not exposed unless a documented, verified local capability exists. The operational lock and access-history guards are unchanged.

The setup and options UI, repair messages, new diagnostic entity labels, and lock-trigger labels are translated into English and Spanish. Dynamic feature names come from the backend and may still appear in English.

## Automation and troubleshooting

Home Assistant provides native device actions and state triggers/conditions for standard entity platforms. Tapo Local additionally exposes device triggers for newly observed lock activity, access failure and alarms, plus the confirmed DL105 doorbell event. Initial or restored history is not replayed; trigger events contain only the Home Assistant device identifier and the event kind.

Use the Configure maintenance action **Test connection** or enable the optional Test connection diagnostic button. Tests follow the same rate limit and report success only after successful communication. For devices exposing reboot, the Configure restart action requires explicit confirmation. Existing restart buttons and automations retain their behavior. Supported legacy PIR devices use the guarded safe restart operation. No restart is automatically repeated.

Optional diagnostics show connection protocol, outcome, recent latency, last successful poll, failures, and last address recovery for locks. Five consecutive communication failures create a repair; successful communication clears it. Use Home Assistant's existing reauthorization and reconfiguration flows to resolve the underlying cause. Use **Start troubleshooting trace (15 minutes)** to capture up to 128 normal poll summaries in memory, with timestamps, outcome and duration only. Download diagnostics before expiry; no extra device traffic, raw payloads, or credentials are collected. Expired summaries are discarded on the next poll or diagnostic request, and a reload clears the trace. The diagnostic download includes bounded metadata and capability names, not raw untrusted device state. The explicit DL105 research probe, when applicable, runs inside a normal gated poll.

Physical hardware qualification is still required for new device/firmware capabilities. Do not test restart or protective settings on equipment where an interruption could cause damage.
