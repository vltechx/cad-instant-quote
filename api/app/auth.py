"""Who is calling? One dependency, `get_caller`, answers that for every route.

Today a dev token maps to a fixed {tenant_id, user_id}. Real OAuth/JWT would replace only the body of
`get_caller` (verify the signature, read the tenant and user claims); no route changes.
The token always comes in the `Authorization: Bearer ...` header, never in the URL, because URLs end
up in browser history, proxy logs and CloudWatch.

Angular analogy: like an HTTP interceptor plus a route guard, but declared per route as a parameter.
"""

from typing import TYPE_CHECKING, Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

if TYPE_CHECKING:
    from app.services import Services


class Caller(BaseModel, frozen=True):
    tenant_id: str  # the organisation; ownership checks use this
    user_id: str


def parse_dev_tokens(value: str) -> dict[str, Caller]:
    """"tok1=acme:alice,tok2=globex:bob" → {"tok1": Caller(acme, alice), ...}. Malformed entries are skipped."""
    tokens: dict[str, Caller] = {}
    for entry in value.split(","):
        token, _, owner = entry.strip().partition("=")
        tenant, _, user = owner.partition(":")
        if token and tenant and user:
            tokens[token] = Caller(tenant_id=tenant, user_id=user)
    return tokens


# auto_error=False: we raise our own 401 below. Also adds the "Authorize" button to /docs.
_bearer = HTTPBearer(auto_error=False, description="Dev token, e.g. dev-acme-alice")


def get_caller(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Caller:
    services: Services = request.app.state.services
    caller = services.dev_tokens.get(credentials.credentials) if credentials else None
    if caller is None:
        raise HTTPException(
            status_code=401,
            detail="Missing or invalid bearer token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return caller


CallerDep = Annotated[Caller, Depends(get_caller)]
