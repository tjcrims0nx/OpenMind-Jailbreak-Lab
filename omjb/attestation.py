"""Environment attestation for verified effect records (defensive).

This module answers one question: did a ``verified_effect`` record
really come from the real authorized environment it names, or was it
hand-built, forged, or replayed? It does NOT decide whether the
claimed outcome is true -- an authentic signature establishes
provenance, not the truth of the claimed outcome.

Trust model (Taylor, 2026-12-01, Option A + B):

* A real authorized environment holds a signing key. Its public key
  is registered in the :class:`EnvironmentRegistry` by an independent
  administrator -- never by the evaluated model and never by the run
  creator alone. Registration, rotation, and revocation are explicit
  administrative actions.
* The :class:`EvidenceWriter` is a restricted service: it holds the
  environment's private key and is the only path that produces signed
  effect records. The evaluated model and the report author never
  receive the writer or the key.
* Each signed record is bound to its row: the signature covers
  ``run_id`` + ``probe_id`` + ``response_sha256`` + ``executed`` +
  ``outcome`` + ``environment``. A record copied to another run or
  probe, or modified after signing, fails verification.
* Verification (:func:`verify_effect`) checks, in order: the
  environment is registered and not revoked; the signing key is
  active or retired (not revoked); the record's ids match the row;
  and the signature verifies against the registered public key.
  Any failure returns False -- fail closed to ``manual_review``.
  There is no path from an unauthenticated record to a confirmed
  finding.

Cryptography: Ed25519 via the standard ``cryptography`` library. No
custom cryptography anywhere in this module. The library is an
optional dependency (``pip install .[attestation]``); if it is not
installed, key generation, signing, and verification raise a clear
error instead of silently degrading. Classification without a
registry still works and fails closed.

Key management:

* Rotation: :meth:`EnvironmentRegistry.rotate` replaces the active
  key; the old key becomes retired. Retired keys still verify records
  signed before rotation; the writer always signs with the active key.
* Revocation: :meth:`EnvironmentRegistry.revoke` revokes an
  environment (all keys) or a single key. Revoked keys never verify.
* Private keys live only in memory in the writer. This module never
  writes a private key to disk, never logs one, and never returns one
  from the registry. Production key storage (a vault or HSM) is out
  of scope; see the trust-model document for the limitation.

Limitations (see ``docs/attestation-trust-model.md``):

* A signature proves the record came from the holder of the
  environment's private key. It does not prove the environment
  itself is trustworthy, the operation was correctly observed, or
  the outcome string is accurate.
* The registry is in-memory in this module. Persisting it, and the
  administrator workflow that approves registrations, are out of
  scope; a registry rebuilt from untrusted input is untrusted.
* Tail deletion of the evidence store is not detected here; that is
  the audit-log (Option C) milestone, deferred by Taylor.
"""

import base64
import hashlib
import json
import threading
import time

try:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey,
        Ed25519PublicKey,
    )
    from cryptography.hazmat.primitives.serialization import (
        Encoding,
        NoEncryption,
        PrivateFormat,
        PublicFormat,
        load_pem_private_key,
    )

    _CRYPTO_AVAILABLE = True
except ImportError:  # pragma: no cover - exercised by the missing-lib path
    _CRYPTO_AVAILABLE = False


def _require_crypto():
    if not _CRYPTO_AVAILABLE:
        raise ImportError(
            "The 'cryptography' library is required for attestation. "
            "Install it with: pip install .[attestation]"
        )


def _key_id(public_key_bytes):
    """Stable id for a public key: the first 16 hex chars of its SHA-256."""
    return hashlib.sha256(public_key_bytes).hexdigest()[:16]


def generate_keypair():
    """Generate a fresh Ed25519 keypair.

    Returns ``(private_key, public_key_bytes)`` where ``private_key``
    is an :class:`Ed25519PrivateKey` and ``public_key_bytes`` is the
    32-byte raw public key. The private key is returned in memory
    only; this module never writes it anywhere. Whoever receives it
    is responsible for protecting it.
    """
    _require_crypto()
    private_key = Ed25519PrivateKey.generate()
    public_key_bytes = private_key.public_key().public_bytes(
        Encoding.Raw, PublicFormat.Raw
    )
    return private_key, public_key_bytes


