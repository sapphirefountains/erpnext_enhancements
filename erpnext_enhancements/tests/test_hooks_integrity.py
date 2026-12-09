"""Structural guards on `hooks.py` (bench-free).

`hooks.py` is one large dict literal, and Python resolves a repeated key by **keeping the
last one and silently discarding the earlier value**. There is no error, no warning at
import, and nothing at runtime — the hooks simply never fire.

That is not hypothetical. Two `doc_events` keys were duplicated by the Training module's
compliance hooks, and the earlier blocks lost:

* **`Task`** — elapsed-time calculation, Google Calendar sync, recurring-task generation,
  the project dashboard's realtime update, and project date sync on both `on_update` and
  `on_trash`. Six handlers.
* **`Sapphire Maintenance Record`** — the next-visit-date update on submit.

Nobody noticed because the symptom is absence: recurring tasks quietly stop generating,
project dates quietly stop moving. Ruff flags this as `F601`, but that job is advisory on
this repo because of a pre-existing backlog, so it does not fail a PR. These tests do.

Read with `ast` rather than by importing, because importing `hooks.py` pulls in `frappe`.

Run: python -m unittest erpnext_enhancements.tests.test_hooks_integrity
"""

import ast
import collections
import sys
import unittest
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = APP_ROOT.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

HOOKS = APP_ROOT / "hooks.py"


def hooks_tree():
    return ast.parse(HOOKS.read_text(encoding="utf-8"))


def walk_dicts(node, path="hooks.py"):
    """Yield (path, ast.Dict) for every dict literal, nested ones included."""
    for child in ast.walk(node):
        if isinstance(child, ast.Dict):
            yield path, child


def top_level_assignments():
    out = {}
    for node in hooks_tree().body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            out[node.targets[0].id] = node.value
    return out


class TestNoDuplicateKeys(unittest.TestCase):
    def test_no_duplicate_keys_in_any_dict(self):
        """The F601 class: a repeated key silently discards everything under the first."""
        offenders = []
        for _path, node in walk_dicts(hooks_tree()):
            keys = [k.value for k in node.keys if isinstance(k, ast.Constant)]
            for key, count in collections.Counter(keys).items():
                if count > 1:
                    offenders.append(f"line {node.lineno}: {key!r} appears {count}x")
        self.assertEqual(
            offenders,
            [],
            "Duplicate dict keys in hooks.py -- the earlier value is silently discarded:\n  "
            + "\n  ".join(offenders),
        )

    def test_doc_events_keys_are_unique(self):
        """Named explicitly: this is the one that actually cost us handlers."""
        value = top_level_assignments().get("doc_events")
        self.assertIsNotNone(value, "doc_events not found in hooks.py")
        keys = [k.value for k in value.keys if isinstance(k, ast.Constant)]
        dupes = sorted(k for k, c in collections.Counter(keys).items() if c > 1)
        self.assertEqual(dupes, [], f"doctypes registered twice in doc_events: {dupes}")


class TestNoDuplicateHandlers(unittest.TestCase):
    def test_no_handler_registered_twice_for_one_event(self):
        """A handler listed twice under one event runs twice per save."""
        value = top_level_assignments().get("doc_events")
        events = ast.literal_eval(value)
        offenders = []
        for doctype, handlers in events.items():
            for event, target in handlers.items():
                targets = target if isinstance(target, list) else [target]
                for name, count in collections.Counter(targets).items():
                    if count > 1:
                        offenders.append(f"{doctype}.{event}: {name} x{count}")
        self.assertEqual(offenders, [], "handler registered more than once:\n  " + "\n  ".join(offenders))

    def test_hook_lists_have_no_repeats(self):
        """Same idea for the flat lists -- after_migrate, before_migrate and friends."""
        offenders = []
        for name, value in top_level_assignments().items():
            if not isinstance(value, ast.List):
                continue
            try:
                items = ast.literal_eval(value)
            except ValueError:
                continue
            strings = [i for i in items if isinstance(i, str)]
            for entry, count in collections.Counter(strings).items():
                if count > 1:
                    offenders.append(f"{name}: {entry} x{count}")
        self.assertEqual(offenders, [], "entry repeated in a hook list:\n  " + "\n  ".join(offenders))


