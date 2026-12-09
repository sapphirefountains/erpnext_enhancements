"""check_ai_pending_action — retrieve gated-action status/results (read-only).

Only imported by frappe_assistant_core's tool loader via the assistant_tools
hook; see the package docstring for the FAC-optional invariant.

This is the model's half of the write-confirmation round-trip: a gated
mutation returns an envelope with an ``action_id``; after the human confirms
in the desk, the model calls this tool to fetch the REAL result (or learns the
action was cancelled / expired / failed). Deliberately read-only — there is no
MCP confirm tool (see ``_gate.py`` for why).
"""

import json
from typing import Any

import frappe
from frappe import _
from frappe_assistant_core.core.base_tool import BaseTool

from erpnext_enhancements.assistant_tools._gate import annotations_for, approval_url, time_left


class CheckAiPendingAction(BaseTool):
    def __init__(self):
        super().__init__()
        self.name = "check_ai_pending_action"  # must match module filename
        self.description = (
            "Check the status of a gated AI action (an 'AI Pending Action'). When a "
            "write tool returns status awaiting_user_confirmation with an action_id, "
            "the action has NOT executed — the user must confirm it in ERPNext. Call "
            "this tool with that action_id after the user says they confirmed (or to "
            "poll politely) to retrieve the real outcome: Pending (still waiting), "
            "Executed (result included), Failed (error included), Cancelled or "
            "Expired. Without action_id it lists your own still-Pending actions. "
            "Never invent a result for an unexecuted action."
        )
        self.category = "AI Governance"
        self.source_app = "erpnext_enhancements"
        self.requires_permission = "AI Pending Action"
        self.annotations = annotations_for(self.name)
        self.inputSchema = {
            "type": "object",
            "properties": {
                "action_id": {
                    "type": "string",
                    "description": "The AI Pending Action id from the confirmation envelope (e.g. AI-PA-2026-00001). Omit to list your own pending actions.",
                },
            },
            "required": [],
        }

    def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        user = frappe.session.user
        action_id = (arguments or {}).get("action_id")

        if not action_id:
            pending = frappe.get_all(
                "AI Pending Action",
                filters={"requested_by": user, "status": "Pending"},
                fields=["name", "tool_name", "summary", "risk", "expires_at", "creation"],
                order_by="creation desc",
                limit_page_length=20,
            )
            return {
                "success": True,
                "pending_actions": [
                    _with_url(
                        {**row, "expires_at": str(row.expires_at), "creation": str(row.creation)},
                        row.name,
                        row.expires_at,
                    )
                    for row in pending
                ],
            }

        if not frappe.db.exists("AI Pending Action", action_id):
            return {"success": False, "error": f"AI Pending Action {action_id} not found"}

        action = frappe.get_doc("AI Pending Action", action_id)
        if action.requested_by != user and "System Manager" not in frappe.get_roles():
            frappe.throw(
                _("This pending action belongs to another user."), frappe.PermissionError
            )

        payload = {
            "success": True,
            "action_id": action.name,
            "status": action.status,
            "tool_name": action.tool_name,
            "summary": action.summary,
            "risk": action.risk,
            "expires_at": str(action.expires_at or ""),
            "decided_by": action.decided_by,
            "decided_at": str(action.decided_at or ""),
        }
        if action.status == "Executed":
            try:
                payload["result"] = json.loads(action.result or "null")
            except Exception:
                payload["result"] = action.result
        elif action.status == "Failed":
            payload["error"] = action.error
        elif action.status == "Pending":
            payload["note"] = (
                "Still awaiting human confirmation in ERPNext. Do not fabricate a result."
            )
            url = approval_url(action.name)
            if url:
                # The same address the envelope gave, for a later "is it approved yet?".
                payload["approval_url"] = url
                payload["note"] += (
                    " To confirm it, the user opens approval_url, exactly as given; never "
                    "write a link yourself."
                )
            left = time_left(action.expires_at)
            if left:
                payload["expires_in"] = left
                payload["note"] += f" It expires in {left}; tell the user how long they have."
        return payload


def _with_url(row, name, expires_at=None):
    """A listed pending action with its card's address and time left, when they can be built."""
    url = approval_url(name)
    if url:
        row["approval_url"] = url
    left = time_left(expires_at)
    if left:
        row["expires_in"] = left
    return row
