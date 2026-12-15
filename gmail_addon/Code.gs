/**
 * ERPNext email capture: a Gmail add-on that logs the open thread to ERPNext with one click.
 *
 * The design and the setup steps are in docs/customer-email-capture.md in the erpnext_enhancements
 * repository. In short:
 *
 * - Nothing is logged until the person presses Log, or, on a thread they chose to keep logged (see
 *   Keep logging below), opens it. Opening a thread sends its headers (addresses, subjects, dates,
 *   Message-IDs, attachment names and sizes) to ERPNext to ask where it would land; ERPNext stores
 *   nothing for that question. Log sends the message bodies, then each attachment in its own request.
 * - Who is clicking is proved by the person's Google ID token (ScriptApp.getIdentityToken), which
 *   ERPNext checks against Google's certificates and the client IDs in Email Capture Settings.
 *   The token travels in the JSON body: ERPNext refuses an Authorization header it does not know.
 *   There is no API key, password or other secret in this project, and none may be added.
 * - Email Templates (v1.924.0): "Reply with a template" on an open thread, and "Insert a template"
 *   in the compose window, put an ERPNext Email Template into a Gmail draft, rendered by ERPNext as
 *   the person against a record of the thread's Account. Nothing is sent or stored: the person edits
 *   the draft and sends it from Gmail. The compose window shares only the draft's recipients
 *   (draftAccess METADATA), and the add-on writes into a draft only when the person presses a button.
 * - Personal templates (v1.926.0) sign with the person's own name, title and phone. A reply draft
 *   made here carries no Gmail signature, so it signs in full; Insert asks, because the draft may
 *   already hold the person's signature, and remembers the answer in their user properties.
 * - The record picker (v1.927.0): once the Account is known (matched, picked from several, or found
 *   by "Search Accounts by name"), "Find another record" lists that Account's Opportunities,
 *   Projects, Service jobs or Events, open ones first, closed ones on a tick, with a search box.
 *   Gmail cards have no search-as-you-type, so a search is a button (or a change of the type) that
 *   redraws the card. ERPNext lists only records the person can read, and Log refuses one that is
 *   not the Account's.
 * - Keep logging (v1.928.0): "Keep logging new emails on this thread" (a tick next to Log, or a button
 *   once something is logged) makes ERPNext remember the thread for this person. Each time they open
 *   it, or press Refresh, its new emails are logged before the card draws, through the same Log, to
 *   where their newest capture on the thread went. ERPNext decides that place; the add-on sends no
 *   Account or record for it. It asks first, with headers only, and sends bodies only for the emails
 *   ERPNext marks new; a thread ERPNext now skips (a blocked address joined it) sends nothing and
 *   ends the watch. An email taken out of ERPNext earlier is never logged again this way, only by
 *   Log. Stop is on the thread card and on the home card, and Undo, turning capture off, or a
 *   refusal (a record the person can no longer open) ends it too. Nothing runs while Gmail is
 *   closed: an add-on has no "new email" trigger.
 * - The hourly check (v1.929.0), off until ERPNext's "Check Kept-Logged Threads Every Hour" is ticked:
 *   while it is, the add-on keeps one hourly trigger per person (onWatchTick). Google's gmail.readonly
 *   scope would let it read the whole mailbox, so the add-on holds the line itself: the person's own
 *   list of threads the check may read, in their UserProperties. Only their own Keep logging click
 *   (or "Check it every hour too" on a thread kept logged before) puts the open thread on it; Stop,
 *   Undo and the person turning capture off take it off, before ERPNext is even asked. Each run sends
 *   that list to ERPNext, which can only narrow it, and reads only IDs that are on it and look like
 *   Gmail thread IDs, through the Gmail API (Users.Threads.get, and Users.Messages.Attachments.get
 *   for files and large bodies). New emails are logged as opening the thread would; drafts, Trash and
 *   Spam are left out, and so is a thread whose record is closed (nothing is sent; the watch stays,
 *   so opening the thread still catches up, and a record that reopens is checked again). A thread
 *   whose destination is out of the person's reach leaves the list. The trigger deletes itself when
 *   ERPNext says there is nothing it may do, when the list is empty, and after TICK_MAX_FAILURES
 *   failed runs in a row, a run in which every thread failed included; a thread that fails that many
 *   runs in a row leaves the list (in a run where all failed, only for ERPNext's refusal of that
 *   thread itself). Opening a kept-logged thread on the list makes the trigger again; the home card
 *   never does. Without the script.scriptapp scope no trigger is made and nothing changes.
 * - Any site but prod is named in every card's header, so a tester left in TEST_SITE_USERS sees it.
 * - The ERPNext site is https://erp.sapphirefountains.com unless the script property ERP_URL
 *   names another (the TEST site, for a test deployment). Both are in appsscript.json's
 *   urlFetchWhitelist; any other address is refused by Apps Script itself.
 */

var DEFAULT_ERP_URL = "https://erp.sapphirefountains.com";
var ENDPOINT = "/api/method/erpnext_enhancements.api.email_capture.addon";
/** Characters of message body one Log request may carry, across the whole thread. */
var BODY_BUDGET = 12 * 1024 * 1024;
/** Most characters of one message's body (ERPNext keeps the same). */
var BODY_LIMIT = 300000;
/** Raw bytes of attachments sent in one batch of parallel requests. */
var UPLOAD_BATCH_BYTES = 12 * 1024 * 1024;
/** A click has about 30 seconds; no new upload batch starts after this many. */
var UPLOAD_SECONDS = 15;

var HOW = {
  explicit: "from the record named in the subject",
  thread: "where this thread was logged before",
  only_open: "the Account's only open Opportunity or Project",
  contact: "the open Opportunity with this Contact",
  none: "pick one, or log to the Account only",
};

var SKIP = {
  blocked: "Not logged: someone on this thread is at a blocked domain (payroll, retirement or workers' compensation).",
  internal_only: "Not logged: everyone on this thread works here.",
  automated: "Not logged: this is automated mail.",
};

var UPLOAD_REASON = {
  too_large: "over the per-file limit",
  message_cap: "over the per-message limit",
};

/** The record picker's types, in the order shown. ERPNext checks the value. */
var KINDS = [
  ["all", "Any type"],
  ["opportunity", "Opportunity"],
  ["project", "Project"],
  ["service", "Service job"],
  ["event", "Event"],
];
var KIND_PLURAL = { all: "records", opportunity: "Opportunities", project: "Projects", service: "Service jobs", event: "Events" };

/** Seconds of attachment uploads in a catch-up: the card still has to draw inside Gmail's time limit. */
var CATCH_UP_UPLOAD_SECONDS = 8;

/** The TEST site, for the people named in the script property TEST_SITE_USERS (v1.929.0). */
var TEST_ERP_URL = "https://beta.erp.sapphirefountains.com";

/** Seconds one hourly run may spend before it stops; Apps Script ends any run at six minutes. */
var WATCH_TICK_SECONDS = 240;

/**
 * ERPNext answers after which the hourly trigger deletes itself: it could not do anything anyway.
 * invalid_token is not one: it can pass (Google's certificates failed to load, or a deploy emptied
 * ERPNext's cache of them), so it counts as a failed run instead.
 */
var TICK_FATAL = ["disabled", "not_configured", "unknown_client", "wrong_domain", "unverified", "no_account", "opt_in", "turned_off", "hourly_off"];

/**
 * Hourly runs in a row that may fail before the trigger deletes itself: a throw, an answer that is
 * not ERPNext's, invalid_token, or a run in which every thread it tried failed (the Gmail API off in
 * the Cloud project fails each Threads.get). So an outage or a site that answers 403 cannot keep it
 * firing forever. A run Google itself refuses (a revoked grant, say) never reaches onWatchTick, so
 * it cannot count that one; section 8 of the doc lists it as unchecked. Opening a kept-logged thread
 * with the panel makes the trigger again. One thread that fails this many runs in a row, while
 * others work, leaves the person's hourly list instead (THREAD_FAILURES_KEY), so it does not write
 * an Error Log every hour; it is still kept logged when opened.
 */
var TICK_MAX_FAILURES = 3;
var TICK_FAILURES_KEY = "hourly_failures";
var THREAD_FAILURES_KEY = "hourly_thread_failures";

/**
 * The person's own list of Gmail threads the hourly check may read (v1.929.0), in their
 * UserProperties. Only their own clicks add to it; ERPNext can only narrow it.
 */
var HOURLY_KEY = "hourly_threads";
var HOURLY_THREAD_ID = /^[0-9a-f]{16}$/;
/** As many as ERPNext lets one person keep logged (MAX_WATCHES). */
var MAX_HOURLY_THREADS = 50;

var KEEP_ON = "Keep logging is on: each time you open this thread, its new emails are logged to the same place.";

var TURNED_OFF = "A System Manager turned email capture off for you. Ask them to turn it back on.";

// --- triggers ------------------------------------------------------------------------------

function onHomepage(e) {
  return homeCard_("");
}

function onGmailMessageOpen(e) {
  return [threadCard_(e, "", "", null, true)];
}

/** The compose window's "Insert a template": templates for the draft's recipients. */
function onComposeTemplates(e) {
  var recipients = draftRecipients_(e);
  var r = call_("templates", { recipients: recipients });
  if (!r.ok) return [errorCard_(r)];
  return [templateCard_(r, "compose", JSON.stringify(recipients))];
}