#: Server-side document events Frappe actually dispatches via ``run_method`` (v16). NOTABLY
#: ABSENT: ``after_save``, which is a CLIENT-side (form) event only — a ``doc_event`` registered
#: under it resolves to a real function but is silently never invoked. That dead-hook class
#: shipped more than once (global Triton sync, Opportunity→Project attachment sync) and survived
#: every CI run, because the *path* checks below pass; only the event *name* was wrong.
DISPATCHED_DOC_EVENTS = frozenset(
    {
        "before_insert",
        "after_insert",
        "before_naming",
        "autoname",
        "before_validate",
        "validate",
        "before_save",
        "on_update",
        "before_submit",
        "on_submit",
        "before_cancel",
        "on_cancel",
        "before_update_after_submit",
        "on_update_after_submit",
        "on_change",
        "before_rename",
        "after_rename",
        "before_delete",
        "on_trash",
        "after_delete",
        "before_print",
        # Fires when the Desk opens a document, not on every ``get_doc``: frappe v16.61.0
        # ``desk/form/load.py`` ``run_onload`` calls ``doc.run_method("onload")``, and ``run_method``
        # composes the ``doc_events`` for that name (``run_notifications`` even special-cases it).
        # Seen firing on the local 16.61 bench for ``api/po_line_edit.onload`` (v1.860.0). A handler
        # here must never raise: it would stop the form from opening.
        "onload",
    }
)


class TestHandlersLookReal(unittest.TestCase):
    def test_doc_event_names_are_dispatched_by_frappe(self):
        """The dead-``after_save`` class: a doc_event under a name Frappe never dispatches
        server-side resolves fine but never fires. Assert every registered event name is one
        Frappe actually runs, so a mistyped or client-only name fails the build."""
        events = ast.literal_eval(top_level_assignments()["doc_events"])
        for doctype, handlers in events.items():
            if not isinstance(handlers, dict):
                continue
            for event in handlers:
                with self.subTest(f"{doctype}.{event}"):
                    self.assertIn(
                        event,
                        DISPATCHED_DOC_EVENTS,
                        f"{doctype!r} registers a handler on {event!r}, which Frappe does not "
                        f"dispatch server-side — the handler would never fire.",
                    )

    def test_doc_event_handlers_are_app_dotted_paths(self):
        """A typo'd module path fails silently at runtime, the same way."""
        events = ast.literal_eval(top_level_assignments()["doc_events"])
        for doctype, handlers in events.items():
            for event, target in handlers.items():
                for name in target if isinstance(target, list) else [target]:
                    with self.subTest(f"{doctype}.{event}"):
                        self.assertTrue(
                            name.startswith("erpnext_enhancements."),
                            f"{doctype}.{event} -> {name}",
                        )
                        self.assertGreaterEqual(name.count("."), 2, name)

    def test_the_previously_lost_handlers_are_registered(self):
        """Regression guard, named. These six were silently dead in production."""
        events = ast.literal_eval(top_level_assignments()["doc_events"])

        def flat(doctype, event):
            target = events.get(doctype, {}).get(event, [])
            return target if isinstance(target, list) else [target]

        self.assertIn(
            "erpnext_enhancements.script_migrations.task.calculate_project_elapsed_time",
            flat("Task", "before_save"),
        )
        # The shared-calendar sync (Task after_insert) was removed in v1.346.0: it
        # broadcast every task to one calendar with no per-person filtering. Assert
        # the absence so a stale merge cannot quietly bring the broadcast back.
        self.assertNotIn(
            "erpnext_enhancements.script_migrations.task.sync_task_to_google_calendar",
            flat("Task", "after_insert"),
        )
        # The recurring-task clone was removed in v1.799.1 (UI field audit: custom_is_recurring
        # was 0 on every task, so it never fired; its fields are hidden). Assert the absence so a
        # stale merge cannot bring a hook back for a feature nobody can switch on.
        self.assertNotIn("erpnext_enhancements.tasks.generate_next_task", flat("Task", "on_update"))
        self.assertIn(
            "erpnext_enhancements.script_migrations.task.sync_project_dates_from_tasks",
            flat("Task", "on_update"),
        )
        self.assertIn(
            "erpnext_enhancements.script_migrations.task.sync_project_dates_from_tasks",
            flat("Task", "on_trash"),
        )
        self.assertIn(
            "erpnext_enhancements.api.maintenance_scheduling.update_next_visit_dates",
            flat("Sapphire Maintenance Record", "on_submit"),
        )
        # ...and the training hooks that displaced them are still registered too.
        self.assertIn(
            "erpnext_enhancements.training.compliance.warn_uncertified_assignee",
            flat("Task", "validate"),
        )
        self.assertIn(
            "erpnext_enhancements.training.compliance.warn_uncertified_technician",
            flat("Sapphire Maintenance Record", "validate"),
        )


