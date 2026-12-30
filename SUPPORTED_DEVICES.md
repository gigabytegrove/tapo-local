# Supported devices

**For new users:** The table below distinguishes hardware verification from experimental support. Other models below are compatibility examples based on upstream python-kasa fixture data, not a guarantee that every hardware or firmware revision works. Home Assistant automatically installs the required python-kasa dependency (minimum 0.11.0.1).


Tapo Local is **capability-driven**. It does not maintain a brittle model whitelist for normal python-kasa devices.

A device is accepted when its locally detected protocol family and python-kasa device type map to a Home Assistant platform Tapo Local implements.

This document separates:

- **Tapo Local hardware verified** — physically tested directly with this project.
- **historical upstream python-kasa fixture examples** — models represented by historical python-kasa fixtures/support and handled by Tapo Local's implemented local transport/platform path.
- **Not yet advertised** — python-kasa may support the device, but Tapo Local does not yet provide the correct Home Assistant platform.

## Tapo Local hardware verified

| Model | Class | Transport | Status |
|---|---|---|---|
| HS300 (US, hardware 2.0) | power strip | IOT/KLAP | Community verified on 0.8.5: fresh setup, migration, outlet entities and energy monitoring (#24) |
| KS200 | wall switch | IOT/XOR TCP 9999 | Verified |
| KS200M | motion wall switch | IOT/XOR TCP 9999 | Verified |
| DL100 | smart lock | DLKLAP HTTP 80 | Verified, including physical lock/unlock |
| DL130 | smart lock | DLKLAP HTTP 80 | Verified, including physical lock/unlock (uses the shared DLKLAP backend) |
| DL105 | smart lock | Explicit DLKLAP HTTP 80 | Control after calibration; community-confirmed access history and doorbell recognition on US firmware 1.0.12 (#31) |
| DL110 | smart lock | Explicit DLKLAP HTTP 80 | Community verified corrected beta.3; control after calibration |

## Legacy Kasa IOT / XOR

Tapo Local explicitly connects the legacy IOT/XOR transport and lets python-kasa specialize the device from local sysinfo.

Supported Home Assistant classes include plug, wall switch, dimmer, power strip/outlet children, bulb, and light strip.

Known historical python-kasa fixture models in this path include:

### Plugs, outlets, switches, dimmers, and strips

- EP10
- EP25 legacy revisions
- EP40
- ES20M
- HS100
- HS103
- HS105
- HS107
- HS110
- HS200 legacy revisions
- HS210
- HS220 legacy revisions
- HS300
- KP100
- KP105
- KP115
- KP125
- KP200
- KP303
- KP400
- KP401
- KP405
- KS200
- KS200M
- KS220
- KS220M
- KS230

Multi-outlet devices are expanded into individual Home Assistant child devices/entities when python-kasa exposes child sockets.

### Bulbs and light strips

- LB100
- LB110
- LB130
- KL110
- KL110B
- KL120
- KL125
- KL130
- KL135
- KL50
- KL60
- KL400L5
- KL400L10
- KL420L5
- KL430

Bulbs, light strips, and dimmers are exposed as native Home Assistant light entities rather than generic number/switch controls.

## Modern Kasa/Tapo SMART devices

Some Kasa IOT plugs and strips, including HS300 hardware 2.0, use KLAP instead of legacy XOR. An existing XOR entry whose device drops TCP 9999 is moved to KLAP in place after Tapo Local verifies that it is the same device.

Tapo Local performs targeted local TDP discovery, preserves the device-advertised family/encryption settings, and connects through python-kasa using the exact AES/KLAP parameters.

Initial local authentication may require the TP-Link account credentials authorized for the device. Plaintext credentials are not retained after setup.

### Supported SMART families

~~~text
IOT.SMARTPLUGSWITCH (KLAP only)
SMART.KASAPLUG
SMART.KASASWITCH
SMART.KASAHUB
SMART.TAPOPLUG
SMART.TAPOBULB
SMART.TAPOSWITCH
SMART.TAPOHUB
~~~

### Known upstream-tested plugs, outlets, and power strips

- EP25 newer SMART revisions
- EP40M
- KP125M
- P100
- P105
- P110
- P110M
- P115
- P125M
- P135
- P210M
- P300
- P304M
- P306
- P316M
- TP15
- TP25

### Known upstream-tested wall switches, dimmers, and fan controls

- HS200 newer SMART revisions
- HS220 newer SMART revisions
- KS205
- KS225
- KS240
- S500
- S500D
- S505
- S505D
- S515D
- TS15

KS240-style fan control is exposed as a native Home Assistant fan entity. Light capability on multifunction devices is exposed separately as a light entity when python-kasa provides it.

### Known upstream-tested bulbs and light strips

- L430C
- L430P
- L510B
- L510E
- L530B
- L530E
- L530EA
- L535E
- L630
- L900-5
- L900-10
- L920-5
- L930-5

Supported capabilities are mapped to native light controls for on/off, brightness, color temperature, and HS color when the device exposes them.

## Hubs and hub-connected sensors

Tapo Local supports python-kasa SMART hub devices as local parent devices and maps supported children as Home Assistant child devices.

Known upstream-tested hubs:

- H100
- KH100
- H200

Known upstream-tested sensor children Tapo Local can map:

- T100 motion sensor
- T110 contact sensor
- T300 water leak sensor
- T310 temperature/humidity sensor
- T315 temperature/humidity sensor
- S210/S220 child switch capabilities when exposed by the hub

Typical child mappings include:

| Child capability | Home Assistant mapping |
|---|---|
| motion_detected | binary_sensor / motion |
| is_open | binary_sensor / opening |
| water_alert | binary_sensor / moisture |
| battery_low | binary_sensor / battery |
| battery_level | sensor / battery |
| temperature | sensor / temperature |
| humidity | sensor / humidity |

### Hub limitations

- S200B/S200D live button-press event streams are not advertised yet because the reference python-kasa fixtures do not provide the event behavior Tapo Local needs.
- KE100-style valves exposing the public python-kasa Thermostat module receive a native climate entity. Physical validation remains pending; a hub-compatible model alone is not proof of working valve control.
- Hubs exposing the Alarm module receive a native siren; tones, duration and volume use the device-reported features.
- H200 camera/video functions are not advertised; the hub/sensor path does not imply camera streaming support.

## Tapo DL100

The DL100 uses Tapo Local's native DLKLAP backend rather than historical upstream python-kasa fixtures.

Current verified behavior:

- local getLockStatus
- local getDeviceRunningInfo
- Home Assistant lock entity
- physical lock
- physical unlock
- post-write state verification
- battery sensor
- low-battery binary sensor
- persistent private DLKLAP session storage

Initial setup uses the original Tapo owner's credentials to authorize an encrypted local session. If your account contains multiple supported DL-series locks, setup lets you choose the correct lock when it cannot be matched automatically. Later lock commands use the local network; authorizing a new encrypted session still requires TP-Link cloud access.

## Tapo DL130

The DL130 identifies itself on the LAN as `SMART.TAPOLOCK` / `DL130(US)` and answers on HTTP port 80 with the same DLKLAP handshake as the DL100. Tapo Local therefore runs it on the shared DLKLAP backend: same setup flow, owner-account session authorization, entities and lock-state mapping (`lock_status` 0 = locked, 1 = unlocked).

Verified on a DL130(US): setup through the owner account, lock status, battery, low-battery warning, and physical lock and unlock from Home Assistant with post-write state verification.

Fingerprint and palm-vein enrollment, keypad credential management and the DL130 doorbell button are not exposed. Access-method recognition is conditional on recognized local access records.

## Tapo DL105 and DL110

0.8.0 includes normal Home Assistant lock and unlock after calibration on DL105/DL110 with explicit DLKLAP/HTTP port 80 discovery. Corrected beta.3 DL110 operation was physically confirmed by contributors; DL105 access history and doorbell recognition were subsequently confirmed in issue #31; broader control and recovery qualification remains open. Existing calibration and sessions are retained. See [qualification instructions](docs/DL110_EXPERIMENTAL.md).

DL105 (US) firmware 1.0.12 signed access history and corrected doorbell recognition were confirmed on physical hardware in issue #31 and are included in 0.8.7.

## Tapo DLW10

The DLW10 is supported through the shared native DLKLAP backend, including standard lock control, lock status, battery reporting and capability-dependent access records. Added in response to issue #29. Physical hardware confirmation is pending.

## Camera, doorbell, vacuum and energy history (0.9.0 development)

- Direct-connected cameras and video doorbells exposing the python-kasa Camera module and RTSP endpoint can provide native live view and snapshots with a separately configured local camera account. Hub child streams and proprietary visitor events are not implied.
- Robot vacuums exposing the Clean module can provide native state and supported actions.
- Energy modules with actual daily statistics can import completed-day kWh totals explicitly into a separate Recorder statistic.

These capabilities have automated coverage but are not yet physically qualified. Button-event remotes requiring live event delivery remain unsupported. TPAP devices using the supported SMART families and P-256/SHA-256 suite can be configured with account credentials or explicitly supplied device setup passcodes/shared tokens when advertised; model and firmware qualification is pending. Chime, sensor and thermostat types can be admitted by the existing capability layer; only actual features are exposed. See [TPAP setup](docs/TPAP.md).

## Firmware and hardware revisions

TP-Link has shipped the same retail model name with different protocol generations.

For example, one hardware revision can use legacy XOR while a later revision uses SMART AES/KLAP.

Tapo Local therefore selects support by **locally detected transport family and capability**, not model name alone.

A model appearing in this document means Tapo Local has a compatible implementation path for the upstream-tested class/revision. It does not mean every firmware ever shipped under that retail model has been physically tested by the Tapo Local project.



### Access records

DL100, DL105, DL110, DL130 and DLW10 automatically try signed local history reads. The DL105 native history schema was reported working on US firmware 1.0.12 in issue #31; the integrated 0.8.7 release candidate was confirmed on DL105, while other models still need physical confirmation. Access metadata and events depend on recognized device responses. Fingerprint enrollment and biometric template handling are not supported. See [access qualification](docs/LOCK_ACCESS_RECORDS.md).
