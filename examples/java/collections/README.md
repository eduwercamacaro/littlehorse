# Collections

This example combines external events, conditionals, a workflow loop, human approval,
and durable sleep to manage a collections case. Task workers log simulated actions.

The workflow requires a searchable `case-id` and waits for string payloads on
`collections-event`:

| Event | Action |
| --- | --- |
| `PAYMENT_RECEIVED` | Record payment and complete the workflow. |
| `PROMISED_PAYMENT` | Propose an action, request approval, and follow up after a delay if approved. |
| `REQUESTED_EXTENSION` | Propose an action, request approval, and follow up after a delay if approved. |
| `CONTACT_ATTEMPTED` | Propose an action and request approval, without a delayed follow-up. |

Each approval task is assigned to user `collector` and includes the proposal as notes.
Rejected proposals return immediately to waiting for another event. Unrecognized event
strings also return to waiting. The workflow ends only after processing `PAYMENT_RECEIVED`.

`FOLLOW_UP_SECONDS` in `CollectionsExample.java` is 10 seconds for this demo. The
`collections-delay` task logs the plan; `sleepSeconds()` performs the durable wait.
Events arriving during approval or sleep are processed when the loop next reaches
`waitForEvent()`, so payment does not interrupt an approval or a pending follow-up.

## Run the example

Use a running LittleHorse server and `lhctl` built from this checkout, with Java 25.
The application reads `~/.config/littlehorse.config` when present and supports `LHC_*`
environment variables. See the [Java examples setup](../README.md).

From the repository root, verify connectivity and start the workers:

```bash
lhctl whoami
./gradlew example-collections:run
```

Keep the worker process running. It registers the six task definitions, the approval
Struct and User Task definitions, the string event definition, and the workflow.
Run the remaining commands in another terminal.

### Start a case and request an extension

```bash
lhctl run collections case-id CASE-001
```

Save the returned workflow run ID as `WF_RUN_ID`, then send an event:

```bash
export WF_RUN_ID=<wf-run-id>
lhctl postEvent "$WF_RUN_ID" collections-event STR REQUESTED_EXTENSION
```

### Review the proposal

Find the approval task assigned to `collector`:

```bash
lhctl search userTaskRun --userId collector --userTaskStatus ASSIGNED \
  --userTaskDefName collections-approval
```

Select the task whose workflow run ID matches `WF_RUN_ID`. Save its `userTaskGuid`
as `USER_TASK_GUID`, inspect the notes, and complete the form:

```bash
export USER_TASK_GUID=<user-task-guid>
lhctl get userTaskRun "$WF_RUN_ID" "$USER_TASK_GUID"
lhctl execute userTaskRun "$WF_RUN_ID" "$USER_TASK_GUID"
```

Enter `collector` as the completing user and `true` for the `approved (BOOL)` field.
The workers log the decision and scheduled delay. After 10 seconds, the follow-up
task runs and the workflow returns to waiting for an event.

To try rejection, post another `PROMISED_PAYMENT` or `REQUESTED_EXTENSION` event,
find the new approval task, and answer `false`. No delay or follow-up is scheduled.
`CONTACT_ATTEMPTED` also creates an approval task, but never schedules a follow-up,
regardless of the decision.

### Record payment and finish

Once the pending approval and any follow-up have finished, post payment:

```bash
lhctl postEvent "$WF_RUN_ID" collections-event STR PAYMENT_RECEIVED
lhctl get wfRun "$WF_RUN_ID"
```

The workflow completes after the `collections-payment` task finishes. You can also
post `PAYMENT_RECEIVED` as the first event on a new case to skip approval entirely.