class TestDoctypeJsDoesNotDoubleLoad(unittest.TestCase):
    """A `doctype_js` entry pointing at one of this app's OWN doctype-folder scripts loads it twice.

    `FormMeta.add_code` (frappe/desk/form/meta.py, v16) always reads
    `<module>/doctype/<name>/<name>.js` for a DocType this app owns, then appends every
    `doctype_js` entry to the SAME `__js` string with no dedupe, and the client evaluates the
    whole thing as one `new Function(...)` body. Duplicate `function` declarations survive that;
    a duplicate top-level `const` / `let` / `class` is a SyntaxError, and the form then loads
    with no custom buttons at all -- which is how the Plaid settings form shipped, twice.
    The hook is for scripts under `public/` and for scripts bound to erpnext's / frappe's
    DocTypes (those folders hold no DocType JSON of ours, so Frappe does not auto-load them).
    """

    def test_no_entry_points_at_an_app_owned_doctypes_own_script(self):
        doctype_js = ast.literal_eval(top_level_assignments()["doctype_js"])
        offenders = []
        for doctype, files in doctype_js.items():
            for rel in files if isinstance(files, list) else [files]:
                parts = rel.strip("/").split("/")
                if len(parts) != 4 or parts[1] != "doctype" or parts[3] != f"{parts[2]}.js":
                    continue
                if (APP_ROOT / parts[0] / "doctype" / parts[2] / f"{parts[2]}.json").exists():
                    offenders.append(f"{doctype}: {rel}")
        self.assertEqual(
            offenders,
            [],
            "doctype_js lists a script Frappe already auto-loads for an app-owned DocType; it "
            "would be evaluated twice in one Function body and any top-level const/let/class "
            "declaration in it becomes a SyntaxError that disables the whole form:\n  "
            + "\n  ".join(offenders),
        )


class TestLogRetention(unittest.TestCase):
    """`default_log_clearing_doctypes` is one line whose absence is invisible.

    `tabNotification Log` grew to 9,717 rows over thirteen months because nothing declared
    it — not this app, not Frappe, not ERPNext. There is no error for an unregistered log
    table; there is only a table that never stops growing, discovered when somebody looks.
    """

    def test_notification_log_is_registered_for_retention(self):
        retention = ast.literal_eval(top_level_assignments()["default_log_clearing_doctypes"])
        self.assertIn(
            "Notification Log",
            retention,
            "tabNotification Log is registered for retention in neither frappe's hooks nor "
            "ERPNext's (both checked), so removing it here means it grows forever again. It "
            "was at 9,717 rows / 13 months when this was added.",
        )

    def test_the_retention_value_is_the_one_that_was_argued(self):
        """Pinned, because the number can only be chosen once.

        `LogSettings.add_default_logtypes` APPENDS rows that are absent and never updates one
        that exists, so editing this value later changes nothing on a site that has already
        run a daily maintenance pass — the only remedy is editing `Logs To Clear` by hand.
        Error Log is the live proof: its hook value is 14 and its row on production says 90.

        90 matches all fifteen rows already on the site. Changing it here is therefore a
        decision about NEW sites only, and this test is where you notice that.
        """
        retention = ast.literal_eval(top_level_assignments()["default_log_clearing_doctypes"])
        self.assertEqual(retention["Notification Log"], 90)

    def test_every_retained_doctype_is_one_we_verified_supports_clearing(self):
        """`remove_unsupported_doctypes()` runs FIRST in `run_log_clean_up` and DELETES the
        `Logs To Clear` row of any doctype whose controller has no `clear_old_logs(days)`.

        So registering a doctype that does not implement it is worse than not registering it:
        the row is created, silently removed on the next daily run, and retention never
        happens — with the hook sitting in the file looking like it works. This list is what
        has actually been checked against the deployed build, and adding a name to the hook
        without adding it here is the reminder to go and check.
        """
        verified = {
            # frappe/desk/doctype/notification_log/notification_log.py — confirmed on the
            # deployed v16 build 2026-08-11: `clear_old_logs(days)` exists.
            "Notification Log",
        }
        retention = ast.literal_eval(top_level_assignments()["default_log_clearing_doctypes"])
        self.assertEqual(
            set(retention) - verified,
            set(),
            "a doctype was registered for retention without confirming its controller "
            "implements clear_old_logs(days); Frappe will delete its Logs To Clear row on the "
            "next daily run and retention will silently never happen",
        )


class TestLoginAndLogoutHooks(unittest.TestCase):
    """`on_login` / `on_logout` run inside frappe's `LoginManager` (v16 `frappe/auth.py`:
    `run_trigger` calls each one with `login_manager=self`), on every sign-in and sign-out of every
    user. A handler that raises fails the login or the logout itself, for everybody.

    The two here (Plan a Trip PR 4, v1.549.0) delete the /itinerary offline marker, the cookie
    that decides whose itinerary a phone may show with no signal. Without `on_logout` a signed-out
    phone keeps showing the last person's trip offline; without `on_login` so does one whose
    session merely expired, to whoever signs in next. The Time Kiosk's pair (v1.753.2) does the
    same for the kiosk's kept page, answers and queued points.
    """

    # The Time Kiosk's marker (v1.753.2, workforce/kiosk_offline.py) is the same pattern, so the
    # same two rules bind its hooks.
    TARGETS = (
        ("on_logout", "erpnext_enhancements.travel_management.itinerary_offline.forget_on_logout"),
        ("on_login", "erpnext_enhancements.travel_management.itinerary_offline.forget_on_login"),
        ("on_logout", "erpnext_enhancements.workforce.kiosk_offline.forget_on_logout"),
        ("on_login", "erpnext_enhancements.workforce.kiosk_offline.forget_on_login"),
    )

    def _function(self, dotted):
        module, name = dotted.rsplit(".", 1)
        path = REPO_ROOT.joinpath(*module.split(".")).with_suffix(".py")
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.FunctionDef) and node.name == name:
                return node
        self.fail(f"{dotted} is not a function in {path}")

    def test_the_offline_marker_is_deleted_on_login_and_logout(self):
        hooks = top_level_assignments()
        for hook, target in self.TARGETS:
            with self.subTest(hook=hook, target=target):
                self.assertIn(hook, hooks, f"hooks.py has no {hook}")
                value = ast.literal_eval(hooks[hook])
                self.assertIn(target, value if isinstance(value, list) else [value])

    def test_each_takes_login_manager_and_cannot_raise(self):
        """`frappe.call` passes only the keywords a function names, so `login_manager` must be one
        of them for on_login to see who is signing in; and the whole body sits in a try whose
        handler catches Exception."""
        for hook, target in self.TARGETS:
            with self.subTest(hook=hook, target=target):
                fn = self._function(target)
                self.assertIn("login_manager", [a.arg for a in fn.args.args])
                body = [
                    n
                    for n in fn.body
                    if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))
                ]
                self.assertEqual(len(body), 1, f"{target}: everything inside one try")
                self.assertIsInstance(body[0], ast.Try)
                caught = [getattr(h.type, "id", None) for h in body[0].handlers]
                self.assertIn("Exception", caught)


