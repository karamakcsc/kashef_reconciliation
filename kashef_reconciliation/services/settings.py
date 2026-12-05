"""Reader and matching settings. Switching models is a settings change only:
a reader is (provider row in Kashef Chat Settings → Providers, optional model
override on the same credentials, image mode). Adding rows or keys is never
done from here."""

import json
from decimal import Decimal

import frappe
from frappe import _

from kashef_reconciliation.services import match


def get():
	return frappe.get_single("Kashef Reconciliation Settings")


def _provider_row(provider_name):
	chat = frappe.get_single("Kashef Chat Settings")
	if provider_name:
		for row in chat.providers:
			if row.provider_name == provider_name and row.is_enabled:
				return row
		frappe.throw(
			_("Reader provider {0} is not an enabled row in Kashef Chat Settings").format(provider_name)
		)
	# Same fallback chain the chat uses for reading files.
	return chat.get_file_reading_provider_row(chat.get_provider_row())


def reader(which="primary"):
	"""{"row", "model", "mode", "timeout"} for the primary or second reader."""
	s = get()
	if which == "second":
		row = _provider_row(s.second_reader_provider or s.primary_reader_provider)
		model, mode = s.second_model_override, s.second_image_mode or "whole"
	elif which == "third":
		row = _provider_row(s.get("third_reader_provider") or s.primary_reader_provider)
		model, mode = s.get("third_model_override"), s.get("third_image_mode") or "strips"
	else:
		row = _provider_row(s.primary_reader_provider)
		model, mode = s.primary_model_override, s.primary_image_mode or "split"
	return {
		"row": row,
		"model": (model or "").strip() or row.model,
		"mode": mode,
		"timeout": s.reader_timeout_sec or 120,
		"strips": max(2, s.strips_count or 3),
		"adaptive": bool(s.get("image_preprocessing")),
		"fit": s.get("image_fit") or "Fixed",
		"glyphs": bool(s.get(f"{which}_glyph_fields")),
		# The second reader's cuts moved by half a part (extract.split_parts): rows
		# near the first reader's cut are read in the middle of a part (measured
		# 2026-12-05, DESIGN_NOTES "Reading quality").
		"offset": 0.5 if which == "second" and s.get("second_strip_offset") == "Half strip" else 0.0,
	}


def verify_mode():
	"""Off / Flagged only / Flagged + risky (services/verify.py). Off by default."""
	return get().get("verify_mode") or "Off"


def verify_reader():
	"""The reader of the zoomed check: its own provider/model, else the primary's."""
	s = get()
	primary = reader("primary")
	row = _provider_row(s.get("verify_provider")) if s.get("verify_provider") else primary["row"]
	model = (s.get("verify_model_override") or "").strip() or (
		primary["model"] if row is primary["row"] else row.model
	)
	return {**primary, "row": row, "model": model}


def shape_check_on():
	"""The shape check (services/shape_check.py). Off by default."""
	return get().get("shape_check") == "On"


def closed_check_on():
	"""The closed check (services/closed_check.py). Off by default."""
	return get().get("closed_check") == "On"


def closed_check_reader():
	"""The reader of the closed check: its own provider/model, else the primary's."""
	s = get()
	primary = reader("primary")
	row = _provider_row(s.get("closed_check_provider")) if s.get("closed_check_provider") else primary["row"]
	model = (s.get("closed_check_model_override") or "").strip() or (
		primary["model"] if row is primary["row"] else row.model
	)
	return {**primary, "row": row, "model": model}


def consensus_mode():
	"""Off / Second only / Tie-break. "Second only" (the default) is the
	behaviour before the setting existed: the second reading runs when
	enable_second_read is on and only highlights cells."""
	s = get()
	mode = s.get("consensus_mode") or "Second only"
	if mode == "Second only" and not s.enable_second_read:
		return "Off"
	return mode


def match_cfg():
	s = get()
	return {
		"amount_tol": Decimal(str(s.amount_tolerance if s.amount_tolerance is not None else 0.005)),
		"date_tol_days": s.date_tolerance_days or 0,
		"suggest_days": s.suggest_window_days or 45,
		"amount_only_window_days": s.amount_only_window_days
		if s.amount_only_window_days is not None
		else 7,
		"confusables": match.parse_confusables(s.confusable_digit_pairs),
		"limit_to_our_period": bool(s.limit_to_our_period),
	}


def snapshot(cfg):
	"""JSON copy of the matching settings used for a run (re-runs are explainable)."""
	return json.dumps(
		{
			**cfg,
			"amount_tol": str(cfg["amount_tol"]),
			"confusables": ["".join(sorted(p)) for p in cfg["confusables"]],
		}
	)
