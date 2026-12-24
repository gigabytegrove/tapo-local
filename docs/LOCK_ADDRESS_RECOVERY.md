# When a lock's IP address changes

Tapo Local follows DL100, DL105, DL110 and DL130 locks to a new IP address. You do not need to remove a lock or add it again. This has been tested with simulated locks; confirmation on physical locks is pending.

## How the lock is found

1. **By MAC address.** Tapo Local saves each lock's MAC the first time it works. When Home Assistant sees that MAC at a new address, it tells Tapo Local.
2. **By searching.** If a lock stops answering, Tapo Local sends local discovery requests to at most 256 addresses: your Home Assistant network if it is /24 or smaller, otherwise the addresses around the old one. It searches again after 5 minutes, then less often, up to once an hour.

If several unknown locks answer, each is asked to prove that it is the missing one. If none can, and the MAC was never saved, Tapo Local looks up the MAC in the TP-Link account you saved for the lock.

## What must be proven

A new address is only a hint. The saved address changes only when:

- the lock answers correctly under its own saved session keys; or
- a DL100 or DL130 that advertised the expected MAC or device ID completes a new authorization. TP-Link issues that key for one lock only.

DL105 and DL110 must also report their identity in a signed reply. Tapo Local ignores addresses where another configured device is working, and never chooses a lock by name or model alone. It sends no lock or unlock command to an unproven address.

## Options

Under **Settings > Devices & services > Tapo Local**, open the lock's options:

- **Find the lock when its IP address changes** turns the search on or off. It is on by default. Notices from Home Assistant about the lock's MAC are always used.
- **Network to search** is only needed when the lock can move outside the 256 addresses around its old one. Enter a private range of /24 or smaller.

## If a lock is not found

- Check that it has power. A dead lock cannot answer, and its battery level in Home Assistant is the last one it reported.
- Check that it is online in the Tapo app and that Home Assistant can reach TCP port 80 and UDP ports 20002 and 20004 on its network.
- Find its address with the [device IP guide](FIND_DEVICE_IP.md), then use **Reconfigure** on the existing entry.
- Reserve the lock's address in your router so that it does not change again.

For a bug report, turn on debug logging for Tapo Local and share only the outcome, model and firmware. Never share account details, session files, full device IDs or unredacted network captures.
