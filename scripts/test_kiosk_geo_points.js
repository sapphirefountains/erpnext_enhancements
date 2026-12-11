#!/usr/bin/env node
/**
 * The points the Time Kiosk's `geo.js` hands to its service worker: each one's id, and its status.
 *
 * Loads the REAL `public/js/kiosk/geo.js` into a vm context over a small fake browser (a geolocation
 * that answers on demand, a service worker that records what it is sent) and starts tracking. Plain
 * node, no runner and no npm install.
 *
 * What it pins:
 *
 *   - **every point is given a `client_id` when it is buffered**, and no two are alike. The site stores
 *     it and skips a point whose id it already holds (`api.time_kiosk.log_geolocation_batch`), which is
 *     what keeps a retried batch from being written twice;
 *   - **the id fits what the site accepts**, whichever way it was made: `crypto.randomUUID`, the
 *     `getRandomValues` fallback, or the last-resort `Math.random` one. The pattern is read from
 *     `api/time_kiosk.py`, so the two cannot drift apart. An id the site does not accept is treated as
 *     no id at all, and the retry protection is silently gone;
 *   - **the fallbacks are real UUIDs** (version 4, variant 8-b), not a clock and a guess: the site's
 *     index is unique across every phone;
 *   - **a second fix is a second id** (the worker stores each point under its id, so a repeat would
 *     overwrite the first);
 *   - **a fix taken with no connection is 'Offline Sync'**, with an id like any other. The site counts it.
 *
 * Run: node scripts/test_kiosk_geo_points.js
 */

"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..", "erpnext_enhancements");
const GEO = path.join(ROOT, "public", "js", "kiosk", "geo.js");
const SERVER = path.join(ROOT, "api", "time_kiosk.py");

let failures = 0;
let checks = 0;

function check(label, actual, expected) {
	checks += 1;
	const a = JSON.stringify(actual);
	const e = JSON.stringify(expected);
	if (a === e) {
		console.log(`  ok   ${label}`);
	} else {
		failures += 1;
		console.error(`  FAIL ${label}: got ${a}, want ${e}`);
	}
}

// The pattern the site accepts a point id by, read from its source (a char class with a length
// bound: the same text means the same thing in a Python and a JavaScript regular expression).
function serverPattern() {
	const source = fs.readFileSync(SERVER, "utf8");
	const found = /_CLIENT_ID_PATTERN\s*=\s*re\.compile\(r"([^"]+)"\)/.exec(source);
	if (!found) throw new Error("_CLIENT_ID_PATTERN not found in api/time_kiosk.py");
	return new RegExp(found[1]);
}

const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

/**
 * A fresh page around `geo.js`.
 *   crypto: 'native' (randomUUID), 'values' (getRandomValues only) or 'none' (neither)
 *   online: what navigator.onLine says
 * Returns { geo, sent, fix } — `sent` is every message the worker was handed, `fix` answers the
 * geolocation request that is waiting.
 */
function makePage({ crypto, online }) {
	const sent = [];
	const waiting = [];
	let counter = 0;

	const fakeCrypto = {};
	if (crypto === "native") {
		fakeCrypto.randomUUID = () => require("crypto").randomUUID();
		fakeCrypto.getRandomValues = (a) => require("crypto").randomFillSync(a);
	} else if (crypto === "values") {
		fakeCrypto.getRandomValues = (a) => require("crypto").randomFillSync(a);
	}

	const navigator = {
		onLine: online,
		userAgent: "test-agent",
		geolocation: {
			getCurrentPosition(ok) { waiting.push(ok); },
			watchPosition() { return 1; },
			clearWatch() {},
		},
		serviceWorker: {
			ready: Promise.resolve({ active: { postMessage: (message) => sent.push(message) } }),
			controller: null,
		},
	};
	const document = { hidden: false, visibilityState: "visible", addEventListener() {} };
	const window = { isSecureContext: true, addEventListener() {} };
	const context = {
		window,
		document,
		navigator,
		self: { crypto: crypto === "none" ? undefined : fakeCrypto },
		Date,
		Math,
		Object,
		Promise,
		Uint8Array,
		setInterval: () => 1,
		clearInterval() {},
		setTimeout: () => 1,
		clearTimeout() {},
		console,
	};
	context.window.self = context.self;
	vm.createContext(context);
	vm.runInContext(fs.readFileSync(GEO, "utf8"), context, { filename: GEO });

	const geo = window.KioskGeo;
	return {
		geo,
		sent,
		// Answer the waiting geolocation request with a fix a little further along each time.
		fix() {
			const answer = waiting.shift();
			counter += 1;
			answer({ coords: { latitude: 40.7 + counter * 0.01, longitude: -111.9, accuracy: 10, speed: null, heading: null, altitude: null } });
			return new Promise((resolve) => setImmediate(resolve));
		},
		enqueued() { return sent.filter((m) => m.type === "enqueue").map((m) => m.data); },
	};
}