// --- actions -------------------------------------------------------------------------------

function onRefresh(e) {
  return update_(threadCard_(e, param_(e, "account"), "", null, true));
}

/**
 * "Find", or a change of the record type or the closed tick: redraw the card with that Account's
 * records of that type. The record picked so far stays picked when it is still listed.
 */
function onFindRecords(e) {
  var browse = {
    kind: input_(e, "record_kind") || "all",
    query: input_(e, "record_query"),
    closed: input_(e, "record_closed") === "1",
    keep: input_(e, "target"),
  };
  return update_(threadCard_(e, param_(e, "account"), "", browse));
}

function onHomeRefresh(e) {
  return update_(homeCard_(""));
}

function onOptIn(e) {
  var on = param_(e, "enabled") === "1";
  if (!on) {
    // The hourly list is the person's own: it empties on their click, whatever ERPNext answers.
    // ERPNext ends every kept-logged thread of the person.
    forgetAllHourly_();
    removeWatchTrigger_();
  }
  var r = call_("set_opt_in", { enabled: on ? 1 : 0 });
  if (!r.ok) return update_(errorCard_(r));
  var note = on ? "Email capture is on for you." : "Email capture is off for you.";
  if (param_(e, "home") === "1") return update_(homeCard_(note), note);
  return update_(threadCard_(e, "", note), note);
}

function onPickAccount(e) {
  var account = param_(e, "account") || input_(e, "account");
  return update_(threadCard_(e, account, ""));
}

function onSearch(e) {
  var query = input_(e, "query");
  var r = call_("search_accounts", { query: query });
  if (!r.ok) return update_(errorCard_(r));
  var section = CardService.newCardSection().setHeader("Accounts matching \"" + esc_(query) + "\"");
  if (!r.items.length) section.addWidget(text_("No Account you can open has that in its name."));
  r.items.forEach(function (item) {
    section.addWidget(
      CardService.newDecoratedText()
        .setText(esc_(item.title))
        .setBottomLabel(esc_(item.name))
        .setWrapText(true)
        .setButton(button_("Use", "onPickAccount", { account: item.name }))
    );
  });
  section.addWidget(button_("Back", "onRefresh", {}));
  return update_(CardService.newCardBuilder().setHeader(header_("Pick an Account")).addSection(section).build());
}

function onLog(e) {
  var account = param_(e, "account");
  var thread = readThread_(e, true);
  var r = call_("log", {
    thread_id: thread.id,
    messages: thread.messages,
    account: account,
    target: target_(input_(e, "target")),
  });
  if (!r.ok) return update_(errorCard_(r));
  var landed = r.results.filter(function (x) { return x.state === "landed"; });
  var failed = r.results.filter(function (x) { return x.state === "error"; });
  var up = uploadPlanned_(thread, landed);
  var note = "Logged " + plural_(landed.length, "email") + " to " + r.landed_on.name + ".";
  if (failed.length) note += " " + plural_(failed.length, "email") + " could not be logged; try again.";
  note += uploadSentence_(up);
  if (input_(e, "keep_logging") === "1") {
    var w = call_("watch", { thread_id: thread.id, subject: thread.subject });
    if (w.ok) allowHourly_(thread.id);
    note += " " + (w.ok ? KEEP_ON : w.message || "Keep logging did not start.");
  }
  return update_(threadCard_(e, account, note), note);
}

/** "Keep logging new emails": ERPNext remembers the thread, for this person only. */
function onWatch(e) {
  var thread = readThread_(e, false);
  var r = call_("watch", { thread_id: thread.id, subject: thread.subject });
  if (r.ok) allowHourly_(thread.id);
  var note = r.ok ? KEEP_ON : r.message || "Keep logging did not start.";
  return update_(threadCard_(e, param_(e, "account"), note), note);
}

/**
 * "Check it every hour too", on a thread kept logged before the hourly check existed (v1.929.0): the
 * person's own click puts the open thread on their list. ERPNext's word is never enough for that.
 */
function onHourly(e) {
  var thread = readThread_(e, false);
  var note;
  if (!allowHourly_(thread.id)) note = "This thread cannot be checked hourly.";
  else if (ensureWatchTrigger_()) note = "This thread is now also checked about once an hour while Gmail is closed, unless its record is closed.";
  else note = "The hourly check needs the add-on's newer permissions. Tell the ERPNext admin.";
  return update_(threadCard_(e, param_(e, "account"), note), note);
}

/** Stop keeping a thread logged: from its own card, or by its row on the home card. */
function onUnwatch(e) {
  var home = param_(e, "home") === "1";
  var threadId = home ? param_(e, "thread") : readThread_(e, false).id;
  // Off the hourly list first, whatever ERPNext answers: the list is the person's, not ERPNext's.
  forgetHourly_(threadId);
  var r = call_("unwatch", home ? { name: param_(e, "watch") } : { thread_id: threadId });
  if (!r.ok) return update_(errorCard_(r));
  var note = r.stopped ? "Stopped. New emails on that thread are no longer logged for you." : "It was already stopped.";
  if (r.remaining_watches === 0) stopHourly_();
  return update_(home ? homeCard_(note) : threadCard_(e, param_(e, "account"), note), note);
}

function onUploadRest(e) {
  var account = param_(e, "account");
  var thread = readThread_(e, false);
  var r = lookup_(thread, account);
  if (!r.ok) return update_(errorCard_(r));
  var mine = (r.messages || []).filter(function (s) { return s.mine && s.uploads && s.uploads.length; });
  var up = uploadPlanned_(thread, mine);
  var note = uploadSentence_(up).trim() || "Nothing left to upload.";
  return update_(threadCard_(e, account, note), note);
}

function onUndoThread(e) {
  var thread = readThread_(e, false);
  var ids = thread.messages.map(function (m) { return m.message_id; }).filter(Boolean);
  // Undo ends keep logging on the thread, so it leaves the hourly list first, whatever ERPNext answers.
  forgetHourly_(thread.id);
  var r = call_("undo", { message_ids: ids });
  if (!r.ok) return update_(errorCard_(r));
  var note = "Removed " + plural_(r.removed, "email") + " from ERPNext. Gmail still has them.";
  if (r.stopped_watching) note += " Keep logging is off for this thread.";
  if (r.remaining_watches === 0) stopHourly_();
  return update_(threadCard_(e, param_(e, "account"), note), note);
}

function onUndoOne(e) {
  var r = call_("undo", { message_ids: [param_(e, "message_id")] });
  if (!r.ok) return update_(errorCard_(r));
  var note = r.removed ? "Removed from ERPNext. Gmail still has it." : "It was already gone.";
  // Its thread leaves the hourly list on the next run, which ERPNext tells it is not watched any more.
  if (r.stopped_watching) note += " Keep logging is off for its thread.";
  if (r.remaining_watches === 0) stopHourly_();
  return update_(homeCard_(note), note);
}

function onMove(e) {
  var thread = readThread_(e, false);
  var ids = thread.messages.map(function (m) { return m.message_id; }).filter(Boolean);
  var r = call_("move", { message_ids: ids, target: target_(input_(e, "target")) });
  if (!r.ok) return update_(errorCard_(r));
  var note = "Moved " + plural_(r.moved, "email") + ".";
  return update_(threadCard_(e, param_(e, "account"), note), note);
}

function onTemplatesForThread(e) {
  var thread = readThread_(e, false);
  var r = call_("templates", { messages: thread.messages, account: param_(e, "account") || null });
  if (!r.ok) return update_(errorCard_(r));
  return push_(templateCard_(r, "reply", ""));
}

function onTemplatesPickAccount(e) {
  var account = input_(e, "template_account");
  var mode = param_(e, "mode");
  var payload = { account: account || null };
  if (mode === "compose") payload.recipients = JSON.parse(param_(e, "recipients") || "[]");
  else payload.messages = readThread_(e, false).messages;
  var r = call_("templates", payload);
  if (!r.ok) return update_(errorCard_(r));
  return update_(templateCard_(r, mode, param_(e, "recipients")));
}

/** "Draft reply": ERPNext renders the template, and Gmail opens a reply draft holding it. */
function onDraftReply(e) {
  return draftReply_(e, false);
}

function onDraftReplyAll(e) {
  return draftReply_(e, true);
}

/**
 * "Insert": the rendered template goes in at the cursor of the open draft, with its subject if asked.
 * The draft may already hold the person's Gmail signature, so a personal template signs with their
 * title and phone only when the tick says so. The choice is remembered for next time, but only from
 * an insert of a template that signs (r.signs): a team template ignores the tick, so inserting one
 * must not overwrite what the person chose for their personal ones.
 */
function onInsertTemplate(e) {
  var signOff = input_(e, "full_sign_off") === "1" ? "full" : "name";
  var r = call_("render_template", { choice: input_(e, "template_choice"), sign_off: signOff });
  if (!r.ok) return notify_(r.message || "Something went wrong.");
  if (r.signs) rememberSignOff_(signOff);
  var builder = CardService.newUpdateDraftActionResponseBuilder().setUpdateDraftBodyAction(
    CardService.newUpdateDraftBodyAction()
      .addUpdateContent(r.html, CardService.ContentType.MUTABLE_HTML)
      .setUpdateType(CardService.UpdateDraftBodyType.IN_PLACE_INSERT)
  );
  if (input_(e, "use_subject") === "1" && r.subject) {
    builder.setUpdateDraftSubjectAction(CardService.newUpdateDraftSubjectAction().addUpdateSubject(r.subject));
  }
  return builder.build();
}

