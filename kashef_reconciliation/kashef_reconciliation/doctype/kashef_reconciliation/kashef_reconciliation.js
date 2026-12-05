// Copyright (c) 2026, KCSC and contributors
// For license information, please see license.txt

// Phase 1 review UI on the standard form. The items grid is read-only: no
// add, delete, move or inline edit. Each review action is a button in the row's
// own form (click a row) and calls a whitelisted endpoint in api.py; the
// controller rejects any other change to items.
// RTL: no CSS here at all. Number and date cells get dir="ltr" as an HTML
// attribute, because rtlcss would flip a CSS `direction: ltr` on an RTL site.

const RESULT_COLORS = {
	Matched: "green",
	"Matched with Differences": "orange",
	"Suggested Match": "blue",
	"Only on Supplier Statement": "red",
	"Only in Our Books": "yellow",
	Excluded: "gray",
};
const LTR_FIELDS = [
	"invoice_no",
	"s_amount",
	"o_amount",
	"s_invoice_no",
	"o_invoice_no",
	"s_date",
	"o_date",
	"amount_diff",
	"date_diff_days",
];
const API = "kashef_reconciliation.api.";

// Reason codes in words, in the user's language. The labels come from the
// server (onload), the same ones the chat summary uses; codes never reach the
// user.
function reason_labels(frm, row) {
	const labels = (frm.doc.__onload && frm.doc.__onload.reason_labels) || {};
	const codes = [
		...(row.diff_flags || "").split(","),
		...(row.reason_code || "").split(","),
	].filter(Boolean);
	return [...new Set(codes)].map((c) => labels[c] || c);
}

frappe.ui.form.on("Kashef Reconciliation", {
	setup(frm) {
		frm.kashef_filter = "review";
	},

	onload(frm) {
		guard_submit(frm);
		clear_default_company(frm);
		if (frm.kashef_realtime) return;
		frm.kashef_realtime = (data) => on_progress(frm, data);
		frappe.realtime.on("kashef_recon_progress", frm.kashef_realtime);
	},

	refresh(frm) {
		release_stale_row_freeze();
		guard_submit(frm);
		render_summary(frm);
		render_filter(frm);
		wrap_grid_refresh(frm);
		decorate_grid(frm);
		if (frm.is_new()) return;

		if (frm.doc.docstatus === 0) {
			frm.add_custom_button(__("Read Files"), () =>
				call(
					frm,
					"read_files",
					{ reconciliation: frm.doc.name },
					__("Reading files…")
				).then(() =>
					frappe.show_alert({
						message: __("Files sent for reading. Matching runs when both are ready."),
						indicator: "blue",
					})
				)
			);
			frm.add_custom_button(__("Run Reconciliation"), () => run_reconciliation(frm));
			if (year_rows(frm).length) {
				frm.add_custom_button(__("Fix Year"), () => fix_year_dialog(frm));
			}
		}
		["supplier_statement", "our_statement"].forEach((field) => {
			if (frm.doc[field]) {
				frm.add_custom_button(
					field === "supplier_statement"
						? __("Supplier Statement")
						: __("Our Books Statement"),
					() => frappe.set_route("Form", "Kashef Statement", frm.doc[field]),
					__("Open")
				);
			}
		});
	},
});

// Review actions live in the row form: the grid is read-only, so rows can't be
// selected with checkboxes.
frappe.ui.form.on("Kashef Reconciliation Item", {
	form_render(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		const grid_row = frm.fields_dict.items.grid.grid_rows_by_docname[cdn];
		if (!grid_row || !grid_row.grid_form) return;
		const $wrapper = $(grid_row.grid_form.wrapper);
		$wrapper.find(".kashef-row-actions").remove();
		const $bar = $('<div class="kashef-row-actions mb-3"></div>').prependTo(
			$wrapper.find(".grid-form-body").first().length
				? $wrapper.find(".grid-form-body").first()
				: $wrapper
		);
		const button = (label, fn, cls = "btn-default") =>
			$(`<button type="button" class="btn btn-xs ${cls} mr-2"></button>`)
				.text(label)
				.on("click", fn)
				.appendTo($bar);

		$wrapper.find(".kashef-row-details").remove();
		$(row_details_html(frm, row)).insertAfter($bar);
		// The handwriting next to the values (services/crops.py); removed when
		// the line has no crop (a spreadsheet row, or read before crops existed).
		$wrapper.find(".kashef-line-crop").remove();
		if (row.supplier_line_ref && frm.doc.supplier_statement) {
			const url =
				"/api/method/" +
				API +
				"line_crop?" +
				$.param({ statement: frm.doc.supplier_statement, line: row.supplier_line_ref });
			$(`<div class="kashef-line-crop mb-3">
				<div class="text-muted small mb-1">${__(
					"Supplier statement, approximate crop: the line is near the middle."
				)}</div>
				<img src="${url}" style="max-width:100%;border:1px solid var(--border-color)"
					onerror="this.closest('.kashef-line-crop').remove()">
			</div>`).insertAfter($bar);
		}

		// Every action closes the row form first. On poc, Confirm left the form
		// open while the "Needs Review" filter hid its (now decided) row, so the
		// form's dark backdrop stayed and the page looked frozen until a reload.
		const act = (fn) => () => {
			$bar.find("button").prop("disabled", true);
			close_row_form(frm, cdn);
			fn();
		};
		if (row.supplier_line_ref) button(__("View Source Page"), () => view_source(frm, row));
		if (frm.doc.docstatus !== 0) return;
		if (row.review_decision === "Excluded") {
			button(
				__("Include Again"),
				act(() => include(frm, row)),
				"btn-primary"
			);
			return;
		}
		if (row.review_decision === "Pending") {
			button(
				__("Correct"),
				act(() => correct_dialog(frm, row)),
				"btn-primary"
			);
			button(
				__("Confirm"),
				act(() => confirm_dialog(frm, row))
			);
			if (row.supplier_line_ref && row.our_line_ref)
				button(
					__("Reject Pair"),
					act(() => reject_dialog(frm, row))
				);
		}
		button(
			__("Exclude"),
			act(() => exclude_dialog(frm, row))
		);
	},
});

