"""Small encrypted OIDC credential records; NewAPI keys are never persisted."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from pathlib import Path

from cryptography.fernet import InvalidToken


class CredentialError(RuntimeError):
    """Credential-free storage error."""


class DeploymentCipher:
    """Adapt the host's rotating deployment credential cipher to a bytes API."""

    def encrypt(self, value: bytes) -> bytes:
        from deerflow.config.credentials_key import get_credentials_cipher

        return get_credentials_cipher().encrypt_text(value.decode("utf8")).encode("ascii")

    def decrypt(self, value: bytes) -> bytes:
        from deerflow.config.credentials_key import get_credentials_cipher

        return get_credentials_cipher().decrypt_text(value.decode("ascii")).encode("utf8")


class CredentialStore:
    """Atomic owner-bound records. Call file I/O from a worker thread."""

    def __init__(self, root: Path, cipher):
        self._root = Path(root)
        self._cipher = cipher

    @property
    def profiles(self) -> CredentialStore:
        """Verified identity metadata with a lifetime independent of access tokens."""
        return CredentialStore(self._root / "profiles", self._cipher)

    def _path(self, owner: str) -> Path:
        if not isinstance(owner, str) or not owner:
            raise CredentialError("An authenticated employee is required.")
        return self._root / (hashlib.sha256(owner.encode()).hexdigest() + ".credential")

    def load(self, owner: str) -> dict | None:
        path = self._path(owner)
        try:
            with path.open("rb") as stream:
                content = stream.read(256 * 1024 + 1)
            if len(content) > 256 * 1024:
                raise CredentialError("Enterprise credentials are unavailable; sign in again.")
            value = json.loads(self._cipher.decrypt(content))
            if not isinstance(value, dict) or value.get("owner") != owner:
                raise CredentialError("Enterprise credentials do not match this account.")
            return value
        except FileNotFoundError:
            return None
        except (OSError, InvalidToken, ValueError, UnicodeError):
            raise CredentialError("Enterprise credentials are unavailable; sign in again.") from None

    def save(self, owner: str, value: dict):
        path = self._path(owner)
        if value.get("owner") != owner:
            raise CredentialError("Enterprise credentials do not match this account.")
        temporary = self._root / ("." + uuid.uuid4().hex + ".tmp")
        try:
            content = self._cipher.encrypt(json.dumps(value, ensure_ascii=False).encode("utf8"))
            if len(content) > 256 * 1024:
                raise CredentialError("Enterprise credential record exceeded its size limit.")
            self._root.mkdir(parents=True, exist_ok=True, mode=0o700)
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        except OSError:
            raise CredentialError("Enterprise credentials could not be stored.") from None
        finally:
            temporary.unlink(missing_ok=True)

    def delete(self, owner: str):
        try:
            self._path(owner).unlink(missing_ok=True)
        except OSError:
            raise CredentialError("Enterprise credentials could not be removed.") from None

    def seal_reference(self, value: dict, *, purpose="enterprise-model-reference-v1") -> dict:
        payload = {"purpose": purpose, "value": value}
        proof = self._cipher.encrypt(json.dumps(payload, sort_keys=True).encode("utf8")).decode("ascii")
        return {**value, "proof": proof}

    def verify_reference(self, reference: dict, *, purpose="enterprise-model-reference-v1"):
        try:
            proof = reference.get("proof")
            if not isinstance(proof, str) or len(proof) > 8192:
                raise ValueError
            payload = json.loads(self._cipher.decrypt(proof.encode("ascii")))
            expected = {key: value for key, value in reference.items() if key != "proof"}
            if payload != {"purpose": purpose, "value": expected}:
                raise ValueError
        except (InvalidToken, ValueError, TypeError, UnicodeError):
            raise CredentialError("The employee model reference is invalid; start a new run.") from None
