// Copyright (c) 2026, KCSC and contributors
// For license information, please see license.txt

// A statement can be created and read on its own (upload now, reconcile later).
// Lines are read-only here and corrected from a reconciliation's review. Number and
// date cells get dir="ltr" as an attribute (rtlcss would flip a CSS direction).

const LINE_LTR = [
	"invoice_no",
	"doc_date",
	"amount",
	"invoice_no_raw",
	"doc_date_raw",
	"amount_raw",
	"line_no",
];

frappe.ui.form.on("Kashef Statement", {
	onload(frm) {
		clear_default_company(frm);
		if (frm.kashef_realtime) return;
		frm.kashef_realtime = (data) => {
			if (!data || data.doctype !== "Kashef Statement" || data.name !== frm.doc.name) return;
			if (data.percent != null && !["done", "failed"].includes(data.stage)) {
				frm.dashboard.show_progress(__("Reading"), data.percent, __(data.stage));
			} else {
				frm.dashboard.hide_progress();
				frm.reload_doc();
			}
		};
		frappe.realtime.on("kashef_recon_progress", frm.kashef_realtime);
	},

	refresh(frm) {
		const d = frm.doc;
		if (d.error_message)
			frm.dashboard.set_headline_alert(frappe.utils.escape_html(d.error_message), "orange");
		else if (d.check_status === "Mismatch")
			frm.dashboard.set_headline_alert(
				__("Independent check MISMATCH: {0}", [
					frappe.utils.escape_html(d.check_detail || ""),
				]),
				"red"
			);

		if (
			!frm.is_new() &&
			d.source_file &&
			["Draft", "Needs Side", "Failed", "Needs Format"].includes(d.extraction_status)
		) {
			frm.add_custom_button(__("Read File"), () => {
				if (!d.side) {
					frappe.msgprint({
						title: __("Side required"),
						message: __(
							"Choose the side first: is this the supplier's statement or our books? Then save and Read File."
						),
						indicator: "orange",
					});
					frm.scroll_to_field("side");
					return;
				}
				frappe
					.call({
						method: "kashef_reconciliation.api.read_statement",
						args: { statement: d.name },
						freeze: true,
						freeze_message: __("Reading…"),
					})
					.then(() => frm.reload_doc());
			});
		}
		if (d.extraction_status === "Needs Side") {
			frm.dashboard.set_headline_alert(
				__(
					"Nothing was read yet: this spreadsheet's layout is unknown. Choose the side, save, then Read File."
				),
				"orange"
			);
		}
		// The side is locked once read (the server refuses a plain change).
		frm.toggle_enable(
			"side",
			!["Queued", "Reading", "Ready", "Needs Review"].includes(d.extraction_status)
		);
		if (!frm.is_new() && ["Ready", "Needs Review"].includes(d.extraction_status)) {
			frm.add_custom_button(__("Change Side"), () => change_side_dialog(frm), __("Actions"));
		}
		period_warning(frm);
		if (
			!frm.is_new() &&
			d.source_type === "Image/PDF" &&
			d.extraction_status === "Ready" &&
			d.reading_raw
		) {
			frm.add_custom_button(__("Re-normalize"), () =>
				frappe.confirm(
					__(
						"Rebuild the lines from the stored reading with the current rules (no new model call)?"
					),
					() =>
						frappe
							.call({
								method: "kashef_reconciliation.api.renormalize_statement",
								args: { statement: d.name },
								freeze: true,
							})
							.then(() => frm.reload_doc())
				)
			);
		}
		if (d.format_profile && d.extraction_status === "Needs Format") {
			frm.add_custom_button(__("Check Format"), () =>
				frappe.set_route("Form", "Kashef Statement Format", d.format_profile)
			);
		}
		setTimeout(() => decorate(frm), 0);
	},
});

