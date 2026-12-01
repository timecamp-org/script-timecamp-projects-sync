import argparse
import json
import os
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Optional
from urllib.parse import urlparse

import requests
from dotenv import load_dotenv

from src.console import make_output_unicode_safe

load_dotenv(override=True)


HUBSPOT_API_BASE_URL = "https://api.hubapi.com"
EXTERNAL_ID_PREFIX = "hubspot_"
DEFAULT_USER_PROPERTIES = ("hubspot_owner_id",)
PAGE_SIZE = 100
MAX_RETRIES = 5
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}

# Standard HubSpot objects use different property names for the record name
# and the pipeline. Custom objects use hs_pipeline / hs_pipeline_stage and
# their schema's primary display property.
STANDARD_OBJECT_DEFAULTS: Dict[str, Dict[str, str]] = {
    "deals": {
        "name": "dealname",
        "pipeline": "pipeline",
        "stage": "dealstage",
    },
    "tickets": {
        "name": "subject",
        "pipeline": "hs_pipeline",
        "stage": "hs_pipeline_stage",
    },
    "companies": {"name": "name"},
    "projects": {
        "name": "hs_name",
        "pipeline": "hs_pipeline",
        "stage": "hs_pipeline_stage",
    },
}
CUSTOM_OBJECT_DEFAULTS = {
    "pipeline": "hs_pipeline",
    "stage": "hs_pipeline_stage",
}


def url_id(value: str) -> str:
    """Return the last path segment of a URL, e.g. a task ID from its link.

    "https://app.example.com/t/abc123?x=1" becomes "abc123". A value that is
    not an http(s) URL is returned unchanged.
    """
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return value
    segments = [segment for segment in parsed.path.split("/") if segment]
    return segments[-1] if segments else value


CUSTOM_FIELD_TRANSFORMS: Dict[str, Callable[[str], str]] = {
    "url_id": url_id,
}


@dataclass(frozen=True)
class CustomFieldMapping:
    property_name: str
    template_id: str
    transform: Optional[str] = None

    def value(self, properties: Dict[str, Any]) -> str:
        value = str(properties.get(self.property_name) or "").strip()
        if value and self.transform:
            value = CUSTOM_FIELD_TRANSFORMS[self.transform](value).strip()
        return value


class HubSpotApiError(RuntimeError):
    """HubSpot returned an error response."""


def hubspot_error_message(response: requests.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict) and body.get("message"):
        return str(body["message"])
    return (getattr(response, "text", "") or "").strip()[:500] or "(no body)"


