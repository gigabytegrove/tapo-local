# TPAP local authentication in 0.9.0

Tapo Local selects TPAP when device discovery explicitly advertises it. TPAP
uses an authenticated SPAKE2+ credential exchange, followed by
AES-128-CCM, AES-256-CCM or ChaCha20-Poly1305 authenticated requests. No TP-Link cloud connection is needed for
TPAP login, polling or control. The existing python-kasa feature modules
provide entities; the integration does not replace the global python-kasa
package.

1. Provision the device normally in the Tapo app.
2. Add it using Tapo Local, or reauthenticate the existing entry after a
   firmware change.
3. Enter the authorized TP-Link account credentials or explicitly select
   an advertised passcode mode as described below. TPAP requires the secret
   again when establishing a new session, so reversible device
   authorization is saved in Home Assistant's private integration storage.
   Back up that storage securely. It is not included in diagnostics.
4. If the device advertises TLS, the certificate is verified normally.
   For a private or self-signed certificate, optionally provide its
   independently verified SHA-256 fingerprint (64 hex digits, colons
   permitted). Never trust a fingerprint obtained solely from an
   unverified network response. A certificate change requires
   reauthentication with the newly verified fingerprint.

The transport supports P-256/SHA-256 (suite 1) with three negotiated
message ciphers. Account-password (PAKE 2) is the default. To use a device
that explicitly advertises setup-passcode (PAKE 0) or shared-token (PAKE 3)
authentication, select that mode in the local authentication form and enter
your legitimately obtained device-specific passcode or token in the password
field. The integration does not derive a default credential from a device
identifier, provision Wi-Fi, generate shared tokens, or switch authentication
modes automatically. It persists the chosen mode with the authorization in
private storage. Multiple advertised modes do not prevent using account
credentials. These paths are verified against a simulated peer; device
firmware interoperability is still unverified.

Unknown password transforms and device-attestation (DAC) announcements
remain rejected rather than downgraded. DAC requires evidence of the original
certificate chain and challenge/response behavior; TLS pinning alone is not
DAC support. Upstream also describes a separate UNOC path requiring
client certificates and a cloud-issued user token; that path is not
implemented here. See [python-kasa issue #1590](https://github.com/python-kasa/python-kasa/issues/1590)
for the protocol distinctions and [TPAP client reference](https://github.com/raymondlo84/tapo-tpap-client)
for negotiated cipher identifiers. Signed confirmation and exact response sequence
are required. Failed writes are not silently replayed. A lost session can
be established again on a later request. The ten-second state-poll floor
remains unchanged.

Automated protocol/transport qualification is not a claim of physical
compatibility with every firmware. Test the exact device model, hardware
version, firmware, discovery mode and ordinary entity controls. TLS
camera/hub dialects require physical qualification, as do vacuum operations.
See [third-party protocol references](../THIRD_PARTY_TPAP.md).
