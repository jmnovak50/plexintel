from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from api.routes.admin_routes import get_current_user
from api.services.user_preferences import get_display_preferences, update_display_preferences

router = APIRouter()


class DisplayPreferencesUpdate(BaseModel):
    model_config = {"extra": "forbid"}
    timezone: str | None = Field(max_length=128)


@router.get("/me/display-preferences")
def my_display_preferences(user=Depends(get_current_user)):
    try:
        return get_display_preferences(user["user_id"])
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None


@router.put("/me/display-preferences")
def update_my_display_preferences(req: DisplayPreferencesUpdate, user=Depends(get_current_user)):
    try:
        return update_display_preferences(user["user_id"], req.timezone)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
