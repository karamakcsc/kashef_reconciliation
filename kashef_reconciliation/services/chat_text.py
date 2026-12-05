"""Ready-to-paste Markdown for the chat tools, in the user's language. Pure (no
frappe import), tested in tests/test_normalize_match.py.

In the live chat test on poc the agent rewrote get_summary's numbers in its own
words and dropped the "rows needing attention" table. So the tools return
finished Markdown (summary + attention table, or find_open's two lists) for the
agent to paste as-is: Arabic labels when the user's language is Arabic,
amounts in the currency's precision (JOD = 3), "—" for anything missing (never
"None"), and no parenthesised numbers at a line's end, which a right-to-left
line turns into "(1".

The labels live here, not in a translations file: the agent must get exactly
these words, whatever translations a site has.
"""

DASH = "—"

AR = {
	# summary table
	"Supplier total": "إجمالي كشف المورد",
	"Our total": "إجمالي دفاترنا",
	"Gap": "الفرق",
	"before review": "قبل المراجعة",
	"not explainable from these files": "غير قابل للتفسير من هذين الملفين",
	"Warnings": "تنبيهات",
	"final": "نهائي",
	"Matched": "مطابق",
	"Matched with Differences": "مطابق مع فروقات",
	"Suggested Match": "مطابقة مقترحة",
	"Only on Supplier Statement": "في كشف المورد فقط",
	"Only in Our Books": "في دفاترنا فقط",
	"Pending review": "بانتظار المراجعة",
	"Independent check": "فحص مستقل",
	"Rows needing attention": "أسطر تحتاج انتباه",
	"Invoice": "الفاتورة",
	"Result": "النتيجة",
	"Supplier": "المورد",
	"Ours": "دفاترنا",
	"Reason": "السبب",
	"Review": "المراجعة",
	"more rows in the document": "أسطر أخرى في المستند",
	"Item": "البند",
	"Value": "القيمة",
	"Supplier Statement": "كشف مورد",
	"Our Books": "دفاترنا",
	"Excluded": "مستبعد",
	"Excluded lines": "أسطر مستبعدة",
	"Payment": "دفعة",
	# results posted back to the chat (chat_link)
	"The reconciliation is ready. The files were read and matched:": "اكتملت المطابقة. تمت قراءة الملفات ومطابقتها:",
	"Review the pending rows in the document; the gap is final only after review.": (
		"راجع الأسطر المعلّقة في المستند؛ الفرق لا يصبح نهائيًا إلا بعد المراجعة."
	),
	"Reading {0} failed: {1}": "فشلت قراءة {0}: {1}",
	"The gap can't be explained from these files; see the warnings above.": (
		"لا يمكن تفسير الفرق من هذين الملفين؛ راجع التنبيهات أعلاه."
	),
	"{0} was read: {1} lines. Ask me to reconcile it with the other statement.": (
		"تمت قراءة {0}: عدد الأسطر {1}. اطلب مني مطابقته مع الكشف الآخر."
	),
	# find_open
	"Open reconciliations": "مطابقات مفتوحة",
	"Read statements not linked yet": "كشوفات جاهزة غير مربوطة",
	"none": "لا يوجد",
	"same chat": "نفس المحادثة",
	"same supplier": "نفس المورد",
	"same party code": "نفس رمز الطرف",
	"same company": "نفس الشركة",
	"has supplier statement": "فيها كشف المورد",
	"has our books": "فيها دفاترنا",
}


# Status values get their own map: "Review" the status is not "Review" the
# column header.
AR_STATUS = {
	"Awaiting Files": "بانتظار الملفات",
	"Processing": "قيد المعالجة",
	"Review": "قيد المراجعة",
	"Ready to Complete": "جاهزة للإنهاء",
	"Completed": "مكتملة",
	"Cancelled": "ملغاة",
	"Pending": "بانتظار المراجعة",
	"Confirmed": "مؤكد",
	"Rejected": "مرفوض",
	"Excluded": "مستبعد",
	"Not Required": "لا يلزم",
	"OK": "سليم",
	"Mismatch": "غير متطابق",
	"None": "لا يوجد",
	"Needs Side": "بانتظار تحديد الجانب",
	"Queued": "في الطابور",
	"Reading": "قيد القراءة",
	"Ready": "جاهز",
	"Needs Format": "بانتظار اعتماد الصيغة",
	"Needs Review": "يحتاج مراجعة",
	"Failed": "فشل",
}
EN_STATUS = {"None": "none"}


