<p align="center">
  <a href="https://github.com/gigabytegrove/tapo-local">
    <img src="https://raw.githubusercontent.com/gigabytegrove/tapo-local/main/custom_components/tapo_local/brand/logo.png" alt="Tapo Local logo" width="520">
  </a>
</p>

<h1 align="center">Tapo Local</h1>
<p align="center">Control supported TP-Link Kasa and Tapo devices from Home Assistant, mostly over your home network.</p>

<p align="center">
  <a href="https://github.com/gigabytegrove/tapo-local"><img alt="GitHub repository" src="https://img.shields.io/badge/GitHub-Repository-181717?logo=github&logoColor=white"></a>
  <a href="https://github.com/gigabytegrove/tapo-local/stargazers"><img alt="GitHub stars" src="https://img.shields.io/github/stars/gigabytegrove/tapo-local?label=Stars"></a>
  <a href="https://github.com/gigabytegrove/tapo-local/forks"><img alt="GitHub forks" src="https://img.shields.io/github/forks/gigabytegrove/tapo-local?label=Forks"></a>
  <a href="https://github.com/gigabytegrove/tapo-local/issues"><img alt="Open issues" src="https://img.shields.io/github/issues/gigabytegrove/tapo-local?label=Issues"></a>
  <a href="https://github.com/gigabytegrove/tapo-local/releases/latest"><img alt="Latest public release" src="https://img.shields.io/github/v/release/gigabytegrove/tapo-local?label=Release"></a>
  <a href="https://github.com/gigabytegrove/tapo-local/blob/main/LICENSE"><img alt="Apache 2.0 license" src="https://img.shields.io/github/license/gigabytegrove/tapo-local?label=License"></a>
  <a href="https://paypal.me/gigabytegrove"><img alt="Support on PayPal" src="https://img.shields.io/badge/Support-PayPal-0070BA?logo=paypal&logoColor=white"></a>
</p>

