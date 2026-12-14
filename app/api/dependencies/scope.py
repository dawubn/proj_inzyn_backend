"""Whose data a list endpoint returns.

Without parameters every user sees only their own data. Administrators can add
`?scope=all` to see everyone's data or `?owner_id=<uuid>` to see one user's data.
"""

import uuid
from dataclasses import dataclass

from fastapi import Depends, Query

from app.api.dependencies.auth import get_current_user
from app.core.exceptions import ForbiddenError
from app.enums.admin import OwnerScope
from app.enums.analysis import UserRole
from app.models.user import User


@dataclass(frozen=True)
class OwnerFilter:
    user: User
    # None means every owner (administrators only)
    owner_id: uuid.UUID | None


def resolve_owner_filter(
    user: User, scope: OwnerScope = OwnerScope.MINE, owner_id: uuid.UUID | None = None
) -> OwnerFilter:
    is_admin = user.role == UserRole.ADMIN
    if not is_admin and (scope == OwnerScope.ALL or owner_id not in (None, user.id)):
        raise ForbiddenError("Only administrators can see other users' data")
    if owner_id is not None:
        return OwnerFilter(user, owner_id)
    return OwnerFilter(user, None if scope == OwnerScope.ALL else user.id)


def owner_filter(
    scope: OwnerScope = Query(
        OwnerScope.MINE, description="`all` returns every user's data (administrators only)"
    ),
    owner_id: uuid.UUID | None = Query(
        None, description="Return the data of this user (administrators only)"
    ),
    current_user: User = Depends(get_current_user),
) -> OwnerFilter:
    return resolve_owner_filter(current_user, scope, owner_id)


def access_owner_id(user: User) -> uuid.UUID | None:
    """Owner to check when reading or changing one record: None lets administrators in."""
    return None if user.role == UserRole.ADMIN else user.id