// Safety net. Frappe's row form puts a counted dark backdrop over the page
// (frappe.dom.freeze "grid-form"); if the row it belongs to is rebuilt or hidden
// while open, hide_form() never runs and the page stays covered until a reload
// (reported on poc after Confirm). Whenever no row form is open, such a
// backdrop is stale: release it. Other freezes (a running request) are left alone.
function release_stale_row_freeze() {
	setTimeout(() => {
		const $freeze = $("#freeze");
		if (!$freeze.length || !$freeze.hasClass("grid-form")) return;
		if ($(".grid-row-open:visible").length) return;
		while (frappe.dom.freeze_count) frappe.dom.unfreeze();
		$("#freeze").remove();
		if (window.cur_frm) cur_frm.cur_grid = null;
	}, 300);
}

function close_row_form(frm, cdn) {
	const grid_row = frm.fields_dict.items.grid.grid_rows_by_docname[cdn];
	if (grid_row && grid_row.grid_form && grid_row.wrapper.hasClass("grid-row-open"))
		grid_row.toggle_view(false);
}

function call(frm, method, args, message) {
	return frappe
		.call({ method: API + method, args, freeze: true, freeze_message: message })
		.then((r) => frm.reload_doc().then(() => r));
}

// Always say what happened: a re-run that changed nothing used to look like
// the button had done nothing.
function run_reconciliation(frm) {
	call(frm, "run_reconciliation", { reconciliation: frm.doc.name }, __("Matching…")).then(
		(r) => {
			const m = (r && r.message) || {};
			const pending = cint((m.counts || {}).pending_review);
			let message;
			if (m.not_ready) {
				message = __("Both statements must be read before matching. Status: {0}", [
					__(m.status || ""),
				]);
			} else if (m.changed) {
				message = __("Matching updated. {0} rows pending review.", [pending]);
			} else {
				message = __("Matching re-run: nothing changed. {0} rows pending review.", [
					pending,
				]);
			}
			frappe.show_alert({ message, indicator: m.not_ready ? "orange" : "green" }, 7);
		}
	);
}

// No Submit (and no "Submit this document to confirm") while rows are pending.
// The server refuses it too (before_submit); this keeps the form from offering it.
function guard_submit(frm) {
	if (!frm.toolbar || frm.toolbar.__kashef_guarded) return;
	const pending = () => frm.doc.docstatus === 0 && cint(frm.doc.pending_review_count) > 0;
	const can_submit = frm.toolbar.can_submit.bind(frm.toolbar);
	frm.toolbar.can_submit = () => !pending() && can_submit();
	const show_submit_message = frm.show_submit_message.bind(frm);
	frm.show_submit_message = () => {
		if (!pending()) show_submit_message();
	};
	frm.toolbar.__kashef_guarded = true;
	frm.toolbar.set_primary_action();
}

function on_progress(frm, data) {
	if (!data || frm.is_new()) return;
	const mine =
		(data.doctype === "Kashef Reconciliation" && data.name === frm.doc.name) ||
		(data.doctype === "Kashef Statement" &&
			[frm.doc.supplier_statement, frm.doc.our_statement].includes(data.name));
	if (!mine) return;
	if (data.percent != null && !["done", "failed"].includes(data.stage)) {
		frm.dashboard.show_progress(__("Reading {0}", [data.name]), data.percent, __(data.stage));
		return;
	}
	frm.dashboard.hide_progress();
	frm.reload_doc();
}

// ---------------------------------------------------------------- summary

function ltr(html) {
	return `<span dir="ltr">${html}</span>`;
}

// The currency's own precision (JOD = 3), as in the grid.
function money(frm, value) {
	return ltr(value == null ? "-" : format_currency(value, frm.doc.currency));
}

function currency_precision(frm) {
	return get_number_format_info(get_number_format(frm.doc.currency)).precision;
}

function count(value) {
	return ltr(frappe.utils.escape_html(String(cint(value))));
}

