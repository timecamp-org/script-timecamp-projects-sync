from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional

INTERNAL_PROJECT_CUSTOM_FIELD_PREFIX = "cf_"


@dataclass
class TaskCustomFieldSyncResult:
    assigned: int = 0
    current: int = 0


def get_task_custom_fields(task: Dict[str, Any]) -> Dict[str, str]:
    """Return TimeCamp custom field template id -> value from a source task."""
    raw_value = task.get("custom_fields")
    if not isinstance(raw_value, dict):
        return {}

    custom_fields: Dict[str, str] = {}
    for template_id, field_value in raw_value.items():
        mapped_id = str(template_id).strip()
        if not mapped_id:
            continue

        if field_value is None:
            continue

        value = str(field_value).strip()
        if not value:
            continue

        custom_fields[mapped_id] = value

    return custom_fields


def internal_project_custom_field_values(
    project: Mapping[str, Any],
) -> Dict[str, Optional[str]]:
    """Return template id -> current value from an internal projects payload.

    The internal projects endpoint returns each task custom field as a
    ``cf_<template id>`` key whose value is null when the field is empty.
    """
    values: Dict[str, Optional[str]] = {}
    for key, value in project.items():
        if not isinstance(key, str):
            continue
        if not key.startswith(INTERNAL_PROJECT_CUSTOM_FIELD_PREFIX):
            continue

        template_id = key[len(INTERNAL_PROJECT_CUSTOM_FIELD_PREFIX):]
        if not template_id:
            continue

        values[template_id] = None if value is None else str(value).strip()

    return values


def sync_custom_fields_to_task(
    client: Any,
    timecamp_task_id: Any,
    source_task: Dict[str, Any],
    current_values: Optional[Mapping[str, Optional[str]]] = None,
) -> TaskCustomFieldSyncResult:
    """Assign source custom_fields values onto a TimeCamp task.

    When ``current_values`` is given, only values that differ from TimeCamp are
    written. A template missing from ``current_values`` is always written, so
    the TimeCamp API reports an unknown template instead of silently skipping
    it. Without ``current_values`` every value is written.
    """
    custom_fields = get_task_custom_fields(source_task)
    result = TaskCustomFieldSyncResult()

    for template_id, value in custom_fields.items():
        if (
            current_values is not None
            and template_id in current_values
            and current_values[template_id] == value
        ):
            result.current += 1
            continue

        client.assign_custom_field_to_task(
            task_id=timecamp_task_id,
            template_id=template_id,
            value=value,
        )
        result.assigned += 1

    return result