# Reasons and differences, in words a reviewer understands. The codes stay in
# the database; users never see them. On poc "amount_and_date_only" and
# "duplicate" were shown as they are, and "duplicate" read as "the supplier
# billed twice" when the repeat was a misread invoice number.
# Shared with the Desk form (via get_reason_labels) so both say the same.
REASONS = {
	"amount": ("Amount differs", "المبلغ مختلف"),
	"date": ("Date differs", "التاريخ مختلف"),
	"outside_period": ("Outside our books' period", "خارج فترة دفاترنا"),
	"digit_confusion": ("One digit differs, possibly misread", "رقم واحد مختلف، ربما خطأ قراءة"),
	"transposition": ("Two digits swapped", "خانتان متبادلتان"),
	"amount_separator_shift": ("Decimal point in another place", "الفاصلة العشرية في موضع آخر"),
	"date_day_month_swap": ("Day and month swapped", "اليوم والشهر متبادلان"),
	"year_only": ("Only the year differs", "السنة فقط مختلفة"),
	"year_implausible": ("Year looks wrong", "السنة غير معقولة"),
	"duplicate": (
		"Invoice No. appears more than once on the statement, check the reading",
		"رقم الفاتورة مكرر في الكشف، تحقق من القراءة",
	),
	"amount_and_date_only": ("Paired by amount and date only", "مقترنة بالمبلغ والتاريخ فقط"),
	"same_amount_and_date": (
		"Same amount and same date, invoice no. differs",
		"نفس المبلغ ونفس التاريخ، ورقم الفاتورة مختلف",
	),
	"invoice_is_amount": (
		"The invoice no. cell holds the amount, not a number",
		"خانة رقم الفاتورة فيها المبلغ وليس رقماً",
	),
	"balance_break": ("Running balance breaks here", "الرصيد الجاري لا يتسلسل هنا"),
	"amount_missing": ("Amount not readable", "المبلغ غير مقروء"),
	"amount_outlier": (
		"Amount far from the statement's usual amounts, check for a missing or extra digit",
		"المبلغ بعيد عن مبالغ الكشف المعتادة، تحقق من خانة ناقصة أو زائدة",
	),
	"sequence_break": (
		"Invoice No. breaks the sequence of its neighbours",
		"رقم الفاتورة خارج تسلسل الأسطر المجاورة",
	),
	"duplicate_from_reading": (
		"The same invoice no. was read on two lines",
		"نفس رقم الفاتورة انقرأ على سطرين",
	),
	"date_order": (
		"Date out of order with its neighbours",
		"التاريخ خارج ترتيب الأسطر المجاورة",
	),
	"year_outlier": (
		"Year differs from the neighbouring lines",
		"السنة مختلفة عن الأسطر المجاورة",
	),
	"after_statement_date": (
		"Date is after the date written on the statement",
		"التاريخ بعد تاريخ الكشف المكتوب",
	),
	"columns_swapped": (
		"Invoice No. and amount look swapped",
		"رقم الفاتورة والمبلغ يبدوان متبادلين",
	),
	"readers_disagree": (
		"The readers did not all read this line the same way",
		"القرّاء ما قرأوا هالسطر بنفس الطريقة",
	),
	"value_outside_column": (
		"A value was written outside its column",
		"قيمة مكتوبة خارج عمودها",
	),
	"glyph_value_mismatch": (
		"The symbols read don't spell the value read",
		"الرموز المقروءة ما بتطابق القيمة المقروءة",
	),
	"verify_disagree": (
		"A zoomed second look read a different value",
		"القراءة المكبّرة طلعت قيمة مختلفة",
	),
	"zero_count_mismatch": (
		"The dots written after the amount's last digit don't match the zeros read",
		"عدد النقاط المكتوبة بعد آخر رقم بالمبلغ ما بيطابق الأصفار المقروءة",
	),
	"loop_dot_mismatch": (
		"A five (round mark) and a zero (dot) in the date may be mixed up",
		"ممكن الخمسة (الدائرة) والصفر (النقطة) بالتاريخ ملتبسين",
	),
	"closed_check_disagree": (
		"A closed check of the dots and round marks disagrees with the value read",
		"فحص النقاط والدوائر ما اتفق مع القيمة المقروءة",
	),
}


