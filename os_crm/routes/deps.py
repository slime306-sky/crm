from collections.abc import Sequence
from uuid import UUID

from fastapi import Depends

from os_acm.core.database import get_db as get_acm_db
from os_acm.integration import require_permission
from os_acm.services.access import get_current_user
from os_crm.core.database import get_db


def perm(permissions: str | Sequence[str], condition: str = "ALL"):
    """Dependency: authenticated Auth identity holding the ACM permission(s)."""
    return require_permission(permissions, condition=condition, current_user=get_current_user)


def user_id_of(user: object) -> UUID:
    value = getattr(user, "id", None) or getattr(user, "user_id", None)
    return value if isinstance(value, UUID) else UUID(str(value))


__all__ = ["Depends", "get_acm_db", "get_current_user", "get_db", "perm", "user_id_of"]
