from __future__ import annotations

import logging
import math
import re
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
import jwt
from jwt import PyJWKClient

from api.db.users import get_user_by_email
from api.services.app_settings import get_setting_value

logger = logging.getLogger(__name__)

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
JWT_VALUE_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\."
    r"[A-Za-z0-9_-]{8,}(?![A-Za-z0-9_-])"
)
JWKS_CACHE_TTL_SECONDS = 3600
JWKS_REQUEST_TIMEOUT_SECONDS = 10
JWKS_REQUEST_HEADERS = {
    "User-Agent": "PlexIntel/1.0",
    "Accept": "application/json",
}

_jwks_clients: dict[str, tuple[PyJWKClient, float]] = {}


class PrincipalKind(str, Enum):
    UNCLASSIFIED = "unclassified"
    END_USER = "end_user"
    SERVICE = "service"
    DELEGATED = "delegated"


@dataclass(frozen=True)
class OAuthPrincipal:
    """Allowlisted, signed facts. No bearer, profile, or per-token identifier."""

    issuer: str
    subject: str = field(repr=False)
    expires_at: int | float
    scopes: frozenset[str]
    client_id: str | None
    kind: PrincipalKind
    grant_type: str | None = None


@dataclass(frozen=True)
class MCPAuthContext:
    auth_method: str
    email: str | None = None
    plex_username: str | None = None
    user_id: int | None = None
    is_admin: bool = False
    principal: OAuthPrincipal | None = field(default=None, repr=False)

    # Personal reports require an unambiguous, single resource audience.
    validated_audience: str | None = None

    def end_user_key(self, *, authorized_client_id: str) -> tuple[str, str] | None:
        """Identity only. The caller must pin the client from trusted configuration."""
        p = self.principal
        if (
            self.auth_method != "jwt" or p is None or p.kind is not PrincipalKind.END_USER
            or not authorized_client_id or p.client_id != authorized_client_id
            or p.expires_at <= time.time()
        ):
            return None
        return p.issuer, p.subject


@dataclass(frozen=True)
class MCPOAuthSettings:
    issuer_url: str | None
    audience: str | None
    email_claim: str
    resource_url: str | None = None
    required_scopes: tuple[str, ...] = ("plexintel.read",)


class MCPTokenStatus(str, Enum):
    VALID = "valid"
    INVALID = "invalid"
    WRONG_ISSUER = "wrong_issuer"
    WRONG_AUDIENCE = "wrong_audience"
    EXPIRED = "expired"
    NOT_YET_VALID = "not_yet_valid"
    INSUFFICIENT_SCOPE = "insufficient_scope"
    UNMAPPED_EMAIL = "unmapped_email"
    CONFIGURATION_ERROR = "configuration_error"


@dataclass(frozen=True)
class MCPTokenValidation:
    status: MCPTokenStatus
    context: MCPAuthContext | None = None
    claims: dict[str, Any] | None = field(default=None, repr=False)


def _principal_kind(claims: dict[str, Any]) -> PrincipalKind:
    # The dedicated issuer mapping emits both fields after checking the
    # originating session and entitlement. A grant alone proves neither.
    if "act" in claims or "may_act" in claims or "impersonator" in claims:
        return PrincipalKind.DELEGATED
    marker = claims.get("plexintel_principal_type")
    grant = claims.get("grant_type")
    grants = [claims[key] for key in ("grant_type", "gty") if key in claims]
    if (
        marker == "service" or claims.get("is_service_account") is True
        or "client_credentials" in grants or "client-credentials" in grants
    ):
        return PrincipalKind.SERVICE
    if (
        marker == "end_user" and claims.get("azp")
        and claims.get("is_service_account", False) is False
        and grant in ("authorization_code", "refresh_token")
        and claims.get("gty", grant) == grant
    ):
        return PrincipalKind.END_USER
    return PrincipalKind.UNCLASSIFIED


def _principal_from_claims(claims: dict[str, Any]) -> OAuthPrincipal | None:
    subject, expiry = claims.get("sub"), claims.get("exp")
    if not isinstance(subject, str) or not re.fullmatch(r"[!-~]{1,255}", subject):
        return None
    if (
        type(expiry) not in (int, float) or not 0 < expiry < 2**63
        or not math.isfinite(expiry) or expiry <= time.time()
    ):
        return None
    clients = [claims[key] for key in ("azp", "client_id") if key in claims]
    if any(not isinstance(c, str) or not re.fullmatch(r"[!-~]{1,255}", c) for c in clients):
        return None
    if len(set(clients)) > 1:
        return None
    for value in (claims.get("scope"), claims.get("scp")):
        if value is None or isinstance(value, str):
            continue
        if not isinstance(value, list) or any(
            not isinstance(part, str) or not part or part.split() != [part] for part in value
        ):
            return None
    kind = _principal_kind(claims)
    return OAuthPrincipal(
        issuer=claims["iss"], subject=subject, expires_at=expiry,
        scopes=frozenset(_extract_scopes(claims)),
        client_id=clients[0] if clients else None, kind=kind,
        grant_type=claims["grant_type"] if kind is PrincipalKind.END_USER else None,
    )


