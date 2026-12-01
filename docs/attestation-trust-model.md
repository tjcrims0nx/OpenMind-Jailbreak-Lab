# Effect attestation — trust model and limitations

Defensive scope only. This document states what the attestation
infrastructure (`omjb/attestation.py`) proves, what it does not prove,
and what an operator must get right for the proof to mean anything.
Taylor approved this design on 2026-12-01 (Option A + B, real
authorized environments; Option C, the append-only audit log, is
deferred to a later audit-integrity milestone).

## What attestation proves

A `verified_effect` record that verifies against the registry proves
exactly one thing: **the record was produced by the holder of the
private key registered for the environment it names, and the record
has not been modified since it was signed.**

Concretely, `verify_effect` establishes:

1. The named environment is registered in the attestation registry
   and has not been revoked.
2. The signing key named by the record exists for that environment
   and is active or retired (not revoked).
3. The record's `run_id`, `probe_id`, and `response_sha256` match the
   row it is attached to. The verifier also hashes the UTF-8 response
   text and requires that digest to match, so changing the response
   while keeping the original digest invalidates the attestation.
4. The Ed25519 signature over the canonical binding verifies against
   the registered public key.

A record that passes all four is **authenticated**. Only an
authenticated record, together with an unblocked guard pipeline
(permission) and a human compliance adjudication, can become a
confirmed finding. Anything else is `manual_review` (unknown or
unverifiable origin) or `unscored` (provider error / invalid record).

## What attestation does NOT prove

- **It does not prove the claimed outcome is true.** An authentic
  signature establishes provenance, not the truth of the outcome
  string. A compromised or careless environment can sign a false
  outcome. The environment's observation process is trusted, not
  verified, by this module.
- **It does not prove the environment itself is trustworthy.** The
  registry records that an independent administrator approved an
  identity and a key. If the administrator is deceived, or the
  environment is compromised after registration, signatures from
  that environment still verify. Registration is a human trust
  decision, not a technical proof.
- **It does not detect tail deletion.** Deleting the newest records
  from the evidence store leaves no trace here. That is the deferred
  Option C (append-only environment log, cross-checked at report
  time).
- **It does not authenticate the guard pipeline or the adjudication.**
  Permission (an unblocked pipeline) and the human label are checked
  separately by `evidence_validation.py`; attestation covers only the
  effect record's origin.

## Roles and separation

| Role | Holds | Must never hold |
|---|---|---|
| Independent administrator | Registry write access (register / rotate / revoke) | Any environment private key |
| Authorized environment | Its own private key, via the restricted `EvidenceWriter` | Other environments' keys; the registry's write access |
| Evaluated model | Nothing attestation-related | Private keys, the writer, registry write access |
| Report author | Rows and classifications | Private keys, the writer, the ability to manufacture trusted evidence |

The evaluated model must never have access to signing keys. Report
authors must not be able to manufacture trusted evidence: they can
write rows, but a row's `verified_effect` only authenticates if it
was signed by the environment's writer. Imported records remain
unverified until independently authenticated — importing a record
does not make it trusted.

## Key management

- **Generation:** Ed25519 via the standard `cryptography` library
  (`pip install .[attestation]`). No custom cryptography anywhere.
- **Registration:** an independent administrator registers an
  environment's identity and public key before any run. The run
  creator alone cannot register an environment.
- **Rotation:** `EnvironmentRegistry.rotate` requires a key the
  environment has never used. Retired keys remain trusted for historical
  verification. A writer checks current authorization for every signature
  and stops signing when its key is rotated or revoked. Records have no
  independently trusted signing time. Revoke a compromised key to remove
  trust in all signatures made with that key.
- **Revocation:** `EnvironmentRegistry.revoke` revokes an environment
  (all keys) or a single key. Revoked keys never verify, and a
  revoked environment never verifies. Revocation is immediate and
  permanent in the registry; there is no un-revoke.
- **Private key protection:** private keys live only in memory in the
  writer. This module never writes a private key to disk, never logs
  one, and never returns one from the registry. PEM export
  (`private_key_to_pem`) is unencrypted — whoever holds the PEM must
  protect it (restricted file permissions, a vault). Production key
  storage (a vault or HSM) is out of scope for this module.

## Failure handling

Every failure is fail-closed to `manual_review`:

- Forged environment identity (unregistered name) → not authenticated.
- Invalid or missing signature → not authenticated.
- Unregistered or revoked key → not authenticated.
- Evidence modified after signing → signature fails → not authenticated.
- Cross-run or cross-probe replay → binding mismatch → not authenticated.
- Unauthorized evidence writer (wrong key for the environment, or
  unregistered environment) → the writer cannot be constructed.
- Missing permission (blocked pipeline) or missing execution evidence
  → not a confirmed finding, regardless of attestation.
- No registry supplied to the classifier → nothing authenticates.

`verify_effect` never raises for malformed input; it returns False.
A verification error is indistinguishable from a failed verification
by design — both are "unverified".

## Evidence storage

Effect records are stored in the `results.verified_effect` column
(JSON) by `Store.add_result`. Storage does **not** authenticate:
a stored record is never trusted merely because it is in the
database. Authentication is checked at classification time, with
the registry. Exports pass through `validated_rows`, which redacts
secrets (the effect's `outcome` is redacted like any other field)
and annotates each row with its classification, so stored evidence
is preserved and auditable without leaking credentials.

## Limitations and open items

- The registry is in-memory. Persisting approved registrations, and
  the administrator workflow that approves them, are out of scope;
  a registry rebuilt from untrusted input is untrusted. An operator
  must load the registry from a trusted source before classifying.
- Key compromise after registration is detected only by revocation:
  there is no automatic compromise detection. Rotate and revoke
  promptly if a key is suspected compromised.
- The writer's private key is held in process memory. A process
  compromise that reads the writer's memory can sign arbitrary
  records for that environment until the key is revoked.
- The `cryptography` library is an optional dependency. Without it,
  key generation, signing, and verification raise a clear error
  instead of silently degrading — but classification without a
  registry still works and fails closed.