function draftReply_(e, all) {
  // A draft made here carries no Gmail signature, so a personal template signs in full.
  var r = call_("render_template", { choice: input_(e, "template_choice"), sign_off: "full" });
  // A compose action must answer with a draft; an error is shown to the person by Gmail.
  if (!r.ok) throw new Error(r.message || "ERPNext could not render that template.");
  GmailApp.setCurrentMessageAccessToken(e.gmail.accessToken);
  var message = replyTarget_(GmailApp.getMessageById(e.gmail.messageId));
  var options = { htmlBody: r.html };
  var draft = all ? message.createDraftReplyAll(r.text, options) : message.createDraftReply(r.text, options);
  return CardService.newComposeActionResponseBuilder().setGmailDraft(draft).build();
}

/**
 * The message a reply answers: the newest one on the thread that the person did not send, so a reply
 * opened on their own last email still goes to the customer. The open message when every one is theirs.
 */
function replyTarget_(open) {
  var me = String(Session.getEffectiveUser().getEmail() || "").toLowerCase();
  var messages = open.getThread().getMessages().filter(function (m) { return !m.isDraft() && !m.isInTrash(); });
  for (var i = messages.length - 1; i >= 0; i--) {
    if (me && String(messages[i].getFrom() || "").toLowerCase().indexOf(me) < 0) return messages[i];
  }
  return open;
}

/**
 * How the person last chose to sign a personal template on Insert, kept in their own user
 * properties. "full" until they untick it; a storage failure never blocks an insert.
 */
function rememberedSignOff_() {
  try {
    return PropertiesService.getUserProperties().getProperty("sign_off") === "name" ? "name" : "full";
  } catch (err) {
    return "full";
  }
}

function rememberSignOff_(value) {
  try {
    PropertiesService.getUserProperties().setProperty("sign_off", value);
  } catch (err) {
    // Remembering is a convenience; the insert goes ahead either way.
  }
}

/** The draft's To and Cc, which Gmail shares with draftAccess METADATA. */
function draftRecipients_(e) {
  var g = (e && e.gmail) || {};
  return (g.toRecipients || []).concat(g.ccRecipients || []);
}

// --- cards ---------------------------------------------------------------------------------

/** ``browse`` is the record picker's state after "Find"; without it the card offers the open records. */
function threadCard_(e, account, notice, browse, catchUp) {
  var thread = readThread_(e, false);
  var r = lookup_(thread, account);
  if (catchUp && r.ok && r.watch && thread.spam) {
    // Keep logging logs without a click, so it never logs a thread in Spam: a spoofed reply Gmail
    // flagged must not land on a customer's record because the thread was opened. Log stays a click.
    var spam = "This thread is in Spam, so its new emails are not kept logged. Press Log if they are real.";
    notice = notice ? spam + " " + notice : spam;
  } else if (catchUp && r.ok && r.watch) {
    // Keep logging: the new emails go first, so the card below shows them as logged.
    var caught = catchUp_(thread, r, { hourly: false, uploadSeconds: CATCH_UP_UPLOAD_SECONDS });
    if (caught.notice) notice = notice ? caught.notice + " " + notice : caught.notice;
    if (caught.changed) {
      thread = readThread_(e, false);
      r = lookup_(thread, account);
    }
  }
  if (!r.ok) return errorCard_(r);
  if (r.watch) {
    // The hourly check reads only threads on the person's own list, and the card says which.
    r.watch.allowed = isHourly_(thread.id);
    r.watch.hourly = !!(r.hourly && r.watch.allowed && ensureWatchTrigger_());
  }
  if (!r.opted_in) return optInCard_(false, r.can_opt_in !== false);

  var card = CardService.newCardBuilder().setHeader(header_("Log to ERPNext", thread.subject));
  if (notice) card.addSection(CardService.newCardSection().addWidget(text_(esc_(notice))));

  if (r.status === "skip") {
    card.addSection(CardService.newCardSection().addWidget(text_(SKIP[r.reason] || "Not logged.")));
    card.addSection(templateSection_(""));
    return card.build();
  }

  if (r.status === "unknown" || r.status === "pick_account") {
    card.addSection(pickAccountSection_(r));
    card.addSection(logStateSection_(r, ""));
    card.addSection(templateSection_(""));
    return card.build();
  }

  // ready
  var accountSection = CardService.newCardSection().setHeader("Account");
  accountSection.addWidget(
    CardService.newDecoratedText()
      .setText(esc_(r.account.title || r.account.name))
      .setBottomLabel(
        r.contacts.length
          ? "Contacts: " + esc_(r.contacts.map(function (c) { return c.title; }).join(", "))
          : "No Contact matched; picked by hand"
      )
      .setWrapText(true)
  );
  if (r.account_choices.length > 1) {
    var switcher = CardService.newSelectionInput()
      .setType(CardService.SelectionInputType.DROPDOWN)
      .setTitle("These people belong to several Accounts")
      .setFieldName("account");
    r.account_choices.forEach(function (a) {
      switcher.addItem(a.title || a.name, a.name, a.name === r.account.name);
    });
    accountSection.addWidget(switcher).addWidget(button_("Use this Account", "onPickAccount", {}));
  }
  card.addSection(accountSection);
  card.addSection(
    accountSearchSection_(CardService.newCardSection().setHeader("Not this Account?").setCollapsible(true))
  );
  card.addSection(targetSection_(r, browse));
  card.addSection(logStateSection_(r, r.account.name));
  card.addSection(templateSection_(r.account.name));
  return card.build();
}

/**
 * Keep logging: log a kept-logged thread's new emails, where ERPNext says they go. ``r`` is the
 * card's own lookup, made from headers only. Bodies go only with the emails it marks new, never with
 * one taken out of ERPNext earlier; a thread it now skips (a blocked address joined it) sends nothing
 * and ends the watch. Returns ``{notice, changed, error, logged}``: the sentence to show ("" when
 * there is nothing to say), whether the card must be looked up again, ERPNext's error code when it
 * refused, and how many emails landed. ``opts.hourly`` marks the hourly trigger's run (v1.929.0),
 * which sends nothing at all to a closed record;
 * ``opts.uploadSeconds`` is the attachments' budget, shorter than Log's, and none when it is 0: what
 * is left is offered by the card's Upload button, as after Log. A watch that ends leaves the hourly
 * list too.
 */
function catchUp_(thread, r, opts) {
  if (r.status === "skip") {
    forgetHourly_(thread.id);
    var stop = call_("unwatch", { thread_id: thread.id });
    if (!stop.ok) return { notice: stop.message || "", changed: false, error: stop.error, logged: 0 };
    return { notice: "Stopped keeping this thread logged. " + (SKIP[r.reason] || "It is not logged any more."), changed: true, error: "", logged: 0 };
  }
  // Where it goes is out of reach (the card says so): the person can no longer open the Account or
  // the record, or the record now belongs to another Account. ERPNext would refuse the log, so send
  // nothing, not even a body, until the person decides.
  if (!r.watch.account || r.watch.reachable === false) return { notice: "", changed: false, error: "", logged: 0 };
  var fresh = freshIds_(r);
  if (!Object.keys(fresh).length) return { notice: "", changed: false, error: "", logged: 0 };
  // Nobody is looking during an hourly run, so it never logs to a closed record (the operations
  // manager, 2026-12-15): no body is decoded or sent, nothing is marked logged, and the watch stays. On
  // open the card says the record is closed and the person decides; a record that reopens is checked
  // again. Not a failure: ERPNext refuses such a log with an ok too.
  if (opts.hourly && r.watch.target && r.watch.target.open === false) {
    var n = Object.keys(fresh).length;
    return { notice: plural_(n, "new email") + " not logged: the thread's record is closed.", changed: false, error: "", logged: 0 };
  }
  addBodies_(thread.messages, thread.gmail, fresh);
  var payload = { thread_id: thread.id, messages: thread.messages, watched: 1 };
  if (opts.hourly) payload.hourly = 1;
  var out = call_("log", payload);
  if (!out.ok) {
    return { notice: out.message || "New emails could not be logged. Press Refresh to try again.", changed: false, error: out.error, logged: 0 };
  }
  var notice = "";
  var landed = (out.results || []).filter(function (x) { return x.state === "landed"; });
  if (landed.length) {
    notice = "Kept logged: " + plural_(landed.length, "new email") + " to " + out.landed_on.name + ".";
    if (opts.uploadSeconds > 0) notice += uploadSentence_(uploadPlanned_(thread, landed, opts.uploadSeconds));
  }
  if (out.stopped) {
    forgetHourly_(thread.id);
    notice = (notice ? notice + " " : "") + (out.message || "Stopped keeping this thread logged.");
  }
  return { notice: notice, changed: true, error: "", logged: landed.length };
}

/** The Message-IDs a lookup marks new and not taken out of ERPNext earlier, as a set. */
function freshIds_(r) {
  var fresh = {};
  (r.messages || []).forEach(function (s) {
    if (s.state === "new" && !s.withdrawn) fresh[s.message_id] = true;
  });
  return fresh;
}