function render_summary(frm) {
	const d = frm.doc;
	const field = frm.get_field("summary_html");
	if (!field) return;
	if (!d.last_run_on) {
		field.$wrapper.html(
			`<p class="text-muted">${__(
				"Attach both files, then Read Files. The summary appears after the first run."
			)}</p>`
		);
		return;
	}
	// What our books' file can't explain (services/books.py), in the user's
	// language from the server (chat_text.warning_lines).
	const books_warnings = (frm.doc.__onload && frm.doc.__onload.books_warnings) || [];
	// books.UNEXPLAINABLE: the gap can't be explained from these files.
	const unexplainable = ["no_overlap", "periods_dont_overlap"].some((c) =>
		(d.books_warnings || "").includes(`"${c}"`)
	);
	const warning = books_warnings.length
		? `<div class="alert alert-danger">${books_warnings
				.map((w) => `<div>⚠️ ${frappe.utils.escape_html(w)}</div>`)
				.join("")}</div>`
		: "";
	const gap_state = unexplainable
		? ""
		: d.gap_is_final
		? `<div class="alert alert-success">${__("Review complete: the gap is final.")}</div>`
		: `<div class="alert alert-warning">${__(
				"Gap BEFORE REVIEW — {0} rows pending. Not final.",
				[count(d.pending_review_count)]
		  )}</div>`;
	const check = {
		OK: `<span class="indicator-pill green">${__("Independent check OK")}</span>`,
		Mismatch: `<span class="indicator-pill red">${__("Independent check MISMATCH")}</span>`,
		None: `<span class="indicator-pill gray">${__(
			"No independent check (no written total or running balance)"
		)}</span>`,
	}[d.check_status || "None"];
	field.$wrapper.html(`
		${warning}
		${gap_state}
		<div class="table-responsive"><table class="table table-bordered table-sm">
			<tr><th>${__("Supplier total")}</th><td>${money(frm, d.supplier_total)}</td>
				<th>${__("Our total")}</th><td>${money(frm, d.our_total)}</td>
				<th>${__("Gap")}</th><td>${money(frm, d.gap)}${d.gap_is_final ? "" : " ⚠️"}</td></tr>
			<tr><th>${__("Matched")}</th><td>${count(d.matched_count)}</td>
				<th>${__("With differences")}</th><td>${count(d.diff_count)}</td>
				<th>${__("Suggested")}</th><td>${count(d.suggested_count)}</td></tr>
			<tr><th>${__("Only on supplier statement")}</th><td>${count(d.only_supplier_count)} · ${money(
		frm,
		d.only_supplier_amount
	)}</td>
				<th>${__("Only in our books")}</th><td>${count(d.only_ours_count)} · ${money(
		frm,
		d.only_ours_amount
	)}</td>
				<th>${__("Paired differences")}</th><td>${money(frm, d.explained_by_pairs)}</td></tr>
			${excluded_summary_row(frm)}
		</table></div>
		${
			cint(d.excluded_count)
				? `<p class="text-muted small">${__(
						"Excluded lines are left out of both totals and the gap."
				  )}</p>`
				: ""
		}
		<div>${check}</div>
		<pre class="small text-muted">${frappe.utils.escape_html(d.check_detail || "")}</pre>`);
}

function excluded_summary_row(frm) {
	const d = frm.doc;
	if (!cint(d.excluded_count)) return "";
	return `<tr><th>${__("Excluded lines")}</th><td>${count(d.excluded_count)}</td>
		<th>${__("Excluded from supplier statement")}</th><td>${money(
		frm,
		d.excluded_supplier_amount
	)}</td>
		<th>${__("Excluded from our books")}</th><td>${money(frm, d.excluded_our_amount)}</td></tr>`;
}

// ---------------------------------------------------------------- grid

