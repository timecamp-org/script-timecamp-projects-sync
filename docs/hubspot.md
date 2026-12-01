# HubSpot to TimeCamp synchronization

`fetch_hubspot.py` reads records of one HubSpot CRM object and writes the
`tasks.json` file consumed by `sync_projects.py`. Run both on a schedule to
keep TimeCamp current (API polling).

The integration never changes HubSpot data. The HubSpot client only sends
`GET` requests, and a unit test fails if it gains any other public method.
All changes are made in TimeCamp.

## How records map to TimeCamp

| HubSpot | TimeCamp |
| --- | --- |
| Record | Task with external ID `hubspot_<record ID>` |
| Name property | Task name, updated when it changes |
| Owner and other user properties | Users assigned to the task, matched by email |
| Selected properties | Custom field values, updated on every sync |
| Selected properties | Task note, updated when it changes |
| Record in an archived stage, outside the selected pipelines, or deleted | Archived task |
| Record back in an active stage | Restored task |

The record ID (`hs_object_id`) is part of the external ID, so the same TimeCamp
task is found on every run.

## Reporting

For reports built on the public TimeCamp API, such as a BI tool joining
TimeCamp time with HubSpot records:

- `GET /tasks` returns `external_task_id`. Removing the `hubspot_` prefix gives
  the HubSpot record ID. This is the recommended join key.
- `GET /entries` returns `task_note` with every time entry. With
  `HUBSPOT_DESCRIPTION_PROPERTIES` set, the note holds one
  `Label: value` line per property, for example:

  ```text
  HubSpot properties:
  Record ID: 12345678901
  Project URL: https://example.com/projects/abc
  ```

  Lines use the property labels shown in HubSpot. A property without a label
  uses its internal name. Renaming a label in HubSpot changes the note on the
  next sync, so a report that parses the note should not rely on labels
  staying the same. A property that becomes empty is removed from the note on
  the next sync.

Custom field values are not returned by these public endpoints.

## Settings

Only `HUBSPOT_ACCESS_TOKEN`, `HUBSPOT_OBJECT_TYPE`, and `TIMECAMP_TASK_ID` are
required. With only these three, every record becomes a task directly below
the `TIMECAMP_TASK_ID` task and its HubSpot owner is assigned to it.

| Setting | Default | Purpose |
| --- | --- | --- |
| `HUBSPOT_ACCESS_TOKEN` | required | Private app access token |
| `TIMECAMP_TASK_ID` | required | TimeCamp task that HubSpot tasks are created below |
| `HUBSPOT_OBJECT_TYPE` | required | `deals`, `tickets`, `companies`, `projects`, or a custom object type ID such as `2-12345678` |
| `HUBSPOT_NAME_PROPERTY` | `dealname`, `subject`, `name`, `hs_name`; for custom objects the schema's primary display property | Task name |
| `HUBSPOT_PIPELINE_IDS` | all pipelines | Comma-separated pipeline IDs to import |
| `HUBSPOT_ARCHIVED_STAGE_IDS` | none | Comma-separated stage IDs whose records are archived in TimeCamp |
| `HUBSPOT_USER_PROPERTIES` | `hubspot_owner_id` | Comma-separated user properties to assign; set empty to skip users |
| `HUBSPOT_CUSTOM_FIELDS` | none | `property:template_id[:transform]` items copied to TimeCamp custom fields, see below |
| `HUBSPOT_DESCRIPTION_PROPERTIES` | none | Properties written to the task note, updated when they change |
| `HUBSPOT_PIPELINE_PROPERTY` | `pipeline` for deals, else `hs_pipeline` | Only for objects with other property names |
| `HUBSPOT_STAGE_PROPERTY` | `dealstage` for deals, else `hs_pipeline_stage` | Only for objects with other property names |

The fetcher checks every configured property name against HubSpot before it
reads records, and stops with an error that names any property that does not
exist. A misspelled setting therefore cannot archive tasks by mistake.

`TIMECAMP_TASK_ID` works as for the other integrations: tasks are created
directly below that TimeCamp task, and only its subtree is matched, updated,
and archived. Create this task in TimeCamp first, for example a project named
"HubSpot", and use its ID. The fetcher stops with an error when
`TIMECAMP_TASK_ID` is missing, so HubSpot tasks are never created at the top
level of the account.

### Example: custom object with several user properties

