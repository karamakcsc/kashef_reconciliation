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
// The Reason column is one unit wide: short labels there, the full codes on
// hover (title) and in the row form.
const REASON_SHORT = {
	outside_period: __("period"),
	digit_confusion: __("digit"),
	transposition: __("swap"),
	amount_separator_shift: __("comma"),
	date_day_month_swap: __("d/m"),
	year_only: __("year"),
	year_implausible: __("year?"),
	duplicate: __("dup"),
	amount_and_date_only: __("amt+date"),
	balance_break: __("balance"),
	amount_missing: __("no amt"),
};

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
		guard_submit(frm);
		render_summary(frm);
		render_filter(frm);
		wrap_grid_refresh(frm);
		decorate_grid(frm);
		if (frm.is_new()) return;

		if (frm.doc.docstatus === 0) {
			frm.add_custom_button(__("Read Files"), () =>
				call(frm, "read_files", { reconciliation: frm.doc.name }, __("Reading files…"))
			);
			frm.add_custom_button(__("Run Reconciliation"), () =>
				call(frm, "run_reconciliation", { reconciliation: frm.doc.name }, __("Matching…"))
			);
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

		if (row.supplier_line_ref) button(__("View Source Page"), () => view_source(frm, row));
		if (frm.doc.docstatus !== 0 || row.review_decision !== "Pending") return;
		button(__("Correct"), () => correct_dialog(frm, row), "btn-primary");
		button(__("Confirm"), () => decide(frm, row, "Confirmed"));
		if (row.supplier_line_ref && row.our_line_ref)
			button(__("Reject Pair"), () => decide(frm, row, "Rejected"));
	},
});

function call(frm, method, args, message) {
	return frappe
		.call({ method: API + method, args, freeze: true, freeze_message: message })
		.then(() => frm.reload_doc());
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
	const warning = d.gap_is_final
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
		</table></div>
		<div>${check}</div>
		<pre class="small text-muted">${frappe.utils.escape_html(d.check_detail || "")}</pre>`);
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
		["diff", __("Differences"), items.filter((r) => r.result !== "Matched").length],
		["all", __("All"), items.length],
	];
	field.$wrapper.html(
		`<div class="btn-group btn-group-sm" role="group">${buttons
			.map(
				([key, label, n]) =>
					`<button type="button" class="btn ${
						frm.kashef_filter === key ? "btn-primary" : "btn-default"
					}" data-filter="${key}">${label} <span dir="ltr">(${n})</span></button>`
			)
			.join("")}</div>
		<p class="text-muted small mt-2">${__("Click a row to correct, confirm or reject it.")}</p>`
	);
	field.$wrapper.find("button").on("click", (e) => {
		frm.kashef_filter = $(e.currentTarget).attr("data-filter");
		render_filter(frm);
		decorate_grid(frm);
	});
}

function visible(frm, row) {
	if (frm.kashef_filter === "review") return row.review_decision === "Pending";
	if (frm.kashef_filter === "diff") return row.result !== "Matched";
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
		$row.toggle(visible(frm, row.doc));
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
		const codes = (row.doc.reason_code || "").split(",").filter(Boolean);
		const $reason = $row.find('[data-fieldname="reason_code"] .static-area');
		if ($reason.length && codes.length) {
			$reason
				.text(codes.map((c) => REASON_SHORT[c] || c).join(" · "))
				.attr("title", codes.join(", "));
		}
		// The columns can't hold NULL, so a side with no line stores 0: show it empty.
		if (!row.doc.our_line_ref) $row.find('[data-fieldname="o_amount"] .static-area').text("");
		if (!row.doc.supplier_line_ref)
			$row.find('[data-fieldname="s_amount"] .static-area').text("");
	});
}

async function decide(frm, row, decision) {
	await frappe.call({
		method: API + "decide_item",
		args: { reconciliation: frm.doc.name, item: row.name, decision },
		freeze: true,
	});
	frm.reload_doc();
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
	const d = new frappe.ui.Dialog({
		title: __("Correct {0}", [row.invoice_no || ""]),
		fields: [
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
			frappe.call({ method: API + "correct_item", args, freeze: true }).then(() => {
				d.hide();
				frm.reload_doc();
			});
		},
	});
	d.show();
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
