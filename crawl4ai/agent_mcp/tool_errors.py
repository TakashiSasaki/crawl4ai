"""Bounded, actionable tool argument errors without echoing argument values.

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)
"""
from __future__ import annotations

import json
import re

from jsonschema import ValidationError


class ToolFailure(ValueError):
    def __init__(self, message: str, code="invalid_arguments", *, details=None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


class UpstreamUnavailable(ToolFailure):
    """A redacted adapter-to-backend failure."""


class BackendToolFailure(ToolFailure):
    """Classify native crawl failures without forwarding upstream bodies."""

    def __init__(self, code, detail):
        diagnostic = detail[:8192] if isinstance(detail, str) else ""
        if diagnostic.startswith("{"):
            try:
                decoded = json.loads(diagnostic)
            except ValueError:
                pass
            else:
                if isinstance(decoded, dict) and isinstance(decoded.get("detail"), str):
                    diagnostic = decoded["detail"]
        self.backend_detail = diagnostic
        status_code = code if type(code) is int and 400 <= code <= 599 else None
        if status_code is None:
            match = re.search(r"\bHTTP (?:error )?([45]\d{2})\b", diagnostic, re.I)
            if match:
                status_code = int(match.group(1))
        retry_after_seconds = None
        if code == 504 and diagnostic.casefold() == "upstream request timed out":
            reason = "backend_timeout"
            message = "The Crawl4AI backend timed out while running the tool."
            retryable = True
            retry_after_seconds = 5
        elif re.search(
            r"\b(?:captcha|datadome|cloudflare|turnstile|perimeterx|akamai|incapsula|anti-bot(?:\s+(?:challenge|protection))?|bot protection|challenge detected|challenge page)\b",
            diagnostic,
            re.I,
        ):
            reason = "target_challenge"
            message = "The target site returned an anti-bot challenge."
            retryable = False
        elif status_code == 429:
            reason = "target_rate_limited"
            message = "The target site rate-limited the request."
            retryable = True
            retry_after_seconds = 30
        elif status_code == 401:
            reason = "target_unauthorized"
            message = "The target site requires authentication (HTTP 401)."
            retryable = False
        elif status_code == 403 or re.search(r"\b(?:access denied|forbidden|blocked)\b", diagnostic, re.I):
            reason = "target_access_denied"
            message = "The target site denied access."
            retryable = False
        elif status_code == 404:
            reason = "target_not_found"
            message = "The target page was not found (HTTP 404)."
            retryable = False
        elif status_code == 410:
            reason = "target_gone"
            message = "The target page is no longer available (HTTP 410)."
            retryable = False
        elif status_code == 406:
            reason = "target_http_error"
            message = "The target site rejected the request format (HTTP 406)."
            retryable = False
        elif status_code == 412:
            reason = "target_http_error"
            message = "The target site rejected request preconditions (HTTP 412)."
            retryable = False
        elif status_code == 451:
            reason = "target_http_error"
            message = "The target page is unavailable for legal reasons (HTTP 451)."
            retryable = False
        elif re.search(r"\b(?:net::ERR_[A-Z_]+|page\.goto|navigation (?:failed|timeout|error))\b",
                       diagnostic, re.I):
            reason = "navigation_failed"
            message = "The browser could not navigate to the target page."
            retryable = False
        elif re.search(r"\b(?:timed out|timeout)\b", diagnostic, re.I):
            reason = "target_timeout"
            message = "The request to the target page timed out."
            retryable = True
            retry_after_seconds = 5
        elif status_code is not None and 400 <= status_code <= 499:
            reason = "target_http_error"
            message = f"The target site returned HTTP {status_code}."
            retryable = False
        elif status_code is not None and 500 <= status_code <= 599:
            reason = "target_server_error"
            message = f"The target site returned HTTP {status_code}."
            retryable = True
            retry_after_seconds = 5
        else:
            reason = "backend_reported_error"
            message = "The Crawl4AI backend reported a tool failure."
            retryable = False
        details = {"reason": reason, "retryable": retryable}
        if retry_after_seconds is not None:
            details["retry_after_seconds"] = retry_after_seconds
        if status_code is not None:
            details["status_code"] = status_code
        # Always emit a string error code so clients that require string codes
        # preserve structured error fields (status_code, reason, operation_id).
        super().__init__(message, reason if type(code) is int else code, details=details)


def safe_name(value) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", "?", str(value))[:80]


def limited_names(values, limit=20):
    return [safe_name(value) for value in sorted(values)[:limit]]


def argument_failure(error: ValidationError) -> ToolFailure:
    # Nullable objects often wrap the useful nested error in anyOf.
    if error.validator in {"anyOf", "oneOf"} and error.context:
        candidates = []
        def leaves(item):
            if item.context:
                for child in item.context:
                    leaves(child)
            else:
                candidates.append(item)
        leaves(error)
        error = max(candidates, key=lambda item: (
            len(item.absolute_path), item.validator != "type",
            item.validator_value != "null",
        ))
    path = [part if isinstance(part, int) else safe_name(part)
            for part in list(error.absolute_path)[:12]]
    location = "arguments" + "".join(f"[{part}]" if isinstance(part, int) else "." + part for part in path)
    details = {"parameter_path": path, "constraint": safe_name(error.validator)}
    schema = error.schema
    if error.validator == "additionalProperties" and isinstance(error.instance, dict):
        properties = schema.get("properties", {})
        patterns = schema.get("patternProperties", {})
        unknown = [key for key in error.instance
                   if key not in properties and not any(re.search(pattern, key) for pattern in patterns)]
        names = limited_names(unknown)
        allowed = limited_names(properties, 40)
        details.update(unknown_parameters=names, allowed_parameters=allowed,
                       parameters_truncated=len(unknown) > len(names) or len(properties) > len(allowed))
        message = (f"Unrecognized parameter(s) at {location}: " + ", ".join(json.dumps(name) for name in names)
                   + ". Allowed parameters: " + ", ".join(allowed) + ".")
    elif error.validator == "required" and isinstance(error.instance, dict):
        missing = [key for key in error.validator_value if key not in error.instance]
        details["missing_parameters"] = limited_names(missing)
        message = f"Missing required parameter(s) at {location}: " + ", ".join(details["missing_parameters"]) + "."
    elif error.validator == "type":
        expected = error.validator_value
        expected = expected if isinstance(expected, list) else [expected]
        details["expected_types"] = limited_names(expected)
        message = f"Invalid {location}: expected " + " or ".join(details["expected_types"]) + "."
    elif error.validator in {"minimum", "maximum", "minLength", "maxLength", "minItems", "maxItems"}:
        details["limit"] = error.validator_value
        message = f"Invalid {location}: {error.validator} must be {error.validator_value}."
    else:
        message = f"Invalid {location}: {safe_name(error.validator)} constraint failed. Check this parameter's schema."
    return ToolFailure(message, details=details)