```dotenv
HUBSPOT_ACCESS_TOKEN=pat-...
HUBSPOT_OBJECT_TYPE=2-12345678
HUBSPOT_NAME_PROPERTY=project_name
HUBSPOT_PIPELINE_IDS=11111111,22222222
HUBSPOT_ARCHIVED_STAGE_IDS=33333333,44444444
HUBSPOT_USER_PROPERTIES=hubspot_owner_id,project_manager,project_team
HUBSPOT_CUSTOM_FIELDS=hs_object_id:<template id>,project_url:<template id>:url_id
HUBSPOT_DESCRIPTION_PROPERTIES=hs_object_id,project_url
TIMECAMP_TASK_ID=<TimeCamp task ID>
TIMECAMP_STRICT_USER_SYNC=true
```

Create the two TimeCamp custom fields first (type text, for tasks) and use
their template IDs. The `GET /v3/custom-fields/template/list` TimeCamp API
endpoint lists all templates with their IDs. The
custom object type ID is shown in the HubSpot URL of the object's records page
(`/objects/2-12345678/`).

In this example the record ID goes to one custom field and the ID taken from
the project link to the other, while the note keeps the full link.

### Custom field transforms

An optional third part of a `HUBSPOT_CUSTOM_FIELDS` item changes the value
before it is written:

| Transform | Result |
| --- | --- |
| `url_id` | Last path segment of a URL, for example `abc123` from `https://app.example.com/t/abc123`. Query and fragment are ignored. A value that is not a URL is kept as it is. |

One property can fill several custom fields, for example the full link in
one field and its ID in another:
`project_url:<template id>,project_url:<template id>:url_id`.

## Finding IDs

This read-only helper prints custom object type IDs, pipeline and stage IDs,
custom property internal names, and owners:

```bash
python3 helpers/hubspot_inspect.py
python3 helpers/hubspot_inspect.py --object-type tickets
```

## Private app and scopes

In HubSpot, go to Development > Legacy apps (or Settings > Integrations >
Private apps), create a private app, and grant only read scopes:

- `crm.objects.owners.read` to resolve users to emails
- `crm.objects.custom.read` and `crm.schemas.custom.read` for custom objects,
  or `crm.objects.deals.read` for deals, `tickets` for tickets, and so on

Use the app's access token as `HUBSPOT_ACCESS_TOKEN`. When a scope is missing,
the fetcher stops and prints HubSpot's message, which names the scope.

## Users

User properties such as `hubspot_owner_id` hold HubSpot owner IDs. Multi-user
properties hold several IDs separated by `;`. The fetcher loads all active and
deactivated owners from the Owners API and passes each user's email and name
to `sync_projects.py`, which assigns the TimeCamp user with the same email,
then the same name.

A user who does not exist in TimeCamp is skipped with a warning. The task is
still created and updated, and the other users are still assigned. After the
user joins TimeCamp, the next sync assigns them.

By default users are only added. Set `TIMECAMP_STRICT_USER_SYNC=true` to also
remove users who were removed in HubSpot. Strict mode removes only direct
assignments, and only on tasks where all HubSpot users were found in TimeCamp.

## Archiving

A record is left out of `tasks.json` when its stage is in
`HUBSPOT_ARCHIVED_STAGE_IDS`, its pipeline is not in `HUBSPOT_PIPELINE_IDS`,
or it was deleted in HubSpot. `sync_projects.py` then archives its task. When
the record moves to an active stage again, the same task is restored with its
time entries.

`hubspot_` tasks are archived only by a sync whose source contains HubSpot
tasks. A ClickUp or other sync in the same account does not archive them.

`sync_projects.py` does nothing when `tasks.json` is empty. Thus the last
remaining task is not archived when every record has moved to an archived
stage. Archive it in TimeCamp by hand, or it is archived by the first sync
after any record is active again.

## Scheduled polling

HubSpot changes reach TimeCamp on the next run. Each run reads all matching
records, so new records, changed properties, stage moves, and deletions are
all handled the same way. Only real differences cause TimeCamp writes.

Run every 5 minutes with cron:

```cron
*/5 * * * * cd /path/to/script-timecamp-projects-sync && (python3 fetch_hubspot.py && python3 sync_projects.py) >> hubspot-sync.log 2>&1
```

The `&&` keeps `sync_projects.py` from running when the fetch fails. A failed
fetch does not overwrite `tasks.json`. One run uses a few HubSpot requests
plus one per 100 records, far below HubSpot's limits. Rate limit
and temporary server errors are retried up to five times.

## Limits

- The integration owns the task note when `HUBSPOT_DESCRIPTION_PROPERTIES` is
  set: manual edits of the note are overwritten by the next sync.
- When a custom field property becomes empty in HubSpot, TimeCamp keeps the
  last value.
- Changing `TIMECAMP_TASK_ID` later does not move tasks that already exist.
  Move them below the new task in TimeCamp once.
