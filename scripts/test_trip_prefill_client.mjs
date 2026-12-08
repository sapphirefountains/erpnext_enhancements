#!/usr/bin/env node
/**
 * A new trip filled from its job, on the Travel Trip form and on Plan a Trip — executed, not grepped.
 *
 * Both screens ask travel_management/trip_prefill.get_trip_prefill as soon as a Project or an
 * Opportunity is picked, and fill what is still blank. The v1.887.0 review found that each then
 * took its own fill for something a person typed: switching Travel For from Project A to Project B
 * kept A's purpose, days, crew and notes, and the server's before_insert added a "Job site: B"
 * stop on A's first day. This runs the REAL scripts, unmodified, against a stub frappe and checks:
 *
 *   - picking another job replaces what the last one filled and nobody has touched since;
 *   - a value a person typed or changed is never replaced, before or after a fill;
 *   - a value the new job does not have is taken back rather than left over from the old one;
 *   - a trip no longer tied to a job gives back what the last one filled, untouched;
 *   - an answer for a job no longer picked is dropped;
 *   - each save names the job whose fill was shown (`__job_prefill` on the form, `job_prefill` on
 *     the page's trip, which planner.apply_plan hands on), so the server leaves a blank made on
 *     the screen blank; and names none while a new job's answer is on its way;
 *   - the form's record of its fill belongs to the trip, not to the form. Frappe reuses ONE frm
 *     for every Travel Trip, so the "one form, two trips" cases swap frm.doc the way Frappe does
 *     (the second fix round of the v1.887.0 review: a second "+" trip was never asked for, and a
 *     trip returned to compared its values with the other trip's record).
 *
 * Every name here is invented. Run: node scripts/test_trip_prefill_client.mjs
 */

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const APP = path.join(HERE, "..", "erpnext_enhancements");
const FORM = path.join(APP, "public", "js", "travel_trip.js");
const PAGE = path.join(APP, "travel_management", "page", "plan_a_trip", "plan_a_trip.js");

const ANSWERS = {
	"PRJ-A": {
		purpose: "Harbor Fountain",
		company: "Example Co",
		start_date: "2099-03-09",
		end_date: "2099-03-10",
		trip_description: "<p>Harbor Fountain</p><p>Gate code at the guard shack</p>",
		travelers: [
			{ employee: "EMP-LEAD", employee_name: "Lee Lead", is_trip_lead: 1 },
			{ employee: "EMP-A", employee_name: "Avery Crew", is_trip_lead: 0 },
		],
	},
	"PRJ-B": {
		purpose: "Canyon Plaza",
		company: "Example Co",
		start_date: "2099-05-01",
		end_date: "2099-05-02",
		trip_description: "<p>Canyon Plaza</p>",
		travelers: [{ employee: "EMP-B", employee_name: "Blair Crew", is_trip_lead: 1 }],
	},
	// A job with nothing to say about days, crew or notes.
	"PRJ-BARE": { purpose: "Bare Job", company: "Example Co", travelers: [] },
};

function makeContext() {
	const calls = [];
	const pending = [];
	const ctx = {
		console,
		__: (text, args) =>
			args ? String(text).replace(/\{(\d+)\}/g, (_m, i) => String(args[Number(i)])) : String(text),
		DOMParser: class {
			parseFromString(html) {
				return { body: { textContent: String(html).replace(/<[^>]+>/g, "") } };
			}
		},
		cint: (v) => parseInt(v, 10) || 0,
		flt: (v) => parseFloat(v) || 0,
		frappe: {
			pages: { "plan-a-trip": {} },
			ui: { form: { on: () => {} } },
			model: {},
			utils: { escape_html: (s) => String(s) },
			// The answer waits until the test releases it, so the order answers arrive in is the test's.
			call(opts) {
				calls.push(opts);
				return new Promise((resolve) => {
					pending.push({ name: opts.args.name, release: () => resolve({ message: ANSWERS[opts.args.name] }) });
				});
			},
		},
	};
	ctx.window = ctx;
	ctx.globalThis = ctx;
	vm.createContext(ctx);
	return { ctx, calls, pending };
}

