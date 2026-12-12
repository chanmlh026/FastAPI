from typing import Annotated

from fastapi import Depends

from app.admin.service import ActorForbidden, ActorIneligible, coordinate_management
from app.auth.dependencies import require_admin
from app.auth.errors import forbidden, unauthenticated
from app.auth.models import UserModel
from app.db.dependencies import DatabaseSession


def require_management_admin(
    actor: Annotated[UserModel, Depends(require_admin)],
    db: DatabaseSession,
) -> UserModel:
    """Reauthorise inside coordination after the normal administrator dependency."""
    actor_id = actor.id
    try:
        return coordinate_management(db, actor_id)
    except ActorIneligible:
        raise unauthenticated() from None
    except ActorForbidden:
        raise forbidden() from None