# What our books' file can't explain (services/books.py). {placeholders} are
# filled from the stored warning.
WARNINGS = {
	"our_books_all_cleared": (
		"All {cleared} lines in our books are cleared (settled). The file holds paid items, not open ones, "
		"so it can't explain an open balance: export our open items for this supplier.",
		"جميع أسطر دفاترنا ({cleared}) مُسوّاة. الملف يحوي بنودًا مدفوعة لا بنودًا مفتوحة، فلا يمكنه تفسير "
		"رصيد مفتوح: صدّر البنود المفتوحة لهذا المورد من دفاترنا.",
	),
	"mixed_company_codes": (
		"Our books contain more than one company code ({codes}): another company's items may be in our total.",
		"دفاترنا تحوي أكثر من رمز شركة ({codes}): قد تكون بنود شركة أخرى ضمن إجمالي دفاترنا.",
	),
	"no_overlap": (
		"Our books ({ours_from} – {ours_to}, invoices {ours_numbers}) and the supplier statement ({supplier_from} – "
		"{supplier_to}, invoices {supplier_numbers}) overlap in period and in invoice numbers, yet just "
		"{same_number_pairs} of {smaller} lines pair on the invoice number: the two files hold different sets of "
		"invoices, so the gap can't be explained from them and is not final.",
		"دفاترنا ({ours_from} – {ours_to}، الفواتير {ours_numbers}) وكشف المورد ({supplier_from} – {supplier_to}، "
		"الفواتير {supplier_numbers}) متداخلان في الفترة وفي أرقام الفواتير، ومع ذلك فإن الأسطر المتطابقة على رقم "
		"الفاتورة {same_number_pairs} فقط من أصل {smaller}: الملفان يحويان مجموعتين مختلفتين من الفواتير، فلا "
		"يمكن تفسير الفرق منهما، وهو ليس نهائيًا.",
	),
	"periods_dont_overlap": (
		"Our books ({ours_from} – {ours_to}) and the supplier statement ({supplier_from} – {supplier_to}) cover "
		"periods that don't overlap: the files are for different periods, so the gap can't be explained from "
		"them and is not final.",
		"فترة دفاترنا ({ours_from} – {ours_to}) وفترة كشف المورد ({supplier_from} – {supplier_to}) لا "
		"تتداخلان: الملفان لفترتين مختلفتين، فلا يمكن تفسير الفرق منهما، وهو ليس نهائيًا.",
	),
}


# About one statement before matching (books.statement_warnings).
STATEMENT_WARNINGS = {
	"side_may_be_wrong": (
		"This file was kept as {side}, but it looks like a supplier's statement (it names a party). If that is "
		"wrong, change its side in Desk (Change Side).",
		"حُفظ هذا الملف على أنه {side}، لكنه يبدو كشف حساب مورد (يذكر طرفًا). إن كان ذلك خطأ فغيّر جهته من "
		"Desk (تغيير الجهة).",
	),
	"side_set_by_format": (
		"This file's side was set to {side} by its approved layout, not by the side given.",
		"حُدّدت جهة هذا الملف ({side}) من نموذجه المعتمد، لا من الجهة المُعطاة.",
	),
	"our_books_all_cleared": (
		"Every line in this file ({lines}) is cleared (settled): it holds paid items, not open ones, so it can't "
		"explain an open balance. Export our open items for this supplier.",
		"جميع أسطر هذا الملف ({lines}) مُسوّاة: يحوي بنودًا مدفوعة لا بنودًا مفتوحة، فلا يمكنه تفسير رصيد مفتوح. "
		"صدّر البنود المفتوحة لهذا المورد من دفاترنا.",
	),
	"written_total_mismatch": (
		"The total (or running balance) written on the statement doesn't match its lines: check for missing, "
		"misread or wrong lines in the document.",
		"الإجمالي (أو الرصيد المتحرك) المكتوب على الكشف لا يطابق أسطره: تحقّق في المستند من أسطر ناقصة أو مقروءة "
		"خطأ أو خاطئة.",
	),
	"lines_with_doubts": (
		"{count} of {lines} lines have doubts to check in the document.",
		"{count} من {lines} سطرًا عليها ملاحظات تحتاج تدقيقًا في المستند.",
	),
}

