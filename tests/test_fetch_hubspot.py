import io
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from fetch_hubspot import (
    CustomFieldMapping,
    HubSpotApiError,
    HubSpotClient,
    HubSpotFetcher,
    build_description,
    build_owner_index,
    parse_custom_field_mapping,
    split_multi_value,
    url_id,
)

CUSTOM_OBJECT_ENV = {
    "HUBSPOT_OBJECT_TYPE": "2-12345678",
    "HUBSPOT_NAME_PROPERTY": "project_name",
    "HUBSPOT_PIPELINE_IDS": "11111111, 22222222",
    "HUBSPOT_ARCHIVED_STAGE_IDS": "33333333,44444444",
    "HUBSPOT_USER_PROPERTIES": (
        "hubspot_owner_id,project_manager,project_team"
    ),
    "HUBSPOT_CUSTOM_FIELDS": (
        "hs_object_id:101,project_url:102,project_url:103:url_id"
    ),
    "HUBSPOT_DESCRIPTION_PROPERTIES": "hs_object_id,project_url",
}

PROPERTY_DEFINITIONS = [
    {"name": "hs_object_id", "label": "Record ID"},
    {"name": "project_name", "label": "Project Name"},
    {"name": "hs_pipeline", "label": "Pipeline"},
    {"name": "hs_pipeline_stage", "label": "Pipeline Stage"},
    {"name": "hubspot_owner_id", "label": "Project Owner"},
    {"name": "project_manager", "label": "Project Manager"},
    {"name": "project_team", "label": "Project Team"},
    {"name": "project_url", "label": "Project URL"},
]


def record(record_id, name, pipeline, stage, **extra):
    properties = {
        "hs_object_id": record_id,
        "project_name": name,
        "hs_pipeline": pipeline,
        "hs_pipeline_stage": stage,
    }
    properties.update(extra)
    return {"id": record_id, "properties": properties}


class FakeHubSpotClient:
    def __init__(self, records, schema=None, properties=None):
        self.records = records
        self.schema = schema or {}
        self.properties = properties or PROPERTY_DEFINITIONS
        self.requested_properties = None
        self.owners_requested = False

    def get_object_schema(self, object_type):
        self.schema_object_type = object_type
        return self.schema

    def get_properties(self, object_type):
        return self.properties

    def get_records(self, object_type, properties):
        self.object_type = object_type
        self.requested_properties = list(properties)
        return self.records

    def get_owners(self):
        self.owners_requested = True
        return [
            {
                "id": "1",
                "userId": 9001,
                "email": "owner@example.com",
                "firstName": "Olivia",
                "lastName": "Owner",
            },
            {
                "id": "2",
                "userId": 9002,
                "email": "manager@example.com",
                "firstName": "Pat",
                "lastName": "Manager",
            },
            {
                "id": "3",
                "userId": 9003,
                "email": "team@example.com",
                "firstName": "",
                "lastName": "",
            },
        ]


def fetch(env, client):
    with patch.dict(
        os.environ,
        {"HUBSPOT_ACCESS_TOKEN": "token", "TIMECAMP_TASK_ID": "1000", **env},
        clear=True,
    ):
        fetcher = HubSpotFetcher(client=client)
        with redirect_stdout(io.StringIO()) as output:
            tasks = fetcher.fetch_all_data()
    return tasks, output.getvalue()