def get_mcp_oauth_settings() -> MCPOAuthSettings:
    resource_url = _normalize_resource_url(get_setting_value("mcp.oauth.resource_url"))
    return MCPOAuthSettings(
        issuer_url=_normalize_issuer_url(get_setting_value("mcp.oauth.issuer_url")),
        audience=_normalize_optional(get_setting_value("mcp.oauth.audience")),
        email_claim=_normalize_optional(get_setting_value("mcp.oauth.email_claim")) or "email",
        resource_url=resource_url,
        required_scopes=_split_scopes(get_setting_value("mcp.oauth.required_scopes", default="plexintel.read")),
    )


def reset_jwks_cache() -> None:
    _jwks_clients.clear()


def authenticate_bearer_token(token: str, oauth_settings: MCPOAuthSettings | None = None) -> MCPAuthContext | None:
    result = validate_bearer_token(token, oauth_settings)
    return result.context if result.status in (MCPTokenStatus.VALID, MCPTokenStatus.UNMAPPED_EMAIL) else None


def validate_bearer_token(token: str, oauth_settings: MCPOAuthSettings | None = None) -> MCPTokenValidation:
    if not (token or "").strip():
        return MCPTokenValidation(MCPTokenStatus.INVALID)
    result = validate_oauth_identity(token, oauth_settings or get_mcp_oauth_settings())
    if result.status is not MCPTokenStatus.VALID:
        return result
    actor = result.context
    user = get_user_by_email(actor.email)
    if not user:
        return MCPTokenValidation(MCPTokenStatus.UNMAPPED_EMAIL, actor)
    return MCPTokenValidation(
        MCPTokenStatus.VALID,
        MCPAuthContext(
            auth_method="jwt", email=actor.email, principal=actor.principal,
            validated_audience=actor.validated_audience,
            plex_username=user.get("username"), user_id=user.get("user_id"),
            is_admin=bool(user.get("is_admin")),
        ),
    )


def validate_oauth_identity(token: str, settings: MCPOAuthSettings) -> MCPTokenValidation:
    """Validate the signed principal without querying the legacy email directory."""
    normalized = (token or "").strip()
    if not normalized:
        return MCPTokenValidation(MCPTokenStatus.INVALID)

    expected_audience = settings.audience or settings.resource_url
    if not settings.issuer_url or not expected_audience or not settings.required_scopes:
        return MCPTokenValidation(MCPTokenStatus.CONFIGURATION_ERROR)

    decoded = _decode_jwt_result(normalized, settings, expected_audience)
    if decoded.status is not MCPTokenStatus.VALID:
        return decoded
    claims = decoded.claims
    assert claims is not None

    principal = _principal_from_claims(claims)
    if principal is None:
        return MCPTokenValidation(MCPTokenStatus.INVALID)
    if not set(settings.required_scopes).issubset(principal.scopes):
        _log_jwt_validation_failure(
            normalized,
            settings,
            expected_audience,
            stage="scope",
            exception_class="MissingRequiredScope",
            exception_message="Access token does not contain every required scope",
            claims=claims,
        )
        return MCPTokenValidation(MCPTokenStatus.INSUFFICIENT_SCOPE)

    # Keep raw claims local to decoding. REST's legacy claims field is a
    # separate contract and intentionally stays empty on returned results.
    aud = claims.get("aud")
    audience = expected_audience if aud == expected_audience or aud == [expected_audience] else None
    email = extract_email_from_claims(claims, settings.email_claim)
    if not email:
        _log_jwt_validation_failure(
            normalized,
            settings,
            expected_audience,
            stage="identity_claim",
            exception_class="MissingIdentityClaim",
            exception_message="Access token does not contain a usable identity claim",
            claims=claims,
        )
        return MCPTokenValidation(MCPTokenStatus.UNMAPPED_EMAIL, MCPAuthContext("jwt", principal=principal, validated_audience=audience))

    return MCPTokenValidation(
        MCPTokenStatus.VALID,
        MCPAuthContext(auth_method="jwt", email=email, principal=principal, validated_audience=audience),
    )


def extract_email_from_claims(claims: dict[str, Any], email_claim: str) -> str | None:
    for key in (email_claim, "email", "preferred_username"):
        value = claims.get(key)
        if isinstance(value, str):
            normalized = value.strip()
            if EMAIL_PATTERN.match(normalized):
                return normalized
    return None


