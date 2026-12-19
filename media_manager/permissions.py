"""
Per-user permission bits (Seerr style).

`users.permissions` stores an integer bitmask. `role == 'admin'` implies every
permission and is the source of truth: the ADMIN bit of a non-admin row is
ignored, so the role column and the bit can never disagree in effect. The
bitmask is always read from the database on each request (the JWT carries no
permissions), so a change takes effect immediately.
"""
from typing import Any

ADD = 1                # may request / add titles
AUTO_APPROVE = 2       # own requests skip the approval queue
MANAGE_REQUESTS = 4    # approve / decline requests, exempt from quotas
MANAGE_LIBRARY = 8
TRANSCODE = 16
MANAGE_USERS = 32      # edit permissions of non-admin users (within own permissions)
ADMIN = 64

ALL = ADD | AUTO_APPROVE | MANAGE_REQUESTS | MANAGE_LIBRARY | TRANSCODE | MANAGE_USERS | ADMIN
# What existing users get on upgrade: exactly the behaviour they had before.
DEFAULT_NEW_USER = ADD | AUTO_APPROVE

NAMES = {
    "add": ADD,
    "auto_approve": AUTO_APPROVE,
    "manage_requests": MANAGE_REQUESTS,
    "manage_library": MANAGE_LIBRARY,
    "transcode": TRANSCODE,
    "manage_users": MANAGE_USERS,
    "admin": ADMIN,
}


def _get(user: Any, name: str):
    if isinstance(user, dict):
        return user.get(name)
    return getattr(user, name, None)


def effective_permissions(user: Any) -> int:
    """Bitmask the user actually holds. Admin role means everything."""
    if _get(user, "role") == "admin":
        return ALL
    bits = _get(user, "permissions")
    # Real rows are NOT NULL ints. Anything else (unsaved object, test double)
    # gets the pre-upgrade default rather than an error.
    if isinstance(bits, bool) or not isinstance(bits, int):
        bits = DEFAULT_NEW_USER
    return bits & ALL & ~ADMIN


def has_permission(user: Any, flag: int) -> bool:
    return (effective_permissions(user) & flag) == flag


def describe(bits: int) -> list:
    return [name for name, flag in NAMES.items() if bits & flag]
