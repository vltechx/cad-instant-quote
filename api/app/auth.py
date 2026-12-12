"""Who is calling? One dependency, `get_caller`, answers that for every route.

- **local mode:** a fixed dev token maps to a {tenant_id, user_id} (see LOCAL_DEV_TOKENS).
- **aws mode:** Google sign-in through Cognito. API Gateway's JWT authorizer has already checked the
  access token's signature, issuer, expiry and app client before Lambda runs, and passes the verified
  claims in the event. We only read them: each user is their own tenant, keyed by their Cognito `sub`.
  Dev tokens never work in aws mode.

The token always comes in the `Authorization: Bearer ...` header, never in the URL, because URLs end
up in browser history, proxy logs and CloudWatch.

Angular analogy: like an HTTP interceptor plus a route guard, but declared per route as a parameter.
"""

from typing import TYPE_CHECKING, Annotated, Any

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


def jwt_claims(event: object) -> dict[str, Any] | None:
    """The claims API Gateway's JWT authorizer verified, from the Lambda event (HTTP API payload 2.0).

    None when the request didn't come through an authorized route. Only API Gateway can set
    requestContext, so a client can't forge these.
    """
    try:
        claims = event["requestContext"]["authorizer"]["jwt"]["claims"]  # type: ignore[index]
    except (KeyError, TypeError):
        return None
    return claims if isinstance(claims, dict) else None


def caller_from_claims(claims: dict[str, Any] | None) -> Caller | None:
    """One tenant per user: tenant_id = user_id = the Cognito `sub` (a stable UUID per user).

    Only access tokens are accepted. An ID token has the same issuer and audience, so the authorizer
    would let it through; it's meant for the client, not for APIs.
    """
    if not claims or claims.get("token_use") != "access":
        return None
    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub:
        return None
    return Caller(tenant_id=sub, user_id=sub)


# auto_error=False: we raise our own 401 below. Also adds the "Authorize" button to /docs.
_bearer = HTTPBearer(auto_error=False, description="Local: a dev token, e.g. dev-acme-alice. AWS: a Cognito access token.")

UNAUTHORIZED = HTTPException(status_code=401, detail="Missing or invalid bearer token.", headers={"WWW-Authenticate": "Bearer"})


def get_caller(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Caller:
    services: Services = request.app.state.services
    if services.settings.app_mode == "aws":
        caller = caller_from_claims(jwt_claims(request.scope.get("aws.event")))
    else:
        caller = services.dev_tokens.get(credentials.credentials) if credentials else None
    if caller is None:
        raise UNAUTHORIZED
    return caller


CallerDep = Annotated[Caller, Depends(get_caller)]