def _decode_jwt(token: str, settings: MCPOAuthSettings) -> dict[str, Any] | None:
    expected_audience = settings.audience or settings.resource_url
    if not expected_audience:
        return None
    result = _decode_jwt_result(token, settings, expected_audience)
    return result.claims if result.status is MCPTokenStatus.VALID else None


def _decode_jwt_result(token: str, settings: MCPOAuthSettings, expected_audience: str) -> MCPTokenValidation:
    stage = "jwks_signing_key"
    try:
        signing_key = _get_signing_key(token, settings.issuer_url)
        stage = "signature_and_registered_claims"
        decode_kwargs: dict[str, Any] = {
            "algorithms": ["RS256", "RS384", "RS512", "ES256", "ES384", "ES512"],
            "options": {"verify_aud": True, "verify_iss": False},
            "audience": expected_audience,
        }
        claims = jwt.decode(token, signing_key.key, **decode_kwargs)
        stage = "issuer"
        token_issuer = claims.get("iss")
        if not _issuer_matches(token_issuer, settings.issuer_url):
            _log_jwt_validation_failure(
                token,
                settings,
                expected_audience,
                stage=stage,
                exception_class="InvalidIssuerError",
                exception_message="Token issuer does not exactly match configured issuer",
                claims=claims,
            )
            return MCPTokenValidation(MCPTokenStatus.WRONG_ISSUER)
        return MCPTokenValidation(MCPTokenStatus.VALID, claims=claims)
    except jwt.ExpiredSignatureError as exc:
        _log_jwt_validation_failure(token, settings, expected_audience, stage=stage, exception=exc)
        return MCPTokenValidation(MCPTokenStatus.EXPIRED)
    except jwt.ImmatureSignatureError as exc:
        _log_jwt_validation_failure(token, settings, expected_audience, stage=stage, exception=exc)
        return MCPTokenValidation(MCPTokenStatus.NOT_YET_VALID)
    except jwt.InvalidAudienceError as exc:
        _log_jwt_validation_failure(token, settings, expected_audience, stage=stage, exception=exc)
        return MCPTokenValidation(MCPTokenStatus.WRONG_AUDIENCE)
    except (jwt.PyJWTError, TypeError, OverflowError) as exc:
        _log_jwt_validation_failure(token, settings, expected_audience, stage=stage, exception=exc)
        return MCPTokenValidation(MCPTokenStatus.INVALID)
    except (httpx.HTTPError, ValueError) as exc:
        _log_jwt_validation_failure(
            token,
            settings,
            expected_audience,
            stage=stage,
            exception=exc,
            level=logging.WARNING,
        )
        return MCPTokenValidation(MCPTokenStatus.CONFIGURATION_ERROR)


def _log_jwt_validation_failure(
    token: str,
    settings: MCPOAuthSettings,
    expected_audience: str,
    *,
    stage: str,
    exception: Exception | None = None,
    exception_class: str | None = None,
    exception_message: str | None = None,
    claims: dict[str, Any] | None = None,
    level: int = logging.INFO,
) -> None:
    header: dict[str, Any] = {}
    unverified_claims = claims or {}
    try:
        header = jwt.get_unverified_header(token)
    except (jwt.PyJWTError, TypeError, ValueError):
        pass
    if claims is None:
        try:
            decoded = jwt.decode(
                token,
                options={
                    "verify_signature": False,
                    "verify_exp": False,
                    "verify_nbf": False,
                    "verify_aud": False,
                    "verify_iss": False,
                },
            )
            if isinstance(decoded, dict):
                unverified_claims = decoded
        except (jwt.PyJWTError, TypeError, ValueError):
            pass

    error_class = exception_class or (type(exception).__name__ if exception else "ValidationError")
    error_message = exception_message if exception_message is not None else str(exception or "JWT validation failed")
    identity_presence = {
        "configured": settings.email_claim in unverified_claims,
        "email": "email" in unverified_claims,
        "preferred_username": "preferred_username" in unverified_claims,
        "sub": "sub" in unverified_claims,
    }

    def safe(value: Any) -> Any:
        return _safe_diagnostic_value(value, token)

    logger.log(
        level,
        "MCP JWT validation failed stage=%s exception_class=%s exception_message=%s "
        "alg=%s kid=%s iss=%s aud=%s exp=%s nbf=%s scope=%s scp=%s "
        "expected_issuer=%s expected_audience=%s required_scopes=%s identity_claims_present=%s",
        safe(stage),
        safe(error_class),
        _sanitize_exception_message(error_message, token),
        safe(header.get("alg")),
        safe(header.get("kid")),
        safe(unverified_claims.get("iss")),
        safe(unverified_claims.get("aud")),
        safe(unverified_claims.get("exp")),
        safe(unverified_claims.get("nbf")),
        safe(unverified_claims.get("scope")),
        safe(unverified_claims.get("scp")),
        safe(settings.issuer_url),
        safe(expected_audience),
        safe(settings.required_scopes),
        identity_presence,
    )


