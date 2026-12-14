import uuid

from app.schemas.base import CamelModel


class UserResponse(CamelModel):
    id: uuid.UUID
    github_id: int
    github_username: str
    display_name: str
    avatar_url: str | None = None


class LoginUrlResponse(CamelModel):
    url: str
