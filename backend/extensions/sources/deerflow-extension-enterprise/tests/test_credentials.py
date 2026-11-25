import json

import pytest
from cryptography.fernet import Fernet

from deerflow_enterprise.credentials import CredentialError, CredentialStore


def test_store_encrypts_and_binds_owner(tmp_path):
    cipher = Fernet(Fernet.generate_key())
    store = CredentialStore(tmp_path, cipher)
    store.save("user-a", {"owner": "user-a", "access_token": "sentinel-access", "employee_id": "000123"})
    assert store.load("user-a")["employee_id"] == "000123"
    assert "sentinel-access" not in next(tmp_path.glob("*.credential")).read_text()
    assert store.load("user-b") is None
    store.delete("user-a")
    assert store.load("user-a") is None


def test_store_rejects_owner_mismatch(tmp_path):
    store = CredentialStore(tmp_path, Fernet(Fernet.generate_key()))
    with pytest.raises(CredentialError):
        store.save("user-a", {"owner": "user-b", "access_token": "sentinel-access"})


def test_store_rejects_corruption_without_exposing_ciphertext(tmp_path):
    store = CredentialStore(tmp_path, Fernet(Fernet.generate_key()))
    store.save("user-a", {"owner": "user-a", "access_token": "sentinel-access"})
    path = next(tmp_path.glob("*.credential"))
    path.write_text("sentinel-corrupt")
    with pytest.raises(CredentialError) as error:
        store.load("user-a")
    assert "sentinel-corrupt" not in str(error.value)


def test_persisted_credentials_survive_recreation(tmp_path):
    key = Fernet.generate_key()
    CredentialStore(tmp_path, Fernet(key)).save("user-a", {"owner": "user-a", "refresh_token": "refresh"})
    assert CredentialStore(tmp_path, Fernet(key)).load("user-a")["refresh_token"] == "refresh"


def test_owner_path_is_never_interpolated(tmp_path):
    store = CredentialStore(tmp_path, Fernet(Fernet.generate_key()))
    owner = "../../outside"
    store.save(owner, {"owner": owner, "value": 1})
    assert len(list(tmp_path.iterdir())) == 1
    assert json.dumps(store.load(owner))