async function main() {
	const accepted = serverPattern();
	check("the pattern was read from the server's source", accepted.source.length > 10, true);

	for (const crypto of ["native", "values", "none"]) {
		console.log(`\n-- ids made with crypto: ${crypto}`);
		const page = makePage({ crypto, online: true });
		page.geo.configure({ enable_tracking: 1, distance_filter_m: 1, heartbeat_seconds: 300, min_accuracy_m: 100 });
		page.geo.start("JI-0001");
		await page.fix();
		const points = page.enqueued();
		check(`a point was handed to the worker (${crypto})`, points.length >= 1, true);
		const ids = points.map((p) => p.client_id);
		check(`every point has a string client_id (${crypto})`, ids.every((i) => typeof i === "string"), true);
		check(`every id fits what the site accepts (${crypto})`, ids.every((i) => accepted.test(i)), true);
		if (crypto !== "none") {
			check(`the ids are version-4 UUIDs (${crypto})`, ids.every((i) => UUID_V4.test(i)), true);
		}
		check(`the first point is a Success fix from the heartbeat (${crypto})`, [points[0].log_status, points[0].fix_source], ["Success", "Heartbeat"]);
		page.geo.stop();
	}

	console.log("\n-- two fixes, two ids");
	{
		const page = makePage({ crypto: "values", online: true });
		page.geo.configure({ enable_tracking: 1, distance_filter_m: 1, heartbeat_seconds: 300, min_accuracy_m: 100 });
		page.geo.start("JI-0001");
		await page.fix();
		page.geo.start("JI-0002"); // another interval: stops the first, takes a fresh first fix
		await page.fix();
		const ids = page.enqueued().map((p) => p.client_id);
		check("two points were handed over", ids.length, 2);
		check("their ids differ", new Set(ids).size, 2);
	}

	console.log("\n-- a fix taken with no connection");
	{
		const page = makePage({ crypto: "native", online: false });
		page.geo.configure({ enable_tracking: 1, distance_filter_m: 1, heartbeat_seconds: 300, min_accuracy_m: 100 });
		page.geo.start("JI-0001");
		await page.fix();
		const point = page.enqueued()[0];
		check("it is tagged Offline Sync", point.log_status, "Offline Sync");
		check("and has an id the site accepts", accepted.test(point.client_id), true);
		check("and still names its interval and source", [point.job_interval, point.fix_source], ["JI-0001", "Heartbeat"]);
	}

	// Math.random is the last resort: it must still make something the site accepts and distinct.
	console.log("\n-- the last-resort ids are distinct");
	{
		const page = makePage({ crypto: "none", online: true });
		page.geo.configure({ enable_tracking: 1, distance_filter_m: 1, heartbeat_seconds: 300, min_accuracy_m: 100 });
		for (let n = 0; n < 40; n += 1) {
			page.geo.start("JI-" + n); // each start takes a fresh first fix
			await page.fix();
		}
		const ids = page.enqueued().map((p) => p.client_id);
		check("forty points, forty ids", [ids.length, new Set(ids).size], [40, 40]);
	}

	console.log(`\n${checks - failures}/${checks} checks passed`);
	process.exit(failures ? 1 : 0);
}

main().catch((err) => {
	console.error(err);
	process.exit(1);
});