function render_filter(frm) {
	const field = frm.get_field("items_filter_html");
	if (!field) return;
	const items = frm.doc.items || [];
	const buttons = [
		[
			"review",
			__("Needs Review"),
			items.filter((r) => r.review_decision === "Pending").length,
		],
		["matched", __("Matched"), items.filter((r) => r.result === "Matched").length],
		[
			"diff",
			__("Differences"),
			items.filter((r) => !["Matched", "Excluded"].includes(r.result)).length,
		],
		["excluded", __("Excluded"), items.filter((r) => r.result === "Excluded").length],
		["all", __("All"), items.length],
	].filter(([key, , n]) => key !== "excluded" || n);
	field.$wrapper.html(
		`<div class="btn-group btn-group-sm" role="group">${buttons
			.map(
				([key, label, n]) =>
					`<button type="button" class="btn ${
						frm.kashef_filter === key ? "btn-primary" : "btn-default"
					}" data-filter="${key}">${label} <span dir="ltr">(${n})</span></button>`
			)
			.join("")}</div>
		<p class="text-muted small mt-2">${__(
			"Click a row to correct, confirm, reject or exclude it."
		)}</p>`
	);
	field.$wrapper.find("button").on("click", (e) => {
		frm.kashef_filter = $(e.currentTarget).attr("data-filter");
		render_filter(frm);
		decorate_grid(frm);
	});
}

function visible(frm, row) {
	if (frm.kashef_filter === "review") return row.review_decision === "Pending";
	if (frm.kashef_filter === "matched") return row.result === "Matched";
	if (frm.kashef_filter === "diff") return !["Matched", "Excluded"].includes(row.result);
	if (frm.kashef_filter === "excluded") return row.result === "Excluded";
	return true;
}

function wrap_grid_refresh(frm) {
	const grid = frm.fields_dict.items && frm.fields_dict.items.grid;
	if (!grid || grid.__kashef_wrapped) return;
	const original = grid.refresh.bind(grid);
	grid.refresh = (...args) => {
		const out = original(...args);
		setTimeout(() => decorate_grid(frm), 0);
		return out;
	};
	grid.__kashef_wrapped = true;
}

function decorate_grid(frm) {
	const grid = frm.fields_dict.items && frm.fields_dict.items.grid;
	if (!grid) return;
	(grid.grid_rows || []).forEach((row) => {
		const $row = $(row.wrapper);
		// Never hide a row whose form is open: its backdrop would stay behind.
		$row.toggle(visible(frm, row.doc) || $row.hasClass("grid-row-open"));
		const $result = $row.find('[data-fieldname="result"] .static-area');
		const color = RESULT_COLORS[row.doc.result] || "gray";
		if ($result.length && !$result.find(".indicator-pill").length && row.doc.result) {
			$result.html(
				`<span class="indicator-pill ${color}">${frappe.utils.escape_html(
					__(row.doc.result)
				)}</span>`
			);
		}
		LTR_FIELDS.forEach((f) =>
			$row.find(`[data-fieldname="${f}"] .static-area`).attr("dir", "ltr")
		);
		const labels = reason_labels(frm, row.doc);
		const $reason = $row.find('[data-fieldname="reason_code"] .static-area');
		if ($reason.length) {
			$reason.text(labels.join(" · ")).attr("title", labels.join("\n")).attr("dir", "auto");
		}
		// The columns can't hold NULL, so a side with no line stores 0: show it empty.
		if (!row.doc.our_line_ref) $row.find('[data-fieldname="o_amount"] .static-area').text("");
		if (!row.doc.supplier_line_ref)
			$row.find('[data-fieldname="s_amount"] .static-area').text("");
	});
}

// ---------------------------------------------------------------- row details and actions

function esc(value) {
	return frappe.utils.escape_html(value == null ? "" : String(value));
}

function fmt_date(value) {
	return value ? frappe.datetime.str_to_user(value) : "—";
}

function line_text(frm, side, row) {
	const [inv, date, amount] =
		side === "supplier"
			? [row.s_invoice_no, row.s_date, row.s_amount]
			: [row.o_invoice_no, row.o_date, row.o_amount];
	return ltr(
		[
			esc(inv || "—"),
			esc(fmt_date(date)),
			format_currency(amount || 0, frm.doc.currency),
		].join(" · ")
	);
}

function zoomed_reading(row) {
	try {
		return row.verify_values ? JSON.parse(row.verify_values) : null;
	} catch (e) {
		return null;
	}
}

function hints_text(frm, hints) {
	const names = { doc_date: __("Date"), amount: __("Amount") };
	return Object.keys(hints)
		.map((f) => {
			const h = hints[f];
			const shown = f === "doc_date" ? fmt_date(h.value) : format_currency(h.value, frm.doc.currency);
			return `${names[f] || esc(f)} ${ltr(esc(shown))} <span class="text-muted">(${esc(h.why || "")})</span>`;
		})
		.join(" · ");
}

function zoomed_text(frm, zoomed) {
	const names = { invoice_no: __("Invoice No"), doc_date: __("Date"), amount: __("Amount") };
	return Object.keys(zoomed)
		.map((f) => {
			const v = zoomed[f];
			const shown =
				f === "doc_date" ? fmt_date(v) : f === "amount" ? format_currency(v, frm.doc.currency) : v;
			return `${names[f] || esc(f)} ${ltr(esc(shown))}`;
		})
		.join(" · ");
}

function check_hints(row) {
	try {
		return row.check_suggestions ? JSON.parse(row.check_suggestions) : null;
	} catch (e) {
		return null;
	}
}

// The supplier amount is ours times or divided by 10 or 100, on a line paired
// with ours by the same invoice number: the usual trailing-zero misread. A help
// for the reviewer only, built from our books' amount; it fills the field and
// the reviewer saves the correction as usual. Pure.
function scale_hint(row) {
	if (!row.supplier_line_ref || !row.our_line_ref) return null;
	if (!row.s_invoice_no || String(row.s_invoice_no) !== String(row.o_invoice_no)) return null;
	const s = flt(row.s_amount);
	const o = flt(row.o_amount);
	if (!s || !o || s === o) return null;
	for (const [label, k] of [
		["÷10", 10],
		["×10", 0.1],
		["÷100", 100],
		["×100", 0.01],
	]) {
		if (Math.abs(s - o * k) < 0.005) return { label, value: s / k };
	}
	return null;
}

function second_reading(row) {
	try {
		return row.second_read_values ? JSON.parse(row.second_read_values) : null;
	} catch (e) {
		return null;
	}
}

// Shown at the top of the row form: why the row is here, what the second reader
// read, and what was decided. All in words; the codes stay in the database.
function row_details_html(frm, row) {
	const parts = [];
	const labels = reason_labels(frm, row);
	if (labels.length) {
		parts.push(
			`<div><b>${__("Why this row needs attention")}:</b><ul class="mb-1">${labels
				.map((l) => `<li dir="auto">${esc(l)}</li>`)
				.join("")}</ul></div>`
		);
	}
	const second = second_reading(row);
	const mismatch = (row.second_read_mismatch || "").split(",").filter(Boolean);
	if (second && mismatch.length) {
		const names = { invoice_no: __("Invoice No"), doc_date: __("Date"), amount: __("Amount") };
		parts.push(
			`<div class="mb-1"><b>${__("The second reading differs")}:</b> ${mismatch
				.map(
					(f) =>
						`${names[f] || esc(f)} ${ltr(
							esc(
								f === "doc_date"
									? fmt_date(second[f])
									: f === "amount"
									? format_currency(second[f], frm.doc.currency)
									: second[f]
							)
						)}`
				)
				.join(" · ")}. ${__("Check the source page, then Correct if needed.")}</div>`
		);
	} else if (mismatch.length && row.supplier_line_ref) {
		// Aligned to a different row by position: its values would mislead.
		parts.push(
			`<div class="mb-1">${__(
				"The second reading could not be matched to this line. Check the source page."
			)}</div>`
		);
	}
	const zoomed = zoomed_reading(row);
	if (zoomed && Object.keys(zoomed).length) {
		parts.push(
			`<div class="mb-1"><b>${__("Zoomed suggestion (not confirmed)")}:</b> ${zoomed_text(
				frm,
				zoomed
			)}. ${__(
				"A closer look at this line, a suggestion that can be wrong. The value read first is kept; Correct shows every reading next to the crop."
			)}</div>`
		);
	}
	const hints = check_hints(row);
	if (hints && Object.keys(hints).length) {
		parts.push(
			`<div class="mb-1"><b>${__("Check suggestion (not confirmed)")}:</b> ${hints_text(frm, hints)}. ${__(
				"A count of the dots and round marks in the handwriting, a suggestion that can be wrong. The value read first is kept; Correct shows it next to the crop."
			)}</div>`
		);
	}
	if (row.decision_detail) {
		parts.push(
			`<div class="mb-1"><b>${__(row.review_decision)}:</b> <span dir="auto">${esc(
				row.decision_detail
			)}</span>${
				row.reviewed_by
					? ` <span class="text-muted">— ${esc(row.reviewed_by)} · ${esc(
							frappe.datetime.str_to_user(row.reviewed_on)
					  )}</span>`
					: ""
			}</div>`
		);
	}
	if (row.review_comment) {
		parts.push(
			`<div class="mb-1"><b>${__("Comment")}:</b> <span dir="auto">${esc(
				row.review_comment
			)}</span></div>`
		);
	}
	return parts.length
		? `<div class="kashef-row-details alert alert-light small mb-3">${parts.join("")}</div>`
		: "";
}

function post(frm, method, args, done_message) {
	return frappe
		.call({
			method: API + method,
			args: { reconciliation: frm.doc.name, ...args },
			freeze: true,
		})
		.then(() => frm.reload_doc())
		.then(() => frappe.show_alert({ message: done_message, indicator: "green" }, 5))
		.then(release_stale_row_freeze, release_stale_row_freeze);
}

// Says exactly what a Confirm means for this row before it is recorded; the
// same words (from the server) stay on the row afterwards.
function confirm_dialog(frm, row) {
	const has_s = !!row.supplier_line_ref;
	const has_o = !!row.our_line_ref;
	const items = [];
	if (has_s && has_o) {
		items.push(__("Supplier: {0}", [line_text(frm, "supplier", row)]));
		items.push(__("Our books: {0}", [line_text(frm, "ours", row)]));
		if (flt(row.amount_diff))
			items.push(
				__("Amount difference {0} is accepted and stays in the gap.", [
					ltr(format_currency(row.amount_diff, frm.doc.currency)),
				])
			);
		if (cint(row.date_diff_days))
			items.push(
				__("Date difference of {0} days is accepted.", [Math.abs(row.date_diff_days)])
			);
		if (row.s_invoice_no !== row.o_invoice_no)
			items.push(
				__("Invoice numbers differ: {0} and {1}.", [
					ltr(esc(row.s_invoice_no || "—")),
					ltr(esc(row.o_invoice_no || "—")),
				])
			);
	} else if (has_s) {
		items.push(line_text(frm, "supplier", row));
		items.push(
			__(
				"It is on the supplier statement and not in our books. It stays in the gap as an open item."
			)
		);
	} else {
		items.push(line_text(frm, "ours", row));
		items.push(
			__(
				"It is in our books and not on the supplier statement. It stays in the gap as an open item."
			)
		);
	}
	const lead =
		has_s && has_o
			? __("You confirm these two lines are the same invoice:")
			: __("You confirm this line as it is:");
	const d = new frappe.ui.Dialog({
		title: __("Confirm {0}", [row.invoice_no || ""]),
		fields: [
			{
				fieldname: "what",
				fieldtype: "HTML",
				options: `<p>${lead}</p><ul>${items
					.map((i) => `<li>${i}</li>`)
					.join("")}</ul><p class="text-muted small">${__(
					"If a value was misread, use Correct instead."
				)}</p>`,
			},
			{ fieldname: "comment", fieldtype: "Small Text", label: __("Comment (optional)") },
		],
		primary_action_label: __("Confirm"),
		primary_action(v) {
			d.get_primary_btn().prop("disabled", true);
			d.hide();
			post(
				frm,
				"decide_item",
				{ item: row.name, decision: "Confirmed", comment: v.comment || "" },
				__("Row {0} confirmed", [row.invoice_no || ""])
			);
		},
	});
	d.show();
}

function reject_dialog(frm, row) {
	frappe.confirm(
		__(
			"Reject this pairing? Supplier {0} and our {1} are then treated as different invoices.",
			[line_text(frm, "supplier", row), line_text(frm, "ours", row)]
		),
		() =>
			post(
				frm,
				"decide_item",
				{ item: row.name, decision: "Rejected" },
				__("Pairing rejected")
			)
	);
}

function exclude_dialog(frm, row) {
	const sides = [
		row.supplier_line_ref && {
			label: __("Supplier statement: {0}", [line_text(frm, "supplier", row)]),
			value: "supplier",
			checked: 1,
		},
		row.our_line_ref && {
			label: __("Our books: {0}", [line_text(frm, "ours", row)]),
			value: "ours",
			checked: 1,
		},
	].filter(Boolean);
	const d = new frappe.ui.Dialog({
		title: __("Exclude {0}", [row.invoice_no || ""]),
		fields: [
			{
				fieldname: "info",
				fieldtype: "HTML",
				options: `<p class="text-muted small">${__(
					"The line is left out of matching, both totals and the gap, for this reconciliation only. The statement keeps it, and Include Again undoes this."
				)}</p>`,
			},
			{
				fieldname: "sides",
				fieldtype: "MultiCheck",
				label: __("Lines to exclude"),
				columns: 1,
				options: sides,
			},
			{
				fieldname: "reason",
				fieldtype: "Small Text",
				label: __("Reason"),
				reqd: 1,
				description: __("For example: opening balance, another period, not an invoice."),
			},
		],
		primary_action_label: __("Exclude"),
		primary_action(v) {
			const chosen = d.fields_dict.sides.get_checked_options();
			if (!chosen.length) return frappe.msgprint(__("Choose at least one line"));
			d.hide();
			post(
				frm,
				"exclude_item",
				{ item: row.name, sides: JSON.stringify(chosen), reason: v.reason },
				__("Excluded from the reconciliation")
			);
		},
	});
	d.show();
}

function include(frm, row) {
	post(frm, "include_item", { item: row.name }, __("Included again"));
}

function correct_dialog(frm, row) {
	const has_s = !!row.supplier_line_ref;
	const has_o = !!row.our_line_ref;
	const side = has_s ? "supplier" : "ours";
	const values = (s) =>
		s === "supplier"
			? [row.s_invoice_no, row.s_date, row.s_amount]
			: [row.o_invoice_no, row.o_date, row.o_amount];
	const [inv, date, amount] = values(side);
	const second = has_s ? second_reading(row) : null;
	const zoomed = has_s ? zoomed_reading(row) : null;
	const has_zoomed = !!(zoomed && Object.keys(zoomed).length);
	const hints = has_s ? check_hints(row) : null;
	const has_hints = !!(hints && Object.keys(hints).length);
	const scale = has_s ? scale_hint(row) : null;
	// Every other reading of the line sits in one table next to its crop: the
	// first (kept), the second reader's, the zoomed check's. Either can be wrong
	// (a zoomed check read 347 as 3472), so their buttons appear only once the
	// crop is on screen.
	const compare_fields =
		second || has_zoomed || has_hints || scale
			? [
					{
						fieldname: "compare",
						fieldtype: "HTML",
						options: readings_compare_html(
							frm,
							row,
							second,
							has_zoomed ? zoomed : null,
							has_hints ? hints : null
						),
					},
					...(second
						? [
								{
									fieldname: "use_second",
									fieldtype: "Button",
									label: __("Use second reading for invoice no. and amount"),
									hidden: 1,
									click: () => {
										d.set_value("side", "supplier");
										if (second.invoice_no) d.set_value("invoice_no", second.invoice_no);
										if (second.amount != null) d.set_value("amount", flt(second.amount));
									},
								},
						  ]
						: []),
					...(has_zoomed
						? [
								{
									fieldname: "use_zoomed",
									fieldtype: "Button",
									label: __("Use zoomed suggestion"),
									hidden: 1,
									click: () => {
										d.set_value("side", "supplier");
										if (zoomed.invoice_no) d.set_value("invoice_no", zoomed.invoice_no);
										if (zoomed.doc_date) d.set_value("doc_date", zoomed.doc_date);
										if (zoomed.amount != null) d.set_value("amount", flt(zoomed.amount));
									},
								},
						  ]
						: []),
					...(has_hints
						? [
								{
									fieldname: "use_check",
									fieldtype: "Button",
									label: __("Use check suggestion"),
									hidden: 1,
									click: () => {
										d.set_value("side", "supplier");
										if (hints.doc_date) d.set_value("doc_date", hints.doc_date.value);
										if (hints.amount) d.set_value("amount", flt(hints.amount.value));
									},
								},
						  ]
						: []),
					...(scale
						? [
								{
									fieldname: "use_scale",
									fieldtype: "Button",
									label: __("Amount {0}", [scale.label]),
									description: __(
										"Our line with the same invoice number has this amount {0}: a zero written as a dot may have been counted wrong. Check the handwriting first.",
										[scale.label]
									),
									hidden: 1,
									click: () => {
										d.set_value("side", "supplier");
										d.set_value("amount", flt(scale.value, currency_precision(frm)));
									},
								},
						  ]
						: []),
			  ]
			: [];
	const d = new frappe.ui.Dialog({
		title: __("Correct {0}", [row.invoice_no || ""]),
		fields: [
			...compare_fields,
			{
				fieldname: "side",
				fieldtype: "Select",
				label: __("Side"),
				options: [has_s ? "supplier" : null, has_o ? "ours" : null]
					.filter(Boolean)
					.join("\n"),
				default: side,
			},
			{
				fieldname: "note",
				fieldtype: "HTML",
				options: `<p class="text-muted small">${__(
					"The value read from the file is kept; this changes the normalized value and re-runs matching."
				)}</p>`,
			},
			{ fieldname: "invoice_no", fieldtype: "Data", label: __("Invoice No"), default: inv },
			{ fieldname: "doc_date", fieldtype: "Date", label: __("Date"), default: date },
			{
				fieldname: "amount",
				fieldtype: "Float",
				label: __("Amount"),
				precision: currency_precision(frm),
				default: amount,
			},
		],
		primary_action_label: __("Save Correction"),
		primary_action(v) {
			const [i0, d0, a0] = values(v.side);
			const args = { reconciliation: frm.doc.name, item: row.name, side: v.side };
			if (v.invoice_no && v.invoice_no !== i0) args.invoice_no = v.invoice_no;
			if (v.doc_date && v.doc_date !== d0) args.doc_date = v.doc_date;
			if (v.amount != null && v.amount !== "" && Number(v.amount) !== Number(a0))
				args.amount = v.amount;
			if (Object.keys(args).length === 3) {
				d.hide();
				return;
			}
			d.hide();
			const { reconciliation, ...rest } = args;
			post(frm, "correct_item", rest, __("Correction saved and matching re-run"));
		},
	});
	d.show();
	if (compare_fields.length)
		show_buttons_with_crop(d, ["use_second", "use_zoomed", "use_check", "use_scale"]);
}

function line_crop_url(frm, row) {
	return (
		"/api/method/" +
		API +
		"line_crop?" +
		$.param({ statement: frm.doc.supplier_statement, line: row.supplier_line_ref })
	);
}

function readings_compare_html(frm, row, second, zoomed, hints) {
	const names = { invoice_no: __("Invoice No"), doc_date: __("Date"), amount: __("Amount") };
	const first = { invoice_no: row.s_invoice_no, doc_date: row.s_date, amount: row.s_amount };
	const shown = (f, v) =>
		v == null || v === ""
			? "—"
			: f === "doc_date"
			? fmt_date(v)
			: f === "amount"
			? format_currency(v, frm.doc.currency)
			: v;
	const differs = (f, v) => v != null && v !== "" && String(v) !== String(first[f] == null ? "" : first[f]);
	const fields = ["invoice_no", "doc_date", "amount"].filter(
		(f) => (second && differs(f, second[f])) || (zoomed && f in zoomed) || (hints && f in hints)
	);
	const cell = (f, v) => {
		const text = ltr(esc(shown(f, v)));
		return differs(f, v) ? `<b>${text}</b>` : text;
	};
	const rows = (fields.length ? fields : ["invoice_no", "doc_date", "amount"])
		.map(
			(f) => `<tr><td>${names[f]}</td><td>${ltr(esc(shown(f, first[f])))}</td>${
				second ? `<td>${cell(f, second[f])}</td>` : ""
			}${zoomed ? `<td>${f in zoomed ? cell(f, zoomed[f]) : "—"}</td>` : ""}${
				hints ? `<td>${f in hints ? cell(f, hints[f].value) : "—"}</td>` : ""
			}</tr>`
		)
		.join("");
	const reasons = hints
		? Object.keys(hints)
				.map((f) => `<li dir="auto">${names[f]}: ${esc(hints[f].why || "")}</li>`)
				.join("")
		: "";
	const crop = frm.doc.supplier_statement
		? `<img class="kashef-zoom-crop" src="${line_crop_url(frm, row)}"
			style="max-width:100%;border:1px solid var(--border-color)">`
		: "";
	return `<div class="kashef-zoom-compare mb-3">
		<div class="alert alert-warning small mb-2">${__(
			"The readings of this line differ. Only the first reading is kept until you correct it. The second reading, the zoomed suggestion and the check suggestion are suggestions, not confirmed values: any can be wrong. Compare them with the handwriting below before you take any."
		)}</div>
		${crop}
		<div class="kashef-zoom-nocrop text-muted small mb-2" style="display:none">${__(
			"No crop of this line: open the source page and type the value you read there."
		)}</div>
		<table class="table table-sm table-bordered small mt-2 mb-0">
			<thead><tr><th></th><th>${__("Read first (kept)")}</th>${
				second ? `<th>${__("Second reading")}</th>` : ""
			}${zoomed ? `<th>${__("Zoomed suggestion")}</th>` : ""}${
				hints ? `<th>${__("Check suggestion")}</th>` : ""
			}</tr></thead>
			<tbody>${rows}</tbody>
		</table>
		${reasons ? `<ul class="small text-muted mt-1 mb-0">${reasons}</ul>` : ""}
	</div>`;
}

function show_buttons_with_crop(d, buttons) {
	// A suggestion can be taken only while the handwriting is on screen.
	const present = buttons.filter((b) => d.fields_dict[b]);
	const $img = d.$wrapper.find("img.kashef-zoom-crop");
	const show = () => present.forEach((b) => d.set_df_property(b, "hidden", 0));
	const missing = () => {
		$img.remove();
		d.$wrapper.find(".kashef-zoom-nocrop").show();
	};
	if (!$img.length) return missing();
	const img = $img.get(0);
	if (img.complete) return img.naturalWidth > 0 ? show() : missing();
	$img.on("load", show).on("error", missing);
}

// ---------------------------------------------------------------- Fix Year

function year_rows(frm) {
	return (frm.doc.items || []).filter(
		(r) =>
			r.review_decision === "Pending" &&
			r.supplier_line_ref &&
			(r.reason_code || "").split(",").includes("year_implausible")
	);
}

function fix_year_dialog(frm) {
	const rows = year_rows(frm);
	// Most common year on our side of these rows, else this year.
	const years = rows.map((r) => (r.o_date || "").slice(0, 4)).filter(Boolean);
	const guess =
		years.sort(
			(a, b) => years.filter((y) => y === b).length - years.filter((y) => y === a).length
		)[0] || String(new Date().getFullYear());
	const d = new frappe.ui.Dialog({
		title: __("Fix Year"),
		fields: [
			{
				fieldname: "info",
				fieldtype: "HTML",
				options: `<p class="text-muted small">${__(
					"Rows whose year failed the plausibility check. Day and month stay as read; each change is recorded as a correction (the raw value is kept), then matching re-runs."
				)}</p>`,
			},
			{
				fieldname: "year",
				fieldtype: "Int",
				label: __("Year"),
				reqd: 1,
				default: cint(guess),
			},
			{
				fieldname: "items",
				fieldtype: "MultiCheck",
				label: __("Rows"),
				columns: 1,
				options: rows.map((r) => ({
					label: `${r.s_invoice_no || r.invoice_no || "-"} · ${r.s_date || ""}`,
					value: r.name,
					checked: 1,
				})),
			},
		],
		primary_action_label: __("Fix Year"),
		primary_action(v) {
			const items = d.fields_dict.items.get_checked_options();
			if (!items.length) return frappe.msgprint(__("Select at least one row"));
			frappe
				.call({
					method: API + "fix_year",
					args: {
						reconciliation: frm.doc.name,
						items: JSON.stringify(items),
						year: v.year,
					},
					freeze: true,
				})
				.then((r) => {
					d.hide();
					const m = r.message || {};
					frappe.show_alert({
						message: __("{0} rows fixed, {1} skipped", [
							(m.fixed || []).length,
							(m.skipped || []).length,
						]),
						indicator: "green",
					});
					frm.reload_doc();
				});
		},
	});
	d.show();
}

// ---------------------------------------------------------------- source images

function view_source(frm, row) {
	if (!row.supplier_line_ref || !frm.doc.supplier_statement) {
		frappe.msgprint(
			__("This row has no supplier-statement line (our books come from a spreadsheet).")
		);
		return;
	}
	frappe
		.call({
			method: API + "source_images",
			args: { statement: frm.doc.supplier_statement, line: row.supplier_line_ref },
		})
		.then((r) => show_images(r.message || [], row.unit_label));
}

function show_images(images, title) {
	if (!images.length) {
		frappe.msgprint(__("No source image for this line (spreadsheet rows have none)."));
		return;
	}
	const html = images
		.map(
			(i) =>
				`<div class="mb-3"><div class="text-muted small">${frappe.utils.escape_html(
					i.label
				)}</div><img src="${encodeURI(i.url)}" style="max-width:100%"></div>`
		)
		.join("");
	const d = new frappe.ui.Dialog({
		title: title || __("Source page"),
		size: "extra-large",
		fields: [{ fieldtype: "HTML", fieldname: "images", options: html }],
	});
	d.show();
}

window.kashef_recon_show_images = show_images;

// A new form gets the user's default company from Frappe; it must be chosen
// instead (the stored default was a stale demo company on poc).
function clear_default_company(frm) {
	if (
		frm.is_new() &&
		frm.doc.company &&
		frm.doc.company === frappe.defaults.get_user_default("company")
	) {
		frm.set_value("company", null);
	}
}
