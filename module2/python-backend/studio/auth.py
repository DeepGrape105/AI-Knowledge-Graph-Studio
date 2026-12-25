import hashlib
import hmac
import os
import time
from dataclasses import dataclass
from getpass import getpass
from typing import Annotated
from uuid import UUID

import jwt
from fastapi import APIRouter, Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from .db import Problem


bearer = HTTPBearer(auto_error=False)
router = APIRouter(prefix="/api/auth", tags=["authentication"])
DEMO_ID = UUID("20000000-0000-4000-8000-000000000001")
SECONDARY_ID = UUID("20000000-0000-4000-8000-000000000002")
PASSWORD_SCHEME = "pbkdf2-sha256"
PASSWORD_ITERATIONS = 600_000


def derive_password(password: bytes, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password, salt, PASSWORD_ITERATIONS)


@dataclass(frozen=True)
class Account:
    id: UUID
    username: str
    email: str
    password: bytes
    salt: bytes | None

    @classmethod
    def configured(cls, id: UUID, prefix: str, default_username: str, *, required=False):
        username = os.getenv(f"{prefix}_USERNAME", default_username)
        password = os.getenv(f"{prefix}_PASSWORD", "").encode()
        encoded = os.getenv(f"{prefix}_PASSWORD_HASH", "")
        salt = None
        if not username or (password and encoded) or (required and not (password or encoded)):
            raise RuntimeError(f"Configure {prefix}_USERNAME and exactly one password or password hash")
        if encoded:
            try:
                scheme, salt_hex, digest_hex = encoded.split("$")
                salt, password = bytes.fromhex(salt_hex), bytes.fromhex(digest_hex)
                if scheme != PASSWORD_SCHEME or len(salt) != 16 or len(password) != 32:
                    raise ValueError
            except ValueError as error:
                raise RuntimeError(f"Invalid {prefix}_PASSWORD_HASH") from error
        return cls(id, username, f"{default_username}@studio.invalid", password, salt)

    def matches(self, password: str) -> bool:
        if not self.password:
            return False
        supplied = password.encode()
        if self.salt is not None:
            supplied = derive_password(supplied, self.salt)
        return hmac.compare_digest(self.password, supplied)

    def identity(self):
        return {"id": str(self.id), "username": self.username, "email": self.email}


def configure(app):
    key = os.environ["JWT_SECRET"].encode()
    if len(key) < 32:
        raise RuntimeError("JWT_SECRET must be at least 32 bytes")
    app.state.jwt_key = key
    # JJWT picks the HMAC algorithm from the UTF-8 key length in the same way.
    app.state.jwt_algorithm = "HS512" if len(key) >= 64 else "HS384" if len(key) >= 48 else "HS256"
    primary = Account.configured(DEMO_ID, "STUDIO_DEMO", "demo", required=True)
    secondary = Account.configured(SECONDARY_ID, "STUDIO_DEMO_SECONDARY", "demo2")
    if primary.username == secondary.username and secondary.password:
        raise RuntimeError("Studio account usernames must be distinct")
    app.state.accounts = {account.id: account for account in (primary, secondary)}


def principal(request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
    if credentials is None:
        raise Problem(401, "请登录")
    try:
        payload = jwt.decode(credentials.credentials, request.app.state.jwt_key,
                             algorithms=[request.app.state.jwt_algorithm], options={"require": ["sub", "exp"]})
        return UUID(payload["sub"]), float(payload["exp"])
    except (jwt.PyJWTError, TypeError, ValueError) as error:
        raise Problem(401, "会话凭证无效或已过期") from error


def authenticated_owner(identity=Depends(principal)) -> UUID:
    return identity[0]


Owner = Annotated[UUID, Depends(authenticated_owner)]


class LoginRequest(BaseModel):
    username: str = Field(alias="usernameOrEmail", max_length=256)
    password: str = Field(max_length=2048)


@router.post("/login")
def login(body: LoginRequest, request: Request, response: Response):
    account = next((account for account in request.app.state.accounts.values() if account.username == body.username), None)
    if account is None or not account.matches(body.password):
        raise Problem(401, "用户名或密码无效")
    token = jwt.encode({"sub": str(account.id), "username": account.username,
                        "exp": int(time.time()) + 8 * 60 * 60},
                       request.app.state.jwt_key, algorithm=request.app.state.jwt_algorithm)
    response.headers["Cache-Control"] = "no-store"
    return {"token": token, "user": account.identity()}


@router.get("/me")
def me(request: Request, response: Response, owner: Owner):
    account = request.app.state.accounts.get(owner)
    if account is None:
        raise Problem(401, "会话凭证无效或已过期")
    response.headers["Cache-Control"] = "no-store"
    return account.identity()


@router.get("/eval-status")
def eval_status():
    offline = not os.getenv("STUDIO_MODEL_URL")
    return {"offline": offline, "model": "offline-unset" if offline else os.getenv("STUDIO_MODEL_NAME", "")}


if __name__ == "__main__":
    password = getpass("Studio password: ").encode()
    if not password:
        raise SystemExit("Password cannot be empty")
    salt = os.urandom(16)
    print(f"{PASSWORD_SCHEME}${salt.hex()}${derive_password(password, salt).hex()}")
