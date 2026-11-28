"""Accounts, roles, permissions and the logging of every access."""
import json

import pytest

from src import auth, store
from eval import load_sets

import secrets
PASSWORDS = {u["username"]: secrets.token_urlsafe(12)   # throwaway, per test run
             for u in json.loads(auth.DEMO_USERS_FILE.read_text())["users"]}
SET_03 = {s.set_id: s for s in load_sets()}["03"]


@pytest.fixture(autouse=True)
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_DB_PATH", str(tmp_path / "t.db"))
    store.init_db()
    auth.seed_demo_users(passwords=PASSWORDS)


def user(name):
    return auth.authenticate(name, PASSWORDS[name])


def actions():
    return [a["action"] for a in store.audit_trail()]


def test_passwords_are_hashed_not_stored():
    with store.connect() as conn:
        row = dict(conn.execute("SELECT * FROM users WHERE username='amina'").fetchone())
    assert PASSWORDS["amina"] not in json.dumps(row)
    assert "pw_hash" not in auth.get_user("amina")


def test_login_success_and_failure_are_logged():
    assert auth.authenticate("amina", "nope") is None
    assert auth.authenticate("nobody", "nope") is None
    assert user("amina")["role"] == "finance"
    assert actions()[-3:] == ["login.failed", "login.failed", "login.success"]


def test_account_locks_after_too_many_failures():
    for _ in range(auth.MAX_FAILED):
        auth.authenticate("amina", "wrong")
    assert "account.locked" in actions()
    assert auth.authenticate("amina", PASSWORDS["amina"]) is None   # even the right one
    auth.unlock(user("admin"), "amina")
    assert user("amina") is not None


def test_role_decides_who_can_review():
    ext_id = store.process_docset(SET_03)
    with pytest.raises(auth.AccessDenied):
        store.record_review(ext_id, "approve", comment="ok", user=user("rachid"))
    with pytest.raises(auth.AccessDenied):
        store.record_review(ext_id, "approve", comment="ok", user=user("admin"))
    assert actions().count("access.denied") == 2
    store.record_review(ext_id, "reject", user=user("amina"))
    # The name comes from the account, not from a text box.
    assert store.get_review(ext_id)["reviewer"] == "Amina Bennani"


def test_only_admin_manages_accounts_and_changes_are_logged():
    with pytest.raises(auth.AccessDenied):
        auth.create_user(user("amina"), "x", "X", "admin", "password123")
    admin = user("admin")
    auth.create_user(admin, "nadia", "Nadia K.", "finance", "password123")
    auth.set_role(admin, "nadia", "auditor")
    auth.set_active(admin, "nadia", False)
    assert auth.authenticate("nadia", "password123") is None
    assert {"user.create", "user.role", "user.disable"} <= set(actions())
    with pytest.raises(ValueError):
        auth.set_role(admin, "admin", "finance")      # can't change own role


def test_disabled_account_loses_rights_immediately():
    amina = user("amina")
    auth.set_active(user("admin"), "amina", False)
    assert not auth.can(amina, "review:supplier_invoice")   # stale session too


def test_seeding_twice_concurrently_does_not_crash(tmp_path, monkeypatch):
    """Two first visits at once on the hosted app both tried to create the
    demo accounts (IntegrityError). Seeding must be idempotent."""
    import threading
    monkeypatch.setenv("HS_DB_PATH", str(tmp_path / "fresh.db"))
    store.init_db()
    errors = []

    def go():
        try:
            auth.seed_demo_users()
        except Exception as e:          # noqa: BLE001
            errors.append(e)
    ts = [threading.Thread(target=go) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors
    assert len(auth.list_users()) == len(json.loads(auth.DEMO_USERS_FILE.read_text())["users"])