function pickAccountSection_(r) {
  var section = CardService.newCardSection().setHeader("Account");
  if (r.status === "pick_account") {
    var dropdown = CardService.newSelectionInput()
      .setType(CardService.SelectionInputType.DROPDOWN)
      .setTitle("These people belong to several Accounts")
      .setFieldName("account");
    r.account_choices.forEach(function (a, i) {
      dropdown.addItem(a.title || a.name, a.name, i === 0);
    });
    section.addWidget(dropdown).addWidget(button_("Use this Account", "onPickAccount", {}));
    section.addWidget(text_("<i>Or another one:</i>"));
    return accountSearchSection_(section);
  }
  section.addWidget(text_("No Account matches the people on this thread. Find it, then pick the record to log to."));
  if (r.suggestion) {
    section.addWidget(
      CardService.newDecoratedText()
        .setTopLabel("Same email domain as")
        .setText(esc_(r.suggestion.title || r.suggestion.name))
        .setWrapText(true)
        .setButton(button_("Use", "onPickAccount", { account: r.suggestion.name }))
    );
  }
  return accountSearchSection_(section);
}

/** "Search Accounts by name": the way to an Account when none matched, or the wrong one did. */
function accountSearchSection_(section) {
  section.addWidget(CardService.newTextInput().setFieldName("query").setTitle("Search Accounts by name"));
  section.addWidget(button_("Search", "onSearch", {}));
  section.addWidget(
    text_("<i>Picking an Account by hand creates no Contact. Add the person as a Contact in ERPNext if they should be one.</i>")
  );
  return section;
}

/**
 * "Log to": the record the thread lands on, and the finder for any other record of the Account.
 * Without ``browse`` the list is the Account's open records, with the proposal picked (even a closed
 * one a subject tag named). With it, the list is what ERPNext found for that type and search.
 */
function targetSection_(r, browse) {
  var account = r.account.name;
  var section = CardService.newCardSection().setHeader("Log to");
  var items = [];
  var note = "";
  var selected = r.proposed ? recordValue_(r.proposed) : "";
  if (browse) {
    var found = call_("records", { account: account, kind: browse.kind, query: browse.query, include_closed: browse.closed });
    if (found.ok) {
      items = found.items;
      note = listingNote_(found);
    } else {
      note = found.message || "ERPNext could not list the records.";
    }
    selected = pickAfterFind_(items, browse.keep);
  } else {
    items = r.targets.slice();
    if (r.proposed && !items.some(function (t) { return recordValue_(t) === selected; })) items.unshift(r.proposed);
    note = HOW[r.proposed ? r.proposed.how : "none"];
  }
  var dropdown = CardService.newSelectionInput()
    .setType(CardService.SelectionInputType.DROPDOWN)
    .setTitle("Record")
    .setFieldName("target")
    .addItem("The Account only", "", selected === "");
  items.forEach(function (t) {
    dropdown.addItem(recordLabel_(t), recordValue_(t), recordValue_(t) === selected);
  });
  section.addWidget(dropdown);
  section.addWidget(text_("<i>" + esc_(note) + "</i>"));

  section.addWidget(CardService.newDivider());
  section.addWidget(text_("<b>Find another record of this Account</b>"));
  var find = action_("onFindRecords", { account: account });
  var kind = browse ? browse.kind : "all";
  var kinds = CardService.newSelectionInput()
    .setType(CardService.SelectionInputType.DROPDOWN)
    .setTitle("Type of record")
    .setFieldName("record_kind")
    .setOnChangeAction(find);
  KINDS.forEach(function (k) {
    kinds.addItem(k[1], k[0], k[0] === kind);
  });
  section.addWidget(kinds);
  section.addWidget(
    CardService.newTextInput()
      .setFieldName("record_query")
      .setTitle("Name or number (optional)")
      .setValue(browse ? browse.query || "" : "")
  );
  section.addWidget(
    CardService.newSelectionInput()
      .setType(CardService.SelectionInputType.CHECK_BOX)
      .setFieldName("record_closed")
      .addItem("Include closed and finished ones", "1", !!(browse && browse.closed))
      .setOnChangeAction(find)
  );
  section.addWidget(button_("Find", "onFindRecords", { account: account }));
  return section;
}

/**
 * After a Find: the record picked before stays picked when it is still listed; a search that left
 * exactly one record picks it; otherwise "The Account only", until the person picks one.
 */
function pickAfterFind_(items, keep) {
  var values = items.map(recordValue_);
  if (keep && values.indexOf(keep) >= 0) return keep;
  if (values.length === 1) return values[0];
  return "";
}

/** What the finder says under the Record dropdown. */
function listingNote_(found) {
  var what = KIND_PLURAL[found.kind] || "records";
  var matching = found.query ? " match \u201c" + found.query + "\u201d" : "";
  if (!found.items.length) {
    if (found.closed_count && !found.include_closed) {
      return "No open " + what + matching + ". " + plural_(found.closed_count, "closed one") + ": tick Include closed.";
    }
    return "No " + what + " of this Account" + (matching ? " that" + matching : " you can open") + ".";
  }
  var out = found.items.length === 1
    ? "Found 1 record. It is picked in Record above."
    : "Found " + found.items.length + " records, open first. Pick one in Record above.";
  if (found.more) out += " There are more: narrow the search.";
  else if (!found.include_closed && found.closed_count) out += " " + plural_(found.closed_count, "closed one") + " not shown: tick Include closed.";
  return out;
}

function recordValue_(t) {
  return t.doctype + "::" + t.name;
}

/** "PRJ-00580: Lobby fountain (Active)", and the Opportunity a Project was reached through. */
function recordLabel_(t) {
  var label = t.name + (t.title && t.title !== t.name ? ": " + t.title : "") + " (" + (t.status || "no status") + ")";
  if (t.via) label += " via " + t.via;
  return label;
}

function logStateSection_(r, account) {
  var section = CardService.newCardSection().setHeader("This thread");
  var parts = [];
  if (r.new_count) parts.push(plural_(r.new_count, "email") + " not in ERPNext yet");
  if (r.logged_count) parts.push(plural_(r.logged_count, "email") + " already in ERPNext");
  if (r.mine_count) parts.push(r.mine_count + " logged by you");
  section.addWidget(text_(esc_(parts.join(", ") || "Nothing to log.")));
  if (r.withdrawn_count) {
    var one = r.withdrawn_count === 1;
    section.addWidget(
      text_(
        (one ? "1 of them was" : r.withdrawn_count + " of them were") +
          " taken out of ERPNext earlier. Log adds " + (one ? "it" : "them") +
          " back; keeping the thread logged never does."
      )
    );
  }
  if (r.watch) section.addWidget(text_(esc_(watchSentence_(r.watch))));
  else if (account && r.new_count) {
    section.addWidget(
      CardService.newSelectionInput()
        .setType(CardService.SelectionInputType.CHECK_BOX)
        .setFieldName("keep_logging")
        .addItem("Keep logging new emails on this thread", "1", false)
    );
  }

  var buttons = CardService.newButtonSet();
  if (account && r.new_count) buttons.addButton(button_("Log " + plural_(r.new_count, "email"), "onLog", { account: account }, true));
  var pending = (r.messages || []).reduce(function (n, s) {
    return n + (s.uploads || []).filter(function (u) { return u.accepted; }).length;
  }, 0);
  if (pending) buttons.addButton(button_("Upload " + plural_(pending, "attachment"), "onUploadRest", { account: account || "" }));
  if (r.mine_count) {
    if (account) buttons.addButton(button_("Move mine here", "onMove", { account: account }));
    buttons.addButton(button_("Undo mine", "onUndoThread", { account: account || "" }));
  }
  if (r.watch) {
    buttons.addButton(button_("Stop keeping it logged", "onUnwatch", { account: account || "" }));
    // Kept logged before the hourly check existed: only the person's own click lets it read the thread.
    if (r.hourly && !r.watch.allowed && r.watch.reachable !== false) buttons.addButton(button_("Check it every hour too", "onHourly", { account: account || "" }));
  } else if (r.mine_count && !r.new_count) {
    buttons.addButton(button_("Keep logging new emails", "onWatch", { account: account || "" }));
  }
  buttons.addButton(button_("Refresh", "onRefresh", { account: account || "" }));
  section.addWidget(buttons);
  if (r.caps) {
    section.addWidget(
      text_(
        "<i>Attachments up to " + mb_(r.caps.max_file_bytes) + " each and " + mb_(r.caps.max_message_bytes) +
          " per email are copied. Larger ones stay in Gmail.</i>"
      )
    );
  }
  return section;
}

/** Where a kept-logged thread's new emails go, in one sentence. */
function watchSentence_(w) {
  var where = w.reachable === false ? "" : w.target ? w.target.name : w.account ? w.account.title || w.account.name : "";
  if (!where) {
    return "Keep logging is on, but new emails can no longer be logged where this thread was logged: you " +
      "cannot open it, or it now belongs to another Account. Nothing is sent. Stop it, or log it again.";
  }
  var closed = w.target && w.target.open === false;
  // The hourly check skips a closed record (catchUp_), and the sentence says so.
  var when = " each time you open it.";
  if (w.hourly && closed) when = " each time you open it, but not hourly while the record is closed.";
  else if (w.hourly && w.target) when = " each time you open it, and about once an hour while Gmail is closed, unless the record is closed.";
  else if (w.hourly) when = " each time you open it, and about once an hour while Gmail is closed.";
  var sentence = "Keep logging is on: new emails on this thread are logged to " + where +
    (closed ? " (" + (w.target.status || "closed") + ")" : "") + when;
  if (closed) sentence += " That record is closed; stop keeping the thread logged if it should not follow it there.";
  return sentence;
}