class HubSpotFetcherTest(unittest.TestCase):
    def test_maps_custom_object_records_with_all_options(self):
        client = FakeHubSpotClient(
            [
                record(
                    "501",
                    "Website redesign",
                    "11111111",
                    "active-stage",
                    hubspot_owner_id="1",
                    project_manager="2",
                    project_team="3;404",
                    project_url="https://example.com/projects/abc",
                ),
                record("502", "Finished project", "22222222", "33333333"),
                record("503", "Other pipeline", "999", "active-stage"),
                record("504", "", "22222222", "idea", project_url=None),
            ]
        )

        tasks, output = fetch(CUSTOM_OBJECT_ENV, client)

        self.assertEqual(client.object_type, "2-12345678")
        self.assertEqual(
            client.requested_properties,
            [
                "hs_object_id",
                "project_name",
                "hs_pipeline",
                "hs_pipeline_stage",
                "hubspot_owner_id",
                "project_manager",
                "project_team",
                "project_url",
            ],
        )
        self.assertEqual(
            tasks,
            [
                {
                    "name": "Website redesign",
                    "task_id": "hubspot_501",
                    "external_task_id": "hubspot_501",
                    "parent_id": 0,
                    "assigned_users": {
                        "1": {
                            "email": "owner@example.com",
                            "username": "Olivia Owner",
                        },
                        "2": {
                            "email": "manager@example.com",
                            "username": "Pat Manager",
                        },
                        "3": {"email": "team@example.com"},
                    },
                    "custom_fields": {
                        "101": "501",
                        "102": "https://example.com/projects/abc",
                        "103": "abc",
                    },
                    "description": (
                        "HubSpot properties:\n"
                        "Record ID: 501\n"
                        "Project URL: https://example.com/projects/abc"
                    ),
                },
                {
                    "name": "HubSpot record 504",
                    "task_id": "hubspot_504",
                    "external_task_id": "hubspot_504",
                    "parent_id": 0,
                    "custom_fields": {"101": "504"},
                    "description": "HubSpot properties:\nRecord ID: 504",
                },
            ],
        )
        self.assertIn("owner 404", output)
        self.assertIn("Skipped 1 record(s) outside pipelines", output)
        self.assertIn("Skipped 1 record(s) in archived stages", output)

    def test_minimal_configuration_imports_all_records_with_owner(self):
        client = FakeHubSpotClient(
            [
                {
                    "id": "7",
                    "properties": {
                        "hs_object_id": "7",
                        "dealname": "Big deal",
                        "pipeline": "default",
                        "dealstage": "closedwon",
                        "hubspot_owner_id": "1",
                    },
                }
            ],
            properties=[
                {"name": name}
                for name in (
                    "hs_object_id",
                    "dealname",
                    "pipeline",
                    "dealstage",
                    "hubspot_owner_id",
                )
            ],
        )

        tasks, _output = fetch({"HUBSPOT_OBJECT_TYPE": "deals"}, client)

        self.assertEqual(
            tasks,
            [
                {
                    "name": "Big deal",
                    "task_id": "hubspot_7",
                    "external_task_id": "hubspot_7",
                    "parent_id": 0,
                    "assigned_users": {
                        "1": {
                            "email": "owner@example.com",
                            "username": "Olivia Owner",
                        }
                    },
                }
            ],
        )

    def test_custom_object_name_defaults_to_schema_primary_display_property(self):
        client = FakeHubSpotClient(
            [record("1", "Example project", "p", "s")],
            schema={"primaryDisplayProperty": "project_name"},
        )

        tasks, _output = fetch({"HUBSPOT_OBJECT_TYPE": "2-12345678"}, client)

        self.assertEqual(client.schema_object_type, "2-12345678")
        self.assertEqual(tasks[0]["name"], "Example project")

    def test_empty_user_properties_skip_owner_lookup(self):
        client = FakeHubSpotClient([record("1", "Example project", "p", "s")])

        tasks, _output = fetch(
            {
                "HUBSPOT_OBJECT_TYPE": "2-12345678",
                "HUBSPOT_NAME_PROPERTY": "project_name",
                "HUBSPOT_USER_PROPERTIES": "",
            },
            client,
        )

        self.assertFalse(client.owners_requested)
        self.assertNotIn("assigned_users", tasks[0])

    def test_unknown_property_fails_before_fetching_records(self):
        client = FakeHubSpotClient([])

        with self.assertRaisesRegex(ValueError, "project_mangaer"):
            fetch(
                {
                    "HUBSPOT_OBJECT_TYPE": "2-12345678",
                    "HUBSPOT_NAME_PROPERTY": "project_name",
                    "HUBSPOT_USER_PROPERTIES": "project_mangaer",
                },
                client,
            )
        self.assertIsNone(client.requested_properties)

    def test_requires_object_type(self):
        with (
            patch.dict(os.environ, {"HUBSPOT_ACCESS_TOKEN": "token"}, clear=True),
            self.assertRaisesRegex(ValueError, "HUBSPOT_OBJECT_TYPE"),
        ):
            HubSpotFetcher(client=FakeHubSpotClient([]))

    def test_requires_access_token_without_injected_client(self):
        with (
            patch.dict(os.environ, {"HUBSPOT_OBJECT_TYPE": "deals"}, clear=True),
            self.assertRaisesRegex(ValueError, "HUBSPOT_ACCESS_TOKEN"),
        ):
            HubSpotFetcher()

    def test_requires_timecamp_parent_task(self):
        for timecamp_task_id in (None, "", "0"):
            env = {"HUBSPOT_ACCESS_TOKEN": "token", "HUBSPOT_OBJECT_TYPE": "deals"}
            if timecamp_task_id is not None:
                env["TIMECAMP_TASK_ID"] = timecamp_task_id
            with (
                self.subTest(timecamp_task_id=timecamp_task_id),
                patch.dict(os.environ, env, clear=True),
                self.assertRaisesRegex(ValueError, "TIMECAMP_TASK_ID"),
            ):
                HubSpotFetcher(client=FakeHubSpotClient([]))


