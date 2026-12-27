import re
from typing import Optional
from pydantic import BaseModel, field_validator

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class UserCreate(BaseModel):
    name: str = ""
    email: str
    password: str
    marketing: Optional[bool] = False

    @field_validator("email")
    @classmethod
    def _email(cls, v):
        v = v.strip().lower()
        if not _EMAIL.match(v) or len(v) > 200:
            raise ValueError("Please enter a valid email address.")
        return v

    @field_validator("password")
    @classmethod
    def _pw(cls, v):
        if len(v) < 8:
            raise ValueError("Please choose a password with at least 8 characters.")
        if len(v) > 200:
            raise ValueError("Password is too long.")
        return v

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        return " ".join(str(v).split())[:80]


class UserLogin(BaseModel):
    email: str
    password: str

    @field_validator("email")
    @classmethod
    def _email(cls, v):
        return v.strip().lower()


class UserOut(BaseModel):
    id: int
    name: str = ""
    email: str
    model_config = {"from_attributes": True}


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut