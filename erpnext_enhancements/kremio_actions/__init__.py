"""What this app offers Kremio Connect, when a site has it (v1.912.0), and the guard that keeps its
MCP server off (v1.914.0).

Imports nothing. Kremio Connect is optional here: only Kremio Connect loads ``time_clock`` (through
the ``kremio_time_clock`` hook) and ``assistant`` (through the ``kremio_assistant`` hook, v1.935.0),
and only on a site where it is installed. ``mcp_guard`` is loaded
by this app's own ``before_request`` and ``doc_events`` hooks and imports nothing from Kremio
Connect. See README.md.
"""