class HelperTest(unittest.TestCase):
    def test_split_multi_value(self):
        self.assertEqual(split_multi_value("1; 2;;3"), ["1", "2", "3"])
        self.assertEqual(split_multi_value("4,5"), ["4", "5"])
        self.assertEqual(split_multi_value(None), [])
        self.assertEqual(split_multi_value(""), [])

    def test_owner_index_resolves_owner_and_user_ids(self):
        active = {"id": "10", "userId": 20, "email": "a@example.com"}
        archived_same_id = {"id": "10", "userId": 21, "email": "old@example.com"}
        clashing = {"id": "20", "userId": 30, "email": "b@example.com"}

        index = build_owner_index([active, archived_same_id, clashing])

        self.assertIs(index["10"], active)
        self.assertIs(index["21"], archived_same_id)
        # Owner ID wins over a user ID with the same value.
        self.assertIs(index["20"], clashing)
        self.assertIs(index["30"], clashing)

    def test_parse_custom_field_mapping(self):
        self.assertEqual(
            parse_custom_field_mapping(
                " hs_object_id:1 , url:22 , url:23 : url_id ,"
            ),
            [
                CustomFieldMapping("hs_object_id", "1"),
                CustomFieldMapping("url", "22"),
                CustomFieldMapping("url", "23", "url_id"),
            ],
        )
        self.assertEqual(parse_custom_field_mapping(""), [])
        for invalid in (
            "hs_object_id",
            "hs_object_id:abc",
            ":12",
            "url:1:unknown",
            "url:1:url_id:extra",
            "a:1,b:1",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_custom_field_mapping(invalid)

    def test_url_id_returns_last_path_segment(self):
        self.assertEqual(url_id("https://app.example.com/t/abc123"), "abc123")
        self.assertEqual(
            url_id("https://app.example.com/t/9001/PROJ-12/?view=1#c"),
            "PROJ-12",
        )
        # Values that are not URLs are kept as they are.
        self.assertEqual(url_id("abc123"), "abc123")
        self.assertEqual(
            url_id("https://app.example.com/"),
            "https://app.example.com/",
        )

    def test_custom_field_mapping_skips_empty_values(self):
        mapping = CustomFieldMapping("url", "1", "url_id")
        self.assertEqual(mapping.value({"url": " "}), "")
        self.assertEqual(mapping.value({}), "")

    def test_description_uses_labels_and_falls_back_to_names(self):
        self.assertEqual(
            build_description(
                {"a": "1", "b": " 2 ", "c": "", "d": "4"},
                ["a", "b", "c", "d"],
                {"a": "Label A", "b": "", "d": "Label D"},
            ),
            "HubSpot properties:\nLabel A: 1\nb: 2\nLabel D: 4",
        )
        self.assertEqual(build_description({"a": None}, ["a"], {}), "")


class FakeResponse:
    def __init__(self, status_code, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class ReadOnlySession:
    """Session that fails the test on any non-GET request."""

    def __init__(self, responses):
        self.headers = {}
        self.responses = list(responses)
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, dict(params or {})))
        return self.responses.pop(0)

    def __getattr__(self, name):
        if name in {"post", "put", "patch", "delete", "request"}:
            raise AssertionError(f"HubSpot client must not call {name}")
        raise AttributeError(name)


