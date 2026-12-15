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
    note += " " + (w.ok ? KEEP_ON : w.message || "Keep logging did not start.");
  }
  return update_(threadCard_(e, account, note), note);
}

/** "Keep logging new emails": ERPNext remembers the thread, for this person only. */
function onWatch(e) {
  var thread = readThread_(e, false);
  var r = call_("watch", { thread_id: thread.id, subject: thread.subject });
  var note = r.ok ? KEEP_ON : r.message || "Keep logging did not start.";
  return update_(threadCard_(e, param_(e, "account"), note), note);
}

/** Stop keeping a thread logged: from its own card, or by its row on the home card. */
function onUnwatch(e) {
  var home = param_(e, "home") === "1";
  var r = call_("unwatch", home ? { name: param_(e, "watch") } : { thread_id: readThread_(e, false).id });
  if (!r.ok) return update_(errorCard_(r));
  var note = r.stopped ? "Stopped. New emails on that thread are no longer logged for you." : "It was already stopped.";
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
  var r = call_("undo", { message_ids: ids });
  if (!r.ok) return update_(errorCard_(r));
  var note = "Removed " + plural_(r.removed, "email") + " from ERPNext. Gmail still has them.";
  if (r.stopped_watching) note += " Keep logging is off for this thread.";
  return update_(threadCard_(e, param_(e, "account"), note), note);
}

function onUndoOne(e) {
  var r = call_("undo", { message_ids: [param_(e, "message_id")] });
  if (!r.ok) return update_(errorCard_(r));
  var note = r.removed ? "Removed from ERPNext. Gmail still has it." : "It was already gone.";
  if (r.stopped_watching) note += " Keep logging is off for its thread.";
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
    var caught = catchUp_(thread, r);
    if (caught.notice) notice = notice ? caught.notice + " " + notice : caught.notice;
    if (caught.changed) {
      thread = readThread_(e, false);
      r = lookup_(thread, account);
    }
  }
  if (!r.ok) return errorCard_(r);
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
 * and ends the watch. Returns ``{notice, changed}``: the sentence to show ("" when there is nothing to
 * say), and whether the card must be looked up again. Attachments get a shorter budget than Log's;
 * what is left is offered by the card's Upload button, as after Log.
 */
function catchUp_(thread, r) {
  if (r.status === "skip") {
    var stop = call_("unwatch", { thread_id: thread.id });
    if (!stop.ok) return { notice: stop.message || "", changed: false };
    return { notice: "Stopped keeping this thread logged. " + (SKIP[r.reason] || "It is not logged any more."), changed: true };
  }
  // Where it goes is out of reach (the card says so): the person can no longer open the Account or
  // the record, or the record now belongs to another Account. ERPNext would refuse the log, so send
  // nothing, not even a body, until the person decides.
  if (!r.watch.account || r.watch.reachable === false) return { notice: "", changed: false };
  var fresh = freshIds_(r);
  if (!Object.keys(fresh).length) return { notice: "", changed: false };
  addBodies_(thread.messages, thread.gmail, fresh);
  var out = call_("log", { thread_id: thread.id, messages: thread.messages, watched: 1 });
  if (!out.ok) return { notice: out.message || "New emails could not be logged. Press Refresh to try again.", changed: false };
  var notice = "";
  var landed = (out.results || []).filter(function (x) { return x.state === "landed"; });
  if (landed.length) {
    var up = uploadPlanned_(thread, landed, CATCH_UP_UPLOAD_SECONDS);
    notice = "Kept logged: " + plural_(landed.length, "new email") + " to " + out.landed_on.name + "." + uploadSentence_(up);
  }
  if (out.stopped) notice = (notice ? notice + " " : "") + (out.message || "Stopped keeping this thread logged.");
  return { notice: notice, changed: true };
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
  if (r.watch) buttons.addButton(button_("Stop keeping it logged", "onUnwatch", { account: account || "" }));
  else if (r.mine_count && !r.new_count) buttons.addButton(button_("Keep logging new emails", "onWatch", { account: account || "" }));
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
  var sentence = "Keep logging is on: new emails on this thread are logged to " + where +
    (closed ? " (" + (w.target.status || "closed") + ")" : "") + " each time you open it.";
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
          .setButton(button_("Stop", "onUnwatch", { home: "1", watch: w.name }))
      );
    });
    kept.addWidget(text_("<i>Kept logged when you open the thread in Gmail.</i>"));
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

// --- ERPNext -------------------------------------------------------------------------------

function erpUrl_() {
  var configured = PropertiesService.getScriptProperties().getProperty("ERP_URL");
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
  if (subtitle) h.setSubtitle(subtitle);
  return h;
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
