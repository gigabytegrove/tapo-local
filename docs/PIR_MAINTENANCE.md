# Legacy Kasa PIR maintenance

Applies to legacy XOR/TCP devices with an initialized python-kasa IotMotion module, including compatible KS200M and ES20M switches. KS200M basic support is hardware verified; these new operations need physical validation. Other protocol families are unaffected.

- Motion inactivity timeout: enter a whole number of milliseconds from 5000 to 1800000. This configures the hardware Smart Control behavior, not the motion entity's state duration. The Kasa app may overwrite it.
- Safe restart: use this instead of ordinary Restart if PIR becomes disarmed after a reboot. It sends one reboot, waits up to 120 seconds for the same MAC to respond, and toggles PIR off and on only if it was initially enabled. Do not press repeatedly. If an error occurs, check the switch and manually restore PIR as needed.
- Connection recycling (experimental): enable through the device's Tapo Local Configure options only when investigating legacy motion-switch polling problems. Off by default. It closes the XOR TCP connection after a successful poll, under the protocol query lock. It does not change poll cadence or prevent every firmware freeze. Disable it if reliability worsens.

Motion reporting remains polled. The per-device polling interval is configurable from 10 to 300 seconds. Existing shorter intervals are clamped to 10 seconds, and requested state refreshes respect the same hard minimum. No global monkey-patches, new cloud services, credentials or changes to other devices are introduced.

## Hardware validation

Check the timeout read/write and observe whether Smart Control retains it. With PIR enabled, press Safe restart once and verify the switch comes back and detects motion; repeat with PIR disabled and confirm it stays disabled. Compare stability with recycling disabled and enabled over several days on the affected firmware. Report the model, firmware, polling interval and sanitized diagnostics; do not post MACs or credentials.

Reference: [CrazyCoder's independently maintained PIR patch and firmware observations](https://github.com/CrazyCoder/hass-tplink-pir-patch).