async function release(pending, name) {
	const i = pending.findIndex((p) => !name || p.name === name);
	assert.ok(i >= 0, `no call waiting for ${name}`);
	const [p] = pending.splice(i, 1);
	p.release();
	for (let n = 0; n < 5; n++) await new Promise((r) => setImmediate(r));
}

// ------------------------------------------------------------------ the form

function loadForm() {
	const env = makeContext();
	vm.runInContext(fs.readFileSync(FORM, "utf8"), env.ctx, { filename: FORM });
	return env;
}

function newTrip(values = {}) {
	return Object.assign({ doctype: "Travel Trip", travelers: [] }, values);
}

function newForm(values = {}) {
	return {
		doc: newTrip(values),
		// Frappe's own frm.is_new() reads the document on screen.
		is_new() {
			return !this.doc.__saved;
		},
		set_value(values) {
			Object.assign(this.doc, values);
			return Promise.resolve();
		},
		clear_table(table) {
			this.doc[table] = [];
		},
		add_child(table) {
			const row = {};
			this.doc[table].push(row);
			return row;
		},
		refresh_field() {},
	};
}

async function pick(env, frm, name, doctype = "Project") {
	frm.doc.travel_for_doctype = doctype;
	frm.doc.travel_for_name = name;
	env.ctx.prefill_from_job(frm);
	if (name && ["Project", "Opportunity"].includes(doctype)) await release(env.pending, name);
}

const crewOf = (frm) => frm.doc.travelers.map((t) => `${t.employee}:${t.is_trip_lead}`);

