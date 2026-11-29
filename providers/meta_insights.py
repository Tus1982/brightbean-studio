"""Helpers shared by Meta-backed providers."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from .exceptions import APIError

logger = logging.getLogger(__name__)

META_PERMISSION_ERROR_CODES = {10, 190, 200}
META_PERMISSION_ERROR_MARKERS = (
    "access token",
    "authorization",
    "authorized",
    "insufficient",
    "permission",
    "permissions",
    "scope",
)


def parse_insights_response(data: dict[str, Any]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    periods: dict[str, str] = {}
    for entry in data.get("data", []):
        name = entry.get("name", "")
        if not name:
            continue
        period = entry.get("period", "")
        if periods.get(name) == "lifetime" and period != "lifetime":
            continue
        if "total_value" in entry:
            value = entry.get("total_value", {}).get("value", 0)
        else:
            value = entry.get("values", [{}])[0].get("value", 0)
        if name not in values or period == "lifetime":
            values[name] = value
            periods[name] = period
            continue
    return values


def is_meta_object_unavailable(exc: Exception) -> bool:
    """Meta cannot expose this Graph object or its insights edge to this caller."""
    if not isinstance(exc, APIError) or exc.status_code != 400 or not isinstance(exc.raw_response, dict):
        return False
    error = exc.raw_response.get("error")
    if not isinstance(error, dict) or error.get("code") != 100:
        return False
    return (
        error.get("error_subcode") == 33
        or "tried accessing nonexisting field (insights)" in str(error.get("message", "")).lower()
    )


def is_meta_permission_error(exc: APIError) -> bool:
    """Return true for Meta auth/scope errors that should trigger reconnect handling."""
    error = exc.raw_response.get("error") if isinstance(exc.raw_response, dict) else None
    error = error if isinstance(error, dict) else {}
    code = error.get("code")
    if code in META_PERMISSION_ERROR_CODES or exc.status_code in (401, 403):
        return True
    # Graph also calls invalid metric values "OAuthException"; the exception
    # type or its serialized envelope alone says nothing about the grant.
    detail = " ".join(str(error[key]) for key in ("message", "error_user_msg") if error.get(key))
    message = (detail or str(exc)).lower()
    return any(marker in message for marker in META_PERMISSION_ERROR_MARKERS)


def fetch_insights_safe(
    request: Callable[..., Any],
    *,
    platform: str,
    endpoint: str,
    access_token: str,
    metrics: list[str],
    base_params: dict[str, Any] | None = None,
    metric_params: dict[str, dict[str, Any]] | None = None,
    endpoint_type: str = "insights",
    require_success: bool = False,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Isolate invalid metrics, optionally requiring a successful insights response."""
    values: dict[str, Any] = {}
    errors: dict[str, str] = {}
    first_error: APIError | None = None
    successful_response = False
    for metric in metrics:
        params = {**(base_params or {}), **(metric_params or {}).get(metric, {}), "metric": metric}
        try:
            resp = request("GET", endpoint, access_token=access_token, params=params)
        except APIError as exc:
            if is_meta_object_unavailable(exc) or is_meta_permission_error(exc):
                raise
            first_error = first_error or exc
            errors[metric] = str(exc)
            logger.warning(
                "Skipping unsupported %s %s metric %s at %s: %s",
                platform,
                endpoint_type,
                metric,
                endpoint,
                exc,
            )
            continue
        successful_response = True
        values.update(parse_insights_response(resp.json()))
    if require_success and not successful_response and first_error is not None:
        raise first_error
    return values, errors
