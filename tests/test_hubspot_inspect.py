import unittest

from helpers.hubspot_inspect import describe_account


class FakeClient:
    def get_object_schemas(self):
        return [
            {
                "objectTypeId": "2-123",
                "name": "project",
                "labels": {"plural": "Projects"},
                "primaryDisplayProperty": "project_name",
            }
        ]

    def get_pipelines(self, object_type):
        self.pipeline_object_type = object_type
        return [
            {
                "id": "11111111",
                "label": "Main Pipeline",
                "stages": [
                    {"id": "s2", "label": "Finished", "displayOrder": 1},
                    {"id": "s1", "label": "In Progress", "displayOrder": 0},
                ],
            }
        ]

    def get_properties(self, object_type):
        return [
            {"name": "hs_object_id", "label": "Record ID", "hubspotDefined": True},
            {
                "name": "project_manager",
                "label": "Project Manager",
                "type": "enumeration",
                "fieldType": "select",
            },
            {"name": "old_prop", "label": "Old", "archived": True},
        ]

    def get_owners(self):
        return [
            {"id": "1", "email": "a@example.com", "firstName": "Ann", "lastName": "Lee"},
            {"id": "2", "email": None, "archived": True},
        ]


class DescribeAccountTest(unittest.TestCase):
    def test_lists_ids_needed_for_configuration(self):
        client = FakeClient()

        lines = describe_account(client, ["2-123"])

        self.assertEqual(client.pipeline_object_type, "2-123")
        self.assertEqual(
            lines,
            [
                "Custom objects (use the type ID as HUBSPOT_OBJECT_TYPE):",
                "  2-123  Projects  (name property: project_name)",
                "",
                "Object 2-123",
                "  Pipelines (HUBSPOT_PIPELINE_IDS) and stages (HUBSPOT_ARCHIVED_STAGE_IDS):",
                "    11111111  Main Pipeline",
                "      stage s1  In Progress",
                "      stage s2  Finished",
                "  Custom properties (internal name, label, type):",
                '    project_manager  "Project Manager"  enumeration/select',
                "",
                "Owners (values of user properties such as hubspot_owner_id):",
                "  1  a@example.com  Ann Lee",
                "  2  (no email)  [deactivated]",
            ],
        )


if __name__ == "__main__":
    unittest.main()
