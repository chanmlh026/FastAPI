from typing import Annotated

from fastapi import Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.admin.service import ActorForbidden, ActorIneligible, coordinate_management
from app.auth.dependencies import require_admin
from app.auth.models import UserModel
from app.db.database import get_db


def require_management_admin(
    actor: Annotated[UserModel, Depends(require_admin)],
    db: Annotated[Session, Depends(get_db)],
) -> UserModel:
    """Reauthorise inside coordination after the normal administrator dependency."""
    actor_id = actor.id
    try:
        return coordinate_management(db, actor_id)
    except ActorIneligible:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Could not validate credentials",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None
    except ActorForbidden:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Permission denied") from None