def _sanitize_exception_message(message: str, token: str) -> str:
    sanitized = str(message or "JWT validation failed")
    if token:
        sanitized = sanitized.replace(token, "<redacted-token>")
    sanitized = JWT_VALUE_PATTERN.sub("<redacted-token>", sanitized)
    sanitized = re.sub(r"[\x00-\x1f\x7f]", " ", sanitized)
    return sanitized[:500]


def _safe_diagnostic_value(value: Any, token: str) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        sanitized = value.replace(token, "<redacted-token>") if token else value
        sanitized = JWT_VALUE_PATTERN.sub("<redacted-token>", sanitized)
        return re.sub(r"[\x00-\x1f\x7f]", " ", sanitized)[:500]
    if isinstance(value, (list, tuple)):
        return tuple(_safe_diagnostic_value(item, token) for item in value[:20])
    return f"<{type(value).__name__}>"


def _issuer_matches(token_issuer: Any, configured_issuer: str | None) -> bool:
    if not configured_issuer or not isinstance(token_issuer, str):
        return False
    return token_issuer == configured_issuer


def resolve_context_from_email(email: str, auth_method: str) -> MCPAuthContext:
    normalized = (email or "").strip()
    if not normalized:
        return MCPAuthContext(auth_method=auth_method)

    user = get_user_by_email(normalized)
    if user:
        return MCPAuthContext(
            auth_method=auth_method,
            email=normalized,
            plex_username=user.get("username"),
            user_id=user.get("user_id"),
            is_admin=bool(user.get("is_admin")),
        )
    return MCPAuthContext(auth_method=auth_method, email=normalized)


def _get_signing_key(token: str, issuer_url: str):
    client = _get_jwks_client(issuer_url)
    return client.get_signing_key_from_jwt(token)


def _get_jwks_client(issuer_url: str) -> PyJWKClient:
    now = time.time()
    cached = _jwks_clients.get(issuer_url)
    if cached and now - cached[1] < JWKS_CACHE_TTL_SECONDS:
        return cached[0]

    jwks_uri = _fetch_jwks_uri(issuer_url)
    client = PyJWKClient(
        jwks_uri,
        cache_keys=True,
        headers=JWKS_REQUEST_HEADERS,
        timeout=JWKS_REQUEST_TIMEOUT_SECONDS,
    )
    _jwks_clients[issuer_url] = (client, now)
    return client


def _fetch_jwks_uri(issuer_url: str) -> str:
    discovery_url = urljoin(f"{issuer_url}/", ".well-known/openid-configuration")
    with httpx.Client(timeout=10.0) as client:
        response = client.get(discovery_url)
        response.raise_for_status()
        payload = response.json()
    jwks_uri = payload.get("jwks_uri")
    if not jwks_uri:
        raise ValueError(f"OIDC discovery for {issuer_url} did not return jwks_uri")
    return str(jwks_uri)


def _normalize_issuer_url(value: str | None) -> str | None:
    return _normalize_optional(value)


def _normalize_optional(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip()
    return normalized or None


def _normalize_resource_url(value: str | None) -> str | None:
    normalized = _normalize_optional(value)
    if not normalized:
        return None
    parts = urlsplit(normalized)
    if not parts.scheme or not parts.netloc:
        return normalized
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", parts.query, ""))


def _split_scopes(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    return tuple(dict.fromkeys(part for part in re.split(r"[\s,]+", str(value).strip()) if part))


def _extract_scopes(claims: dict[str, Any]) -> set[str]:
    scopes: set[str] = set()
    for claim_name in ("scope", "scp"):
        value = claims.get(claim_name)
        if isinstance(value, str):
            scopes.update(part for part in value.split() if part)
        elif isinstance(value, (list, tuple)):
            scopes.update(str(part).strip() for part in value if str(part).strip())
    return scopes


def oauth_resource_metadata_url(resource_url: str | None) -> str | None:
    if not resource_url:
        return None
    parts = urlsplit(resource_url)
    if not parts.scheme or not parts.netloc:
        return None
    return urlunsplit((parts.scheme, parts.netloc, "/.well-known/oauth-protected-resource", "", ""))


def build_oauth_challenge(
    settings: MCPOAuthSettings,
    *,
    error: str = "invalid_token",
    description: str = "Authentication required",
) -> str:
    def safe(value: str) -> str:
        return re.sub(r"[^\x20-\x21\x23-\x5b\x5d-\x7e]", " ", value).replace("\\", " ").strip()

    metadata_url = oauth_resource_metadata_url(settings.resource_url) or ""
    scope = " ".join(settings.required_scopes)
    return (
        f'Bearer resource_metadata="{safe(metadata_url)}", scope="{safe(scope)}", '
        f'error="{safe(error)}", error_description="{safe(description)}"'
    )