function optInCard_(home, canOptIn) {
  var section = CardService.newCardSection();
  if (!canOptIn) {
    // A System Manager turned it off for this person; only they can turn it back on (ERPNext refuses too).
    section.addWidget(text_(TURNED_OFF));
    var off = CardService.newCardBuilder().setHeader(header_("ERPNext email capture")).addSection(section);
    if (!home) off.addSection(templateSection_(""));
    return off.build();
  }
  section
    .addWidget(
      text_(
        "Log customer email to ERPNext from here: the thread lands on the Account, its Contacts, and " +
          "the open Opportunity or Project. Nothing is logged until you press Log, and you can undo it."
      )
    )
    .addWidget(button_("Turn on email capture for me", "onOptIn", { enabled: "1", home: home ? "1" : "" }, true));
  var card = CardService.newCardBuilder().setHeader(header_("ERPNext email capture")).addSection(section);
  // Templates log nothing, so they do not wait for the person to turn capture on.
  if (!home) card.addSection(templateSection_(""));
  return card.build();
}

/** The thread card's way in to the templates. Templates log nothing, so it needs no opt-in. */
function templateSection_(account) {
  return CardService.newCardSection()
    .setHeader("Write a reply")
    .addWidget(text_("Start a reply from an ERPNext email template, filled in from this Account's records."))
    .addWidget(button_("Reply with a template", "onTemplatesForThread", { account: account || "" }));
}

/**
 * Pick a template and the record it draws on. ``mode`` is "reply" (a contextual card: the buttons open
 * a reply draft) or "compose" (the compose window: the button inserts at the cursor).
 */
function templateCard_(r, mode, recipientsJson) {
  var card = CardService.newCardBuilder().setHeader(
    header_("ERPNext email templates", r.account ? r.account.title || r.account.name : "No Account matched")
  );
  if (!r.account && r.account_choices.length > 1) {
    var accounts = CardService.newSelectionInput()
      .setType(CardService.SelectionInputType.DROPDOWN)
      .setTitle("These people belong to several Accounts")
      .setFieldName("template_account");
    r.account_choices.forEach(function (a, i) {
      accounts.addItem(a.title || a.name, a.name, i === 0);
    });
    card.addSection(
      CardService.newCardSection()
        .addWidget(accounts)
        .addWidget(button_("Use this Account", "onTemplatesPickAccount", { mode: mode, recipients: recipientsJson || "" }))
    );
  }
  var section = CardService.newCardSection().setHeader("Template");
  if (!r.choices.length) {
    section.addWidget(text_("No template fits this email yet."));
  } else {
    var dropdown = CardService.newSelectionInput()
      .setType(CardService.SelectionInputType.DROPDOWN)
      .setFieldName("template_choice");
    r.choices.forEach(function (c, i) {
      dropdown.addItem(c.label, c.value, i === 0);
    });
    section.addWidget(dropdown);
    if (mode === "compose") {
      section.addWidget(
        CardService.newSelectionInput()
          .setType(CardService.SelectionInputType.CHECK_BOX)
          .setFieldName("use_subject")
          .addItem("Use the template's subject", "1", true)
      );
      section.addWidget(
        CardService.newSelectionInput()
          .setType(CardService.SelectionInputType.CHECK_BOX)
          .setFieldName("full_sign_off")
          .addItem(
            "Personal templates: sign with my title and phone (untick if your Gmail signature has them)",
            "1",
            rememberedSignOff_() === "full"
          )
      );
      section.addWidget(button_("Insert", "onInsertTemplate", {}, true));
    } else {
      section.addWidget(
        CardService.newButtonSet()
          .addButton(composeButton_("Draft reply", "onDraftReply", true))
          .addButton(composeButton_("Draft reply all", "onDraftReplyAll", false))
      );
    }
    section.addWidget(text_("<i>You can change anything in the draft before you send it. Fill in the parts in [brackets].</i>"));
  }
  if (r.missing && r.missing.length) {
    section.addWidget(
      text_("<i>Not offered here, because this Account has no record for them: " + esc_(r.missing.join(", ")) + ".</i>")
    );
  }
  card.addSection(section);
  return card.build();
}

function homeCard_(notice) {
  var r = call_("mine", { limit: 20 });
  if (!r.ok) return errorCard_(r);
  if (!r.opted_in && !r.items.length) return optInCard_(true, r.can_opt_in !== false);
  var card = CardService.newCardBuilder().setHeader(header_("ERPNext email capture", "Open an email to log it"));
  if (notice) card.addSection(CardService.newCardSection().addWidget(text_(esc_(notice))));
  var list = CardService.newCardSection().setHeader("What you logged recently");
  if (!r.items.length) list.addWidget(text_("Nothing yet."));
  r.items.forEach(function (item) {
    list.addWidget(
      CardService.newDecoratedText()
        .setTopLabel(esc_((item.communication_date || "").slice(0, 16) + "  " + (item.account_title || item.account || "")))
        .setText(esc_(item.subject || "(no subject)"))
        .setBottomLabel(esc_(item.target_name || "Account only"))
        .setWrapText(true)
        .setButton(button_("Undo", "onUndoOne", { message_id: item.message_id }))
    );
  });
  card.addSection(list);
  var watching = r.watching || [];
  if (watching.length) {
    var kept = CardService.newCardSection().setHeader("Threads you keep logged");
    watching.forEach(function (w) {
      kept.addWidget(
        CardService.newDecoratedText()
          .setText(esc_(w.subject || "(no subject)"))
          .setBottomLabel(
            w.logged_count
              ? plural_(w.logged_count, "email") + " kept logged, last " + esc_((w.last_logged || "").slice(0, 16))
              : "Nothing new since you started"
          )
          .setWrapText(true)
          .setButton(button_("Stop", "onUnwatch", { home: "1", watch: w.name, thread: w.thread_id || "" }))
      );
    });
    // The home card only says whether the trigger is there; it never makes one. After the trigger
    // removed itself (three failed runs), a look at the sidebar must not start three more: only
    // opening a kept-logged thread on the list, or the person's own click, makes it again.
    var hourly = r.hourly && hourlyThreads_().length && hasWatchTrigger_();
    kept.addWidget(
      text_(
        hourly
          ? "<i>Kept logged when you open the thread, and about once an hour for the threads you allowed it on, while their record is open.</i>"
          : "<i>Kept logged when you open the thread in Gmail.</i>"
      )
    );
    card.addSection(kept);
  }
  var you = CardService.newCardSection().setHeader("You");
  if (r.opted_in) you.addWidget(button_("Turn email capture off for me", "onOptIn", { enabled: "0", home: "1" }));
  else if (r.can_opt_in === false) you.addWidget(text_(TURNED_OFF));
  else you.addWidget(button_("Turn email capture on for me", "onOptIn", { enabled: "1", home: "1" }));
  you.addWidget(button_("Refresh", "onHomeRefresh", {}));
  card.addSection(you);
  card.addSection(setupSection_());
  return card.build();
}

function errorCard_(r) {
  var card = CardService.newCardBuilder()
    .setHeader(header_("ERPNext email capture"))
    .addSection(CardService.newCardSection().addWidget(text_(esc_(r.message || "Something went wrong."))));
  if (["not_configured", "unknown_client", "disabled", "invalid_token", "wrong_domain", "no_account"].indexOf(r.error) >= 0) {
    card.addSection(setupSection_());
  }
  return card.build();
}

/** What the ERPNext admin needs to finish setup. None of it is secret. */
function setupSection_() {
  var claims = tokenClaims_();
  return CardService.newCardSection()
    .setHeader("Setup details")
    .setCollapsible(true)
    .addWidget(CardService.newDecoratedText().setTopLabel("Signed in as").setText(esc_(claims.email || "-")).setWrapText(true))
    .addWidget(
      CardService.newDecoratedText()
        .setTopLabel("Add-on client ID (paste into Email Capture Settings)")
        .setText(esc_(String(claims.aud || "-")))
        .setWrapText(true)
    )
    .addWidget(CardService.newDecoratedText().setTopLabel("ERPNext site").setText(esc_(erpUrl_())).setWrapText(true));
}

// --- Gmail ---------------------------------------------------------------------------------

/** The open message's thread, as ERPNext reads it. Bodies only when ``withBodies``. */
function readThread_(e, withBodies) {
  GmailApp.setCurrentMessageAccessToken(e.gmail.accessToken);
  var open = GmailApp.getMessageById(e.gmail.messageId);
  var thread = open.getThread();
  var gmail = thread.getMessages().filter(function (m) { return !m.isDraft() && !m.isInTrash(); });
  var messages = gmail.map(describeMessage_);
  if (withBodies) addBodies_(messages, gmail);
  // A GmailMessage cannot say whether it is Spam; its thread can. Keep logging reads it (threadCard_).
  return { id: thread.getId(), subject: thread.getFirstMessageSubject(), messages: messages, gmail: gmail, spam: thread.isInSpam() };
}

