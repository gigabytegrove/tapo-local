# TPAP local authentication in 0.9.0

Tapo Local selects TPAP when device discovery explicitly advertises it. TPAP
uses an authenticated SPAKE2+ account-password exchange, followed by
AES-128-CCM authenticated requests. No TP-Link cloud connection is needed for
TPAP login, polling or control. The existing python-kasa feature modules
provide entities; the integration does not replace the global python-kasa
package.

1. Provision the device normally in the Tapo app.
2. Add it using Tapo Local, or reauthenticate the existing entry after a
   firmware change.
3. Enter the authorized TP-Link owner account. TPAP requires the password
   again when establishing a new session, so reversible account
   authorization is saved in Home Assistant's private integration storage.
   Back up that storage securely. It is not included in diagnostics.
4. If the device advertises TLS, the certificate is verified normally.
   For a private or self-signed certificate, optionally provide its
   independently verified SHA-256 fingerprint (64 hex digits, colons
   permitted). Never trust a fingerprint obtained solely from an
   unverified network response. A certificate change requires
   reauthentication with the newly verified fingerprint.

The transport supports P-256/SHA-256 with AES-128-CCM and the account-password
PAKE mode. It rejects setup/default-passcode modes, unknown password
transforms, and advertised device attestation (DAC) modes instead of
downgrading authentication. Signed confirmation and exact response sequence
are required. Failed writes are not silently replayed. A lost session can
be established again on a later request. The ten-second state-poll floor
remains unchanged.

Automated protocol/transport qualification is not a claim of physical
compatibility with every firmware. Test the exact device model, hardware
version, firmware, discovery mode and ordinary entity controls. TLS
camera/hub dialects require physical qualification, as do vacuum operations.
See [third-party protocol references](../THIRD_PARTY_TPAP.md).
