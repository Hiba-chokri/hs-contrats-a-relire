"""Users, roles and permissions — who may do what, and a log of every attempt.

Rules:
  - Every person logs in with their own account; the name on a decision comes
    from the account, never from a text box.
  - A role grants a fixed set of permissions. Approving needs the permission
    for that document type (finance -> supplier invoices, HR -> expense
    reports). The admin manages accounts but cannot approve anything
    (separation of duties); the auditor reads everything and changes nothing.
  - Permissions are checked in the storage layer, not only hidden in the UI:
    calling the function directly without the right role fails too.
  - Logins (success, failure, lock), refused actions and every account change
    are written to the same append-only audit log as the decisions.
  - Passwords are stored as salted PBKDF2 hashes; an account locks after
    MAX_FAILED wrong passwords until an admin unlocks it.

Production note: replace this with the company's identity provider (SSO via
Azure AD / Keycloak, MFA); the role -> permission table and the checks stay.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
from pathlib import Path
from typing import Optional

from src import store

DEMO_USERS_FILE = Path(__file__).resolve().parent.parent / "data" / "demo_users.json"
MAX_FAILED = 5
_ITERATIONS = 200_000

ROLES: dict[str, tuple[str, frozenset]] = {
    "finance": ("Comptabilité fournisseurs",
                frozenset({"review:supplier_invoice"})),
    "rh":      ("RH — notes de frais",
                frozenset({"review:expense_report"})),
    "juridique": ("Juridique — contrats",
                  frozenset({"review:contract"})),
    "auditor": ("Audit interne (lecture seule)",
                frozenset({"audit:all"})),
    "admin":   ("Administrateur des accès",
                frozenset({"audit:all", "users:manage"})),
}


class AccessDenied(PermissionError):
    pass


def role_label(role: str) -> str:
    return ROLES[role][0] if role in ROLES else role


# --------------------------------------------------------------------------
# Passwords
# --------------------------------------------------------------------------

def _hash(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt),
                               _ITERATIONS).hex()


def _check_password(password: str) -> None:
    if len(password) < 8:
        raise ValueError("le mot de passe doit contenir au moins 8 caractères")


# --------------------------------------------------------------------------
# Reading users
# --------------------------------------------------------------------------

def _public(row) -> dict:
    d = dict(row)
    d.pop("pw_hash", None)
    d.pop("salt", None)
    d["active"] = bool(d["active"])
    d["locked"] = d["failed_attempts"] >= MAX_FAILED
    return d


def get_user(username: str, path=None) -> Optional[dict]:
    with store.connect(path) as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?",
                           (username.strip().lower(),)).fetchone()
    return _public(row) if row else None


def list_users(path=None) -> list[dict]:
    with store.connect(path) as conn:
        return [_public(r) for r in conn.execute("SELECT * FROM users ORDER BY id")]


# --------------------------------------------------------------------------
# Permission checks
# --------------------------------------------------------------------------

def can(user: Optional[dict], permission: str) -> bool:
    """True if this (still active, unlocked) account's role grants it.
    The account is re-read from the database: a role change or a disabled
    account takes effect immediately, whatever the session still holds."""
    if not user:
        return False
    fresh = get_user(user["username"])
    if not fresh or not fresh["active"] or fresh["locked"]:
        return False
    return permission in ROLES.get(fresh["role"], ("", frozenset()))[1]


def require(user: Optional[dict], permission: str, set_id: Optional[str] = None,
            extraction_id: Optional[int] = None) -> dict:
    """Raise AccessDenied (and log the refusal) unless `user` may do it."""
    if can(user, permission):
        return get_user(user["username"])
    who = user["username"] if user else "anonyme"
    store.log_event(who, "access.denied", set_id, extraction_id,
                    {"permission": permission})
    raise AccessDenied(f"{who} n'a pas le droit « {permission} »")


# --------------------------------------------------------------------------
# Login
# --------------------------------------------------------------------------

def authenticate(username: str, password: str, path=None) -> Optional[dict]:
    """The account if the password is right, else None. The same answer is
    given for an unknown user, a wrong password, or a locked/disabled account,
    so the screen never reveals which accounts exist."""
    username = username.strip().lower()
    with store.connect(path) as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?",
                           (username,)).fetchone()
        if row is None:
            store._audit(conn, username or "anonyme", "login.failed", None, None,
                         {"reason": "unknown user"})
            return None
        if not row["active"] or row["failed_attempts"] >= MAX_FAILED:
            store._audit(conn, username, "login.failed", None, None,
                         {"reason": "disabled" if not row["active"] else "locked"})
            return None
        if not hmac.compare_digest(_hash(password, row["salt"]), row["pw_hash"]):
            n = row["failed_attempts"] + 1
            conn.execute("UPDATE users SET failed_attempts = ? WHERE id = ?",
                         (n, row["id"]))
            store._audit(conn, username, "login.failed", None, None,
                         {"reason": "wrong password", "attempt": n})
            if n >= MAX_FAILED:
                store._audit(conn, username, "account.locked", None, None,
                             {"after_attempts": n})
            return None
        conn.execute("UPDATE users SET failed_attempts = 0 WHERE id = ?", (row["id"],))
        store._audit(conn, username, "login.success", None, None, {"role": row["role"]})
    return get_user(username, path)


def logout(user: dict) -> None:
    store.log_event(user["username"], "logout", None, None, {})


# --------------------------------------------------------------------------
# Account management (admin only, every change logged)
# --------------------------------------------------------------------------

def _create(conn, username: str, display_name: str, role: str, password: str) -> None:
    if role not in ROLES:
        raise ValueError(f"rôle inconnu : {role}")
    if not username.strip() or not display_name.strip():
        raise ValueError("identifiant et nom obligatoires")
    _check_password(password)
    salt = secrets.token_hex(16)
    conn.execute(
        "INSERT INTO users (username, display_name, role, pw_hash, salt, active,"
        " failed_attempts, created_at) VALUES (?, ?, ?, ?, ?, 1, 0, ?)",
        (username.strip().lower(), display_name.strip(), role,
         _hash(password, salt), salt, store._now()))


def create_user(admin: dict, username: str, display_name: str, role: str,
                password: str) -> None:
    actor = require(admin, "users:manage")["username"]
    with store.connect() as conn:
        if conn.execute("SELECT 1 FROM users WHERE username = ?",
                        (username.strip().lower(),)).fetchone():
            raise ValueError("cet identifiant existe déjà")
        _create(conn, username, display_name, role, password)
        store._audit(conn, actor, "user.create", None, None,
                     {"user": username.strip().lower(), "role": role})


def _change(admin: dict, username: str, sql: str, args: tuple, action: str,
            details: dict) -> None:
    actor = require(admin, "users:manage")["username"]
    username = username.strip().lower()
    if username == actor and action in ("user.role", "user.disable"):
        raise ValueError("un administrateur ne peut pas modifier son propre rôle "
                         "ni désactiver son propre compte")
    with store.connect() as conn:
        if conn.execute("SELECT 1 FROM users WHERE username = ?",
                        (username,)).fetchone() is None:
            raise ValueError(f"utilisateur inconnu : {username}")
        conn.execute(sql + " WHERE username = ?", (*args, username))
        store._audit(conn, actor, action, None, None, {"user": username, **details})


def set_role(admin: dict, username: str, role: str) -> None:
    if role not in ROLES:
        raise ValueError(f"rôle inconnu : {role}")
    old = get_user(username)
    _change(admin, username, "UPDATE users SET role = ?", (role,), "user.role",
            {"from": old and old["role"], "to": role})


def set_active(admin: dict, username: str, active: bool) -> None:
    _change(admin, username, "UPDATE users SET active = ?", (int(active),),
            "user.enable" if active else "user.disable", {})


def unlock(admin: dict, username: str) -> None:
    _change(admin, username, "UPDATE users SET failed_attempts = 0", (),
            "user.unlock", {})


def reset_password(admin: dict, username: str, new_password: str) -> None:
    _check_password(new_password)
    salt = secrets.token_hex(16)
    _change(admin, username,
            "UPDATE users SET pw_hash = ?, salt = ?, failed_attempts = 0",
            (_hash(new_password, salt), salt), "user.password_reset", {})


def seed_demo_users(path=None, passwords: Optional[dict] = None) -> int:
    """Create the fictional demo accounts of data/demo_users.json that don't
    exist yet (existing accounts are never touched). The file holds no
    password: each account gets a random one, never stored in clear nor shown
    (the demo has no login). Tests may pass their own throwaway passwords."""
    with store.connect(path) as conn:
        have = {r[0] for r in conn.execute("SELECT username FROM users")}
        users = [u for u in json.loads(DEMO_USERS_FILE.read_text(encoding="utf-8"))["users"]
                 if u["username"] not in have]
        if not users:
            return 0
        created = []
        for u in users:
            pw = (passwords or {}).get(u["username"]) or secrets.token_urlsafe(18)
            try:
                _create(conn, u["username"], u["display_name"], u["role"], pw)
                created.append(u)
            except sqlite3.IntegrityError:
                # Two first visits at the same moment: the other one created it.
                pass
        users = created
        if not users:
            return 0
        store._audit(conn, "system", "users.seed", None, None,
                     {"users": [u["username"] for u in users]})
    return len(users)