function describeMessage_(m) {
  return {
    gmail_message_id: m.getId(),
    message_id: cleanId_(header_value_(m, "Message-ID") || header_value_(m, "Message-Id")),
    from: m.getFrom(),
    to: m.getTo(),
    cc: m.getCc(),
    bcc: m.getBcc(),
    subject: m.getSubject(),
    date: m.getDate().toISOString(),
    in_reply_to: header_value_(m, "In-Reply-To"),
    references: header_value_(m, "References"),
    auto_submitted: header_value_(m, "Auto-Submitted"),
    precedence: header_value_(m, "Precedence"),
    attachments: attachmentsOf_(m).map(function (a, i) {
      return { name: a.getName(), size: a.getSize(), index: i };
    }),
  };
}

/** A Message-ID as ERPNext keeps it: no angle brackets, no spaces. Results come back keyed by it. */
function cleanId_(value) {
  var text = String(value || "").trim();
  var inside = /<([^<>\s]+)>/.exec(text);
  return inside ? inside[1] : text.replace(/^<+|>+$/g, "");
}

function attachmentsOf_(m) {
  return m.getAttachments({ includeInlineImages: false, includeAttachments: true });
}

function header_value_(m, name) {
  try {
    return m.getHeader(name) || "";
  } catch (err) {
    return "";
  }
}

/**
 * HTML when it fits this message's share of the budget, else the plain text cut to fit. ``only``,
 * when given, is a set of Message-IDs: the other messages get no body at all.
 */
function addBodies_(messages, gmail, only) {
  var count = only ? messages.filter(function (m) { return only[m.message_id]; }).length : gmail.length;
  var share = Math.max(20000, Math.min(BODY_LIMIT, Math.floor(BODY_BUDGET / Math.max(1, count))));
  gmail.forEach(function (m, i) {
    if (only && !only[messages[i].message_id]) return;
    var html = m.getBody() || "";
    if (html.length <= share) {
      messages[i].body_html = html;
      messages[i].body_text = "";
      return;
    }
    var plain = m.getPlainBody() || "";
    messages[i].body_html = "";
    messages[i].body_text = plain.slice(0, share);
    messages[i].body_truncated = plain.length > share;
  });
}

/**
 * Upload the attachments ERPNext accepted, in parallel batches, until the time budget runs out.
 * ``planned`` items carry ``message_id`` and ``uploads`` (ERPNext's plan, with our ``index``).
 * ``seconds`` is the time budget, UPLOAD_SECONDS unless given.
 */
function uploadPlanned_(thread, planned, seconds) {
  var byId = {};
  thread.messages.forEach(function (m, i) { byId[m.message_id] = thread.gmail[i]; });
  var jobs = [];
  var refused = [];
  planned.forEach(function (p) {
    var gm = byId[p.message_id];
    if (!gm) return;
    var files = attachmentsOf_(gm);
    (p.uploads || []).forEach(function (u) {
      if (!u.accepted) {
        refused.push(u.name + " (" + (UPLOAD_REASON[u.reason] || u.reason) + ")");
        return;
      }
      var file = files[u.index];
      if (file && file.getSize() === u.size) jobs.push({ message_id: p.message_id, file: file });
    });
  });
  var started = Date.now();
  var done = 0;
  var failed = 0;
  var i = 0;
  var budget = seconds || UPLOAD_SECONDS;
  while (i < jobs.length && (Date.now() - started) / 1000 < budget) {
    var batch = [];
    var bytes = 0;
    while (i < jobs.length && (batch.length === 0 || bytes + jobs[i].file.getSize() <= UPLOAD_BATCH_BYTES)) {
      bytes += jobs[i].file.getSize();
      batch.push(jobs[i]);
      i++;
    }
    var token = ScriptApp.getIdentityToken();
    var requests = batch.map(function (job) {
      var req = request_("attach_file", {
        message_id: job.message_id,
        file_name: job.file.getName(),
        content: Utilities.base64Encode(job.file.getBytes()),
      }, token);
      req.url = erpUrl_() + ENDPOINT;
      return req;
    });
    UrlFetchApp.fetchAll(requests).forEach(function (response) {
      var r = parse_(response);
      if (r.ok) done++;
      else failed++;
    });
  }
  return { done: done, failed: failed, left: jobs.length - i, refused: refused };
}

function uploadSentence_(up) {
  var out = "";
  if (up.done) out += " Uploaded " + plural_(up.done, "attachment") + ".";
  if (up.failed) out += " " + plural_(up.failed, "attachment") + " failed.";
  if (up.left) out += " " + plural_(up.left, "attachment") + " still to upload: press Upload.";
  if (up.refused.length) out += " Left in Gmail: " + up.refused.join(", ") + ".";
  return out;
}

// --- the hourly check (v1.929.0) ---------------------------------------------------------

/**
 * The person's hourly trigger. Everything it does is inside one try: a throw, or an answer that is
 * not ERPNext's (an outage, a 403 or 404 from the site), counts as a failed run, and after
 * TICK_MAX_FAILURES in a row the trigger deletes itself. An answer ERPNext gives on purpose deletes it
 * at once when it means the run could never do anything (TICK_FATAL). What it did is in the Apps
 * Script executions log, never in an email.
 */
function onWatchTick() {
  var outcome;
  try {
    outcome = watchTick_();
  } catch (err) {
    console.log("Keep logging, hourly: the run failed: " + err);
    outcome = "failed";
  }
  try {
    var props = PropertiesService.getUserProperties();
    if (outcome !== "failed") {
      props.deleteProperty(TICK_FAILURES_KEY);
      return;
    }
    var failures = Number(props.getProperty(TICK_FAILURES_KEY) || 0) + 1;
    if (failures < TICK_MAX_FAILURES) {
      props.setProperty(TICK_FAILURES_KEY, String(failures));
      return;
    }
    console.log("Keep logging, hourly: " + failures + " runs in a row failed, so the trigger is removed. Opening a kept-logged thread makes it again.");
    props.deleteProperty(TICK_FAILURES_KEY);
    removeWatchTrigger_();
  } catch (err) {
    console.log("Keep logging, hourly: failures could not be counted, so the trigger is removed: " + err);
    removeWatchTrigger_();
  }
}

/**
 * One hourly run: "ok", "failed" or "removed". Sends ERPNext the person's own list of threads the
 * check may read; ERPNext answers which of them to check now, least recently checked first, and which
 * are not watched any more (dropped from the list). Only an ID that is on the list and looks like a
 * Gmail thread ID is read, whatever ERPNext answers. Stops at WATCH_TICK_SECONDS.
 */
function watchTick_() {
  var started = Date.now();
  var allowed = hourlyThreads_();
  if (!allowed.length) {
    console.log("Keep logging, hourly: no thread is allowed an hourly check, so the trigger is removed.");
    removeWatchTrigger_();
    return "removed";
  }
  var w = call_("watched", { thread_ids: allowed });
  if (!w.ok) {
    console.log("Keep logging, hourly: ERPNext answered " + w.error + ".");
    if (TICK_FATAL.indexOf(w.error) < 0) return "failed";
    removeWatchTrigger_();
    return "removed";
  }
  (w.unknown || []).forEach(function (id) { forgetHourly_(id); });
  if (!w.hourly || !w.opted_in || !w.total) {
    console.log("Keep logging, hourly: nothing to check, so the trigger is removed.");
    removeWatchTrigger_();
    return "removed";
  }
  var threads = (w.threads || []).filter(function (x) {
    return HOURLY_THREAD_ID.test(String(x.thread_id)) && allowed.indexOf(x.thread_id) >= 0;
  });
  var checked = 0;
  var logged = 0;
  var failed = [];
  var own = [];
  var worked = [];
  for (var i = 0; i < threads.length; i++) {
    if ((Date.now() - started) / 1000 > WATCH_TICK_SECONDS) break;
    var outcome = tickThread_(threads[i].thread_id, started);
    if (outcome.fatal) {
      console.log("Keep logging, hourly: ERPNext answered " + outcome.fatal + ".");
      removeWatchTrigger_();
      return "removed";
    }
    checked++;
    logged += outcome.logged;
    (outcome.failed ? failed : worked).push(threads[i].thread_id);
    if (outcome.own) own.push(threads[i].thread_id);
  }
  console.log(
    "Keep logging, hourly: checked " + checked + " of " + threads.length + " threads, logged " + plural_(logged, "email") +
      (failed.length ? ", " + failed.length + " failed" : "") + "."
  );
  if (checked && failed.length === checked) {
    // Nothing worked. One strike for the run. A thread ERPNext refused or failed on its own account
    // (more than 100 emails, an error in ERPNext) still gets its own strike, or a list where every
    // thread fails for its own reason would never shrink. Not for what says nothing about the thread:
    // the Gmail API off, a sign-in or rate refusal, an answer that is not ERPNext's.
    console.log("Keep logging, hourly: every thread it tried failed, so the run counts as failed.");
    countThreadFailures_(own, []);
    return "failed";
  }
  countThreadFailures_(failed, worked);
  return "ok";
}

/**
 * A thread that fails TICK_MAX_FAILURES runs in a row while others work leaves the hourly list: it is
 * still kept logged when the person opens it, and its card offers "Check it every hour too" again.
 */