class TestTheKnowledgeMirrorIsPullOnly(unittest.TestCase):
    """WI-080 PR 8 (v1.561.0): the company's private knowledge repo PULLS
    `api/knowledge_base_mirror.snapshot` on its own schedule. ERPNext holds no GitHub credential and
    queues nothing for it, so an ERPNext compromise cannot rewrite that repo, and the deploy's
    FLUSHDB has no job to kill.

    The endpoint is reached only by its own dotted path, so no hook may name it: an
    `override_whitelisted_methods` entry would swap in a function without its role check (or put
    its answer behind another name), a `scheduler_events` entry would be a push, and a `doc_events`
    one would render the knowledge base on every save.

    The one hook that does name the mirror is its account's confinement (PR 8 review, finding
    PR8-1): `knowledge_base.mirror_guard.confine_mirror_account`, which refuses that account every
    request but the snapshot. It must be an `auth_hooks` entry. frappe v16 runs `before_request`
    inside `init_request` and reads the API key only afterwards, in `validate_auth`, whose last step
    runs `auth_hooks` (`app.py:139-141`, `:244-245`; `auth.py:640`, v16.35.0): in `before_request`
    it would see every keyed request as Guest and confine nothing, while this test and every other
    one still passed.
    """

    GUARD = "erpnext_enhancements.knowledge_base.mirror_guard.confine_mirror_account"
    #: Claude Chat's hook (v1.895.0), the only other auth_hooks entry: it signs a verified Google Chat
    #: event in as a no-roles gateway account and never confines or touches the mirror's account.
    CHAT_HOOK = "erpnext_enhancements.claude_chat.auth.accept_google_chat_event"

    def _names_the_mirror(self, text):
        return any(
            part in text for part in ("knowledge_base_mirror", "kb_mirror", "knowledge_base.mirror")
        )

    def test_the_only_hook_naming_the_mirror_is_its_confinement(self):
        strings = [
            node.value
            for node in ast.walk(hooks_tree())
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]
        self.assertEqual(
            [s for s in strings if self._names_the_mirror(s)],
            [self.GUARD],
            "hooks.py names the knowledge mirror; it must stay a pulled endpoint, and the only hook "
            "naming it is the auth_hook that confines its account",
        )

    def test_the_confinement_is_an_auth_hook_and_not_a_before_request(self):
        hooks = top_level_assignments()
        self.assertIn("auth_hooks", hooks, "hooks.py has no auth_hooks")
        self.assertEqual(ast.literal_eval(hooks["auth_hooks"]), [self.GUARD, self.CHAT_HOOK])
        before = ast.literal_eval(hooks["before_request"])
        self.assertNotIn(self.GUARD, before if isinstance(before, list) else [before])
        for name, value in hooks.items():
            if name != "auth_hooks":
                with self.subTest(hook=name):
                    self.assertNotIn(self.GUARD, ast.dump(value))

    def test_the_confinement_is_a_function_frappe_can_call_with_no_arguments(self):
        """v16's `validate_auth_via_hooks` calls each one as `frappe.get_attr(path)()`."""
        for hook in (self.GUARD, self.CHAT_HOOK):
            with self.subTest(hook=hook):
                module, name = hook.rsplit(".", 1)
                path = REPO_ROOT.joinpath(*module.split(".")).with_suffix(".py")
                fn = next(
                    node
                    for node in ast.parse(path.read_text(encoding="utf-8")).body
                    if isinstance(node, ast.FunctionDef) and node.name == name
                )
                args = fn.args
                self.assertEqual(
                    (args.posonlyargs, args.args, args.kwonlyargs, args.vararg, args.kwarg),
                    ([], [], [], None, None),
                )
                self.assertEqual(fn.decorator_list, [], "a hook, never an endpoint")

    def test_the_check_reads_the_hooks_it_means(self):
        """Not vacuous: the three hooks it is about exist and hold dotted paths of this app, and the
        match finds the endpoint's own dotted path."""
        hooks = top_level_assignments()
        for name in ("override_whitelisted_methods", "scheduler_events", "doc_events"):
            with self.subTest(hook=name):
                self.assertIn(name, hooks)
                rendered = ast.dump(hooks[name])
                self.assertIn("erpnext_enhancements.", rendered)
        self.assertTrue(
            self._names_the_mirror("erpnext_enhancements.api.knowledge_base_mirror.snapshot")
        )
        self.assertFalse(
            self._names_the_mirror(
                "erpnext_enhancements.crm_enhancements.fountain_move.photos.sweep_unmirrored_photos"
            )
        )

    def test_the_endpoint_module_exists_where_the_mirror_calls_it(self):
        path = APP_ROOT / "api" / "knowledge_base_mirror.py"
        self.assertTrue(path.is_file())
        body = ast.parse(path.read_text(encoding="utf-8")).body
        names = [n.name for n in body if isinstance(n, ast.FunctionDef)]
        self.assertIn("snapshot", names)


class TestAIPendingActionExpirySweep(unittest.TestCase):
    """The AI Pending Action expiry sweep runs every 15 minutes, once (v1.894.2).

    Approval refuses an expired card on its own, so the sweep's cadence only decides how long a
    dead card lingers in the approver's list. With prod's 3-hour TTL (the setting's default is 1
    hour), hourly was up to a third of a card's life on top.
    Registering it under both "hourly" and the cron key would run it five times an hour for no
    gain; leaving it under neither would leave every expired card Pending in the list forever.
    """

    SWEEP = "erpnext_enhancements.ai_governance.tasks.expire_stale_pending_actions"

    def _events(self):
        return ast.literal_eval(top_level_assignments()["scheduler_events"])

    def test_the_sweep_runs_every_fifteen_minutes(self):
        self.assertIn(self.SWEEP, self._events()["cron"].get("*/15 * * * *", []))

    def test_the_sweep_is_registered_exactly_once(self):
        places = []
        for frequency, jobs in self._events().items():
            if isinstance(jobs, dict):
                places += [f"cron {key}" for key, methods in jobs.items() if self.SWEEP in methods]
            elif self.SWEEP in jobs:
                places.append(frequency)
        self.assertEqual(places, ["cron */15 * * * *"])

    def test_the_sweep_is_where_the_hook_points(self):
        tree = ast.parse((APP_ROOT / "ai_governance" / "tasks.py").read_text(encoding="utf-8"))
        names = [n.name for n in tree.body if isinstance(n, ast.FunctionDef)]
        self.assertIn("expire_stale_pending_actions", names)


if __name__ == "__main__":
    unittest.main()