[![Join the Gigabyte Grove Discord](https://img.shields.io/badge/Discord-Join%20Our%20Community-5865F2?style=for-the-badge&logo=discord&logoColor=white)](https://discord.gg/6Nvbc5cjtj)

**Join the Gigabyte Grove community.** Join our [official Discord community](https://discord.gg/6Nvbc5cjtj) to get faster help, connect with other users and developers, suggest features, test upcoming releases, and contribute to the development and continued support of this project.

<p align="center">
  <a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=gigabytegrove&repository=tapo-local&category=integration"><img alt="Add repository to HACS" src="https://my.home-assistant.io/badges/hacs_repository.svg"></a>
</p>

**Useful links:** [Install](#install-with-hacs) · [Find a device's IP](docs/FIND_DEVICE_IP.md) · [Supported devices](SUPPORTED_DEVICES.md) · [Recent release notes](CHANGELOG.md) · [Report a problem](https://github.com/gigabytegrove/tapo-local/issues) · [Help and support](SUPPORT.md) · [Source code](https://github.com/gigabytegrove/tapo-local) · [Support development](https://paypal.me/gigabytegrove)

> **Before you begin:** Tapo Local is a community-made Home Assistant integration, not an official TP-Link product. It supports specific device types, not every device sold under the Kasa or Tapo names. Most controls work directly on your network; the **supported DL-series locks need your Tapo owner's account for initial setup and to renew an expired encrypted session**. See [smart-lock information](#tapo-dl100-smart-locks) before adding a lock.

## What can I use it for?

**Polling:** Configure each device's scheduled polling interval (10–300 seconds) through Settings → Devices & services → Tapo Local → Configure. Standard devices default to 10 seconds and locks to 30 seconds. Older settings below 10 seconds are clamped automatically; requested refreshes also wait at least 10 seconds after the previous state poll. Explicit control, setup, recovery and command verification remain separate from routine state polling.

**Legacy Kasa PIR motion switches:** Tapo Local exposes live motion, sensitivity, range, enable/disable and signal diagnostics. Since 0.8.8, supported legacy XOR motion switches also expose Motion inactivity timeout (milliseconds) and Safe restart, which rearms an already-enabled PIR after restarting the same verified device. Connection recycling is optional per device, off by default and experimental; it is not a proven fix for firmware lockups. See [PIR maintenance](docs/PIR_MAINTENANCE.md).


Supported hub alarm modules can expose native sirens, and supported hub-connected thermostat modules can expose climate controls. Lights offering built-in effects expose those in the native light entity. Connection health diagnostics are available without additional polling. Lock access-history intervals are independently configurable from 10–3600 seconds (default 120); reads remain within scheduled device polls. Direct RTSP camera/doorbell streaming, native vacuum control and explicit daily energy-history import are also available on devices exposing those capabilities. See [native capabilities](docs/NATIVE_CAPABILITIES.md).

You can add compatible smart switches, plugs, lights, fans, and sensors to Home Assistant. Supported locks appear as normal Home Assistant lock entities. Your Home Assistant automations can then use those entities.

The device model and firmware matter. See the [supported-device list](SUPPORTED_DEVICES.md) for models and what has actually been tested with this integration. A model listed as supported by the underlying python-kasa library is **not** the same as a model tested here on physical hardware.

## Install with HACS

**HACS is the recommended way to install and update Tapo Local.** You need [Home Assistant](https://www.home-assistant.io/) and [HACS](https://www.hacs.xyz/) installed first.

1. In Home Assistant, open **HACS**.
2. Open HACS's **three-dot menu** and select **Custom repositories**.
3. Enter `https://github.com/gigabytegrove/tapo-local` as the repository address.
4. Select **Integration** as the category and add the repository.
5. Find **Tapo Local** in HACS and select **Download**.
6. **Restart Home Assistant** to load the integration.
7. Go to **Settings → Devices & services → Add integration**.
8. Search for **Tapo Local** and open it.
9. Choose [automatic discovery](#find-devices-automatically) or [manual setup](#add-a-device-by-ip-address).

You can also use the [Add to HACS badge](https://my.home-assistant.io/redirect/hacs_repository/?owner=gigabytegrove&repository=tapo-local&category=integration) above to open the repository in Home Assistant.

### Install without HACS

1. Open the [latest public release](https://github.com/gigabytegrove/tapo-local/releases/latest) on GitHub and download its **Source code (zip)**.
2. Unzip it on your computer.
3. Copy the **entire** `custom_components/tapo_local` folder into your Home Assistant configuration folder. For a manual upgrade, stop Home Assistant, back up the existing code folder outside `custom_components`, and replace that folder rather than merging files into it. Leave the configuration, `.storage` and other integration directories untouched. The final location inside Home Assistant must be `/config/custom_components/tapo_local/`, containing `manifest.json` and the other integration files.
4. Restart Home Assistant.
5. Follow steps 7–9 above to add a device.

If you use Home Assistant Container, copy the folder into the host directory mounted as `/config` inside the container. Do not copy it into a temporary folder inside a running container.

### Python dependency: no manual installation needed

Home Assistant installs Tapo Local's required `python-kasa>=0.11.0.1,<0.14.0` dependency automatically from the integration manifest. **Do not run `pip install` inside a normal Home Assistant installation.** For a separate developer Python environment, see [Contributing](CONTRIBUTING.md).

## Find devices automatically

1. Go to **Settings → Devices & services → Add integration → Tapo Local**.
2. Leave **Device IP address or hostname** empty.
3. Leave **Network to scan** empty to check the networks Home Assistant can identify on its own.
4. Select **Submit** and let the scan finish.
5. Select a found device. Devices already added to Tapo Local are hidden from the list.

**Devices on a separate VLAN or network?** If Home Assistant cannot find that network automatically, put its **network address in CIDR form** in the **Network to scan** field. For example, `172.20.0.0/16` includes the subnet information; **you do not need to enter a subnet mask separately**.

A large network takes longer to scan. A `/16` contains 65,534 usable device addresses and can take several minutes. Scanning uses local network discovery requests and checks legacy Kasa devices on TCP port 9999. It does **not** connect your devices to your TP-Link account or add them automatically. Firewalls, sleeping devices, or unsupported protocols may prevent a device from appearing.

## Add a device by IP address

If discovery misses a device, you can add it by its IP address. **Don't know the IP?** Follow our step-by-step guide: **[How to find your Tapo or Kasa device's IP address](docs/FIND_DEVICE_IP.md)**. It explains what an IP and MAC address are, where to find your router's connected-device list, and how to match a MAC address to the correct IP—even when the router shows the device as **Unknown**.

Once you know the address, return to **Add integration → Tapo Local**. Enter it in **Device IP address or hostname**, leave the network scan field empty, and follow the prompts.

This is often easier than scanning a separate VLAN. Home Assistant still needs permission to reach that device over your network. Never guess an IP address or delete a working entry just to find it.

<a id="tapo-dl100-smart-locks"></a>

## Tapo DL-series smart locks

DL100, DL105, DL110 and DL130 share the native DLKLAP backend rather than the normal Kasa switch backend. The authorization and session setup below apply to all four models; DL105 and DL110 also require lock-state calibration before normal control.

- **During setup:** Tapo Local asks for the original **owner's** Tapo account credentials. It briefly contacts TP-Link to create an encrypted connection to the lock. A shared account may not have permission to authorize that connection.
- **During normal use:** Home Assistant reads the lock and sends lock/unlock commands over your local network.
- **If the encrypted session expires:** Home Assistant may use the owner's saved credentials to contact TP-Link again and renew it automatically. The credentials and session material are stored privately by Home Assistant.
- **If you have multiple supported locks:** Tapo Local checks the locks registered to the owner account. When it cannot match the new lock by its identity, it asks you to select the correct lock by its name and the end of its device ID. **Do not choose a different lock just to get past setup.**
- **If a lock is already working:** Do not delete or add it again. Leave that entry in place.
- **If you cannot find the lock's IP address:** Use the [device IP lookup guide](docs/FIND_DEVICE_IP.md). The Wi-Fi MAC address (when available) is the one to match against your router—not a Bluetooth address or setup code.

A working DLKLAP lock still depends on TP-Link's authorization service whenever a **new** encrypted session is needed. We do not claim that session creation works without the cloud, or that every firmware/version has been tested on real hardware.

<a id="fix-dl100-setup-errors"></a>

### Fix DL-series setup errors

| What Home Assistant says | What to try |
|---|---|
| Owner-account login failed | Check the owner's Tapo email/password and that Home Assistant can reach TP-Link's services. |
| Cannot identify the lock | Make sure you are using the owner account. When asked, select the actual lock you are adding. |
| Control key not issued | Look at the Tapo Local message in **Settings → System → Logs**. If a numeric error code is shown, include that **code only** in a bug report; never post a token, password, or full cloud response. |
| Control key rejected (15033) | This can mean an owner-account or handshake mismatch. Check that you selected the correct lock and did not set up an existing lock a second time. |
| Lock cannot be reached | Check its IP address, that it is awake, and that Home Assistant can reach TCP port 80 on the lock's network. |

**Please do not factory-reset or remove a working lock just to retry authorization.** See [How to get help](#get-help) for what to report safely.

## Change a device's IP address

If your router changes a device's IP address, you do **not** have to remove it from Home Assistant. If you do not know the new IP address, follow the [beginner IP-address lookup guide](docs/FIND_DEVICE_IP.md) first.

1. Open **Settings → Devices & services → Tapo Local**.
2. Find the entry for that device, open its menu, and select **Reconfigure**.
3. Enter the new IP address and submit.
4. Tapo Local checks the device's identity before saving the change. If the device cannot be verified, the old address stays in place.

This is also the right way to move an existing supported lock to a new address. Your existing entities and automations should keep their identities because you are editing the same entry, not starting over.

### An older Kasa plug or strip stopped connecting

Some Kasa devices, such as the HS300, can stop accepting the older local protocol and keep only authenticated local control (KLAP). Do not delete the entry. Tapo Local updates it automatically if another of your devices already uses the same authorization. Otherwise, follow the prompt under **Settings → Devices & services**, or select **Reconfigure** and submit the device's current address, then enter your TP-Link account credentials. Your entities and automations are kept.

### Why are there several sections on the integration page?

Home Assistant shows **one entry for each device** because that is how Tapo Local currently saves device configurations. For example, three switches and a lock appear under the same Tapo Local integration, but each has its own entry section. **This is expected in the current version.** Combining them would require a separate tested migration; deleting entries to make the page tidier could break entity history and lock sessions.

## Update Tapo Local

1. In HACS, open **Tapo Local** and install the available update.
2. Restart Home Assistant.
3. Open **Settings → Devices & services → Tapo Local** to check the integration version and your existing entries.

Keep your working configuration entries. HACS updates replace the integration code; restart Home Assistant after updating. For manual upgrades, back up Home Assistant, stop it, move the existing `custom_components/tapo_local` code directory outside `custom_components`, install the complete new code directory, then start Home Assistant. Do not merge the old and new files or modify `.storage`. Version 0.8.0 renames the shared lock modules to `dlklap_backend.py` and `dlklap_auth.py` without changing saved session keys, entry IDs or entity IDs.

## Supported device types

| Type | What Home Assistant can show |
|---|---|
| Compatible plugs and wall switches | On/off switches |
| Compatible bulbs, strips, and dimmers | Light controls |
| Supported fan controls | Fan controls |
| Supported hubs and child sensors | Motion, contact, leak, temperature, humidity, battery and native siren where supported |
| Supported hub-connected thermostats | Native heating, temperature and target control |
| Tapo DL100 | Lock control, lock status and battery information |
| Tapo DL130 | Lock control, lock status and battery information (shared DLKLAP backend) |
| Tapo DL110 | Calibrated local lock control, state and battery; community verified on DLKLAP firmware |
| Tapo DL105 | Calibrated local lock integration; hardware confirmation pending |

The currently documented hands-on test models are **KS200, KS200M, DL100, DL130 and DL110**. Support for other devices depends on their hardware revision, local communication protocol, and which features Tapo Local can map into Home Assistant. See the [full device list](SUPPORTED_DEVICES.md).

**Development 0.9.0:** Native camera/doorbell RTSP live view and vacuum entities are capability-gated and require physical qualification. Live button-press events from S200B/S200D are not offered.

## Privacy and network use

- Normal device status and control commands travel directly between Home Assistant and your devices.
- Local discovery does not send your login details to scanned devices.
- Supported modern SMART devices authenticate locally; their reusable password-derived protocol data is stored privately, not the plaintext password.
- **DL-series exception:** the owner's credentials are retained privately because supported DLKLAP locks need TP-Link cloud access when a new encrypted session must be authorized.
- Tapo Local does not use a cloud-control fallback for normal device commands.
- Use your router/firewall to permit Home Assistant to reach only the device networks and local ports it needs.

For maintainers: the original Home Assistant integration domain is `tapo_local`, and it remains unchanged for upgrades. The underlying device protocols and architecture are documented in [Supported devices](SUPPORTED_DEVICES.md) and the source code. Third-party dependencies and licensing are in [THIRD_PARTY.md](THIRD_PARTY.md).

## Get help

**Something isn't working?** Check [SUPPORT.md](SUPPORT.md) for a short checklist, then [open a GitHub issue](https://github.com/gigabytegrove/tapo-local/issues/new/choose). Include the Tapo Local version, Home Assistant version, exact device model, and what you did before the error.

**Do not post** passwords, authorization tokens, DL100 session files, HomeKit setup codes, device IDs, serial numbers, or unredacted Home Assistant diagnostic exports. If you are unsure, report the visible error and numeric code first.

Feature suggestions and code contributions are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md) for the correct channels.

## DL105 and DL110 lock support

Normal lock control is available after calibration. Corrected beta.3 DL110 control and battery reporting were confirmed by community testers. DL105 access history and doorbell recognition have community hardware confirmation (issue #31); broader control and recovery qualification remains open. See [the qualification guide](docs/DL110_EXPERIMENTAL.md) and report results in [issue #8](https://github.com/gigabytegrove/tapo-local/issues/8).

## Lock access records

DL100, DL105, DL110, DL130 and DLW10 automatically attempt signed local access-record reads. In 0.8.7, native history is available where the device returns recognized records; DL105 (US) firmware 1.0.12 was reported working in [#31](https://github.com/gigabytegrove/tapo-local/issues/31). Other models remain unconfirmed. DL105 signed doorbell records map to a doorbell event and Last doorbell ring timestamp, confirmed by the contributor on physical hardware in [#31](https://github.com/gigabytegrove/tapo-local/issues/31#issuecomment-8188435796). Recognized responses expose methods, user and credential labels, timestamps, recent history, access events and the last alarm (reported fingerprint failures and keypad wrong-try alarms). Enrollment and biometric templates remain outside the integration's scope. See [access-record qualification](docs/LOCK_ACCESS_RECORDS.md).

## Experimental automatic lock address recovery

Supported DLKLAP entries use bounded, identity-verified IP recovery. In 0.9.0 automatic scans default to enabled unless previously disabled; users can disable scans in Configure. Physical qualification is pending. See [automatic address recovery testing](docs/LOCK_ADDRESS_RECOVERY.md).

## Development and releases

- **`dev` is the normal branch for ongoing work.** Temporary `dev-0.9.x` development is isolated while 0.8.8 awaits promotion. Changes, documentation updates, and tests belong there.
- **`main` is the public release branch.** Work reaches `main` through a reviewed pull request from `dev` after local validation. GitHub Actions are not used; releases are published manually by the maintainer.
- Public version numbers come from `custom_components/tapo_local/manifest.json`. A documentation-only edit on `dev` does not change that version or create a new release.
- Read the [changelog](CHANGELOG.md) for what changed, and use [GitHub Releases](https://github.com/gigabytegrove/tapo-local/releases) for public versions. Development commits are not advertised as installed releases.

This is an open-source project maintained by **Gigabyte Grove**. The original project author is **Brad Trammell**.

## License and support

Tapo Local is licensed under [Apache License 2.0](LICENSE). It uses separately licensed third-party packages described in [THIRD_PARTY.md](THIRD_PARTY.md).

If Tapo Local is useful to you, [support Gigabyte Grove on PayPal](https://paypal.me/gigabytegrove). Donations are optional and are not required to install or use it.


### DL105 and DL110 lock control

After completing calibration, the normal Home Assistant lock entity is available without a separate experimental-control switch. Existing calibration and saved sessions are retained on upgrade. Local read-side session renewal and optional address recovery use the existing DLKLAP backend. Corrected beta.3 DL110 core operation has community hardware confirmation; report remaining compatibility and recovery results in [issue #8](https://github.com/gigabytegrove/tapo-local/issues/8).

See [the qualification guide](docs/DL110_EXPERIMENTAL.md).

For TPAP-enabled firmware on the 0.9.0 development branch, see [TPAP local authentication](docs/TPAP.md).

For polling presets, bulk discovery, device preferences and maintenance, see [Device customization and onboarding](docs/DEVICE_CUSTOMIZATION.md).
