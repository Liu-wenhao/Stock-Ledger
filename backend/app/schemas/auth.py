from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)


class SessionStatus(BaseModel):
    authenticated: bool
    configured: bool
    username: str | None = None
    csrf_token: str = ""
