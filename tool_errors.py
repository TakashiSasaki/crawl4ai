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
