# Reporting security concerns

Use [private reporting](https://github.com/RiemannChow/RiemannDB/security/advisories/new)
for suspected vulnerabilities. If private reporting is unavailable, open an
issue requesting a private contact without publishing technical details.
Include the SDK version, OS, build options, impact and a minimal synthetic
reproduction. Never attach database files, media, access URLs, tokens or keys.
Maintainers should acknowledge privately, assess affected versions, coordinate
a fix and publish a reviewed advisory with upgrade instructions.

## Trust boundaries

Use the latest maintained 2.x patch. Treat local filesystem permissions,
the host account, the Python process and key provider as trusted. The SDK
does not authenticate users. Separate user files and keys. OS administrators
can see process memory. Treat retrieved text as untrusted input to agents.
Keep the read-only Studio on loopback. Never share its session URL.

Files default to plaintext. Select SQLCipher before recording sensitive data.
Keep keys out of CLI arguments, logs and backups. Rotate by creating and
verifying an encrypted copy with a new key before switching. Track backups
separately when applying deletion requests. Logical purge cannot erase
historical copies or guarantee physical erasure. See the
[operations guide](https://riemannchow.github.io/RiemannDB/#security).
