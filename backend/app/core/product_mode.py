"""Explicit deployment scope; a missing/invalid value fails closed to catalog."""

from os import getenv

from fastapi import Depends

from app.core.auth import AuthenticatedSession, AuthFailure, require_authenticated_session


def catalog_only() -> bool:
    return getenv("EDUMIND_PRODUCT_MODE", "catalog_only") != "dynamic"


def course_generation_enabled() -> bool:
    return not catalog_only() and getenv("EDUMIND_OM_GENERATION_DEV") == "1"


async def require_dynamic_mode(
    current: AuthenticatedSession = Depends(require_authenticated_session),
) -> None:
    if catalog_only():
        raise AuthFailure(409, "FEATURE_UNAVAILABLE", "Feature is unavailable in this course.")


async def require_legacy_course_generation(
    _current: AuthenticatedSession = Depends(require_authenticated_session),
) -> None:
    """Reject retired writes before resolving their execution dependencies."""
    raise AuthFailure(409, "FREE_COURSE_DISABLED", "Legacy course generation has been retired.")