const FORM_TESTS = {
	async "a job fills the blanks and the save names it"() {
		const env = loadForm();
		const frm = newForm();
		await pick(env, frm, "PRJ-A");
		assert.equal(frm.doc.purpose, "Harbor Fountain");
		assert.equal(frm.doc.start_date, "2099-03-09");
		assert.deepEqual(crewOf(frm), ["EMP-LEAD:1", "EMP-A:0"]);
		assert.match(frm.doc.trip_description, /Gate code/);
		assert.equal(frm.doc.__job_prefill, "Project::PRJ-A");
	},

	async "another job replaces what nobody touched"() {
		const env = loadForm();
		const frm = newForm();
		await pick(env, frm, "PRJ-A");
		await pick(env, frm, "PRJ-B");
		assert.equal(frm.doc.purpose, "Canyon Plaza");
		assert.deepEqual([frm.doc.start_date, frm.doc.end_date], ["2099-05-01", "2099-05-02"]);
		assert.deepEqual(crewOf(frm), ["EMP-B:1"]);
		assert.equal(frm.doc.trip_description, "<p>Canyon Plaza</p>");
		assert.equal(frm.doc.__job_prefill, "Project::PRJ-B");
	},

	async "what a person changed after the fill stays"() {
		const env = loadForm();
		const frm = newForm();
		await pick(env, frm, "PRJ-A");
		frm.doc.purpose = "Harbor Fountain pump swap";
		frm.doc.end_date = "2099-03-12";
		frm.doc.travelers.push({ employee: "EMP-X", is_trip_lead: 0 });
		frm.doc.trip_description = "<p>Bring the long ladder</p>";
		await pick(env, frm, "PRJ-B");
		assert.equal(frm.doc.purpose, "Harbor Fountain pump swap");
		assert.deepEqual([frm.doc.start_date, frm.doc.end_date], ["2099-03-09", "2099-03-12"]);
		assert.deepEqual(crewOf(frm), ["EMP-LEAD:1", "EMP-A:0", "EMP-X:0"]);
		assert.equal(frm.doc.trip_description, "<p>Bring the long ladder</p>");
	},

	async "a new trip lead counts as a change"() {
		const env = loadForm();
		const frm = newForm();
		await pick(env, frm, "PRJ-A");
		frm.doc.travelers[0].is_trip_lead = 0;
		frm.doc.travelers[1].is_trip_lead = 1;
		await pick(env, frm, "PRJ-B");
		assert.deepEqual(crewOf(frm), ["EMP-LEAD:0", "EMP-A:1"]);
	},

	async "what the new job lacks is taken back, not left from the old one"() {
		const env = loadForm();
		const frm = newForm();
		await pick(env, frm, "PRJ-A");
		await pick(env, frm, "PRJ-BARE");
		assert.equal(frm.doc.purpose, "Bare Job");
		assert.deepEqual([frm.doc.start_date, frm.doc.end_date], ["", ""]);
		assert.deepEqual(frm.doc.travelers, []);
		assert.equal(frm.doc.trip_description, "");
	},

	async "a value typed before the fill is never replaced"() {
		const env = loadForm();
		const frm = newForm({ purpose: "Typed first", start_date: "2099-01-01", end_date: "2099-01-02" });
		await pick(env, frm, "PRJ-A");
		assert.equal(frm.doc.purpose, "Typed first");
		assert.deepEqual([frm.doc.start_date, frm.doc.end_date], ["2099-01-01", "2099-01-02"]);
		await pick(env, frm, "PRJ-B");
		assert.equal(frm.doc.purpose, "Typed first");
		assert.equal(frm.doc.start_date, "2099-01-01");
	},

	async "no longer tied to a job gives back the untouched fill"() {
		const env = loadForm();
		const frm = newForm();
		await pick(env, frm, "PRJ-A");
		frm.doc.purpose = "Kept, typed over";
		await pick(env, frm, "CUST-1", "Customer");
		assert.equal(frm.doc.purpose, "Kept, typed over");
		assert.deepEqual([frm.doc.start_date, frm.doc.end_date], ["", ""]);
		assert.deepEqual(frm.doc.travelers, []);
		assert.equal(frm.doc.trip_description, "");
		assert.equal(frm.doc.__job_prefill, undefined, "nothing was shown for a Customer");
	},

	async "an answer for a job no longer picked is dropped"() {
		const env = loadForm();
		const frm = newForm();
		frm.doc.travel_for_doctype = "Project";
		frm.doc.travel_for_name = "PRJ-A";
		env.ctx.prefill_from_job(frm);
		frm.doc.travel_for_name = "PRJ-B";
		env.ctx.prefill_from_job(frm);
		await release(env.pending, "PRJ-B");
		await release(env.pending, "PRJ-A");
		assert.equal(frm.doc.purpose, "Canyon Plaza");
		assert.deepEqual(crewOf(frm), ["EMP-B:1"]);
		assert.equal(frm.doc.__job_prefill, "Project::PRJ-B");
	},

	async "one form, two trips: a second trip from the same job is asked for and filled"() {
		const env = loadForm();
		const frm = newForm();
		await pick(env, frm, "PRJ-A");
		// Saved: Frappe shows the stored trip in the same frm.
		frm.doc = Object.assign(newTrip(), frm.doc, { __saved: 1 });
		// The Project's Connections "+" again: a new trip in the same frm.
		frm.doc = newTrip({ project: "PRJ-A" });
		frm.doc.travel_for_doctype = "Project";
		frm.doc.travel_for_name = "PRJ-A";
		env.ctx.prefill_from_job(frm);
		assert.equal(env.calls.length, 2, "the second trip asks for its own fill");
		await release(env.pending, "PRJ-A");
		assert.equal(frm.doc.purpose, "Harbor Fountain");
		assert.deepEqual(crewOf(frm), ["EMP-LEAD:1", "EMP-A:0"]);
		assert.equal(frm.doc.__job_prefill, "Project::PRJ-A");
	},

	async "one form, two trips: a trip returned to keeps its own record"() {
		const env = loadForm();
		const frm = newForm();
		await pick(env, frm, "PRJ-A");
		const trip1 = frm.doc;
		frm.doc = newTrip();
		await pick(env, frm, "PRJ-BARE");
		const trip2 = frm.doc;
		// Back to trip 1, and its job changes: A's untouched fill is replaced by B's.
		frm.doc = trip1;
		await pick(env, frm, "PRJ-B");
		assert.equal(trip1.purpose, "Canyon Plaza");
		assert.deepEqual([trip1.start_date, trip1.end_date], ["2099-05-01", "2099-05-02"]);
		assert.deepEqual(crewOf(frm), ["EMP-B:1"]);
		assert.equal(trip1.__job_prefill, "Project::PRJ-B");
		// Trip 2 is untouched by any of it.
		assert.equal(trip2.purpose, "Bare Job");
		assert.equal(trip2.__job_prefill, "Project::PRJ-BARE");
	},

	async "one form, two trips: an answer that arrives on another trip is dropped and asked again"() {
		const env = loadForm();
		const frm = newForm();
		frm.doc.travel_for_doctype = "Project";
		frm.doc.travel_for_name = "PRJ-A";
		env.ctx.prefill_from_job(frm);
		const trip1 = frm.doc;
		frm.doc = newTrip({ purpose: "Someone else's trip" });
		await release(env.pending, "PRJ-A");
		assert.equal(frm.doc.purpose, "Someone else's trip", "nothing lands on the trip on screen");
		assert.equal(trip1.purpose, undefined);
		// Trip 1 opened again asks again.
		frm.doc = trip1;
		env.ctx.prefill_from_job(frm);
		assert.equal(env.calls.length, 2);
		await release(env.pending, "PRJ-A");
		assert.equal(trip1.purpose, "Harbor Fountain");
	},

	async "a save while a new job's answer is on its way names no job"() {
		const env = loadForm();
		const frm = newForm();
		await pick(env, frm, "PRJ-A");
		frm.doc.travel_for_name = "PRJ-B";
		env.ctx.prefill_from_job(frm);
		assert.equal(frm.doc.__job_prefill, undefined, "the server does its own fill for B");
		await release(env.pending, "PRJ-B");
		assert.equal(frm.doc.__job_prefill, "Project::PRJ-B");
	},

	async "the same job is asked once"() {
		const env = loadForm();
		const frm = newForm();
		await pick(env, frm, "PRJ-A");
		env.ctx.prefill_from_job(frm);
		assert.equal(env.calls.length, 1);
		assert.equal(env.calls[0].type, "GET");
	},
};

