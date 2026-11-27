import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import sync_projects
from src.mandatory_tags import MandatoryTagSyncResult, TagDefinition


class SyncProjectsCliTest(unittest.TestCase):
    def setUp(self):
        self.timecamp_task_id_patcher = patch.object(
            sync_projects,
            "TIMECAMP_TASK_ID",
            None,
        )
        self.timecamp_task_id_patcher.start()
        self.addCleanup(self.timecamp_task_id_patcher.stop)

    def test_main_uses_input_file_for_preview_and_sync(self):
        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "TIMECAMP_STRICT_USER_SYNC", None),
            patch.object(sync_projects, "get_enabled_sync_actions", return_value={"tasks"}),
            patch.object(sync_projects, "print_sync_action_plan"),
            patch.object(sync_projects, "show_sync_preview") as show_sync_preview,
            patch.object(sync_projects, "sync_hierarchical_tasks_to_timecamp") as sync_tasks,
        ):
            sync_projects.main(["--input", "task_tc.json"])

        show_sync_preview.assert_called_once_with("task_tc.json")
        sync_tasks.assert_called_once_with({"tasks"}, "task_tc.json", False)

    def test_main_passes_cli_strict_user_sync_to_sync(self):
        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "TIMECAMP_STRICT_USER_SYNC", None),
            patch.object(sync_projects, "get_enabled_sync_actions", return_value={"users"}),
            patch.object(sync_projects, "print_sync_action_plan"),
            patch.object(sync_projects, "show_sync_preview") as show_sync_preview,
            patch.object(sync_projects, "sync_hierarchical_tasks_to_timecamp") as sync_tasks,
        ):
            sync_projects.main(["--input", "task_tc.json", "--strict-user-sync"])

        show_sync_preview.assert_called_once_with("task_tc.json")
        sync_tasks.assert_called_once_with({"users"}, "task_tc.json", True)

    def test_env_strict_user_sync_is_truthy(self):
        with patch.object(sync_projects, "TIMECAMP_STRICT_USER_SYNC", "true"):
            self.assertTrue(sync_projects.get_strict_user_sync_enabled(False))

    def test_show_sync_preview_limits_hierarchy_output_to_50_tasks(self):
        tasks = [
            {
                "task_id": f"task_{index}",
                "parent_id": 0,
                "name": f"Task {index}",
            }
            for index in range(55)
        ]

        with patch.object(sync_projects, "load_tasks_from_json", return_value=tasks):
            output = io.StringIO()
            with redirect_stdout(output):
                sync_projects.show_sync_preview("task_tc.json")

        lines = output.getvalue().splitlines()
        hierarchy_lines = [line for line in lines if "(ID: task_" in line]

        self.assertEqual(len(hierarchy_lines), 50)
        self.assertIn("Would sync 55 total tasks:", lines)
        self.assertIn("[L0] Task 49 (ID: task_49)", lines)
        self.assertNotIn("[L0] Task 50 (ID: task_50)", lines)
        self.assertIn("... hierarchy preview truncated after 50 task(s)", lines)

    def test_sync_logs_task_processing_plan_and_progress(self):
        class FakeClient:
            def __init__(self):
                self.counts = {}
                self.seconds = {}

            def _record_api_call(self, key):
                self.counts[key] = self.counts.get(key, 0) + 1
                self.seconds[key] = self.seconds.get(key, 0.0) + 1.0

            def get_api_metrics_snapshot(self):
                return {
                    "counts": dict(self.counts),
                    "seconds": dict(self.seconds),
                }

            def get_tasks(self, include_archived=False):
                self._record_api_call("GET tasks")
                return [
                    {
                        "task_id": 123,
                        "external_task_id": "source_1",
                        "name": "Parent",
                        "users": {},
                    }
                ]

            def get_users(self):
                self._record_api_call("GET users")
                return [{"user_id": 1, "email": "one@example.com"}]

            def create_task(self, name, parent_id, external_task_id):
                self._record_api_call("POST tasks")
                return {
                    "task_id": 124,
                    "external_task_id": external_task_id,
                    "name": name,
                    "users": {},
                }

        source_tasks = [
            {
                "task_id": "source_1",
                "parent_id": 0,
                "name": "Parent",
                "external_task_id": "source_1",
                "assigned_users": {
                    "monday_user_1": {
                        "email": "one@example.com",
                        "username": "One User",
                    }
                },
            },
            {
                "task_id": "source_2",
                "parent_id": "source_1",
                "name": "Child",
                "external_task_id": "source_2",
            },
        ]
        user_sync_result = object()
        client = FakeClient()

        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "load_tasks_from_json", return_value=source_tasks),
            patch.object(sync_projects, "TimeCampClient", return_value=client),
            patch.object(
                sync_projects,
                "build_assigned_user_sync_result",
                return_value=user_sync_result,
            ),
            patch.object(sync_projects, "sync_users_to_task") as sync_users_to_task,
        ):
            sync_users_to_task.return_value.assigned = 1
            sync_users_to_task.return_value.unassigned = 0
            output = io.StringIO()
            with redirect_stdout(output):
                sync_projects.sync_hierarchical_tasks_to_timecamp(
                    {"tasks", "users"},
                    "task_tc.json",
                    False,
                )

        lines = output.getvalue().splitlines()

        self.assertIn("Starting hierarchical task synchronization to TimeCamp...", lines)
        self.assertIn("Preparing task hierarchy and workload details...", lines)
        self.assertIn("- Source tasks sorted parent-before-child: 2 task(s) across 2 level(s)", lines)
        self.assertIn("- Existing TimeCamp source matches: 1", lines)
        self.assertIn("- Missing TimeCamp tasks: 1 (will create)", lines)
        self.assertIn("- Tasks with source assigned users: 1", lines)
        self.assertIn("Processing tasks in hierarchy order...", lines)
        self.assertIn(
            "API calls during setup/preflight: total=1; GET tasks=1 (1.00s)",
            lines,
        )
        self.assertIn(
            "Processed 2/2 task(s): created=1, existing=1, missing_skipped=0, "
            "mandatory_tags=0, mandatory_tag_cache_skips=0, "
            "users_assigned=1, users_unassigned=0, "
            "custom_fields=0, "
            "custom_fields_current=0, "
            "api_calls=1, elapsed=0.00s",
            lines,
        )
        self.assertIn("Task processing loop completed in 0.00s", lines)
        self.assertIn(
            "API calls during task loop: total=1; POST tasks=1 (1.00s)",
            lines,
        )

    def test_estimate_sync_updates_only_changed_bulk_loaded_budgets(self):
        class FakeClient:
            def __init__(self):
                self.counts = {}
                self.seconds = {}
                self.estimate_updates = []

            def _record_api_call(self, key):
                self.counts[key] = self.counts.get(key, 0) + 1
                self.seconds[key] = self.seconds.get(key, 0.0) + 1.0

            def get_api_metrics_snapshot(self):
                return {
                    "counts": dict(self.counts),
                    "seconds": dict(self.seconds),
                }

            def get_tasks(self, include_archived=False):
                self._record_api_call("GET tasks")
                return [
                    {
                        "task_id": 101,
                        "external_task_id": "source_current",
                        "budgeted": 7200,
                        "budget_unit": "hours",
                    },
                    {
                        "task_id": 102,
                        "external_task_id": "source_changed",
                        "budgeted": 0,
                        "budget_unit": "hours",
                    },
                    {
                        "task_id": 103,
                        "external_task_id": "source_without_estimate",
                        "budgeted": 3600,
                        "budget_unit": "hours",
                    },
                ]

            def update_task_estimate(self, task_id, estimate_seconds):
                self._record_api_call("PATCH v3/task/{id}/billing-settings")
                self.estimate_updates.append((task_id, estimate_seconds))
                return {}

        source_tasks = [
            {
                "task_id": "source_current",
                "external_task_id": "source_current",
                "parent_id": 0,
                "name": "Already current",
                "original_estimate_seconds": 7200,
            },
            {
                "task_id": "source_changed",
                "external_task_id": "source_changed",
                "parent_id": 0,
                "name": "Needs update",
                "original_estimate_seconds": 2700,
            },
            {
                "task_id": "source_without_estimate",
                "external_task_id": "source_without_estimate",
                "parent_id": 0,
                "name": "Leave manual estimate alone",
                "original_estimate_seconds": None,
            },
        ]
        client = FakeClient()

        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "load_tasks_from_json", return_value=source_tasks),
            patch.object(sync_projects, "TimeCampClient", return_value=client),
        ):
            output = io.StringIO()
            with redirect_stdout(output):
                sync_projects.sync_hierarchical_tasks_to_timecamp(
                    {"estimates"},
                    "tasks.json",
                    False,
                )

        self.assertEqual(client.estimate_updates, [(102, 2700)])
        self.assertIn("- Estimates updated: 1", output.getvalue())
        self.assertIn("- Estimates already current: 1", output.getvalue())
        self.assertIn(
            "API calls during task loop: total=1; "
            "PATCH v3/task/{id}/billing-settings=1 (1.00s)",
            output.getvalue(),
        )

    def test_name_sync_updates_only_real_mismatches_and_is_idempotent(self):
        class FakeClient:
            def __init__(self):
                self.counts = {}
                self.seconds = {}
                self.name_updates = []
                self.tasks = [
                    {
                        "task_id": 101,
                        "external_task_id": "source_current",
                        "name": "[TCD-1] Already current",
                    },
                    {
                        "task_id": 102,
                        "external_task_id": "source_changed",
                        "name": "Old task name",
                    },
                    {
                        "task_id": 103,
                        "external_task_id": "source_sanitized",
                        "name": "[TCD-3] " + ("x" * 182),
                    },
                ]

            def _record_api_call(self, key):
                self.counts[key] = self.counts.get(key, 0) + 1
                self.seconds[key] = self.seconds.get(key, 0.0) + 1.0

            def get_api_metrics_snapshot(self):
                return {
                    "counts": dict(self.counts),
                    "seconds": dict(self.seconds),
                }

            def get_tasks(self, include_archived=False):
                self._record_api_call("GET tasks")
                return self.tasks

            def update_task_name(self, task_id, name):
                self._record_api_call("PUT tasks")
                self.name_updates.append((task_id, name))
                return {}

        source_tasks = [
            {
                "task_id": "source_current",
                "external_task_id": "source_current",
                "parent_id": 0,
                "name": "[TCD-1] Already current",
            },
            {
                "task_id": "source_changed",
                "external_task_id": "source_changed",
                "parent_id": 0,
                "name": " [TCD-2] New | task → name ",
            },
            {
                "task_id": "source_sanitized",
                "external_task_id": "source_sanitized",
                "parent_id": 0,
                "name": "  [TCD-3]\t" + ("x" * 200),
            },
        ]
        client = FakeClient()

        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "load_tasks_from_json", return_value=source_tasks),
            patch.object(sync_projects, "TimeCampClient", return_value=client),
        ):
            first_output = io.StringIO()
            with redirect_stdout(first_output):
                sync_projects.sync_hierarchical_tasks_to_timecamp(
                    {"names"},
                    "tasks.json",
                    False,
                )

            second_output = io.StringIO()
            with redirect_stdout(second_output):
                sync_projects.sync_hierarchical_tasks_to_timecamp(
                    {"names"},
                    "tasks.json",
                    False,
                )

        self.assertEqual(client.name_updates, [(102, "[TCD-2] New  task  name")])
        self.assertIn("- Task name updates needed: 1", first_output.getvalue())
        self.assertIn("- Names updated: 1", first_output.getvalue())
        self.assertIn("- Names already current: 2", first_output.getvalue())
        self.assertIn("- Task name updates needed: 0", second_output.getvalue())
        self.assertIn("- Names updated: 0", second_output.getvalue())
        self.assertIn("- Names already current: 3", second_output.getvalue())
        self.assertIn(
            "API calls during task loop: no tracked API calls",
            second_output.getvalue(),
        )

    def test_custom_field_sync_writes_only_changed_values_and_is_idempotent(self):
        class FakeClient:
            def __init__(self):
                self.counts = {}
                self.seconds = {}
                self.custom_field_writes = []
                self.tasks = [
                    {
                        "task_id": 101,
                        "external_task_id": "source_current",
                        "name": "Current",
                        "parent_id": 999,
                    },
                    {
                        "task_id": 102,
                        "external_task_id": "source_changed",
                        "name": "Changed",
                        "parent_id": 999,
                    },
                    {
                        "task_id": 103,
                        "external_task_id": "source_empty",
                        "name": "Empty",
                        "parent_id": 999,
                    },
                ]
                self.values = {
                    101: {"446": "1001", "447": "https://example.com/1"},
                    102: {"446": "old", "447": "https://example.com/2"},
                    103: {"446": None, "447": None},
                }

            def _record_api_call(self, key):
                self.counts[key] = self.counts.get(key, 0) + 1
                self.seconds[key] = self.seconds.get(key, 0.0) + 1.0

            def get_api_metrics_snapshot(self):
                return {
                    "counts": dict(self.counts),
                    "seconds": dict(self.seconds),
                }

            def get_tasks(self, include_archived=False):
                return self.tasks

            def get_internal_projects(self, parent_id, status="active", include=None, page=1):
                self._record_api_call("POST internal/v3/projects")
                if parent_id != 999 or include != ["custom_fields"]:
                    raise AssertionError((parent_id, include))
                if status != "all" or page != 1:
                    raise AssertionError((status, page))
                return {
                    "data": [
                        {
                            "taskId": task_id,
                            **{f"cf_{key}": value for key, value in values.items()},
                        }
                        for task_id, values in self.values.items()
                    ],
                    "pagination": {"page": 1, "totalPages": 1},
                }

            def assign_custom_field_to_task(self, task_id, template_id, value):
                self._record_api_call("POST v3/custom-fields")
                self.custom_field_writes.append((task_id, template_id, value))
                self.values[task_id][template_id] = value

        source_tasks = [
            {
                "task_id": task_id,
                "external_task_id": task_id,
                "parent_id": 0,
                "name": name,
                "custom_fields": custom_fields,
            }
            for task_id, name, custom_fields in [
                (
                    "source_current",
                    "Current",
                    {"446": "1001", "447": "https://example.com/1"},
                ),
                (
                    "source_changed",
                    "Changed",
                    {"446": "1002", "447": "https://example.com/2"},
                ),
                ("source_empty", "Empty", {"446": "1003"}),
            ]
        ]
        client = FakeClient()

        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "load_tasks_from_json", return_value=source_tasks),
            patch.object(sync_projects, "TimeCampClient", return_value=client),
        ):
            first_output = io.StringIO()
            with redirect_stdout(first_output):
                sync_projects.sync_hierarchical_tasks_to_timecamp(
                    {"custom_fields"},
                    "tasks.json",
                    False,
                )
            first_writes = list(client.custom_field_writes)

            second_output = io.StringIO()
            with redirect_stdout(second_output):
                sync_projects.sync_hierarchical_tasks_to_timecamp(
                    {"custom_fields"},
                    "tasks.json",
                    False,
                )

        self.assertEqual(first_writes, [(102, "446", "1002"), (103, "446", "1003")])
        self.assertIn("- Custom fields assigned/updated: 2", first_output.getvalue())
        self.assertIn("- Custom fields already current: 3", first_output.getvalue())
        self.assertEqual(client.custom_field_writes, first_writes)
        self.assertIn("- Custom fields assigned/updated: 0", second_output.getvalue())
        self.assertIn("- Custom fields already current: 5", second_output.getvalue())
        self.assertIn(
            "API calls during task loop: total=1; POST internal/v3/projects=1 (1.00s)",
            second_output.getvalue(),
        )

    def test_custom_field_sync_writes_all_values_when_current_values_are_unreadable(self):
        class FakeClient:
            def __init__(self):
                self.custom_field_writes = []

            def get_tasks(self, include_archived=False):
                return [
                    {
                        "task_id": 101,
                        "external_task_id": "source_1",
                        "name": "Project",
                        "parent_id": 999,
                    }
                ]

            def get_internal_projects(self, parent_id, status="active", include=None, page=1):
                raise ValueError("internal API unavailable")

            def assign_custom_field_to_task(self, task_id, template_id, value):
                self.custom_field_writes.append((task_id, template_id, value))

        source_tasks = [
            {
                "task_id": "source_1",
                "external_task_id": "source_1",
                "parent_id": 0,
                "name": "Project",
                "custom_fields": {"446": "1001"},
            }
        ]
        client = FakeClient()

        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "load_tasks_from_json", return_value=source_tasks),
            patch.object(sync_projects, "TimeCampClient", return_value=client),
        ):
            output = io.StringIO()
            with redirect_stdout(output):
                sync_projects.sync_hierarchical_tasks_to_timecamp(
                    {"custom_fields"},
                    "tasks.json",
                    False,
                )

        self.assertEqual(client.custom_field_writes, [(101, "446", "1001")])
        self.assertIn(
            "Warning: could not read current custom field values below "
            "TimeCamp task 999, writing all values instead: internal API unavailable",
            output.getvalue(),
        )

    def test_new_task_gets_custom_fields_without_reading_current_values(self):
        class FakeClient:
            def __init__(self):
                self.custom_field_writes = []

            def get_tasks(self, include_archived=False):
                return []

            def create_task(self, name, parent_id, external_task_id, note=None):
                return {
                    "task_id": 201,
                    "parent_id": parent_id,
                    "name": name,
                    "external_task_id": external_task_id,
                }

            def get_internal_projects(self, parent_id, status="active", include=None, page=1):
                raise AssertionError("a new task has no custom field values to read")

            def assign_custom_field_to_task(self, task_id, template_id, value):
                self.custom_field_writes.append((task_id, template_id, value))

        source_tasks = [
            {
                "task_id": "source_1",
                "external_task_id": "source_1",
                "parent_id": 0,
                "name": "Project",
                "custom_fields": {"446": "1001"},
            }
        ]
        client = FakeClient()

        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "load_tasks_from_json", return_value=source_tasks),
            patch.object(sync_projects, "TimeCampClient", return_value=client),
            patch.object(sync_projects, "TIMECAMP_TASK_ID", "999"),
            redirect_stdout(io.StringIO()),
        ):
            sync_projects.sync_hierarchical_tasks_to_timecamp(
                {"tasks", "custom_fields"},
                "tasks.json",
                False,
            )

        self.assertEqual(client.custom_field_writes, [(201, "446", "1001")])

    def test_note_sync_updates_only_changed_notes_and_is_idempotent(self):
        class FakeClient:
            def __init__(self):
                self.counts = {}
                self.seconds = {}
                self.note_updates = []
                self.tasks = [
                    {
                        "task_id": 101,
                        "external_task_id": "source_current",
                        "name": "Current",
                        "note": "Header:\r\nid: 1\r\n",
                    },
                    {
                        "task_id": 102,
                        "external_task_id": "source_changed",
                        "name": "Changed",
                        "note": "Header:\nid: old",
                    },
                    {
                        "task_id": 103,
                        "external_task_id": "source_empty",
                        "name": "Empty",
                        "note": None,
                    },
                    {
                        "task_id": 104,
                        "external_task_id": "source_without_description",
                        "name": "Manual note",
                        "note": "Written by hand",
                    },
                ]

            def _record_api_call(self, key):
                self.counts[key] = self.counts.get(key, 0) + 1
                self.seconds[key] = self.seconds.get(key, 0.0) + 1.0

            def get_api_metrics_snapshot(self):
                return {
                    "counts": dict(self.counts),
                    "seconds": dict(self.seconds),
                }

            def get_tasks(self, include_archived=False):
                self._record_api_call("GET tasks")
                return self.tasks

            def update_task_note(self, task_id, note):
                self._record_api_call("PUT tasks")
                self.note_updates.append((task_id, note))
                for task in self.tasks:
                    if task["task_id"] == task_id:
                        task["note"] = note

        source_tasks = [
            {
                "task_id": "source_current",
                "external_task_id": "source_current",
                "parent_id": 0,
                "name": "Current",
                "description": "Header:\nid: 1",
            },
            {
                "task_id": "source_changed",
                "external_task_id": "source_changed",
                "parent_id": 0,
                "name": "Changed",
                "description": "Header:\nid: 2",
            },
            {
                "task_id": "source_empty",
                "external_task_id": "source_empty",
                "parent_id": 0,
                "name": "Empty",
                "description": "Header:\nid: 3",
            },
            {
                "task_id": "source_without_description",
                "external_task_id": "source_without_description",
                "parent_id": 0,
                "name": "Manual note",
            },
        ]
        client = FakeClient()

        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "load_tasks_from_json", return_value=source_tasks),
            patch.object(sync_projects, "TimeCampClient", return_value=client),
        ):
            first_output = io.StringIO()
            with redirect_stdout(first_output):
                sync_projects.sync_hierarchical_tasks_to_timecamp(
                    {"notes"},
                    "tasks.json",
                    False,
                )

            second_output = io.StringIO()
            with redirect_stdout(second_output):
                sync_projects.sync_hierarchical_tasks_to_timecamp(
                    {"notes"},
                    "tasks.json",
                    False,
                )

        self.assertEqual(
            client.note_updates,
            [(102, "Header:\nid: 2"), (103, "Header:\nid: 3")],
        )
        self.assertEqual(client.tasks[3]["note"], "Written by hand")
        self.assertIn("- Task note updates needed: 2", first_output.getvalue())
        self.assertIn("- Notes updated: 2", first_output.getvalue())
        self.assertIn("- Notes already current: 1", first_output.getvalue())
        self.assertIn("- Task note updates needed: 0", second_output.getvalue())
        self.assertIn("- Notes updated: 0", second_output.getvalue())
        self.assertIn("- Notes already current: 3", second_output.getvalue())
        self.assertIn(
            "API calls during task loop: no tracked API calls",
            second_output.getvalue(),
        )

    def test_new_task_note_is_set_on_creation_without_a_note_update(self):
        class FakeClient:
            def __init__(self):
                self.created = []

            def get_tasks(self, include_archived=False):
                return []

            def create_task(self, name, parent_id, external_task_id, note=None):
                self.created.append(note)
                return {
                    "task_id": 201,
                    "parent_id": parent_id,
                    "name": name,
                    "external_task_id": external_task_id,
                }

            def update_task_note(self, task_id, note):
                raise AssertionError("the note is already sent on creation")

        source_tasks = [
            {
                "task_id": "source_1",
                "external_task_id": "source_1",
                "parent_id": 0,
                "name": "Project",
                "description": "Header:\nid: 1",
            }
        ]
        client = FakeClient()

        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "load_tasks_from_json", return_value=source_tasks),
            patch.object(sync_projects, "TimeCampClient", return_value=client),
            patch.object(sync_projects, "TIMECAMP_TASK_ID", "999"),
            redirect_stdout(io.StringIO()),
        ):
            sync_projects.sync_hierarchical_tasks_to_timecamp(
                {"tasks", "notes"},
                "tasks.json",
                False,
            )

        self.assertEqual(client.created, ["Header:\nid: 1"])

    def test_new_task_uses_timecamp_normalized_name(self):
        class FakeClient:
            def __init__(self):
                self.created_names = []

            def get_tasks(self, include_archived=False):
                return []

            def get_api_metrics_snapshot(self):
                return {"counts": {}, "seconds": {}}

            def create_task(self, name, parent_id, external_task_id):
                self.created_names.append(name)
                return {
                    "task_id": 201,
                    "external_task_id": external_task_id,
                    "name": name,
                }

        source_task = {
            "task_id": "source_new",
            "external_task_id": "source_new",
            "parent_id": 0,
            "name": " New | task → name ",
        }
        client = FakeClient()

        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "TIMECAMP_TASK_ID", None),
            patch.object(sync_projects, "load_tasks_from_json", return_value=[source_task]),
            patch.object(sync_projects, "TimeCampClient", return_value=client),
            redirect_stdout(io.StringIO()),
        ):
            sync_projects.sync_hierarchical_tasks_to_timecamp(
                {"tasks"},
                "tasks.json",
                False,
            )

        self.assertEqual(client.created_names, ["New  task  name"])

    def test_new_task_sends_source_description_as_timecamp_note(self):
        class FakeClient:
            def __init__(self):
                self.created_task_kwargs = []

            def get_tasks(self, include_archived=False):
                return []

            def get_api_metrics_snapshot(self):
                return {"counts": {}, "seconds": {}}

            def create_task(self, **kwargs):
                self.created_task_kwargs.append(kwargs)
                return {
                    "task_id": 201,
                    "external_task_id": kwargs["external_task_id"],
                    "name": kwargs["name"],
                }

        source_task = {
            "task_id": "clickup_1",
            "external_task_id": "clickup_1",
            "parent_id": 0,
            "name": "ClickUp project",
            "description": "ClickUp custom fields:\nClient: Acme",
        }
        client = FakeClient()

        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "TIMECAMP_TASK_ID", None),
            patch.object(sync_projects, "load_tasks_from_json", return_value=[source_task]),
            patch.object(sync_projects, "TimeCampClient", return_value=client),
        ):
            sync_projects.sync_hierarchical_tasks_to_timecamp(
                {"tasks"},
                "tasks.json",
                False,
            )

        self.assertEqual(
            client.created_task_kwargs,
            [
                {
                    "name": "ClickUp project",
                    "parent_id": 0,
                    "external_task_id": "clickup_1",
                    "note": "ClickUp custom fields:\nClient: Acme",
                }
            ],
        )

    def test_new_task_gets_source_estimate_after_creation(self):
        class FakeClient:
            def __init__(self):
                self.estimate_updates = []

            def get_tasks(self, include_archived=False):
                return []

            def get_api_metrics_snapshot(self):
                return {"counts": {}, "seconds": {}}

            def create_task(self, name, parent_id, external_task_id):
                return {
                    "task_id": 201,
                    "external_task_id": external_task_id,
                    "name": name,
                }

            def update_task_estimate(self, task_id, estimate_seconds):
                self.estimate_updates.append((task_id, estimate_seconds))
                return {}

        source_task = {
            "task_id": "source_new",
            "external_task_id": "source_new",
            "parent_id": 0,
            "name": "New estimated task",
            "original_estimate_seconds": 5400,
        }
        client = FakeClient()

        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "load_tasks_from_json", return_value=[source_task]),
            patch.object(sync_projects, "TimeCampClient", return_value=client),
        ):
            sync_projects.sync_hierarchical_tasks_to_timecamp(
                {"tasks", "estimates"},
                "tasks.json",
                False,
            )

        self.assertEqual(client.estimate_updates, [(201, 5400)])

    def test_jira_source_task_is_restored_when_it_returns_during_delay(self):
        class FakeClient:
            def __init__(self):
                self.restored_task_ids = []
                self.tasks = [
                    {
                        "task_id": 201,
                        "external_task_id": "sync_org_1_proj_TCD_TCD-123",
                        "name": "[TCD-123] Recently completed",
                        "archived": "1",
                    }
                ]

            def get_tasks(self, include_archived=False):
                # Like the real API: archived tasks only with status=all.
                return [
                    task for task in self.tasks
                    if include_archived or task["archived"] == "0"
                ]

            def get_api_metrics_snapshot(self):
                return {"counts": {}, "seconds": {}}

            def restore_task(self, task_id):
                self.restored_task_ids.append(task_id)
                return {"task_id": task_id, "archived": 0}

            def archive_task(self, task_id):
                raise AssertionError("a source task must not be archived")

        source_task = {
            "task_id": "org_1_proj_TCD_TCD-123",
            "parent_id": 0,
            "name": "[TCD-123] Recently completed",
            "restore_if_archived": True,
        }
        client = FakeClient()

        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "load_tasks_from_json", return_value=[source_task]),
            patch.object(sync_projects, "TimeCampClient", return_value=client),
        ):
            output = io.StringIO()
            with redirect_stdout(output):
                sync_projects.sync_hierarchical_tasks_to_timecamp(
                    {"archive"},
                    "tasks.json",
                    False,
                )

        self.assertEqual(client.restored_task_ids, [201])
        self.assertEqual(client.tasks[0]["archived"], 0)
        self.assertIn("- Restore candidates: 1", output.getvalue())
        self.assertIn("- Restored: 1 source tasks", output.getvalue())

    def test_source_task_without_restore_marker_is_restored(self):
        class FakeClient:
            def __init__(self):
                self.restored_task_ids = []

            def get_tasks(self, include_archived=False):
                # Like the real API: archived tasks only with status=all.
                if not include_archived:
                    return []
                return [
                    {
                        "task_id": 201,
                        "external_task_id": "sync_org_1_42",
                        "name": "Moved from Done back to Revert",
                        "archived": "1",
                    }
                ]

            def get_api_metrics_snapshot(self):
                return {"counts": {}, "seconds": {}}

            def create_task(self, name, parent_id, external_task_id):
                raise AssertionError("an archived match must be restored, not duplicated")

            def restore_task(self, task_id):
                self.restored_task_ids.append(task_id)
                return {"task_id": task_id, "archived": 0}

            def archive_task(self, task_id):
                raise AssertionError("a source task must not be archived")

        source_task = {
            "task_id": "org_1_42",
            "parent_id": 0,
            "name": "Moved from Done back to Revert",
        }
        client = FakeClient()

        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "load_tasks_from_json", return_value=[source_task]),
            patch.object(sync_projects, "TimeCampClient", return_value=client),
        ):
            output = io.StringIO()
            with redirect_stdout(output):
                sync_projects.sync_hierarchical_tasks_to_timecamp(
                    {"tasks", "archive"},
                    "tasks.json",
                    False,
                )

        self.assertEqual(client.restored_task_ids, [201])
        self.assertIn("- Restore candidates: 1", output.getvalue())
        self.assertIn("- Restored: 1 source tasks", output.getvalue())

    def test_archives_clickup_task_missing_from_source(self):
        class FakeClient:
            def __init__(self):
                self.archived_task_ids = []

            def get_tasks(self, include_archived=False):
                return [
                    {
                        "task_id": 201,
                        "external_task_id": "clickup_current",
                        "name": "Current ClickUp project",
                        "parent_id": 900,
                        "archived": 0,
                    },
                    {
                        "task_id": 202,
                        "external_task_id": "clickup_completed",
                        "name": "Completed ClickUp project",
                        "parent_id": 900,
                        "archived": 0,
                    },
                    {
                        "task_id": 203,
                        "external_task_id": "clickup_outside_tree",
                        "name": "ClickUp project outside configured tree",
                        "parent_id": 901,
                        "archived": 0,
                    },
                ]

            def get_api_metrics_snapshot(self):
                return {"counts": {}, "seconds": {}}

            def archive_task(self, task_id):
                self.archived_task_ids.append(task_id)
                return {"task_id": task_id, "archived": 1}

        source_task = {
            "task_id": "clickup_current",
            "external_task_id": "clickup_current",
            "parent_id": 0,
            "name": "Current ClickUp project",
        }
        client = FakeClient()

        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "TIMECAMP_TASK_ID", "900"),
            patch.object(sync_projects, "load_tasks_from_json", return_value=[source_task]),
            patch.object(sync_projects, "TimeCampClient", return_value=client),
        ):
            output = io.StringIO()
            with redirect_stdout(output):
                sync_projects.sync_hierarchical_tasks_to_timecamp(
                    {"archive"},
                    "tasks.json",
                    False,
                )

        self.assertEqual(client.archived_task_ids, [202])
        self.assertIn(
            "TimeCamp task scope: 2 descendant task(s) under parent 900",
            output.getvalue(),
        )
        self.assertIn("- Archive candidates: 1", output.getvalue())
        self.assertIn("- Archived: 1 obsolete tasks", output.getvalue())

    def test_hubspot_tasks_are_archived_only_by_a_hubspot_sync(self):
        class FakeClient:
            def __init__(self):
                self.archived_task_ids = []
                self.restored_task_ids = []

            def get_tasks(self, include_archived=False):
                return [
                    {
                        "task_id": 301,
                        "external_task_id": "hubspot_501",
                        "name": "Active project",
                        "archived": 0,
                    },
                    {
                        "task_id": 302,
                        "external_task_id": "hubspot_502",
                        "name": "Project moved to Finished",
                        "archived": 0,
                    },
                    {
                        "task_id": 303,
                        "external_task_id": "hubspot_503",
                        "name": "Project moved back from Cancelled",
                        "archived": 1,
                    },
                ]

            def get_api_metrics_snapshot(self):
                return {"counts": {}, "seconds": {}}

            def archive_task(self, task_id):
                self.archived_task_ids.append(task_id)

            def restore_task(self, task_id):
                self.restored_task_ids.append(task_id)

        def run_sync(source_tasks):
            client = FakeClient()
            with (
                patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
                patch.object(sync_projects, "TIMECAMP_TASK_ID", None),
                patch.object(
                    sync_projects,
                    "load_tasks_from_json",
                    return_value=source_tasks,
                ),
                patch.object(sync_projects, "TimeCampClient", return_value=client),
                redirect_stdout(io.StringIO()),
            ):
                sync_projects.sync_hierarchical_tasks_to_timecamp(
                    {"archive"},
                    "tasks.json",
                    False,
                )
            return client

        hubspot_client = run_sync(
            [
                {
                    "task_id": "hubspot_501",
                    "external_task_id": "hubspot_501",
                    "parent_id": 0,
                    "name": "Active project",
                },
                {
                    "task_id": "hubspot_503",
                    "external_task_id": "hubspot_503",
                    "parent_id": 0,
                    "name": "Project moved back from Cancelled",
                },
            ]
        )
        self.assertEqual(hubspot_client.archived_task_ids, [302])
        self.assertEqual(hubspot_client.restored_task_ids, [303])

        other_source_client = run_sync(
            [
                {
                    "task_id": "clickup_1",
                    "external_task_id": "clickup_1",
                    "parent_id": 0,
                    "name": "ClickUp project",
                }
            ]
        )
        self.assertEqual(other_source_client.archived_task_ids, [])

    def test_returning_source_task_is_not_restored_without_archive_action(self):
        class FakeClient:
            def get_tasks(self, include_archived=False):
                return [
                    {
                        "task_id": 201,
                        "external_task_id": "source_1",
                        "name": "Archived",
                        "archived": 1,
                    }
                ]

            def get_api_metrics_snapshot(self):
                return {"counts": {}, "seconds": {}}

            def restore_task(self, task_id):
                raise AssertionError("restore requires the archive action")

        source_task = {
            "task_id": "source_1",
            "parent_id": 0,
            "name": "Archived",
            "external_task_id": "source_1",
        }

        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "load_tasks_from_json", return_value=[source_task]),
            patch.object(sync_projects, "TimeCampClient", return_value=FakeClient()),
            redirect_stdout(io.StringIO()),
        ):
            sync_projects.sync_hierarchical_tasks_to_timecamp(
                {"tasks"},
                "tasks.json",
                False,
            )

    def test_active_duplicate_is_used_instead_of_archived_copy(self):
        class FakeClient:
            def get_tasks(self, include_archived=False):
                return [
                    {
                        "task_id": 201,
                        "external_task_id": "source_1",
                        "name": "Task",
                        "archived": 0,
                    },
                    {
                        "task_id": 202,
                        "external_task_id": "source_1",
                        "name": "Task",
                        "archived": 1,
                    },
                ]

            def get_api_metrics_snapshot(self):
                return {"counts": {}, "seconds": {}}

            def restore_task(self, task_id):
                raise AssertionError("the archived duplicate must stay archived")

            def archive_task(self, task_id):
                raise AssertionError("the active task must not be archived")

        source_task = {
            "task_id": "source_1",
            "parent_id": 0,
            "name": "Task",
            "external_task_id": "source_1",
        }

        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "load_tasks_from_json", return_value=[source_task]),
            patch.object(sync_projects, "TimeCampClient", return_value=FakeClient()),
        ):
            output = io.StringIO()
            with redirect_stdout(output):
                sync_projects.sync_hierarchical_tasks_to_timecamp(
                    {"archive"},
                    "tasks.json",
                    False,
                )

        self.assertIn("- Restore candidates: 0", output.getvalue())
        self.assertIn("- Archive candidates: 0", output.getvalue())

    def test_source_task_with_restore_disabled_stays_archived(self):
        class FakeClient:
            def get_tasks(self, include_archived=False):
                return [
                    {
                        "task_id": 201,
                        "external_task_id": "source_1",
                        "name": "Manually archived",
                        "archived": 1,
                    }
                ]

            def get_api_metrics_snapshot(self):
                return {"counts": {}, "seconds": {}}

            def restore_task(self, task_id):
                raise AssertionError("restore_if_archived: false must keep the task archived")

            def archive_task(self, task_id):
                raise AssertionError("an existing source task must not be archived")

        source_task = {
            "task_id": "source_1",
            "parent_id": 0,
            "name": "Manually archived",
            "external_task_id": "source_1",
            "restore_if_archived": False,
        }

        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "load_tasks_from_json", return_value=[source_task]),
            patch.object(sync_projects, "TimeCampClient", return_value=FakeClient()),
        ):
            output = io.StringIO()
            with redirect_stdout(output):
                sync_projects.sync_hierarchical_tasks_to_timecamp(
                    {"archive"},
                    "tasks.json",
                    False,
                )

        self.assertIn("- Restore candidates: 0", output.getvalue())
        self.assertIn("- Restored: 0 source tasks", output.getvalue())

    def test_strict_user_sync_skips_tasks_with_no_source_or_current_users(self):
        class FakeClient:
            def get_tasks(self, include_archived=False):
                return [
                    {
                        "task_id": 123,
                        "external_task_id": "source_1",
                        "name": "Project",
                        "users": {},
                    }
                ]

        source_task = {
            "task_id": "source_1",
            "parent_id": 0,
            "name": "Project",
            "external_task_id": "source_1",
        }
        user_sync_result = object()

        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "load_tasks_from_json", return_value=[source_task]),
            patch.object(sync_projects, "TimeCampClient", return_value=FakeClient()),
            patch.object(
                sync_projects,
                "build_assigned_user_sync_result",
                return_value=user_sync_result,
            ),
            patch.object(sync_projects, "sync_users_to_task") as sync_users_to_task,
        ):
            output = io.StringIO()
            with redirect_stdout(output):
                sync_projects.sync_hierarchical_tasks_to_timecamp(
                    {"users"},
                    "task_tc.json",
                    True,
                )

        sync_users_to_task.assert_not_called()
        self.assertIn(
            "- User sync skipped because no source/current users: 1",
            output.getvalue().splitlines(),
        )
        self.assertIn(
            "- Strict user sync candidates: 0 task(s)",
            output.getvalue().splitlines(),
        )

    def test_strict_user_sync_runs_for_tasks_without_assigned_users(self):
        class FakeClient:
            def get_tasks(self, include_archived=False):
                return [
                    {
                        "task_id": 123,
                        "external_task_id": "source_1",
                        "name": "Project",
                        "users": {
                            "20": {"user_id": "20", "role_id": "3"},
                        },
                    }
                ]

        source_task = {
            "task_id": "source_1",
            "parent_id": 0,
            "name": "Project",
            "external_task_id": "source_1",
        }
        user_sync_result = object()

        client = FakeClient()

        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "load_tasks_from_json", return_value=[source_task]),
            patch.object(sync_projects, "TimeCampClient", return_value=client),
            patch.object(
                sync_projects,
                "build_assigned_user_sync_result",
                return_value=user_sync_result,
            ),
            patch.object(sync_projects, "sync_users_to_task") as sync_users_to_task,
        ):
            sync_users_to_task.return_value.assigned = 0
            sync_users_to_task.return_value.unassigned = 2

            sync_projects.sync_hierarchical_tasks_to_timecamp(
                {"users"},
                "task_tc.json",
                True,
            )

        sync_users_to_task.assert_called_once_with(
            client=client,
            timecamp_task_id=123,
            source_task=source_task,
            user_sync_result=user_sync_result,
            strict=True,
            current_assigned_users={
                "20": {"user_id": "20", "role_id": "3"},
            },
        )

    def test_strict_user_sync_makes_no_user_api_calls_when_current_users_match(self):
        class FakeClient:
            def __init__(self):
                self.counts = {}
                self.seconds = {}

            def _record_api_call(self, key):
                self.counts[key] = self.counts.get(key, 0) + 1
                self.seconds[key] = self.seconds.get(key, 0.0) + 1.0

            def get_api_metrics_snapshot(self):
                return {
                    "counts": dict(self.counts),
                    "seconds": dict(self.seconds),
                }

            def get_tasks(self, include_archived=False):
                self._record_api_call("GET tasks")
                return [
                    {
                        "task_id": 123,
                        "external_task_id": "source_1",
                        "name": "Project",
                        "users": {
                            "10": {"user_id": "10", "role_id": "3"},
                        },
                    }
                ]

            def get_users(self):
                self._record_api_call("GET users")
                return [{"user_id": 10, "email": "keep@example.com"}]

            def assign_users_to_task(self, task_id, user_ids, role_id):
                raise AssertionError("matching users should not be assigned again")

            def get_project_assigned_users(self, task_id):
                raise AssertionError("main sync should use users from /tasks")

            def unassign_users_from_task(self, task_id, user_ids):
                raise AssertionError("matching users should not be unassigned")

        source_task = {
            "task_id": "source_1",
            "parent_id": 0,
            "name": "Project",
            "external_task_id": "source_1",
            "assigned_users": {
                "monday_user_1": {
                    "email": "keep@example.com",
                    "username": "Keep User",
                }
            },
        }

        with (
            patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
            patch.object(sync_projects, "load_tasks_from_json", return_value=[source_task]),
            patch.object(sync_projects, "TimeCampClient", return_value=FakeClient()),
        ):
            output = io.StringIO()
            with redirect_stdout(output):
                sync_projects.sync_hierarchical_tasks_to_timecamp(
                    {"users"},
                    "task_tc.json",
                    True,
                )

        lines = output.getvalue().splitlines()

        self.assertIn("users_assigned=0", output.getvalue())
        self.assertIn("users_unassigned=0", output.getvalue())
        self.assertIn("api_calls=0", output.getvalue())
        self.assertIn("API calls during task loop: no tracked API calls", lines)

    def test_mandatory_tag_cache_skips_current_task_tag_lookup(self):
        class FakeClient:
            def __init__(self):
                self.counts = {}
                self.seconds = {}
                self.task_tag_calls = []

            def get_api_metrics_snapshot(self):
                return {
                    "counts": dict(self.counts),
                    "seconds": dict(self.seconds),
                }

            def get_tasks(self, include_archived=False):
                return [
                    {
                        "task_id": 123,
                        "external_task_id": "source_1",
                        "name": "Project",
                        "modify_time": "2026-07-09 10:00:00",
                        "users": {},
                    }
                ]

            def get_task_tags(self, task_id):
                self.task_tag_calls.append(task_id)
                return {}

        source_task = {
            "task_id": "source_1",
            "parent_id": 0,
            "name": "Project",
            "external_task_id": "source_1",
            "mandatory_tags": {"Client": ["Acme"]},
        }
        tag_sync = MandatoryTagSyncResult(
            tags={("client", "acme"): TagDefinition(tag_list_id=1, tag_id=10)}
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            cache_path = Path(temp_dir) / "mandatory_tag_cache.json"
            cache_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "tasks": {
                            "source_1": {
                                "timecamp_task_id": "123",
                                "timecamp_modify_time": "2026-07-09 10:00:00",
                                "desired_tag_assignments": [
                                    {
                                        "tag_list_id": 1,
                                        "tag_id": 10,
                                        "mandatory": True,
                                    }
                                ],
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            client = FakeClient()

            with (
                patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
                patch.object(sync_projects, "TIMECAMP_MANDATORY_TAG_CACHE_FILE", str(cache_path), create=True),
                patch.object(sync_projects, "load_tasks_from_json", return_value=[source_task]),
                patch.object(sync_projects, "TimeCampClient", return_value=client),
                patch.object(sync_projects, "ensure_mandatory_tags", return_value=tag_sync),
            ):
                output = io.StringIO()
                with redirect_stdout(output):
                    sync_projects.sync_hierarchical_tasks_to_timecamp(
                        {"mandatory_tags"},
                        "task_tc.json",
                        False,
                    )

        self.assertEqual(client.task_tag_calls, [])
        self.assertIn("mandatory_tag_cache_skips=1", output.getvalue())
        self.assertIn("API calls during task loop: no tracked API calls", output.getvalue())

    def test_mandatory_tag_cache_records_noop_checked_task(self):
        class FakeClient:
            def __init__(self):
                self.counts = {}
                self.seconds = {}

            def _record_api_call(self, key):
                self.counts[key] = self.counts.get(key, 0) + 1
                self.seconds[key] = self.seconds.get(key, 0.0) + 1.0

            def get_api_metrics_snapshot(self):
                return {
                    "counts": dict(self.counts),
                    "seconds": dict(self.seconds),
                }

            def get_tasks(self, include_archived=False):
                return [
                    {
                        "task_id": 123,
                        "external_task_id": "source_1",
                        "name": "Project",
                        "modify_time": "2026-07-09 10:00:00",
                        "users": {},
                    }
                ]

            def get_task_tags(self, task_id):
                self._record_api_call("GET task/{id}/tags")
                return {
                    "1": {
                        "id": "1",
                        "name": "Client",
                        "inherit": 0,
                        "hasAssignedTags": True,
                        "tags": [
                            {
                                "id": "10",
                                "name": "Acme",
                                "mandatory": "1",
                                "inherit": 0,
                            }
                        ],
                    }
                }

        source_task = {
            "task_id": "source_1",
            "parent_id": 0,
            "name": "Project",
            "external_task_id": "source_1",
            "mandatory_tags": {"Client": ["Acme"]},
        }
        tag_sync = MandatoryTagSyncResult(
            tags={("client", "acme"): TagDefinition(tag_list_id=1, tag_id=10)}
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            cache_path = Path(temp_dir) / "mandatory_tag_cache.json"
            with (
                patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
                patch.object(sync_projects, "TIMECAMP_MANDATORY_TAG_CACHE_FILE", str(cache_path), create=True),
                patch.object(sync_projects, "load_tasks_from_json", return_value=[source_task]),
                patch.object(sync_projects, "TimeCampClient", return_value=FakeClient()),
                patch.object(sync_projects, "ensure_mandatory_tags", return_value=tag_sync),
            ):
                sync_projects.sync_hierarchical_tasks_to_timecamp(
                    {"mandatory_tags"},
                    "task_tc.json",
                    False,
                )

            cache = json.loads(cache_path.read_text(encoding="utf-8"))

        self.assertEqual(
            cache["tasks"]["source_1"],
            {
                "timecamp_task_id": "123",
                "timecamp_modify_time": "2026-07-09 10:00:00",
                "desired_tag_assignments": [
                    {
                        "tag_list_id": 1,
                        "tag_id": 10,
                        "mandatory": True,
                    }
                ],
            },
        )

    def test_mandatory_tags_use_internal_bulk_project_tags_on_cache_miss(self):
        class FakeClient:
            def __init__(self):
                self.counts = {}
                self.seconds = {}
                self.task_tag_calls = []

            def _record_api_call(self, key):
                self.counts[key] = self.counts.get(key, 0) + 1
                self.seconds[key] = self.seconds.get(key, 0.0) + 1.0

            def get_api_metrics_snapshot(self):
                return {
                    "counts": dict(self.counts),
                    "seconds": dict(self.seconds),
                }

            def get_tasks(self, include_archived=False):
                return [
                    {
                        "task_id": 123,
                        "external_task_id": "source_1",
                        "name": "Project",
                        "parent_id": 999,
                        "modify_time": "2026-07-09 10:00:00",
                        "users": {},
                    }
                ]

            def get_internal_projects(self, parent_id, status="active", include=None, page=1):
                self._record_api_call("POST internal/v3/projects")
                self.assertEqual(parent_id, 999)
                self.assertEqual(status, "active")
                self.assertEqual(include, ["tags"])
                self.assertEqual(page, 1)
                return {
                    "data": [
                        {
                            "taskId": 123,
                            "tags": {
                                "10": {
                                    "mandatory": 1,
                                    "tagListId": "1",
                                }
                            },
                            "tag_lists": {
                                "1": 0,
                            },
                        }
                    ],
                    "pagination": {
                        "page": 1,
                        "totalPages": 1,
                    },
                }

            def get_task_tags(self, task_id):
                self.task_tag_calls.append(task_id)
                raise AssertionError("should use internal bulk project tags")

        source_task = {
            "task_id": "source_1",
            "parent_id": 0,
            "name": "Project",
            "external_task_id": "source_1",
            "mandatory_tags": {"Client": ["Acme"]},
        }
        tag_sync = MandatoryTagSyncResult(
            tags={("client", "acme"): TagDefinition(tag_list_id=1, tag_id=10)}
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            cache_path = Path(temp_dir) / "mandatory_tag_cache.json"
            client = FakeClient()
            with (
                patch.object(sync_projects, "TIMECAMP_API_TOKEN", "token"),
                patch.object(sync_projects, "TIMECAMP_MANDATORY_TAG_CACHE_FILE", str(cache_path), create=True),
                patch.object(sync_projects, "load_tasks_from_json", return_value=[source_task]),
                patch.object(sync_projects, "TimeCampClient", return_value=client),
                patch.object(sync_projects, "ensure_mandatory_tags", return_value=tag_sync),
            ):
                output = io.StringIO()
                with redirect_stdout(output):
                    sync_projects.sync_hierarchical_tasks_to_timecamp(
                        {"mandatory_tags"},
                        "task_tc.json",
                        False,
                    )

        self.assertEqual(client.task_tag_calls, [])
        self.assertIn("API calls during task loop: total=1; POST internal/v3/projects=1", output.getvalue())


if __name__ == "__main__":
    unittest.main()
