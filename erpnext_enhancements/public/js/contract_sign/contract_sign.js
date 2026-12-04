/* Public contract signing page (/contract-sign).
 *
 * Boot data arrives as window.CS_BOOT — an explicit server-side allowlist, never
 * a config endpoint. The recipient address is only ever present here masked.
 *
 * Signing starts with a code the server emails to the address on file
 * (esign.portal.send_signing_code). Until it is entered (verify_signing_code) the
 * agreement on screen is a preview with the client's address masked and the form is
 * hidden; the answer to a right code carries the agreement as stored, which replaces
 * the preview before any initials box is wired up.
 *
 * The CSRF header is sent ONLY when the server handed us a token. A Guest
 * session has none (validation short-circuits server-side), but a logged-in
 * staff member previewing this page does, and omitting it there is a hard 400.
 */
(function () {
	"use strict";

	var BOOT = window.CS_BOOT || {};
	var sid = null;
	var mode = "Typed";
	var strokes = 0;
	var pad = null;
	var ctx = null;
	var turnstileToken = null;

	function $(id) {
		return document.getElementById(id);
	}

	function post(method, body) {
		var headers = { "Content-Type": "application/json" };
		if (BOOT.csrf_token) headers["X-Frappe-CSRF-Token"] = BOOT.csrf_token;
		return fetch("/api/method/" + method, {
			method: "POST",
			headers: headers,
			body: JSON.stringify(body || {}),
		})
			.then(function (r) {
				return r.json().catch(function () {
					return {};
				});
			})
			.then(function (payload) {
				return payload.message || {};
			});
	}

	function showError(text) {
		var box = $("cs-error");
		if (!box) return;
		box.textContent = text;
		box.hidden = !text;
	}

	/* ---------------------------------------------------------------- mode */

	function setMode(next) {
		mode = next;
		var typed = next === "Typed";
		$("cs-mode-typed").classList.toggle("is-active", typed);
		$("cs-mode-drawn").classList.toggle("is-active", !typed);
		$("cs-mode-typed").setAttribute("aria-selected", String(typed));
		$("cs-mode-drawn").setAttribute("aria-selected", String(!typed));
		$("cs-typed-pane").hidden = !typed;
		$("cs-drawn-pane").hidden = typed;
		if (!typed && pad) sizePad();
	}

	function signedName() {
		var el = mode === "Typed" ? $("cs-signed-name") : $("cs-signed-name-drawn");
		return (el && el.value ? el.value : "").trim();
	}

	/* ------------------------------------------------------------ signature */

	function sizePad() {
		// Scale the backing store by devicePixelRatio: without it the exported
		// PNG is a blurry mess at print resolution.
		var ratio = window.devicePixelRatio || 1;
		var rect = pad.getBoundingClientRect();
		if (!rect.width) return;
		var w = Math.round(rect.width * ratio);
		var h = Math.round(rect.height * ratio);

		// Assigning width/height resets the bitmap even when the value is
		// unchanged. Without this guard every resize event — an Android URL bar
		// collapsing on scroll, a rotation, a desktop zoom — and every
		// Draw/Type/Draw toggle silently erased a signature the customer had
		// already drawn, and they were told to draw one they could still see.
		if (ctx && pad.width === w && pad.height === h) return;

		var previous = null;
		if (ctx && strokes && pad.width && pad.height) {
			previous = document.createElement("canvas");
			previous.width = pad.width;
			previous.height = pad.height;
			previous.getContext("2d").drawImage(pad, 0, 0);
		}

		pad.width = w;
		pad.height = h;
		ctx = pad.getContext("2d");
		ctx.scale(ratio, ratio);
		ctx.lineWidth = 2;
		ctx.lineCap = "round";
		ctx.lineJoin = "round";
		ctx.strokeStyle = "#111";
		if (previous) {
			// Redraw in CSS pixels — the context is already scaled by ratio.
			ctx.drawImage(previous, 0, 0, rect.width, rect.height);
		}
	}

	function setupPad() {
		pad = $("cs-pad");
		if (!pad) return;
		sizePad();
		window.addEventListener("resize", sizePad);

		var drawing = false;
		function pos(event) {
			var rect = pad.getBoundingClientRect();
			return { x: event.clientX - rect.left, y: event.clientY - rect.top };
		}
		pad.addEventListener("pointerdown", function (event) {
			drawing = true;
			strokes += 1;
			pad.setPointerCapture(event.pointerId);
			var p = pos(event);
			ctx.beginPath();
			ctx.moveTo(p.x, p.y);
			event.preventDefault();
		});
		pad.addEventListener("pointermove", function (event) {
			if (!drawing) return;
			var p = pos(event);
			ctx.lineTo(p.x, p.y);
			ctx.stroke();
			event.preventDefault();
		});
		["pointerup", "pointercancel", "pointerleave"].forEach(function (name) {
			pad.addEventListener(name, function () {
				drawing = false;
			});
		});
		$("cs-clear").addEventListener("click", function () {
			ctx.clearRect(0, 0, pad.width, pad.height);
			strokes = 0;
		});
	}

	/* Trim to the ink bounding box so the PDF doesn't get a mostly-empty image. */
	function trimmedSignature() {
		if (!pad || !strokes) return "";
		return trimInk(pad);
	}

	function trimInk(canvas) {
		var w = canvas.width;
		var h = canvas.height;
		var data = canvas.getContext("2d").getImageData(0, 0, w, h).data;
		var minX = w;
		var minY = h;
		var maxX = -1;
		var maxY = -1;
		for (var y = 0; y < h; y++) {
			for (var x = 0; x < w; x++) {
				if (data[(y * w + x) * 4 + 3] > 8) {
					if (x < minX) minX = x;
					if (x > maxX) maxX = x;
					if (y < minY) minY = y;
					if (y > maxY) maxY = y;
				}
			}
		}
		if (maxX < 0) return ""; // nothing actually drawn
		var pad2 = 6;
		minX = Math.max(0, minX - pad2);
		minY = Math.max(0, minY - pad2);
		maxX = Math.min(w - 1, maxX + pad2);
		maxY = Math.min(h - 1, maxY + pad2);
		var out = document.createElement("canvas");
		out.width = maxX - minX + 1;
		out.height = maxY - minY + 1;
		out.getContext("2d").drawImage(canvas, minX, minY, out.width, out.height, 0, 0, out.width, out.height);
		return out.toDataURL("image/png");
	}

	/* -------------------------------------------------------------- initials */

	/* The agreement marks each clause the client must initial with a box
	 * (<span class="ct-initial" data-initial="renewal" data-label="…">, from the
	 * template's initial() helper). Each box is tapped and drawn on its own pad,
	 * which starts empty every time — including a redo — so no set of initials is
	 * ever a copy of another, and the server refuses two identical drawings.
	 *
	 * The pad is an overlay, not a screen: like everything else here it adds no
	 * history entry, and closes with its own buttons or Escape. */
	var initialBoxes = [];
	var activeInitial = null;
	var ipad = null;
	var ictx = null;
	var istrokes = 0;

	function setupInitials() {
		var agreement = $("cs-agreement");
		if (!agreement || !agreement.querySelectorAll) return;
		var nodes = agreement.querySelectorAll(".ct-initial[data-initial]");
		var seen = {};
		for (var i = 0; i < nodes.length; i++) {
			var el = nodes[i];
			var key = el.getAttribute("data-initial");
			if (!key || seen[key] || el.classList.contains("is-signed")) continue;
			seen[key] = true;
			var box = { key: key, label: el.getAttribute("data-label") || "", el: el, image: "" };
			el.classList.add("is-pending");
			el.setAttribute("role", "button");
			el.setAttribute("tabindex", "0");
			el.setAttribute("aria-label", "Initial: " + (box.label || key));
			el.addEventListener("click", openInitial.bind(null, box));
			el.addEventListener("keydown", initialKey.bind(null, box));
			initialBoxes.push(box);
		}
		if (!initialBoxes.length) return;

		$("cs-initials").hidden = false;
		$("cs-initials-next").addEventListener("click", goToNextInitial);
		$("cs-initial-apply").addEventListener("click", applyInitial);
		$("cs-initial-cancel").addEventListener("click", closeInitial);
		$("cs-initial-clear").addEventListener("click", function () {
			if (ictx) ictx.clearRect(0, 0, ipad.width, ipad.height);
			istrokes = 0;
		});
		document.addEventListener("keydown", function (event) {
			if (event.key === "Escape" && activeInitial) closeInitial();
		});
		setupInitialPad();
		updateInitialsProgress();
	}

	function initialKey(box, event) {
		if (event.key === "Enter" || event.key === " ") {
			event.preventDefault();
			openInitial(box);
		}
	}

	function setupInitialPad() {
		ipad = $("cs-initial-pad");
		if (!ipad) return;
		var drawing = false;
		function pos(event) {
			var rect = ipad.getBoundingClientRect();
			return { x: event.clientX - rect.left, y: event.clientY - rect.top };
		}
		ipad.addEventListener("pointerdown", function (event) {
			drawing = true;
			istrokes += 1;
			ipad.setPointerCapture(event.pointerId);
			var p = pos(event);
			ictx.beginPath();
			ictx.moveTo(p.x, p.y);
			event.preventDefault();
		});
		ipad.addEventListener("pointermove", function (event) {
			if (!drawing) return;
			var p = pos(event);
			ictx.lineTo(p.x, p.y);
			ictx.stroke();
			event.preventDefault();
		});
		["pointerup", "pointercancel", "pointerleave"].forEach(function (name) {
			ipad.addEventListener(name, function () {
				drawing = false;
			});
		});
	}

	/* Size the pad for this screen and wipe it. Called every time the overlay
	 * opens, so every set of initials starts from an empty pad. */
	function resetInitialPad() {
		var ratio = window.devicePixelRatio || 1;
		var rect = ipad.getBoundingClientRect();
		ipad.width = Math.round((rect.width || 300) * ratio);
		ipad.height = Math.round((rect.height || 140) * ratio);
		ictx = ipad.getContext("2d");
		ictx.scale(ratio, ratio);
		ictx.lineWidth = 2;
		ictx.lineCap = "round";
		ictx.lineJoin = "round";
		ictx.strokeStyle = "#111";
		istrokes = 0;
	}

	function openInitial(box) {
		activeInitial = box;
		$("cs-initial-what").textContent = box.label ? "Initialing: " + box.label : "";
		$("cs-initial-error").hidden = true;
		$("cs-initial-modal").hidden = false;
		resetInitialPad();
	}

	function closeInitial(moving_on) {
		$("cs-initial-modal").hidden = true;
		var box = activeInitial;
		activeInitial = null;
		// After a cancel, focus returns to the box; after an apply, advanceFrom moves it on.
		if (!moving_on && box && box.el.focus) box.el.focus();
	}

	function applyInitial() {
		var box = activeInitial;
		if (!box) return;
		var image = istrokes ? trimInk(ipad) : "";
		if (!image) {
			var error = $("cs-initial-error");
			error.textContent = "Draw your initials in the box first.";
			error.hidden = false;
			return;
		}
		box.image = image;
		box.el.classList.remove("is-pending");
		box.el.classList.add("is-done");
		while (box.el.firstChild) box.el.removeChild(box.el.firstChild);
		var img = document.createElement("img");
		img.className = "ct-initial-img";
		img.src = image;
		img.alt = "Your initials";
		box.el.appendChild(img);
		closeInitial(true);
		updateInitialsProgress();
		advanceFrom(box);
	}

	/* The operations manager, 2026-10-13: "when doing one initial can you have it auto scroll to the next and
	 * the next". After each set of initials the agreement scrolls to the next box still
	 * waiting, after this one in reading order (then any skipped earlier), and highlights it.
	 * It does not open the pad by itself: the client should read the clause first. Once the
	 * last box is done, it moves on to the signature. */
	function advanceFrom(box) {
		var start = initialBoxes.indexOf(box);
		var next = null;
		for (var i = start + 1; i < initialBoxes.length && !next; i++) {
			if (!initialBoxes[i].image) next = initialBoxes[i];
		}
		next = next || pendingInitials()[0];
		if (next) {
			showBox(next);
			return;
		}
		var signature = $("cs-signature");
		if (signature && signature.scrollIntoView) {
			signature.scrollIntoView({ behavior: "smooth", block: "start" });
		}
	}

	function showBox(box) {
		if (box.el.scrollIntoView) box.el.scrollIntoView({ behavior: "smooth", block: "center" });
		if (box.el.focus) box.el.focus({ preventScroll: true });
		box.el.classList.add("is-flash");
		setTimeout(function () {
			box.el.classList.remove("is-flash");
		}, 1600);
	}

	function pendingInitials() {
		return initialBoxes.filter(function (box) {
			return !box.image;
		});
	}

	function updateInitialsProgress() {
		var progress = $("cs-initials-progress");
		if (!progress) return;
		var left = pendingInitials().length;
		var done = initialBoxes.length - left;
		progress.textContent = left
			? "You have initialed " + done + " of " + initialBoxes.length + " clauses."
			: "All " + initialBoxes.length + " clauses are initialed. Thank you.";
		$("cs-initials-next").hidden = !left;
	}

	function goToNextInitial() {
		var next = pendingInitials()[0];
		if (next) showBox(next);
	}

	function collectInitials() {
		var out = {};
		initialBoxes.forEach(function (box) {
			if (box.image) out[box.key] = box.image;
		});
		return out;
	}

	/* ------------------------------------------------------------ turnstile */

	var turnstileRendered = false;

	function startTurnstile() {
		var host = $("cs-turnstile");
		// Guarded: the immediate call and the poll below are not mutually
		// exclusive on a warm cache, and Cloudflare refuses a second render.
		if (turnstileRendered || !host || !BOOT.turnstile_sitekey || !window.turnstile) return;
		turnstileRendered = true;
		window.turnstile.render(host, {
			sitekey: BOOT.turnstile_sitekey,
			action: BOOT.turnstile_action || "contract-sign",
			callback: function (token) {
				turnstileToken = token;
				begin();
			},
			"expired-callback": function () {
				turnstileToken = null;
				window.turnstile.reset();
			},
			"error-callback": function () {
				// The widget itself failed. Open the session without a token: whether
				// that is acceptable is the server's call, from its own settings.
				widgetUnavailable();
			},
		});
	}

	function widgetUnavailable() {
		if (sid) return;
		turnstileToken = null;
		begin();
	}

	function resetChallenge() {
		turnstileToken = null;
		if (turnstileRendered && window.turnstile) window.turnstile.reset();
	}

	var opening = null; // a begin_signing call in flight, so a tap meanwhile waits for it

	function begin() {
		opening = post("erpnext_enhancements.project_enhancements.esign.portal.begin_signing", {
			ref: BOOT.ref,
			turnstile_token: turnstileToken,
			esign_sid: sid,
		}).then(
			function (result) {
				opening = null;
				if (result.esign_sid) sid = result.esign_sid;
				return result;
			},
			function (error) {
				opening = null;
				throw error;
			}
		);
		return opening;
	}

	function session() {
		return sid ? Promise.resolve({}) : opening || begin();
	}

	/* ------------------------------------------------------------ the code */

	var unlocked = false;

	function codeError(text) {
		var box = $("cs-code-error");
		if (!box) return;
		box.textContent = text || "";
		box.hidden = !text;
	}

	function codeNote(text) {
		var note = $("cs-code-note");
		if (note) note.textContent = text || "";
	}

	function setCodeButtons(disabled) {
		["cs-code-send", "cs-code-resend", "cs-code-verify"].forEach(function (id) {
			var button = $(id);
			if (button) button.disabled = disabled;
		});
	}

	/* A refusal from either code call. `restart`: the server has no session for us any
	 * more (the cache is cleared on every deploy), so open a new one and let the customer
	 * ask for a new code. `retry_captcha`: the bot check has to be done again. */
	function codeRefused(result) {
		codeError((result && result.error) || "Something went wrong. Please try again.");
		if (result && result.restart) {
			sid = null;
			if (turnstileRendered && window.turnstile) resetChallenge(); // its callback opens the session
			else begin();
		} else if (result && result.retry_captcha) {
			resetChallenge();
		}
	}

	function sendCode() {
		codeError("");
		if (!sid && !opening && BOOT.turnstile_sitekey && turnstileRendered && !turnstileToken) {
			codeError("Please finish the security check above, then ask for the code.");
			return;
		}
		setCodeButtons(true);
		var ready = session();
		ready
			.then(function () {
				return post("erpnext_enhancements.project_enhancements.esign.portal.send_signing_code", {
					esign_sid: sid,
				});
			})
			.then(function (result) {
				setCodeButtons(false);
				if (result && result.ok) {
					$("cs-code-send").hidden = true;
					$("cs-code-form").hidden = false;
					codeNote(
						"We sent a code to " + (result.sent_to || BOOT.signer_email_hint || "your email") +
							". It works for " + (result.minutes || BOOT.code_minutes || 10) + " minutes."
					);
					var field = $("cs-code");
					if (field) {
						field.value = "";
						field.focus();
					}
					return;
				}
				codeRefused(result);
			})
			.catch(function () {
				setCodeButtons(false);
				codeError("Something went wrong. Please try again.");
			});
	}

	function verifyCode(event) {
		if (event) event.preventDefault();
		codeError("");
		var code = ($("cs-code").value || "").replace(/[\s-]/g, "");
		if (!/^[0-9]{6}$/.test(code)) {
			codeError("Enter the 6-digit code from the email.");
			$("cs-code").focus();
			return;
		}
		setCodeButtons(true);
		var ready = session();
		ready
			.then(function () {
				return post("erpnext_enhancements.project_enhancements.esign.portal.verify_signing_code", {
					esign_sid: sid,
					code: code,
				});
			})
			.then(function (result) {
				setCodeButtons(false);
				if (result && result.ok) {
					unlock(result.agreement_html);
					return;
				}
				codeRefused(result);
			})
			.catch(function () {
				setCodeButtons(false);
				codeError("Something went wrong. Please try again.");
			});
	}

	/* The code was right: the agreement as stored replaces the masked preview, and the
	 * signing form appears. Initials, the pad and the read-to-the-end cue are wired only
	 * now, on the agreement that will be signed. No history entry: a swap in place. */
	function unlock(html) {
		var agreement = $("cs-agreement");
		if (html && agreement) agreement.innerHTML = html;
		$("cs-verify").hidden = true;
		$("cs-locked").hidden = true;
		$("cs-verified").hidden = false;
		$("cs-form").hidden = false;
		if (unlocked) return;
		unlocked = true;
		setupPad();
		setupInitials();
		// Reading to the end emphasises the primary action but never gates it —
		// a hard scroll gate is theatre and breaks screen readers.
		if (agreement && "IntersectionObserver" in window) {
			var sentinel = document.createElement("div");
			agreement.appendChild(sentinel);
			new IntersectionObserver(function (entries) {
				if (entries[0].isIntersecting) $("cs-submit").classList.add("is-ready");
			}).observe(sentinel);
		}
	}

	/* The server says this session has no verified code (a resend replaced the link it
	 * was entered for, say): back to the code step. */
	function relock() {
		$("cs-verified").hidden = true;
		$("cs-verify").hidden = false;
		$("cs-code-send").hidden = false;
		$("cs-code-form").hidden = true;
		codeNote("");
		goToCode();
	}

	function goToCode() {
		var step = $("cs-verify");
		if (step && step.scrollIntoView) step.scrollIntoView({ behavior: "smooth", block: "start" });
		var send = $("cs-code-send");
		var field = $("cs-code");
		if (field && !$("cs-code-form").hidden) field.focus();
		else if (send && send.focus) send.focus();
	}

	/* ----------------------------------------------------------------- flow */

	function submit(event) {
		event.preventDefault();
		showError("");
		var button = $("cs-submit");
		button.disabled = true;

		var name = signedName();
		if (!name) {
			showError("Enter your full name as your signature.");
			button.disabled = false;
			return;
		}
		var image = mode === "Drawn" ? trimmedSignature() : "";
		if (mode === "Drawn" && !image) {
			showError("Draw your signature in the box, or switch to typing it.");
			button.disabled = false;
			return;
		}
		var missing = pendingInitials().length;
		if (missing) {
			showError(
				"Please initial every marked clause in the agreement: " + missing + " still to do."
			);
			goToNextInitial();
			button.disabled = false;
			return;
		}

		var ready = sid ? Promise.resolve({}) : begin();
		ready
			.then(function () {
				return post("erpnext_enhancements.project_enhancements.esign.portal.sign_contract", {
					esign_sid: sid,
					signature_mode: mode,
					signed_name: name,
					signature_image: image,
					signed_title: ($("cs-title").value || "").trim(),
					agree: $("cs-agree").checked ? 1 : 0,
					initials: JSON.stringify(collectInitials()),
				});
			})
			.then(function (result) {
				if (result && result.ok) {
					$("cs-form").hidden = true;
					$("cs-agreement").hidden = true;
					$("cs-verified").hidden = true;
					$("cs-done").hidden = false;
					// Offered only now, after the contract is executed and committed.
					if (result.autopay && result.autopay.offer) {
						$("cs-autopay").hidden = false;
					}
					window.scrollTo(0, 0);
					return;
				}
				showError((result && result.error) || "Something went wrong. Please try again.");
				if (result && result.retry_captcha) resetChallenge();
				if (result && result.code_required) relock();
				button.disabled = false;
			})
			.catch(function () {
				showError("Something went wrong. Please try again.");
				button.disabled = false;
			});
	}

	function decline() {
		// Reachable only once the code is entered: the button is in the form, which is
		// hidden until then, and the server asks for the same verified code.
		if (!window.confirm("Let us know you don't want to sign this agreement?")) return;
		var reason = window.prompt("Anything you'd like us to know? (optional)") || "";
		var ready = sid ? Promise.resolve({}) : begin();
		ready
			.then(function () {
				return post("erpnext_enhancements.project_enhancements.esign.portal.decline_contract", {
					esign_sid: sid,
					reason: reason,
				});
			})
			.then(function (result) {
				if (result && result.ok) {
					// In place, like signing. Declining retires the link, so a reload
					// could only say "This link isn't available", never "declined".
					$("cs-form").hidden = true;
					$("cs-agreement").hidden = true;
					$("cs-verified").hidden = true;
					$("cs-declined").hidden = false;
					window.scrollTo(0, 0);
					return;
				}
				showError((result && result.error) || "Something went wrong. Please try again.");
				if (result && result.code_required) relock();
			});
	}

	/* ------------------------------------------------- autopay, after Back */

	/* "Save a card" leaves for Stripe's own page. Back from there reloads this
	 * link, which by then says "Already signed", and the enrolment just left had
	 * no way back in: the server hands out one Stripe link per request, and never
	 * from the link alone. So the one it handed this tab is kept for this tab:
	 * sessionStorage (never sent anywhere, gone with the tab), filed under a
	 * fingerprint of the ref rather than the ref itself, and offered again only
	 * while the server says the enrolment is unfinished (BOOT.autopay_resumable).
	 * No history entry is added anywhere on this page: the executed form must
	 * never come back, so signing and declining swap in place. */
	var CHECKOUT_KEY = "cs_autopay_checkout";
	var CHECKOUT_TTL_MS = 23 * 60 * 60 * 1000; // Stripe expires the session at 24 hours

	function refPrint() {
		// FNV-1a: an identity check between two pages of one tab, not a secret.
		var text = String(BOOT.ref || "");
		var hash = 0x811c9dc5;
		for (var i = 0; i < text.length; i++) {
			hash ^= text.charCodeAt(i);
			hash = Math.imul(hash, 0x01000193) >>> 0;
		}
		return hash.toString(16);
	}

	function rememberCheckout(url) {
		try {
			window.sessionStorage.setItem(
				CHECKOUT_KEY,
				JSON.stringify({ ref: refPrint(), url: url, at: Date.now() })
			);
		} catch (e) {
			// Private mode or storage off: Back simply cannot offer it again.
		}
	}

	function savedCheckout() {
		try {
			var saved = JSON.parse(window.sessionStorage.getItem(CHECKOUT_KEY) || "null");
			if (
				saved &&
				saved.ref === refPrint() &&
				typeof saved.url === "string" &&
				saved.url.indexOf("https://") === 0 &&
				Date.now() - saved.at < CHECKOUT_TTL_MS
			) {
				return saved.url;
			}
		} catch (e) {
			// Unreadable is the same as absent.
		}
		return null;
	}

	function forgetCheckout() {
		try {
			window.sessionStorage.removeItem(CHECKOUT_KEY);
		} catch (e) {
			// Nothing to forget.
		}
	}

	function startAutopay() {
		var button = $("cs-autopay-start");
		// A page the browser kept in memory, shown again by Back from Stripe: the link
		// this tab was given still works, and asking again only gets "already started".
		var kept = savedCheckout();
		if (kept) {
			window.location.href = kept;
			return;
		}
		button.disabled = true;
		post("erpnext_enhancements.project_enhancements.esign.portal.start_autopay", {
			esign_sid: sid,
		})
			.then(function (result) {
				if (result && result.ok && result.checkout_url) {
					rememberCheckout(result.checkout_url);
					window.location.href = result.checkout_url;
					return;
				}
				// Never an error on a page that has just executed a contract.
				$("cs-autopay-note").hidden = false;
				button.disabled = true;
			})
			.catch(function () {
				$("cs-autopay-note").hidden = false;
			});
	}

	function skipAutopay() {
		$("cs-autopay").hidden = true;
		post("erpnext_enhancements.project_enhancements.esign.portal.decline_autopay", {
			esign_sid: sid,
		});
	}

	function freshLink() {
		var button = $("cs-fresh");
		if (button) button.disabled = true;
		post("erpnext_enhancements.project_enhancements.esign.portal.request_fresh_link", {
			ref: BOOT.ref,
		}).then(function () {
			var note = $("cs-fresh-done");
			if (note) note.hidden = false;
		});
	}

	/* ----------------------------------------------------------------- init */

	// Restored from the back-forward cache by Back from Stripe (the page is
	// no-store, so this is rare): "Save a card" was disabled on the way out, and
	// nothing else would ever enable it again.
	window.addEventListener("pageshow", function (event) {
		if (!event.persisted) return;
		var start = $("cs-autopay-start");
		var offer = $("cs-autopay");
		if (!start || !offer || offer.hidden || !start.disabled) return;
		if (savedCheckout()) start.disabled = false;
		else $("cs-autopay-note").hidden = false;
	});

	document.addEventListener("DOMContentLoaded", function () {
		var fresh = $("cs-fresh");
		if (fresh) fresh.addEventListener("click", freshLink);

		var autopayStart = $("cs-autopay-start");
		if (autopayStart) autopayStart.addEventListener("click", startAutopay);
		var autopaySkip = $("cs-autopay-skip");
		if (autopaySkip) autopaySkip.addEventListener("click", skipAutopay);

		// "Already signed", reached by Back from Stripe's card page.
		var resume = $("cs-autopay-resume");
		if (resume) {
			if (BOOT.autopay_resumable && savedCheckout()) {
				resume.hidden = false;
				$("cs-autopay-resume-start").addEventListener("click", function () {
					var url = savedCheckout();
					if (url) window.location.href = url;
				});
				$("cs-autopay-resume-skip").addEventListener("click", function () {
					forgetCheckout();
					resume.hidden = true;
				});
			} else if (!BOOT.autopay_resumable) {
				forgetCheckout(); // finished, or never started: nothing to go back to
			}
		}

		var form = $("cs-form");
		if (!form) return; // a notice state — nothing else to wire up

		$("cs-mode-typed").addEventListener("click", function () {
			setMode("Typed");
		});
		$("cs-mode-drawn").addEventListener("click", function () {
			setMode("Drawn");
		});
		$("cs-signed-name").addEventListener("input", function (event) {
			$("cs-preview").textContent = event.target.value;
		});
		// The pad, the initials and the read-to-the-end cue are wired by unlock(), once
		// the code is entered and the agreement as stored is on screen.
		form.addEventListener("submit", submit);
		$("cs-decline").addEventListener("click", decline);

		$("cs-code-send").addEventListener("click", sendCode);
		$("cs-code-resend").addEventListener("click", sendCode);
		$("cs-code-form").addEventListener("submit", verifyCode);
		$("cs-locked-go").addEventListener("click", goToCode);

		if (BOOT.turnstile_sitekey) {
			if (window.turnstile) startTurnstile();
			var poll = setInterval(function () {
				if (window.turnstile) {
					clearInterval(poll);
					startTurnstile();
				}
			}, 250);
			setTimeout(function () {
				clearInterval(poll);
				// challenges.cloudflare.com never loaded (blocked, offline, outage).
				// Open the session without a token; the server decides from its own
				// settings whether the code may be sent.
				if (!window.turnstile) widgetUnavailable();
			}, 10000);
		} else {
			// No keys configured: open the session anyway so signing still works.
			begin();
		}
	});
})();