// ------------------------------------------------------------------ the page

function loadPage() {
	const env = makeContext();
	const source = fs.readFileSync(PAGE, "utf8") + "\n;globalThis.__TripPlanner = TripPlanner;\n";
	vm.runInContext(source, env.ctx, { filename: PAGE });
	return env;
}

function newPlanner(env, trip = {}) {
	const planner = Object.create(env.ctx.__TripPlanner.prototype);
	planner.draft_id = null;
	planner.copies = {};
	planner.renders = 0;
	planner.render = function () {
		this.renders += 1;
	};
	planner.state = {
		name: null,
		trip: Object.assign(
			{ purpose: "", company: "", start_date: "", end_date: "", travel_for_doctype: "", travel_for_name: "" },
			trip
		),
		travelers: [],
		bookings: {},
		documents: [],
		freight: [],
		stops: [],
		description_text: "",
		description_changed: false,
	};
	return planner;
}

async function pickOnPage(env, planner, name, doctype = "Project") {
	planner.state.trip.travel_for_doctype = doctype;
	planner.state.trip.travel_for_name = name;
	planner.prefill_from_job();
	if (name && ["Project", "Opportunity"].includes(doctype)) await release(env.pending, name);
}

const pageCrew = (planner) => planner.state.travelers.map((t) => `${t.employee}:${t.is_trip_lead}`);