class HubSpotClient:
    """Read-only HubSpot CRM client.

    The integration must never change HubSpot data, so this client only
    exposes GET requests. Do not add POST, PATCH, PUT, or DELETE calls here.
    """

    def __init__(
        self,
        access_token: str,
        session: Optional[requests.Session] = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.base_url = HUBSPOT_API_BASE_URL
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "Accept": "application/json",
                "Authorization": f"Bearer {access_token}",
                "User-Agent": "TimeCamp-HubSpot-Sync",
            }
        )
        self._sleep = sleep

    def _get(
        self,
        endpoint: str,
        params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        for attempt in range(MAX_RETRIES + 1):
            response = self.session.get(url, params=params, timeout=30)
            if (
                response.status_code in RETRYABLE_STATUS_CODES
                and attempt < MAX_RETRIES
            ):
                delay = retry_delay_seconds(response, attempt)
                print(
                    f"HubSpot returned {response.status_code} for {endpoint}; "
                    f"retrying in {delay:.1f}s"
                )
                self._sleep(delay)
                continue
            if response.status_code >= 400:
                # HubSpot explains auth problems in the body, for example
                # which private app scopes are missing.
                raise HubSpotApiError(
                    f"HubSpot GET {endpoint} failed with HTTP "
                    f"{response.status_code}: {hubspot_error_message(response)}"
                )
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError(
                    f"Unexpected HubSpot response for {endpoint}: {type(data)}"
                )
            return data
        raise RuntimeError("unreachable")  # pragma: no cover

    def _get_all_pages(
        self,
        endpoint: str,
        params: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        page_params = dict(params or {})
        while True:
            data = self._get(endpoint, page_params)
            results.extend(data.get("results", []))
            after = ((data.get("paging") or {}).get("next") or {}).get("after")
            if not after:
                return results
            page_params["after"] = after

    def get_object_schema(self, object_type: str) -> Dict[str, Any]:
        return self._get(f"crm/v3/schemas/{object_type}")

    def get_object_schemas(self) -> List[Dict[str, Any]]:
        """Return all custom object schemas of the account."""
        return self._get("crm/v3/schemas").get("results", [])

    def get_pipelines(self, object_type: str) -> List[Dict[str, Any]]:
        return self._get(f"crm/v3/pipelines/{object_type}").get("results", [])

    def get_properties(self, object_type: str) -> List[Dict[str, Any]]:
        return self._get(f"crm/v3/properties/{object_type}").get("results", [])

    def get_records(
        self,
        object_type: str,
        properties: Iterable[str],
    ) -> List[Dict[str, Any]]:
        # The list endpoint has no 10,000-result cap, unlike CRM search.
        return self._get_all_pages(
            f"crm/v3/objects/{object_type}",
            {
                "limit": PAGE_SIZE,
                "archived": "false",
                "properties": ",".join(properties),
            },
        )

    def get_owners(self) -> List[Dict[str, Any]]:
        # Deactivated owners can still be referenced by records, so both
        # active and archived owners are loaded.
        owners: List[Dict[str, Any]] = []
        for archived in ("false", "true"):
            owners.extend(
                self._get_all_pages(
                    "crm/v3/owners",
                    {"limit": PAGE_SIZE, "archived": archived},
                )
            )
        return owners


class HubSpotFetcher:
    """Fetch HubSpot CRM records as a flat list of TimeCamp tasks."""

    def __init__(self, client: Optional[HubSpotClient] = None):
        access_token = os.getenv("HUBSPOT_ACCESS_TOKEN", "").strip()
        if client is None and not access_token:
            raise ValueError("HUBSPOT_ACCESS_TOKEN must be set in .env")
        self.client = client or HubSpotClient(access_token)

        self.object_type = os.getenv("HUBSPOT_OBJECT_TYPE", "").strip()
        if not self.object_type:
            raise ValueError(
                "HUBSPOT_OBJECT_TYPE must be set in .env, for example deals, "
                "tickets, or a custom object type ID like 2-12345678"
            )
        defaults = STANDARD_OBJECT_DEFAULTS.get(
            self.object_type.casefold(),
            CUSTOM_OBJECT_DEFAULTS,
        )

        self.name_property = (
            os.getenv("HUBSPOT_NAME_PROPERTY", "").strip()
            or defaults.get("name", "")
        )
        self.pipeline_property = (
            os.getenv("HUBSPOT_PIPELINE_PROPERTY", "").strip()
            or defaults.get("pipeline", "")
        )
        self.stage_property = (
            os.getenv("HUBSPOT_STAGE_PROPERTY", "").strip()
            or defaults.get("stage", "")
        )
        self.pipeline_ids = env_list("HUBSPOT_PIPELINE_IDS")
        self.archived_stage_ids = env_list("HUBSPOT_ARCHIVED_STAGE_IDS")
        if self.pipeline_ids and not self.pipeline_property:
            raise ValueError(
                "HUBSPOT_PIPELINE_PROPERTY must be set to use "
                "HUBSPOT_PIPELINE_IDS with this object type"
            )
        if self.archived_stage_ids and not self.stage_property:
            raise ValueError(
                "HUBSPOT_STAGE_PROPERTY must be set to use "
                "HUBSPOT_ARCHIVED_STAGE_IDS with this object type"
            )

        user_properties = os.getenv("HUBSPOT_USER_PROPERTIES")
        self.user_properties = (
            env_list("HUBSPOT_USER_PROPERTIES")
            if user_properties is not None
            else list(DEFAULT_USER_PROPERTIES)
        )
        self.custom_fields = parse_custom_field_mapping(
            os.getenv("HUBSPOT_CUSTOM_FIELDS", "")
        )
        self.description_properties = env_list(
            "HUBSPOT_DESCRIPTION_PROPERTIES"
        )
        # Filled from HubSpot property definitions before records are read.
        self.property_labels: Dict[str, str] = {}
        # sync_projects.py creates the tasks below this TimeCamp task and
        # archives only within its subtree. Without it HubSpot tasks would be
        # created at the top level of the account.
        timecamp_task_id = os.getenv("TIMECAMP_TASK_ID", "").strip()
        if not timecamp_task_id or timecamp_task_id == "0":
            raise ValueError(
                "TIMECAMP_TASK_ID must be set in .env to the TimeCamp task "
                "that HubSpot tasks are created below"
            )

    def fetch_all_data(self) -> List[Dict[str, Any]]:
        if not self.name_property:
            schema = self.client.get_object_schema(self.object_type)
            self.name_property = str(
                schema.get("primaryDisplayProperty") or ""
            ).strip()
            if not self.name_property:
                raise ValueError(
                    f"HubSpot object {self.object_type!r} has no primary "
                    "display property; set HUBSPOT_NAME_PROPERTY in .env"
                )

        self._validate_properties()

        print(f"Fetching HubSpot {self.object_type} records...")
        records = self.client.get_records(
            self.object_type,
            self._requested_properties(),
        )
        print(f"  Found {len(records)} record(s)")

        owners_by_id = build_owner_index(
            self.client.get_owners() if self.user_properties else []
        )

        tasks: List[Dict[str, Any]] = []

        skipped_pipeline = 0
        skipped_archived_stage = 0
        for record in records:
            properties = record.get("properties") or {}
            if self.pipeline_ids and (
                str(properties.get(self.pipeline_property) or "")
                not in self.pipeline_ids
            ):
                skipped_pipeline += 1
                continue
            if (
                str(properties.get(self.stage_property) or "")
                in self.archived_stage_ids
            ):
                skipped_archived_stage += 1
                continue
            tasks.append(
                self._to_timecamp_task(record, owners_by_id)
            )

        if self.pipeline_ids:
            print(f"  Skipped {skipped_pipeline} record(s) outside pipelines")
        if self.archived_stage_ids:
            print(
                f"  Skipped {skipped_archived_stage} record(s) in archived "
                "stages (TimeCamp tasks will be archived)"
            )
        return tasks

    def _requested_properties(self) -> List[str]:
        properties = [
            "hs_object_id",
            self.name_property,
            self.pipeline_property,
            self.stage_property,
            *self.user_properties,
            *(mapping.property_name for mapping in self.custom_fields),
            *self.description_properties,
        ]
        return list(dict.fromkeys(item for item in properties if item))

    def _validate_properties(self) -> None:
        """Fail fast on misspelled property names and load their labels."""
        definitions = self.client.get_properties(self.object_type)
        existing = {
            str(definition.get("name"))
            for definition in definitions
            if definition.get("name")
        }
        self.property_labels = {
            str(definition["name"]): str(definition.get("label") or "").strip()
            for definition in definitions
            if definition.get("name")
        }
        missing = [
            name for name in self._requested_properties() if name not in existing
        ]
        if missing:
            raise ValueError(
                f"HubSpot {self.object_type} has no properties named: "
                f"{', '.join(missing)}"
            )

    def _to_timecamp_task(
        self,
        record: Dict[str, Any],
        owners_by_id: Dict[str, Dict[str, Any]],
    ) -> Dict[str, Any]:
        record_id = str(record["id"])
        properties = record.get("properties") or {}
        external_id = f"{EXTERNAL_ID_PREFIX}{record_id}"
        name = str(properties.get(self.name_property) or "").strip()

        task: Dict[str, Any] = {
            "name": name or f"HubSpot record {record_id}",
            "task_id": external_id,
            "external_task_id": external_id,
            "parent_id": 0,
        }

        assigned_users = build_assigned_users(
            properties,
            self.user_properties,
            owners_by_id,
            record_id,
        )
        if assigned_users:
            task["assigned_users"] = assigned_users

        custom_fields = {
            mapping.template_id: value
            for mapping in self.custom_fields
            if (value := mapping.value(properties))
        }
        if custom_fields:
            task["custom_fields"] = custom_fields

        description = build_description(
            properties,
            self.description_properties,
            self.property_labels,
        )
        if description:
            task["description"] = description

        return task

    @staticmethod
    def save_to_json(
        data: List[Dict[str, Any]],
        filename: str = "tasks.json",
    ) -> str:
        with open(filename, "w", encoding="utf-8") as output_file:
            json.dump(data, output_file, indent=2, ensure_ascii=False)
        return filename


def retry_delay_seconds(response: requests.Response, attempt: int) -> float:
    retry_after = response.headers.get("Retry-After")
    if retry_after:
        try:
            return max(0.0, float(retry_after))
        except ValueError:
            pass
    # HubSpot rate limits use rolling 10-second windows.
    return float(min(2 ** attempt, 10))


def build_owner_index(
    owners: Iterable[Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """Index owners by owner ID and by HubSpot user ID.

    HubSpot user properties normally store owner IDs, but some store user
    IDs. Owner IDs take precedence when both kinds of ID collide.
    """
    by_user_id: Dict[str, Dict[str, Any]] = {}
    by_owner_id: Dict[str, Dict[str, Any]] = {}
    for owner in owners:
        if owner.get("userId") is not None:
            by_user_id.setdefault(str(owner["userId"]), owner)
        if owner.get("id") is not None:
            # Active owners are listed first, so they win over archived ones.
            by_owner_id.setdefault(str(owner["id"]), owner)
    return {**by_user_id, **by_owner_id}


def split_multi_value(value: Any) -> List[str]:
    """Split HubSpot multi-select values ("1;2") into single IDs."""
    if value is None:
        return []
    items = str(value).replace(",", ";").split(";")
    return [item.strip() for item in items if item.strip()]


def build_assigned_users(
    properties: Dict[str, Any],
    user_properties: Iterable[str],
    owners_by_id: Dict[str, Dict[str, Any]],
    record_id: str,
) -> Dict[str, Dict[str, str]]:
    result: Dict[str, Dict[str, str]] = {}
    for property_name in user_properties:
        for hubspot_id in split_multi_value(properties.get(property_name)):
            owner = owners_by_id.get(hubspot_id)
            if owner is None:
                print(
                    f"Warning: HubSpot owner {hubspot_id} from "
                    f"{property_name} on record {record_id} was not found; "
                    "skipping that user"
                )
                continue

            owner_id = str(owner.get("id") or hubspot_id)
            user: Dict[str, str] = {}
            if owner.get("email"):
                user["email"] = str(owner["email"])
            username = " ".join(
                str(owner.get(key) or "").strip()
                for key in ("firstName", "lastName")
            ).strip()
            if username:
                user["username"] = username
            if user:
                result[owner_id] = user
    return result


def build_description(
    properties: Dict[str, Any],
    description_properties: Iterable[str],
    labels: Optional[Dict[str, str]] = None,
) -> str:
    """Return the task note: one "Label: value" line per property.

    The label is the property name shown in HubSpot. The internal property
    name is used when a property has no label.
    """
    labels = labels or {}
    lines = [
        f"{labels.get(name) or name}: {str(properties[name]).strip()}"
        for name in description_properties
        if str(properties.get(name) or "").strip()
    ]
    if not lines:
        return ""
    return "HubSpot properties:\n" + "\n".join(lines)


def parse_custom_field_mapping(raw_value: str) -> List[CustomFieldMapping]:
    """Parse "property:template_id,property2:template_id2:transform".

    The optional transform, such as url_id, changes the value before it is
    written. One property can fill several custom fields.
    """
    mappings: List[CustomFieldMapping] = []
    template_ids = set()
    for item in raw_value.split(","):
        item = item.strip()
        if not item:
            continue
        parts = [part.strip() for part in item.split(":")]
        if (
            len(parts) not in (2, 3)
            or not parts[0]
            or not parts[1].isdigit()
        ):
            raise ValueError(
                "HUBSPOT_CUSTOM_FIELDS items must look like "
                "hubspot_property:timecamp_template_id[:transform], "
                f"got {item!r}"
            )
        transform = parts[2] if len(parts) == 3 else None
        if transform is not None and transform not in CUSTOM_FIELD_TRANSFORMS:
            raise ValueError(
                f"Unknown HUBSPOT_CUSTOM_FIELDS transform {transform!r} in "
                f"{item!r}; available: {', '.join(CUSTOM_FIELD_TRANSFORMS)}"
            )
        if parts[1] in template_ids:
            raise ValueError(
                f"HUBSPOT_CUSTOM_FIELDS uses template ID {parts[1]} twice"
            )
        template_ids.add(parts[1])
        mappings.append(CustomFieldMapping(parts[0], parts[1], transform))
    return mappings


def env_list(name: str) -> List[str]:
    return [
        value.strip()
        for value in os.getenv(name, "").split(",")
        if value.strip()
    ]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Fetch HubSpot CRM records (read-only) into tasks.json for "
            "TimeCamp synchronization."
        )
    )
    parser.add_argument(
        "-o",
        "--output",
        default="tasks.json",
        help="Output file path (default: tasks.json)",
    )
    return parser.parse_args()


def main() -> None:
    make_output_unicode_safe()
    args = parse_args()
    print("Starting HubSpot fetch...")
    print(f"Started at: {datetime.now()}")

    try:
        fetcher = HubSpotFetcher()
        tasks = fetcher.fetch_all_data()
    except (HubSpotApiError, ValueError) as exc:
        raise SystemExit(f"Error: {exc}") from exc
    filename = fetcher.save_to_json(tasks, args.output)

    print(f"\nData fetch completed at: {datetime.now()}")
    print(f"Data saved to: {filename}")
    print(f"Tasks: {len(tasks)}")


if __name__ == "__main__":
    main()