function change_side_dialog(frm) {
	const other = frm.doc.side === "Our Books" ? "Supplier Statement" : "Our Books";
	const d = new frappe.ui.Dialog({
		title: __("Change Side"),
		fields: [
			{
				fieldtype: "HTML",
				fieldname: "info",
				options: `<p class="text-muted small">${__(
					"Every draft reconciliation using this statement is re-linked and re-run. Completed ones block the change. The change is recorded."
				)}</p>`,
			},
			{
				fieldname: "side",
				fieldtype: "Select",
				label: __("New Side"),
				options: other,
				default: other,
				reqd: 1,
			},
			{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 },
		],
		primary_action_label: __("Change Side"),
		primary_action(v) {
			frappe
				.call({
					method: "kashef_reconciliation.api.change_side",
					args: { statement: frm.doc.name, side: v.side, reason: v.reason },
					freeze: true,
				})
				.then((r) => {
					d.hide();
					const relinked = (r.message && r.message.relinked) || [];
					frappe.show_alert({
						message: __("Side changed; {0} reconciliations re-linked", [
							relinked.length,
						]),
						indicator: "green",
					});
					frm.reload_doc();
				});
		},
	});
	d.show();
}

// A period taken from rows whose year failed the plausibility check is suspect
// (٢٠٢٦ read as 2023 moves Period From years back).
function period_warning(frm) {
	const flagged = (frm.doc.lines || []).filter(
		(l) => (l.check_flags || "").split(",").includes("year_implausible") && l.doc_date
	);
	const dates = flagged.map((l) => l.doc_date);
	["period_from", "period_to"].forEach((f) => {
		const suspect = frm.doc[f] && dates.includes(frm.doc[f]);
		frm.set_df_property(
			f,
			"description",
			suspect
				? __(
						"⚠️ Taken from rows whose year looks wrong ({0} rows). Fix the year in the reconciliation, then this updates.",
						[flagged.length]
				  )
				: ""
		);
	});
}

// The lines grid is read-only; "View Source Page" is a button in the row's form.
frappe.ui.form.on("Kashef Statement Line", {
	form_render(frm, cdt, cdn) {
		if (!(frm.doc.units || []).length) return;
		const grid_row = frm.fields_dict.lines.grid.grid_rows_by_docname[cdn];
		if (!grid_row || !grid_row.grid_form) return;
		const $wrapper = $(grid_row.grid_form.wrapper);
		$wrapper.find(".kashef-row-actions").remove();
		const $target = $wrapper.find(".grid-form-body").first().length
			? $wrapper.find(".grid-form-body").first()
			: $wrapper;
		const $bar = $('<div class="kashef-row-actions mb-3"></div>').prependTo($target);
		const line = locals[cdt][cdn];
		if (line.crop_url && !line.__islocal) {
			$(line_crop_html(frm.doc.name, cdn)).appendTo($bar);
		}
		$('<button type="button" class="btn btn-xs btn-default"></button>')
			.text(__("View Source Page"))
			.on("click", () =>
				frappe
					.call({
						method: "kashef_reconciliation.api.source_images",
						args: { statement: frm.doc.name, line: cdn },
					})
					.then((r) =>
						window.kashef_recon_show_images
							? window.kashef_recon_show_images(
									r.message || [],
									locals[cdt][cdn].unit_label
							  )
							: show(r.message || [])
					)
			)
			.appendTo($bar);
	},
});

// The page around a line (services/crops.py): approximate, so it says so.
function line_crop_html(statement, line) {
	const url =
		"/api/method/kashef_reconciliation.api.line_crop?" +
		$.param({ statement: statement, line: line });
	return `<div class="kashef-line-crop mb-2">
		<div class="text-muted small mb-1">${__(
			"Approximate crop of the page: the line is near the middle."
		)}</div>
		<img src="${url}" style="max-width:100%;border:1px solid var(--border-color)"
			onerror="this.closest('.kashef-line-crop').remove()">
	</div>`;
}

function decorate(frm) {
	const grid = frm.fields_dict.lines && frm.fields_dict.lines.grid;
	(grid ? grid.grid_rows || [] : []).forEach((row) => {
		LINE_LTR.forEach((f) =>
			$(row.wrapper).find(`[data-fieldname="${f}"] .static-area`).attr("dir", "ltr")
		);
	});
}

function show(images) {
	const html = images
		.map((i) => `<img src="${encodeURI(i.url)}" style="max-width:100%" class="mb-3">`)
		.join("");
	new frappe.ui.Dialog({
		title: __("Source page"),
		size: "extra-large",
		fields: [{ fieldtype: "HTML", fieldname: "i", options: html }],
	}).show();
}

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