const PAGE_TESTS = {
	async "a job fills the blanks and the save names it"() {
		const env = loadPage();
		const planner = newPlanner(env);
		await pickOnPage(env, planner, "PRJ-A");
		const t = planner.state.trip;
		assert.equal(t.purpose, "Harbor Fountain");
		assert.deepEqual([t.start_date, t.end_date], ["2099-03-09", "2099-03-10"]);
		assert.deepEqual(pageCrew(planner), ["EMP-LEAD:1", "EMP-A:0"]);
		assert.match(planner.state.description_text, /Gate code/);
		assert.equal(t.job_prefill, "Project::PRJ-A");
	},

	async "another job replaces what nobody touched"() {
		const env = loadPage();
		const planner = newPlanner(env);
		await pickOnPage(env, planner, "PRJ-A");
		await pickOnPage(env, planner, "PRJ-B");
		const t = planner.state.trip;
		assert.equal(t.purpose, "Canyon Plaza");
		assert.deepEqual([t.start_date, t.end_date], ["2099-05-01", "2099-05-02"]);
		assert.deepEqual(pageCrew(planner), ["EMP-B:1"]);
		assert.equal(planner.state.description_text, "Canyon Plaza");
		assert.equal(t.job_prefill, "Project::PRJ-B");
	},

	async "what a person changed after the fill stays"() {
		const env = loadPage();
		const planner = newPlanner(env);
		await pickOnPage(env, planner, "PRJ-A");
		planner.state.trip.purpose = "Harbor Fountain pump swap";
		planner.add_traveler({ name: "EMP-X", employee_name: "Xan" });
		planner.state.description_text = "Bring the long ladder";
		await pickOnPage(env, planner, "PRJ-B");
		assert.equal(planner.state.trip.purpose, "Harbor Fountain pump swap");
		assert.deepEqual(pageCrew(planner), ["EMP-LEAD:1", "EMP-A:0", "EMP-X:0"]);
		assert.equal(planner.state.description_text, "Bring the long ladder");
		// The days were nobody's choice, so they are the new job's.
		assert.equal(planner.state.trip.start_date, "2099-05-01");
	},

	async "what the new job lacks is taken back"() {
		const env = loadPage();
		const planner = newPlanner(env);
		await pickOnPage(env, planner, "PRJ-A");
		await pickOnPage(env, planner, "PRJ-BARE");
		const t = planner.state.trip;
		assert.deepEqual([t.start_date, t.end_date], ["", ""]);
		assert.deepEqual(planner.state.travelers, []);
		assert.equal(planner.state.description_text, "");
	},

	async "no longer tied to a job gives back the untouched fill"() {
		const env = loadPage();
		const planner = newPlanner(env);
		await pickOnPage(env, planner, "PRJ-A");
		const before = planner.renders;
		await pickOnPage(env, planner, "", "");
		const t = planner.state.trip;
		assert.deepEqual([t.purpose, t.start_date, t.end_date], ["", "", ""]);
		assert.deepEqual(planner.state.travelers, []);
		assert.equal(t.job_prefill, undefined);
		assert.ok(planner.renders > before, "the page redraws what it gave back");
	},

	async "an answer for a job no longer picked is dropped"() {
		const env = loadPage();
		const planner = newPlanner(env);
		const t = planner.state.trip;
		t.travel_for_doctype = "Project";
		t.travel_for_name = "PRJ-A";
		planner.prefill_from_job();
		t.travel_for_name = "PRJ-B";
		planner.prefill_from_job();
		await release(env.pending, "PRJ-B");
		await release(env.pending, "PRJ-A");
		assert.equal(t.purpose, "Canyon Plaza");
		assert.deepEqual(pageCrew(planner), ["EMP-B:1"]);
	},

	async "a save while a new job's answer is on its way names no job"() {
		const env = loadPage();
		const planner = newPlanner(env);
		await pickOnPage(env, planner, "PRJ-A");
		planner.state.trip.travel_for_name = "PRJ-B";
		planner.prefill_from_job();
		assert.equal(planner.state.trip.job_prefill, undefined);
		await release(env.pending, "PRJ-B");
		assert.equal(planner.state.trip.job_prefill, "Project::PRJ-B");
	},

	async "the save carries the marker"() {
		const source = fs.readFileSync(PAGE, "utf8");
		const payload = source.slice(source.indexOf("\tpayload() {"), source.indexOf("\tpayload() {") + 400);
		assert.match(payload, /const trip = Object\.assign\(\{\}, s\.trip\);/, "payload sends the whole trip object");
	},
};

let failed = 0;
for (const [suite, tests] of [
	["form", FORM_TESTS],
	["page", PAGE_TESTS],
]) {
	for (const [name, fn] of Object.entries(tests)) {
		try {
			await fn();
			console.log(`ok   ${suite}: ${name}`);
		} catch (err) {
			failed += 1;
			console.log(`FAIL ${suite}: ${name}\n     ${err && err.stack ? err.stack.split("\n").slice(0, 4).join("\n     ") : err}`);
		}
	}
}
if (failed) {
	console.log(`\n${failed} failed`);
	process.exit(1);
}
console.log("\nall passed");
