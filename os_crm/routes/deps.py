from collections.abc import Sequence
from uuid import UUID

from fastapi import Depends, Header

from os_acm.core.database import get_db as get_acm_db
from os_acm.integration import require_permission
from os_acm.services.access import get_current_user
from os_crm.core.database import get_db
from os_crm.core.errors import CRMError
from os_crm.model.document import DEFAULT_ORG_ID


def perm(permissions: str | Sequence[str], condition: str = "ALL"):
    """Dependency: authenticated Auth identity holding the ACM permission(s)."""
    return require_permission(permissions, condition=condition, current_user=get_current_user)


def user_id_of(user: object) -> UUID:
    value = getattr(user, "id", None) or getattr(user, "user_id", None)
    return value if isinstance(value, UUID) else UUID(str(value))


def org_id_of(user: object, x_org_id: str | None = None) -> UUID:
    """Resolve organization scope from Auth user claim, X-Org-ID header, or default org."""
    claim = getattr(user, "org_id", None)
    if claim is not None:
        return claim if isinstance(claim, UUID) else UUID(str(claim))
    if x_org_id is not None and x_org_id.strip():
        try:
            return UUID(x_org_id.strip())
        except ValueError as exc:
            raise CRMError(
                422,
                "validation",
                "Invalid X-Org-ID header.",
                field_errors={"X-Org-ID": "Must be a valid UUID."},
            ) from exc
    return DEFAULT_ORG_ID


async def get_org_id(
    user=Depends(get_current_user),
    x_org_id: str | None = Header(default=None, alias="X-Org-ID"),
) -> UUID:
    return org_id_of(user, x_org_id)


__all__ = [
    "Depends",
    "get_acm_db",
    "get_current_user",
    "get_db",
    "get_org_id",
    "org_id_of",
    "perm",
    "user_id_of",
]
