# Automatic lock address recovery (development)

0.9.0 enables bounded recovery scans by default for supported DLKLAP locks unless the option was explicitly disabled. Physical recovery qualification remains outstanding.

## Enable for a test lock

1. Back up Home Assistant and retain the existing integration entry and private session store. Use an existing working DL100, DL105, DL110 or DL130.
2. Under Settings > Devices & services > Tapo Local, open the lock's integration options.
3. Enable **Automatically recover lock IP address (experimental)**.
4. Leave **Recovery network** blank only if the lock is on an enabled Home Assistant adapter's actual private IPv4 subnet of /24 or smaller. Otherwise enter an authorized private IPv4 CIDR of /24 or smaller containing the new address. For example, `172.20.0.0/24` is a possible range, not an inferred VLAN mask. If your DHCP scope spans a larger network, choose a known bounded part of the pool for this test.
5. Save the options and confirm the existing lock still polls normally.

## Test a controlled address change

- Record the existing integration entry and entity names, old address, firmware and current Home Assistant version. Do not export or share private session data.
- Keep the door open and ensure physical access to the lock. Arrange a controlled DHCP address change within the permitted recovery range. Confirm the new address in the router's client list; do not reset, unpair, delete, or add the lock again.
- With the normal 30-second poll interval, the first two connection misses retain the last-known state. On the third miss, the integration may perform one bounded scan. Allow time for connection timeouts and discovery. On initial setup with an unreachable old address, it can attempt recovery after the first connection failure.
- Inspect the same existing entry. If recovery succeeds, its host changes to the verified new address, the original entity IDs and options remain intact, and normal polling resumes. Confirm the battery and physical state match before relying on automations.
- Restart Home Assistant normally and confirm polling continues at the new address.

## What must be proven

Discovery must advertise the same saved persistent device ID and model, or match a known MAC without contradictory identity. A MAC from an exact authenticated owner record can be used as a temporary hint only. An encrypted read-only probe using the existing session must authenticate response signatures and return the same device ID. DL110 uses authenticated get_device_info for the missing identity; DL105 uses it when the status responses lack the ID. A verified move preserves the existing device calibration. Physical recovery confirmation remains outstanding; offline fixtures do not establish hardware compatibility.

The integration will not select a device by its nickname, model alone, or former IP address. It will not adopt ambiguous candidates, an address occupied by another configured Tapo Local entry, an out-of-scope address, or an unverified response. Candidate verification never sends bolt commands. On explicit HTTP 403, a uniquely matched candidate can use saved owner authorization to renew a session; bad signatures never permit renewal. It does use the existing local session over the LAN. An attempted probe can advance the in-memory session sequence.

Automatic scans use TDP over UDP 20002/20004, never legacy TCP sweeps, and are limited to 256 addresses. Recovery backs off from five minutes to one hour per entry, with one scan at a time per Home Assistant instance. A recent matching DHCP hint may also trigger recovery after a session failure. Exact owner MAC lookup is limited to once every six hours per entry and only after an incomplete matching scan. Occupied addresses and missing-session startup relocation still need manual reconfiguration.

## Troubleshooting and rollback

If no verified address is found, the original configuration entry and address remain in place. Use the existing **Reconfigure** workflow with the confirmed new address. If the previous session has expired, manual reconfiguration can renew authorization. Avoid changing configuration or running simultaneous manual reconfiguration during a recovery test.

For diagnostic testing, enable debug logging for Tapo Local, reproduce the failure, and review the discovery/recovery messages. Share only the outcome and sanitized firmware/model details: never share account credentials, cookies, keys, session exports, complete device IDs or unredacted network captures.

To disable automatic network scans, turn the option off. Matching DHCP hints can still be verified without scanning. To revert the software, redownload the previous nightly from HACS and restart. Keep existing entries intact; check compatibility with the older release; keep existing working entries and private sessions.


## 0.9.0 reciprocal moves and missing sessions

A reciprocal DHCP hint (or a bounded scan that identifies both moved locks) can permit a signed saved-session relocation to an occupied lock address. Both locks must have distinct known MACs and signed sessions; a competing non-lock or ambiguous entry blocks recovery. No owner renewal is attempted at an occupied address. If the second relocation cannot be verified it stays unavailable rather than adopting the other lock. Missing sessions can be renewed at one uniquely matched unoccupied candidate with saved exact owner identity, then saved only after signed local verification. Owner lookup is bounded and only supplies a MAC hint; it never replaces device verification.
