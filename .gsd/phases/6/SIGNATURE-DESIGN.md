# Signed Mutation Contract

## Contract

- Sign the complete `PatchDelta` before persisting it in the offline queue.
- Bind the signature to signature format version, authenticated node ID, delta ID (the sync ID), key ID, and every delta field except signature metadata.
- Require the top-level sync node ID to match `delta.origin_node_id`; require sync ID to match `delta.delta_id`.
- Canonicalize as UTF-8 JSON with sorted object keys, compact separators, and non-finite numbers rejected.
- Use HMAC-SHA-256 with at least 256 bits of high-entropy key material and constant-time comparison.
- Carry `signature_version`, `signature_key_id`, and `signature` on the serialized delta. Never store the secret with the delta.

## Key Configuration and Rotation

`SYNC_NODE_KEYS` is a JSON object mapping node IDs to an active key ID and a map of key IDs to base64-encoded secrets. The server and relevant edge node receive their configuration through a secret manager or protected environment. Keep previous key IDs configured while offline queues signed with them may still reconnect; remove old keys only after those queues are drained or explicitly retired.

## Replay and Compatibility

The signature covers the delta ID used as the sync ID. Replaying a signed request is still harmless only because server idempotency binds that sync ID to the canonical payload and returns the stored result. Do not remove idempotency records while old signed requests can still be replayed.

Existing development/test clients may remain unsigned while the server is in explicit non-production mode. Production rollout requires provisioning node keys and updating all edge clients before enabling signed-request enforcement. The server must reject missing, unknown, malformed, or invalid signatures before writing fingerprints or state.

## Limits

HMAC proves integrity and possession of a shared node secret; it does not protect a compromised edge process or prevent the server from forging a node signature. Do not log keys or include them in queue rows. Device hardware-backed key storage remains a future mobile-platform concern.
