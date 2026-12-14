# AI Write Confirmation Workflow

This site can gate AI-initiated writes behind human confirmation ("AI
Governance"). When the gate is on, mutating tools (`create_document`,
`update_document`, `delete_document`, `submit_document`, `run_workflow`,
`run_python_code`, dashboard creation) — and this app's own write tools such as
`create_followup_task` and `cancel_document` — do **not** execute immediately.

**To cancel a submitted document, use `cancel_document`** (doctype, name and a
short reason). `update_document` cannot cancel: it refuses any change to a
submitted document, so a `docstatus: 2` update is refused before it reaches a
card. Never use `run_python_code` to cancel.

## What a gated response looks like

Instead of a result, the tool returns:

```json
{
  "status": "awaiting_user_confirmation",
  "executed": false,
  "output": null,
  "action_id": "AI-PA-2026-00001",
  "summary": "Create ToDo",
  "risk": "low",
  "expires_at": "2026-06-11 15:04:00",
  "expires_in": "about 3 hours",
  "approval_url": "https://<site>/desk/ai-pending-action/AI-PA-2026-00001"
}
```

## The rules — follow them exactly

1. **The action has NOT run.** There is no document, no docname, no output.
   Never fabricate, summarize, or describe a result that does not exist.
2. **Do not chain.** Skip any follow-up step that depends on this action
   until it has really executed.
3. **Tell the user to confirm in ERPNext, with the link the tool returned.**
   Show `approval_url` exactly as the tool gave it. Never build, shorten or
   change a link yourself; if there is no `approval_url`, name the action
   (*AI Governance → AI Pending Action*, `action_id`) instead. They also
   received a desk notification. Only they (or a System Manager) can click
   **Confirm & Execute**; for a change asked for in a shared Google Chat space,
   only they can. You cannot confirm it yourself, and no tool can.
4. **Fetch the real outcome afterwards** with `check_ai_pending_action`
   (`action_id` from the envelope). Statuses:
   - `Pending` — still waiting; remind the user with its `approval_url`, and
     don't poll in a tight loop.
   - `Executed` — the real result is included; continue from it.
   - `Failed` — the error is included; explain it, don't retry blindly.
   - `Cancelled` / `Expired` — the human declined or waited too long; ask
     before proposing again.
5. **Identical retries are deduplicated.** Re-sending the same mutation while
   one is Pending returns the same `action_id`, not a new card — so don't
   spam retries to "make it work".
6. **Say how long they have.** Actions expire at their `expires_at` (the site
   sets how long; usually a few hours). Tell the user the `expires_in` the tool
   gave ("about 3 hours"), not the clock time: `expires_at` is the site's local
   time, which may not be theirs. If expired, propose again only when the user
   still wants it.
7. **A refused write was not queued.** A `create_document` or `update_document`
   can come back as `success: false` with `error_type: AIGateValidationError`.
   That happens when a Select value is not one of the field's options (the error
   lists the valid ones; this site spells it "Canceled"), or when the DocType
   does not exist. Nothing ran and no card exists. Correct the value, then call
   again. That is a corrected call, not a retry of the same one. An
   `update_document` with `docstatus: 2` is refused the same way: call
   `cancel_document` instead.

## When the gate is off

Mutations execute immediately (and are still audited by FAC). You can tell
the difference by the response shape: a gated call always carries
`"status": "awaiting_user_confirmation"`.