function countThreadFailures_(failed, worked) {
  var counts = threadFailures_();
  worked.forEach(function (id) { delete counts[id]; });
  failed.forEach(function (id) {
    var n = Number(counts[id] || 0) + 1;
    if (n < TICK_MAX_FAILURES) {
      counts[id] = n;
      return;
    }
    delete counts[id];
    forgetHourly_(id);
    console.log("Keep logging, hourly: a thread failed " + n + " runs in a row, so it leaves the hourly list. It is still kept logged when opened.");
  });
  var listed = hourlyThreads_();
  Object.keys(counts).forEach(function (id) { if (listed.indexOf(id) < 0) delete counts[id]; });
  try {
    var props = PropertiesService.getUserProperties();
    if (Object.keys(counts).length) props.setProperty(THREAD_FAILURES_KEY, JSON.stringify(counts));
    else props.deleteProperty(THREAD_FAILURES_KEY);
  } catch (err) {
    console.log("Keep logging, hourly: a thread's failures could not be counted: " + err);
  }
}

function threadFailures_() {
  try {
    var counts = JSON.parse(PropertiesService.getUserProperties().getProperty(THREAD_FAILURES_KEY) || "{}");
    return counts && typeof counts === "object" && !Array.isArray(counts) ? counts : {};
  } catch (err) {
    return {};
  }
}

/**
 * One kept-logged thread of an hourly run: ``{logged, fatal, failed, own}``, ``fatal`` an error code
 * or "", ``failed`` when Gmail would not hand it over or ERPNext refused or failed it, ``own`` when
 * that failure was ERPNext's answer about this thread (ownError_). A thread deleted from Gmail, or
 * with every email in the Trash or Spam, ends its watch, so it stops holding a turn; one whose
 * destination is out of the person's reach leaves the hourly list.
 */
function tickThread_(threadId, started) {
  var thread;
  try {
    thread = apiThread_(threadId);
  } catch (err) {
    if (threadGone_(err)) return endGoneThread_(threadId, "it is no longer in Gmail");
    console.log("Keep logging, hourly: a thread could not be read from Gmail: " + err);
    return { logged: 0, fatal: "", failed: true, own: false };
  }
  if (!thread.messages.length) return endGoneThread_(threadId, "every email of it is in the Trash or Spam");
  var r = call_("lookup", { thread_id: thread.id, messages: thread.messages, account: null, hourly: 1 });
  if (!r.ok) {
    var fatal = TICK_FATAL.indexOf(r.error) >= 0 ? r.error : "";
    if (!fatal) console.log("Keep logging, hourly: ERPNext answered " + r.error + " for a thread.");
    return { logged: 0, fatal: fatal, failed: !fatal, own: !fatal && ownError_(r.error) };
  }
  if (!r.watch) {
    forgetHourly_(threadId);
    return { logged: 0, fatal: "", failed: false, own: false };
  }
  if (!r.watch.account || r.watch.reachable === false) {
    // Nothing can be logged there until the person acts on the card (4.6), so reading it every hour
    // gains nothing. It leaves the list; the watch stays, and opening the thread says why.
    forgetHourly_(threadId);
    console.log("Keep logging, hourly: a thread's destination is out of reach, so it leaves the hourly list.");
    return { logged: 0, fatal: "", failed: false, own: false };
  }
  var left = WATCH_TICK_SECONDS - (Date.now() - started) / 1000 - 5;
  var caught;
  try {
    caught = catchUp_(thread, r, { hourly: true, uploadSeconds: Math.max(0, Math.min(UPLOAD_SECONDS, left)) });
  } catch (err) {
    // A body Gmail would not hand over: nothing of this thread was logged, so the next run tries again.
    console.log("Keep logging, hourly: a thread's new emails could not be read: " + err);
    return { logged: 0, fatal: "", failed: true, own: false };
  }
  if (caught.notice) console.log("Keep logging, hourly: " + caught.notice);
  var fatal = TICK_FATAL.indexOf(caught.error) >= 0 ? caught.error : "";
  var failed = !!caught.error && !fatal;
  return { logged: caught.logged, fatal: fatal, failed: failed, own: failed && ownError_(caught.error) };
}

function endGoneThread_(threadId, why) {
  forgetHourly_(threadId);
  var r = call_("unwatch", { thread_id: threadId });
  console.log("Keep logging, hourly: a thread is no longer kept logged: " + why + ".");
  var fatal = !r.ok && TICK_FATAL.indexOf(r.error) >= 0 ? r.error : "";
  return { logged: 0, fatal: fatal, failed: !r.ok && !fatal, own: false };
}

/**
 * Whether an ERPNext error code is about the thread itself (more than 100 emails, an error in ERPNext
 * on it), not about reaching ERPNext: a sign-in that may pass (invalid_token), a rate limit, or an
 * answer that is not ERPNext's (http_*). Only the former counts against the thread in a run where
 * every thread failed.
 */
function ownError_(code) {
  return !!code && code !== "invalid_token" && code !== "rate_limited" && !/^http_/.test(String(code));
}

/**
 * Whether a Gmail API error says the thread is gone: Gmail's own "Requested entity was not found.",
 * or the error's HTTP code 404. Never "404" anywhere in the text: a 403's Cloud project number or a
 * 429's timestamp can hold it, and a false "gone" ends the watch.
 */
function threadGone_(err) {
  var details = err && err.details;
  if (details && Number(details.code) === 404) return true;
  return /Requested entity was not found\./.test(String((err && err.message) || err));
}

/**
 * A kept-logged thread read through the Gmail API by the ID ERPNext handed out, shaped like GmailApp's
 * messages so describeMessage_, addBodies_ and uploadPlanned_ work on it unchanged. GmailApp cannot
 * open a thread that is not open in Gmail without the full https://mail.google.com/ scope.
 */
function apiThread_(threadId) {
  var t = Gmail.Users.Threads.get("me", threadId, { format: "full" });
  // Drafts, Trash and Spam are left out: a spoofed reply Gmail flagged must not land on a customer's
  // record with nobody looking.
  var gmail = (t.messages || []).map(apiMessage_).filter(function (m) { return !m.isDraft() && !m.isInTrash() && !m.isSpam(); });
  return {
    id: t.id,
    subject: gmail.length ? gmail[0].getSubject() : "",
    messages: gmail.map(describeMessage_),
    gmail: gmail,
  };
}

function apiMessage_(msg) {
  var headers = {};
  ((msg.payload && msg.payload.headers) || []).forEach(function (h) {
    var key = String(h.name || "").toLowerCase();
    if (!(key in headers)) headers[key] = String(h.value || "");
  });
  var get = function (name) { return headers[String(name).toLowerCase()] || ""; };
  var parts = { html: null, text: null, files: [] };
  walkParts_(msg.id, msg.payload, parts);
  var labels = msg.labelIds || [];
  // Bodies are decoded when asked for, so only the new emails' bodies are ever fetched.
  var decoded = {};
  var body = function (kind) {
    if (!(kind in decoded)) decoded[kind] = parts[kind] ? decodePart_(msg.id, parts[kind]) : "";
    return decoded[kind];
  };
  return {
    getId: function () { return msg.id; },
    getHeader: get,
    getFrom: function () { return get("From"); },
    getTo: function () { return get("To"); },
    getCc: function () { return get("Cc"); },
    getBcc: function () { return get("Bcc"); },
    getSubject: function () { return get("Subject"); },
    getDate: function () { return new Date(Number(msg.internalDate)); },
    isDraft: function () { return labels.indexOf("DRAFT") >= 0; },
    isInTrash: function () { return labels.indexOf("TRASH") >= 0; },
    isSpam: function () { return labels.indexOf("SPAM") >= 0; },
    // GmailApp's getBody() is the text of a plain-text email; so is this.
    getBody: function () {
      var html = body("html");
      if (html) return html;
      var text = body("text");
      return text ? "<div>" + esc_(text).replace(/\r?\n/g, "<br>") + "</div>" : "";
    },
    getPlainBody: function () { return body("text"); },
    getAttachments: function () { return parts.files; },
  };
}

/**
 * The first HTML and plain-text body parts, and the attachments (not inline images, as GmailApp). A
 * large body comes as an attachmentId instead of data; it is still the body, fetched when read.
 */
function walkParts_(messageId, part, out) {
  if (!part) return;
  var body = part.body || {};
  if (part.filename) {
    if (!isInlineImage_(part)) out.files.push(apiAttachment_(messageId, part));
    return;
  }
  var mime = String(part.mimeType || "").toLowerCase();
  var has = !!(body.data || body.attachmentId);
  if (mime === "text/html" && has && !out.html) out.html = part;
  else if (mime === "text/plain" && has && !out.text) out.text = part;
  (part.parts || []).forEach(function (child) { walkParts_(messageId, child, out); });
}

function partHeader_(part, name) {
  var found = (part.headers || []).filter(function (h) { return String(h.name || "").toLowerCase() === name; });
  return found.length ? String(found[0].value || "") : "";
}

function isInlineImage_(part) {
  return !!partHeader_(part, "content-id") && !/^\s*attachment/i.test(partHeader_(part, "content-disposition"));
}

function decodePart_(messageId, part) {
  var charset = (/charset="?([^";\s]+)"?/i.exec(partHeader_(part, "content-type")) || [])[1] || "UTF-8";
  var bytes = Utilities.base64DecodeWebSafe(padBase64_(partData_(messageId, part.body)));
  try {
    return Utilities.newBlob(bytes).getDataAsString(charset);
  } catch (err) {
    return Utilities.newBlob(bytes).getDataAsString("UTF-8");
  }
}