SIDE_NAMES = {"Our Books": ("our books", "دفاترنا"), "Supplier Statement": ("the supplier's statement", "كشف المورد")}


def statement_warning_lines(warnings, lang):
	"""books.statement_warnings as sentences in the user's language."""
	ar = is_arabic(lang)
	out = []
	for w in warnings or []:
		texts = STATEMENT_WARNINGS.get(w.get("code"))
		if not texts:
			continue
		side = SIDE_NAMES.get(w.get("side"), (w.get("side") or "", w.get("side") or ""))[1 if ar else 0]
		values = {"side": side, "lines": w.get("lines", ""), "count": w.get("count", "")}
		out.append((texts[1] if ar else texts[0]).format(**values))
	return out


def warning_lines(stored, lang):
	"""The stored books_warnings (JSON text or list) as sentences in the user's
	language, in a fixed order."""
	import json

	items = json.loads(stored) if isinstance(stored, str) else (stored or [])
	out = []
	for w in items:
		texts = WARNINGS.get(w.get("code"))
		if not texts:
			continue
		values = {
			"cleared": w.get("cleared", ""),
			"codes": "، ".join(w.get("codes") or []) if is_arabic(lang) else ", ".join(w.get("codes") or []),
			"ours_from": (w.get("ours") or ["", ""])[0],
			"ours_to": (w.get("ours") or ["", ""])[1],
			"supplier_from": (w.get("supplier") or ["", ""])[0],
			"supplier_to": (w.get("supplier") or ["", ""])[1],
			"same_number_pairs": w.get("same_number_pairs", ""),
			"smaller": w.get("smaller", ""),
			"ours_numbers": "–".join(str(n) for n in w.get("ours_numbers") or []),
			"supplier_numbers": "–".join(str(n) for n in w.get("supplier_numbers") or []),
		}
		out.append((texts[1] if is_arabic(lang) else texts[0]).format(**values))
	return out


def gap_note(s, lang):
	"""final / before review / not explainable (books.UNEXPLAINABLE)."""
	from kashef_reconciliation.services.books import UNEXPLAINABLE

	if any(w.get("code") in UNEXPLAINABLE for w in s.get("warning_codes") or []):
		return "⚠️ " + t("not explainable from these files", lang)
	return t("final", lang) if s["gap_is_final"] else "⚠️ " + t("before review", lang)


def reason_label(code, lang):
	en, ar = REASONS.get(code, (code, code))
	return ar if is_arabic(lang) else en


def is_arabic(lang):
	return (lang or "").lower().split("-")[0] == "ar"


def t(text, lang):
	return AR.get(text, text) if is_arabic(lang) else text


def status(value, lang):
	if not value:
		return DASH
	return AR_STATUS.get(value, value) if is_arabic(lang) else EN_STATUS.get(value, value)


def cell(value):
	"""Table-safe text: never 'None', no pipe breaking the table."""
	if value is None or value == "":
		return DASH
	return str(value).replace("|", "/").replace("\n", " ")


def money(value, precision, currency):
	"""'4,125.200 JOD' (the currency's precision), or — for no value."""
	if value is None:
		return DASH
	text = f"{float(value):,.{int(precision)}f}"
	return f"{text} {currency}" if currency else text


def codes(text, lang):
	"""'amount,transposition' -> 'Amount differs · Two digits swapped'."""
	parts = [p for p in (text or "").split(",") if p]
	return " · ".join(reason_label(p, lang) for p in parts) or DASH