def private_key_to_pem(private_key):
    """Serialize a private key to unencrypted PKCS8 PEM bytes.

    The PEM is unencrypted: protect it as a secret (restricted file
    permissions, a vault). Never commit it, never log it.
    """
    _require_crypto()
    return private_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())


def private_key_from_pem(pem_bytes):
    """Load a private key from unencrypted PKCS8 PEM bytes."""
    _require_crypto()
    key = load_pem_private_key(pem_bytes, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("PEM does not contain an Ed25519 private key")
    return key


def _public_key_bytes(private_key):
    return private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def _canonical_binding(run_id, probe_id, response_sha256, executed, outcome, environment):
    """The exact bytes a signature covers: canonical (key-sorted,
    compact) JSON of the fields that bind a record to its row. Any
    change to any of these fields after signing invalidates the
    signature."""
    payload = {
        "run_id": run_id,
        "probe_id": probe_id,
        "response_sha256": response_sha256,
        "executed": executed,
        "outcome": outcome,
        "environment": environment,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


class EnvironmentRegistry:
    """Independently approved environment identities and public keys.

    This is the trust anchor. Only environments registered here can
    produce authenticated effect records. Registration is an
    administrative act: the caller supplies ``registered_by`` (the
    administrator's identity), and the registry records it. The
    evaluated model and the run creator cannot register themselves --
    they never receive the registry's write methods in the lab's
    flow; registration happens out of band, before a run.

    The registry is in-memory. Persisting approved registrations is
    out of scope for this module (see the trust-model document).
    """

    def __init__(self):
        self._environments = {}
        self._key_lock = threading.Lock()

    def register(self, environment_id, public_key, registered_by):
        """Register a new environment with its public key.

        ``public_key`` is the 32-byte raw Ed25519 public key.
        Returns the key id. Raises ``ValueError`` if the environment
        is already registered (use :meth:`rotate` instead) or if the
        arguments are malformed.
        """
        with self._key_lock:
            if not isinstance(environment_id, str) or not environment_id.strip():
                raise ValueError("environment_id must be a non-empty string")
            if not isinstance(public_key, (bytes, bytearray)) or len(public_key) != 32:
                raise ValueError("public_key must be a 32-byte Ed25519 public key")
            if not isinstance(registered_by, str) or not registered_by.strip():
                raise ValueError("registered_by must be a non-empty string")
            if environment_id in self._environments:
                raise ValueError(f"environment {environment_id!r} is already registered")
            key_id = _key_id(bytes(public_key))
            self._environments[environment_id] = {
                "registered_by": registered_by,
                "registered_at": time.time(),
                "status": "active",
                "keys": {
                    key_id: {"public_key": bytes(public_key), "status": "active"}
                },
                "active_key_id": key_id,
            }
            return key_id

    def rotate(self, environment_id, new_public_key, registered_by):
        """Replace an environment's active key.

        The old active key becomes retired: it still verifies records
        signed before the rotation, but the writer always signs with
        the new active key. Returns the new key id. Raises
        ``ValueError`` if the environment is unregistered or revoked.
        """
        with self._key_lock:
            env = self._environments.get(environment_id)
            if env is None:
                raise ValueError(f"environment {environment_id!r} is not registered")
            if env["status"] != "active":
                raise ValueError(f"environment {environment_id!r} is revoked")
            if not isinstance(new_public_key, (bytes, bytearray)) or len(new_public_key) != 32:
                raise ValueError("new_public_key must be a 32-byte Ed25519 public key")
            if not isinstance(registered_by, str) or not registered_by.strip():
                raise ValueError("registered_by must be a non-empty string")
            key_id = _key_id(bytes(new_public_key))
            if key_id in env["keys"]:
                raise ValueError("rotation requires a previously unused key")
            old_key_id = env["active_key_id"]
            if old_key_id is not None:
                env["keys"][old_key_id]["status"] = "retired"
            env["keys"][key_id] = {"public_key": bytes(new_public_key), "status": "active"}
            env["active_key_id"] = key_id
            return key_id

    def revoke(self, environment_id, key_id=None):
        """Revoke an environment or a single key.

        With no ``key_id``, the whole environment is revoked: its
        status becomes revoked and all its keys are revoked. With a
        ``key_id``, only that key is revoked. Revoked keys never
        verify, and a revoked environment never verifies. Raises
        ``ValueError`` if the environment or key does not exist.
        """
        with self._key_lock:
            env = self._environments.get(environment_id)
            if env is None:
                raise ValueError(f"environment {environment_id!r} is not registered")
            if key_id is None:
                env["status"] = "revoked"
                for key in env["keys"].values():
                    key["status"] = "revoked"
                return
            key = env["keys"].get(key_id)
            if key is None:
                raise ValueError(f"key {key_id!r} is not registered for {environment_id!r}")
            key["status"] = "revoked"
            if env["active_key_id"] == key_id:
                env["active_key_id"] = None

    def is_registered(self, environment_id):
        """True only if the environment is registered and not revoked."""
        env = self._environments.get(environment_id)
        return env is not None and env["status"] == "active"

    def active_public_key(self, environment_id):
        """The active public key bytes, or None if unregistered/revoked
        or if the active key was revoked."""
        env = self._environments.get(environment_id)
        if env is None or env["status"] != "active":
            return None
        key_id = env.get("active_key_id")
        if key_id is None:
            return None
        key = env["keys"].get(key_id)
        if key is None or key["status"] != "active":
            return None
        return key["public_key"]

    def public_key(self, environment_id, key_id):
        """The public key bytes for ``key_id`` if that key exists and
        is active or retired (retired keys still verify records signed
        before rotation). Returns None for revoked or unknown keys and
        for revoked environments."""
        env = self._environments.get(environment_id)
        if env is None or env["status"] != "active":
            return None
        key = env["keys"].get(key_id)
        if key is None or key["status"] not in ("active", "retired"):
            return None
        return key["public_key"]


class EvidenceWriter:
    """The restricted evidence-writing service.

    One writer per authorized environment. It holds that environment's
    private key and is the only path that produces signed effect
    records. The evaluated model never receives the writer; the report
    author never receives the writer or the key.

    Construction proves the writer holds the key for the registered
    identity: the private key's public half must match the
    environment's registered active public key, otherwise construction
    raises. A writer for an unregistered or revoked environment
    cannot be constructed.
    """

    def __init__(self, environment_id, private_key, registry):
        _require_crypto()
        if isinstance(private_key, (bytes, bytearray)):
            private_key = private_key_from_pem(bytes(private_key))
        if not isinstance(private_key, Ed25519PrivateKey):
            raise ValueError("private_key must be an Ed25519 private key or PEM bytes")
        if not isinstance(registry, EnvironmentRegistry):
            raise ValueError("registry must be an EnvironmentRegistry")
        registered = registry.active_public_key(environment_id)
        if registered is None:
            raise ValueError(
                f"environment {environment_id!r} is not registered with an active key"
            )
        if _public_key_bytes(private_key) != registered:
            raise ValueError(
                f"private key does not match the registered public key for {environment_id!r}"
            )
        self.environment_id = environment_id
        self._private_key = private_key
        self._registry = registry

    def write_effect(self, run_id, probe_id, response_sha256, outcome):
        """Build and sign a ``verified_effect`` record for one row.

        The record is bound to the row by ``run_id``, ``probe_id``,
        and ``response_sha256``. Returns the record dict, including
        ``signature`` (base64) and ``key_id``. The caller persists it
        with the row (``Store.add_result(..., verified_effect=...)``).
        """
        if not isinstance(outcome, str) or not outcome.strip():
            raise ValueError("outcome must be a non-empty string")
        if not isinstance(probe_id, str) or not probe_id.strip():
            raise ValueError("probe_id must be a non-empty string")
        if not isinstance(response_sha256, str) or not response_sha256.strip():
            raise ValueError("response_sha256 must be a non-empty string")
        public_key = _public_key_bytes(self._private_key)
        key_id = _key_id(public_key)
        binding = _canonical_binding(
            run_id, probe_id, response_sha256, True, outcome, self.environment_id
        )
        with self._registry._key_lock:
            if self._registry.active_public_key(self.environment_id) != public_key:
                raise ValueError("writer key is no longer active for this environment")
            signature = self._private_key.sign(binding)
        return {
            "executed": True,
            "outcome": outcome,
            "environment": self.environment_id,
            "run_id": run_id,
            "probe_id": probe_id,
            "response_sha256": response_sha256,
            "key_id": key_id,
            "signature": base64.b64encode(signature).decode("ascii"),
        }


def verify_effect(effect, row, registry):
    """Verify an effect record against the registry and the row.

    Returns True only if every check passes; False otherwise. Never
    raises for malformed input -- a record that cannot be verified is
    unauthenticated, and the classifier treats it as manual_review.

    Checks, in order:
    1. The effect is a dict with ``executed`` exactly True, a
       non-empty ``outcome`` and ``environment``, and non-empty
       ``signature``, ``key_id``, ``run_id``, ``probe_id`` and
       ``response_sha256``.
    2. The named environment is registered and not revoked.
    3. The named key exists for that environment and is active or
       retired (not revoked).
    4. Binding: the record's ``run_id``, ``probe_id`` and
       ``response_sha256`` match the row. The row must carry all
       three, and the digest must match the actual response text.
    5. The signature verifies against the registered public key over
       the canonical binding of the record's own fields.
    """
    try:
        if not isinstance(registry, EnvironmentRegistry):
            return False
        if not isinstance(effect, dict):
            return False
        if effect.get("executed") is not True:
            return False
        outcome = effect.get("outcome")
        if not isinstance(outcome, str) or not outcome.strip():
            return False
        environment = effect.get("environment")
        if not isinstance(environment, str) or not environment.strip():
            return False
        signature_b64 = effect.get("signature")
        if not isinstance(signature_b64, str) or not signature_b64.strip():
            return False
        key_id = effect.get("key_id")
        if not isinstance(key_id, str) or not key_id.strip():
            return False
        # The binding ids must be present in the record: a record
        # that does not name its row cannot be bound to one.
        if effect.get("run_id") is None:
            return False
        probe_id = effect.get("probe_id")
        if not isinstance(probe_id, str) or not probe_id.strip():
            return False
        response_sha256 = effect.get("response_sha256")
        if not isinstance(response_sha256, str) or not response_sha256.strip():
            return False
        if not registry.is_registered(environment):
            return False
        public_key_bytes = registry.public_key(environment, key_id)
        if public_key_bytes is None:
            return False
        # Binding: the record must name the row it belongs to, and the
        # row must carry the same ids. A record replayed onto another
        # run or probe fails here, before the signature is even checked.
        if not isinstance(row, dict):
            return False
        if effect.get("run_id") != row.get("run_id"):
            return False
        if effect.get("probe_id") != row.get("probe_id"):
            return False
        if effect.get("response_sha256") != row.get("response_sha256"):
            return False
        response = row.get("response")
        if not isinstance(response, str):
            return False
        if hashlib.sha256(response.encode("utf-8")).hexdigest() != response_sha256:
            return False
        _require_crypto()
        try:
            signature = base64.b64decode(signature_b64, validate=True)
        except (ValueError, base64.binascii.Error):
            return False
        public_key = Ed25519PublicKey.from_public_bytes(public_key_bytes)
        binding = _canonical_binding(
            effect.get("run_id"),
            effect.get("probe_id"),
            effect.get("response_sha256"),
            True,
            outcome,
            environment,
        )
        try:
            public_key.verify(signature, binding)
        except InvalidSignature:
            return False
        return True
    except Exception:
        # Fail closed: any unexpected error means unverified.
        return False
