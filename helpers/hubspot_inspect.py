"""Print the HubSpot IDs needed to configure fetch_hubspot.py.

Read-only: lists custom objects, pipelines with their stage IDs, custom
properties, and owners. Nothing in HubSpot or TimeCamp is changed.
"""

import argparse
import os
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fetch_hubspot import HubSpotApiError, HubSpotClient
from src.console import make_output_unicode_safe


def describe_account(client: Any, object_types: Iterable[str]) -> List[str]:
    lines: List[str] = ["Custom objects (use the type ID as HUBSPOT_OBJECT_TYPE):"]
    schemas = client.get_object_schemas()
    if not schemas:
        lines.append("  (none)")
    for schema in schemas:
        lines.append(
            f"  {schema.get('objectTypeId')}  "
            f"{(schema.get('labels') or {}).get('plural') or schema.get('name')}  "
            f"(name property: {schema.get('primaryDisplayProperty')})"
        )

    for object_type in object_types:
        lines.append("")
        lines.append(f"Object {object_type}")
        lines.extend(describe_pipelines(client.get_pipelines(object_type)))
        lines.extend(describe_properties(client.get_properties(object_type)))

    lines.append("")
    lines.append("Owners (values of user properties such as hubspot_owner_id):")
    owners = client.get_owners()
    if not owners:
        lines.append("  (none)")
    for owner in owners:
        name = " ".join(
            str(owner.get(key) or "") for key in ("firstName", "lastName")
        ).strip()
        parts = [
            str(owner.get("id")),
            str(owner.get("email") or "(no email)"),
            name,
            "[deactivated]" if owner.get("archived") else "",
        ]
        lines.append("  " + "  ".join(part for part in parts if part))
    return lines


def describe_pipelines(pipelines: List[Dict[str, Any]]) -> List[str]:
    lines = ["  Pipelines (HUBSPOT_PIPELINE_IDS) and stages (HUBSPOT_ARCHIVED_STAGE_IDS):"]
    if not pipelines:
        lines.append("    (none)")
    for pipeline in pipelines:
        lines.append(f"    {pipeline.get('id')}  {pipeline.get('label')}")
        stages = sorted(
            pipeline.get("stages") or [],
            key=lambda stage: stage.get("displayOrder", 0),
        )
        for stage in stages:
            lines.append(f"      stage {stage.get('id')}  {stage.get('label')}")
    return lines


def describe_properties(properties: List[Dict[str, Any]]) -> List[str]:
    lines = ["  Custom properties (internal name, label, type):"]
    custom = [
        prop
        for prop in properties
        if not prop.get("hubspotDefined") and not prop.get("archived")
    ]
    if not custom:
        lines.append("    (none)")
    for prop in sorted(custom, key=lambda item: str(item.get("name"))):
        lines.append(
            f"    {prop.get('name')}  \"{prop.get('label')}\"  "
            f"{prop.get('type')}/{prop.get('fieldType')}"
        )
    return lines


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Print HubSpot object, pipeline, stage, and owner IDs."
    )
    parser.add_argument(
        "--object-type",
        action="append",
        help=(
            "Object to describe, for example tickets or 2-12345678. Repeatable. "
            "Default: HUBSPOT_OBJECT_TYPE, or every custom object."
        ),
    )
    return parser.parse_args()


def main() -> None:
    from dotenv import load_dotenv

    load_dotenv(override=True)
    make_output_unicode_safe()
    args = parse_args()
    token = os.getenv("HUBSPOT_ACCESS_TOKEN", "").strip()
    if not token:
        raise SystemExit("Error: HUBSPOT_ACCESS_TOKEN must be set in .env")

    client = HubSpotClient(token)
    try:
        object_types = args.object_type or [
            value
            for value in [os.getenv("HUBSPOT_OBJECT_TYPE", "").strip()]
            if value
        ]
        if not object_types:
            object_types = [
                str(schema["objectTypeId"])
                for schema in client.get_object_schemas()
                if schema.get("objectTypeId")
            ]
        lines = describe_account(client, object_types)
    except HubSpotApiError as exc:
        raise SystemExit(f"Error: {exc}") from exc
    print("\n".join(lines))


if __name__ == "__main__":
    main()