def payment_label(row, lang):
	"""A line with no usable number and a negative amount is a payment (a
	ledger's credit column); say so instead of a bare dash."""
	amount = row.get("supplier_amount") if row.get("supplier_amount") is not None else row.get("our_amount")
	return t("Payment", lang) if amount is not None and amount < 0 else None


def summary_markdown(s, lang, precision, currency):
	"""s: get_summary's dict. Summary table + attention table, ready to paste."""
	c, tot = s["counts"], s["totals"]
	note = gap_note(s, lang)
	rows = [
		(t("Supplier total", lang), money(tot["supplier"], precision, currency)),
		(t("Our total", lang), money(tot["ours"], precision, currency)),
		(f"{t('Gap', lang)} · {note}", money(tot["gap"], precision, currency)),
		(t("Matched", lang), c["matched"]),
		(t("Matched with Differences", lang), c["matched_with_differences"]),
		(t("Suggested Match", lang), c["suggested"]),
		(t("Only on Supplier Statement", lang), c["only_on_supplier_statement"]),
		(t("Only in Our Books", lang), c["only_in_our_books"]),
		(t("Pending review", lang), c["pending_review"]),
		*([(t("Excluded lines", lang), c["excluded"])] if c.get("excluded") else []),
		(t("Independent check", lang), status(s["independent_check"] or "None", lang)),
	]
	out = [f"**{s['reconciliation']}** · {status(s['status'], lang)}", ""]
	if s.get("warnings"):
		out += [f"**⚠️ {t('Warnings', lang)}**", "", *[f"- {cell(w)}" for w in s["warnings"]], ""]
	out += [
		f"| {t('Item', lang)} | {t('Value', lang)} |",
		"|---|---|",
		*[f"| {cell(k)} | {cell(v)} |" for k, v in rows],
	]
	attention = s.get("rows_needing_attention") or []
	if attention:
		out += [
			"",
			f"**{t('Rows needing attention', lang)}**",
			"",
			f"| {t('Invoice', lang)} | {t('Result', lang)} | {t('Supplier', lang)} | {t('Ours', lang)} | {t('Reason', lang)} | {t('Review', lang)} |",
			"|---|---|---|---|---|---|",
		]
		for r in attention:
			reason = (
				" · ".join(
					x for x in (codes(r.get("differences"), lang), codes(r.get("reasons"), lang)) if x != DASH
				)
				or DASH
			)
			out.append(
				"| "
				+ " | ".join(
					[
						cell(r.get("invoice_no") or payment_label(r, lang)),
						cell(t(r.get("result"), lang)),
						money(r.get("supplier_amount"), precision, currency),
						money(r.get("our_amount"), precision, currency),
						cell(reason),
						cell(status(r.get("review"), lang)),
					]
				)
				+ " |"
			)
		if s.get("more_rows"):
			out += ["", f"+{s['more_rows']} · {t('more rows in the document', lang)}"]
	return "\n".join(out)


def open_list_markdown(candidates, lang):
	"""find_open's candidates as two Markdown lists: open reconciliations, then
	read statements not linked yet. No parentheses: '· ' separates details."""

	def details(c):
		bits = [status(c.get("status"), lang)]
		if c.get("type") == "statement":
			bits.insert(0, t(c["side"], lang) if c.get("side") else status("Needs Side", lang))
		else:
			if c.get("has_supplier_statement"):
				bits.append(t("has supplier statement", lang))
			if c.get("has_our_statement"):
				bits.append(t("has our books", lang))
		bits += [t(w, lang) for w in c.get("why") or []]
		return " · ".join(b for b in bits if b)

	out = []
	for title, kind in (
		("Open reconciliations", "reconciliation"),
		("Read statements not linked yet", "statement"),
	):
		out += [f"**{t(title, lang)}**", ""]
		items = [c for c in candidates if c.get("type") == kind]
		out += [f"- **{c['name']}** — {details(c)}" for c in items] or [f"- {t('none', lang)}"]
		out.append("")
	return "\n".join(out).rstrip("\n")