class HubSpotClientTest(unittest.TestCase):
    def test_client_exposes_only_read_methods(self):
        public_methods = {
            name
            for name in dir(HubSpotClient)
            if not name.startswith("_") and callable(getattr(HubSpotClient, name))
        }
        self.assertEqual(
            public_methods,
            {
                "get_object_schema",
                "get_object_schemas",
                "get_pipelines",
                "get_properties",
                "get_records",
                "get_owners",
            },
        )

    def test_get_records_follows_paging_and_retries_rate_limits(self):
        session = ReadOnlySession(
            [
                FakeResponse(
                    200,
                    {"results": [{"id": "1"}], "paging": {"next": {"after": "c1"}}},
                ),
                FakeResponse(429, headers={"Retry-After": "2"}),
                FakeResponse(200, {"results": [{"id": "2"}]}),
            ]
        )
        sleeps = []
        client = HubSpotClient("token", session=session, sleep=sleeps.append)

        with redirect_stdout(io.StringIO()):
            records = client.get_records("2-1", ["a", "b"])

        self.assertEqual(records, [{"id": "1"}, {"id": "2"}])
        self.assertEqual(sleeps, [2.0])
        self.assertEqual(session.headers["Authorization"], "Bearer token")
        self.assertEqual(
            session.calls[0],
            (
                "https://api.hubapi.com/crm/v3/objects/2-1",
                {"limit": 100, "archived": "false", "properties": "a,b"},
            ),
        )
        self.assertEqual(session.calls[2][1]["after"], "c1")

    def test_get_owners_loads_active_and_archived_owners(self):
        session = ReadOnlySession(
            [
                FakeResponse(200, {"results": [{"id": "1"}]}),
                FakeResponse(200, {"results": [{"id": "2", "archived": True}]}),
            ]
        )
        client = HubSpotClient("token", session=session)

        owners = client.get_owners()

        self.assertEqual([owner["id"] for owner in owners], ["1", "2"])
        self.assertEqual(
            [params["archived"] for _url, params in session.calls],
            ["false", "true"],
        )

    def test_gives_up_after_max_retries(self):
        session = ReadOnlySession([FakeResponse(503)] * 6)
        client = HubSpotClient("token", session=session, sleep=lambda _s: None)

        with (
            redirect_stdout(io.StringIO()),
            self.assertRaisesRegex(RuntimeError, "HTTP 503"),
        ):
            client.get_properties("deals")
        self.assertEqual(len(session.calls), 6)

    def test_error_includes_hubspot_message(self):
        session = ReadOnlySession(
            [
                FakeResponse(
                    403,
                    {"message": "This app hasn't been granted all required scopes"},
                )
            ]
        )
        client = HubSpotClient("token", session=session)

        with self.assertRaisesRegex(
            HubSpotApiError,
            r"HTTP 403: This app hasn't been granted all required scopes",
        ):
            client.get_owners()


if __name__ == "__main__":
    unittest.main()
