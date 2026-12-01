"""Verify checkpoint bytes against a trusted external SHA-256 digest."""
import hashlib
import hmac
import re

def verify_checkpoint(path, expected_sha256):
    """Return whether file bytes match the supplied trusted digest."""
    if not isinstance(expected_sha256, str) or not re.fullmatch(
        r"[0-9a-f]{64}", expected_sha256
    ):
        raise ValueError("Expected a lowercase SHA-256 digest")
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return hmac.compare_digest(digest.hexdigest(), expected_sha256)
