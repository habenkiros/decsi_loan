"""Who may manage staff accounts (access review finding 9).

Super Administrators manage everyone. System Administrators (role ``admin``)
manage every account except Super Administrators, and can't hand out the Super
Administrator role — otherwise they could promote themselves to full rights or
take over a Super Administrator's account by changing its email or phone.
"""
from __future__ import annotations

USER_MANAGER_ROLES = ('admin',)


def can_manage_users(user) -> bool:
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    return bool(user.is_superuser or getattr(user, 'role', None) in USER_MANAGER_ROLES)


def is_protected_account(target) -> bool:
    """Accounts only a Super Administrator may change."""
    return bool(target.is_superuser or target.role == 'superadmin')


def can_manage_account(editor, target) -> bool:
    if not can_manage_users(editor):
        return False
    if editor.is_superuser:
        return True
    return not is_protected_account(target)


def assignable_role_choices(editor, choices):
    if editor is not None and editor.is_superuser:
        return list(choices)
    return [c for c in choices if c[0] != 'superadmin']