function apiAttachment_(messageId, part) {
  var body = part.body || {};
  return {
    getName: function () { return part.filename; },
    getSize: function () { return Number(body.size || 0); },
    getBytes: function () {
      return Utilities.base64DecodeWebSafe(padBase64_(partData_(messageId, body)));
    },
  };
}

/** A part's base64url data: inline, or fetched by its attachmentId from the same message. */
function partData_(messageId, body) {
  return body.data || Gmail.Users.Messages.Attachments.get("me", messageId, body.attachmentId).data;
}

function padBase64_(data) {
  var s = String(data || "");
  while (s.length % 4) s += "=";
  return s;
}

/**
 * The person's one hourly trigger, made when missing. True when it exists. Apps Script refuses
 * without the script.scriptapp scope, and then nothing changes: the card says "each time you open it".
 */
function ensureWatchTrigger_() {
  try {
    var mine = ScriptApp.getProjectTriggers().filter(function (t) { return t.getHandlerFunction() === "onWatchTick"; });
    for (var i = 1; i < mine.length; i++) ScriptApp.deleteTrigger(mine[i]);
    if (!mine.length) {
      ScriptApp.newTrigger("onWatchTick").timeBased().everyHours(1).create();
      PropertiesService.getUserProperties().deleteProperty(TICK_FAILURES_KEY);
    }
    return true;
  } catch (err) {
    console.log("Keep logging, hourly: no trigger: " + err);
    return false;
  }
}

/** Whether this person's hourly trigger exists. Makes nothing. */
function hasWatchTrigger_() {
  try {
    return ScriptApp.getProjectTriggers().some(function (t) { return t.getHandlerFunction() === "onWatchTick"; });
  } catch (err) {
    return false;
  }
}

function removeWatchTrigger_() {
  try {
    ScriptApp.getProjectTriggers().forEach(function (t) {
      if (t.getHandlerFunction() === "onWatchTick") ScriptApp.deleteTrigger(t);
    });
  } catch (err) {
    console.log("Keep logging, hourly: the trigger could not be removed: " + err);
  }
}

/** Nothing left to keep logged: the list empties and the trigger goes. */
function stopHourly_() {
  forgetAllHourly_();
  removeWatchTrigger_();
}

/** The person's own list of threads the hourly check may read; only Gmail thread IDs survive a read. */
function hourlyThreads_() {
  try {
    var ids = JSON.parse(PropertiesService.getUserProperties().getProperty(HOURLY_KEY) || "[]");
    return Array.isArray(ids) ? ids.filter(function (id) { return HOURLY_THREAD_ID.test(String(id)); }) : [];
  } catch (err) {
    return [];
  }
}

function isHourly_(threadId) {
  return hourlyThreads_().indexOf(threadId) >= 0;
}

/** Writes the list; false when Apps Script would not, which leaves the hourly check reading less. */
function setHourlyThreads_(ids) {
  try {
    var props = PropertiesService.getUserProperties();
    if (ids.length) props.setProperty(HOURLY_KEY, JSON.stringify(ids));
    else props.deleteProperty(HOURLY_KEY);
    return true;
  } catch (err) {
    console.log("Keep logging, hourly: the list could not be saved: " + err);
    return false;
  }
}

/** Puts the open thread on the list, from the person's own click only. False for an ID that is not Gmail's. */
function allowHourly_(threadId) {
  if (!HOURLY_THREAD_ID.test(String(threadId || ""))) return false;
  var ids = hourlyThreads_();
  if (ids.indexOf(threadId) >= 0) return true;
  ids.push(threadId);
  return setHourlyThreads_(ids.slice(-MAX_HOURLY_THREADS));
}

function forgetHourly_(threadId) {
  var ids = hourlyThreads_();
  if (ids.indexOf(threadId) >= 0) setHourlyThreads_(ids.filter(function (id) { return id !== threadId; }));
}

function forgetAllHourly_() {
  try {
    PropertiesService.getUserProperties().deleteProperty(HOURLY_KEY);
  } catch (err) {
    console.log("Keep logging, hourly: the list could not be cleared: " + err);
  }
}

// --- ERPNext -------------------------------------------------------------------------------

/**
 * The ERPNext site. The script property ERP_URL names another, for everyone: script properties are
 * shared by every deployment. TEST_SITE_USERS (v1.929.0), Google addresses separated by commas,
 * sends only those people's add-on to the TEST site, so a check on TEST moves no one else.
 */
function erpUrl_() {
  var props = PropertiesService.getScriptProperties();
  var testers = String(props.getProperty("TEST_SITE_USERS") || "").toLowerCase().split(/[\s,;]+/).filter(Boolean);
  if (testers.length && testers.indexOf(String(Session.getEffectiveUser().getEmail() || "").toLowerCase()) >= 0) {
    return TEST_ERP_URL;
  }
  var configured = props.getProperty("ERP_URL");
  return String(configured || DEFAULT_ERP_URL).replace(/\/+$/, "");
}

function lookup_(thread, account) {
  return call_("lookup", { thread_id: thread.id, messages: thread.messages, account: account || null });
}

function call_(action, payload) {
  var req = request_(action, payload, ScriptApp.getIdentityToken());
  return parse_(UrlFetchApp.fetch(erpUrl_() + ENDPOINT, req));
}

function request_(action, payload, token) {
  return {
    method: "post",
    contentType: "application/json",
    payload: JSON.stringify({ action: action, id_token: token, payload: payload || {} }),
    muteHttpExceptions: true,
    followRedirects: false,
  };
}

function parse_(response) {
  var code = response.getResponseCode();
  var body = null;
  try {
    body = JSON.parse(response.getContentText());
  } catch (err) {
    body = null;
  }
  if (body && body.message && typeof body.message === "object") return body.message;
  if (code === 429) return { ok: false, error: "rate_limited", message: "Too many requests. Wait a minute and try again." };
  return { ok: false, error: "http_" + code, message: "ERPNext answered " + code + ". Try again, or tell the ERPNext admin." };
}

/** The ID token's claims, read without checking them, for the setup details only. */
function tokenClaims_() {
  try {
    var part = ScriptApp.getIdentityToken().split(".")[1];
    while (part.length % 4) part += "=";
    return JSON.parse(Utilities.newBlob(Utilities.base64DecodeWebSafe(part)).getDataAsString());
  } catch (err) {
    return {};
  }
}

// --- small helpers -------------------------------------------------------------------------

function update_(card, notice) {
  var builder = CardService.newActionResponseBuilder().setNavigation(CardService.newNavigation().updateCard(card));
  if (notice) builder.setNotification(CardService.newNotification().setText(notice));
  return builder.build();
}

function push_(card) {
  return CardService.newActionResponseBuilder().setNavigation(CardService.newNavigation().pushCard(card)).build();
}

function notify_(message) {
  return CardService.newActionResponseBuilder().setNotification(CardService.newNotification().setText(message)).build();
}

/** A button that opens a Gmail reply draft (its callback returns a ComposeActionResponse). */
function composeButton_(label, fn, filled) {
  var b = CardService.newTextButton()
    .setText(label)
    .setComposeAction(CardService.newAction().setFunctionName(fn), CardService.ComposedEmailType.REPLY_AS_DRAFT);
  if (filled) b.setTextButtonStyle(CardService.TextButtonStyle.FILLED);
  return b;
}

function header_(title, subtitle) {
  var h = CardService.newCardHeader().setTitle(title);
  var sub = [siteNote_(), subtitle].filter(Boolean).join(" · ");
  if (sub) h.setSubtitle(sub);
  return h;
}

/**
 * "" on prod; otherwise the site, in every card's header, so nobody logs real mail to TEST without
 * seeing it (a tester left in TEST_SITE_USERS, or ERP_URL left pointing at TEST).
 */
function siteNote_() {
  var url = erpUrl_();
  if (url === DEFAULT_ERP_URL) return "";
  return (url === TEST_ERP_URL ? "TEST site: " : "ERPNext site: ") + url.replace(/^https?:\/\//, "");
}

function text_(html) {
  return CardService.newTextParagraph().setText(html);
}

function action_(fn, params) {
  return CardService.newAction().setFunctionName(fn).setParameters(params || {});
}

function button_(label, fn, params, filled) {
  var b = CardService.newTextButton()
    .setText(label)
    .setOnClickAction(action_(fn, params));
  if (filled) b.setTextButtonStyle(CardService.TextButtonStyle.FILLED);
  return b;
}

function param_(e, name) {
  var p = (e && e.commonEventObject && e.commonEventObject.parameters) || (e && e.parameters) || {};
  return p[name] || "";
}

function input_(e, name) {
  var f = e && e.commonEventObject && e.commonEventObject.formInputs;
  if (f && f[name] && f[name].stringInputs && f[name].stringInputs.value.length) return f[name].stringInputs.value[0];
  return (e && e.formInput && e.formInput[name]) || "";
}

function target_(value) {
  var parts = String(value || "").split("::");
  return parts.length === 2 ? { doctype: parts[0], name: parts[1] } : null;
}

function plural_(n, word) {
  return n + " " + word + (n === 1 ? "" : "s");
}

function mb_(bytes) {
  return Math.round(bytes / (1024 * 1024)) + " MB";
}

function esc_(s) {
  return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
