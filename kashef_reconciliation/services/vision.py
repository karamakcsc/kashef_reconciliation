"""What a page image becomes before the model reads it, and how to keep the
handwriting legible (layer 1 of the reading improvements, 2026-12-05).

Providers downscale large images before reading them:
- Anthropic, Opus 4.7 and later and Sonnet 5 and later (the high-resolution
  tier, which includes Opus 5.5 and Sonnet 5.5): up to 2576 px on the long edge
  and 4784 visual tokens, about one token per 28x28 patch (claude-api skill,
  shared/model-migration.md, 2026-12-05). A larger image is scaled down to fit.
- OpenAI, detail "high": the image is fit into 2048x2048, then scaled so its
  short side is at most 768 px. That is from community posts, not an official
  page found on 2026-12-05; one unconfirmed post says the mini/nano models use
  32 px patches, up to 1536, instead. Both are treated as estimates.

kashef_chat's JPEG helper also caps every image at 2000 px (IMAGE_MAX_SIDE), so
this module encodes its own images when it fits them.

Measured on the two samples: digits are about 21-24 px tall on the phone photo
(1200x1600) and about 30 px on the 200 dpi PDF. Neither is downscaled by
Anthropic, but a digit is smaller than one 28 px patch, so a moderate upscale
(LANCZOS, at most MAX_UPSCALE) is the only lever there. OpenAI shrank the PDF's
split halves to 0.59, which more, shorter strips avoid. No other processing:
contrast and deskew made readings worse (Phase 1).

Pure: Pillow and numpy only (kashef_chat dependencies), no frappe.
"""

import base64
import io
import math

import numpy as np
from PIL import Image, ImageOps

from kashef_reconciliation.services.preprocess import INK  # the same ink threshold as the crops

ANTHROPIC_LONG_EDGE = 2576
ANTHROPIC_MAX_PIXELS = 4784 * 28 * 28  # 4784 visual tokens of 28x28 px (~3.75 MP)
OPENAI_FIT = 2048
OPENAI_SHORT = 768
OPENAI_PATCH_PIXELS = 1536 * 32 * 32  # mini/nano, unconfirmed

MIN_GLYPH_PX = 40  # a digit at least this tall: more than one 28 px patch
MAX_UPSCALE = 2.0
MAX_DPI = 400
OVERLAP = 0.06  # share of a part's height repeated in the next part
JPEG_QUALITY = 90  # the zero is a dot of a few pixels; keep JPEG artefacts low


def provider_kind(row, model=""):
	"""anthropic / openai / openai_patch / None (unknown: keep the fixed behaviour)."""
	t = (getattr(row, "provider_type", None) or "").lower()
	if t == "anthropic":
		return "anthropic"
	if t == "openai":
		m = (model or getattr(row, "model", "") or "").lower()
		return "openai_patch" if ("mini" in m or "nano" in m) else "openai"
	return None


def provider_scale(kind, w, h):
	"""The factor (<= 1) the provider applies to a w x h image before reading."""
	if kind == "anthropic":
		return min(1.0, ANTHROPIC_LONG_EDGE / max(w, h), math.sqrt(ANTHROPIC_MAX_PIXELS / (w * h)))
	if kind == "openai":
		s = min(1.0, OPENAI_FIT / max(w, h))
		return s * min(1.0, OPENAI_SHORT / (min(w, h) * s))
	if kind == "openai_patch":
		return min(1.0, math.sqrt(OPENAI_PATCH_PIXELS / (w * h)))
	return 1.0


def glyph_height(image):
	"""Typical height in px of a handwritten digit, an estimate: 1.5 x the
	median vertical ink run between 0.6% and 5% of the page height (a stroke is
	shorter than the whole digit; table rules fall outside the range). None if
	there is too little ink. Against connected-component heights: photo 18 vs
	24 px, PDF pages 33/39/33 vs 30/29/32. The 90th percentile was tried first:
	the rules of a page with two lines pulled it to 59 px."""
	gray = np.asarray(ImageOps.autocontrast(image.convert("L"), cutoff=1))
	ink = gray < 255 - INK
	h = ink.shape[0]
	lo, hi = max(2, int(0.006 * h)), int(0.05 * h)
	runs = []
	for x in range(0, ink.shape[1], 2):
		d = np.diff(np.concatenate(([0], ink[:, x].astype(np.int8), [0])))
		length = np.where(d == -1)[0] - np.where(d == 1)[0]
		runs.append(length[(length >= lo) & (length <= hi)])
	runs = np.concatenate(runs) if runs else np.array([])
	return float(1.5 * np.median(runs)) if runs.size >= 50 else None


def upscale_for(glyph_px, width, kind):
	"""How much to enlarge the page: enough for MIN_GLYPH_PX, at most MAX_UPSCALE,
	and never so wide that the provider would shrink it back."""
	if not glyph_px or glyph_px >= MIN_GLYPH_PX:
		u = 1.0
	else:
		u = min(MAX_UPSCALE, MIN_GLYPH_PX / glyph_px)
	# Below 1 only when the page is wider than the provider reads (a PDF
	# rendered at a high DPI): the provider would shrink it anyway.
	if kind == "anthropic":
		u = min(u, ANTHROPIC_LONG_EDGE / width)
	elif kind == "openai":
		u = min(u, OPENAI_FIT / width)
	return u


def max_part_height(kind, width):
	"""Tallest part of this width the provider reads without shrinking it."""
	if kind == "anthropic":
		return int(min(ANTHROPIC_LONG_EDGE, ANTHROPIC_MAX_PIXELS / width))
	if kind == "openai":
		return OPENAI_SHORT if width >= OPENAI_SHORT else OPENAI_FIT
	if kind == "openai_patch":
		return int(OPENAI_PATCH_PIXELS / width)
	return None


def plan(width, height, glyph_px, kind, min_parts=2):
	"""{upscale, parts} for a page: the number of overlapping horizontal parts
	so that none is shrunk by the provider (at least min_parts)."""
	u = upscale_for(glyph_px, width, kind)
	w, h = width * u, height * u
	limit = max_part_height(kind, w)
	n = min_parts
	if limit:
		# n parts of height h/n plus the overlap on both sides.
		while n < 12 and (h / n) * (1 + 2 * OVERLAP) > limit:
			n += 1
	return {"upscale": round(u, 3), "parts": n}


def cut(image, n):
	"""[(label, image)]: n horizontal parts with OVERLAP of a part's height."""
	if n <= 1:
		return [("whole", image)]
	width, height = image.size
	step = height / n
	pad = int(step * OVERLAP)
	out = []
	for k in range(n):
		top, bottom = max(0, int(k * step) - pad), min(height, int((k + 1) * step) + pad)
		label = ("top", "bottom")[k] if n == 2 else f"strip {k + 1}"
		out.append((label, image.crop((0, top, width, bottom))))
	return out


def fit_parts(image, kind, min_parts=2, glyph_px=None):
	"""(parts, record) for one page: parts as [(label, image)] after the
	upscale, and the record of what is sent (sizes, provider scale, digit
	height before and after) for the reading's raw data."""
	render_dpi = image.info.get("render_dpi")
	glyph_px = glyph_height(image) if glyph_px is None else glyph_px
	p = plan(image.width, image.height, glyph_px, kind, min_parts)
	if abs(p["upscale"] - 1.0) > 0.001:
		image = image.resize(
			(round(image.width * p["upscale"]), round(image.height * p["upscale"])), Image.Resampling.LANCZOS
		)
	parts = cut(image, p["parts"])
	sent = []
	for label, part in parts:
		s = provider_scale(kind, part.width, part.height)
		sent.append(
			{
				"part": label,
				"w": part.width,
				"h": part.height,
				"provider_scale": round(s, 3),
				"downscaled": s < 0.999,
				"glyph_px": round(glyph_px * p["upscale"] * s, 1) if glyph_px else None,
			}
		)
	record = {
		"fit": "Adaptive",
		"kind": kind,
		"render_dpi": render_dpi,
		"glyph_px_source": glyph_px and round(glyph_px, 1),
		**p,
		"sent": sent,
	}
	return parts, record


def fixed_record(parts, kind, glyph_px=None, cap=2000):
	"""The same record for the fixed split (kashef_chat's 2000 px JPEG cap)."""
	sent = []
	for label, part in parts:
		c = min(1.0, cap / max(part.size))
		w, h = part.width * c, part.height * c
		s = provider_scale(kind, w, h) * c
		sent.append(
			{
				"part": label,
				"w": round(w),
				"h": round(h),
				"provider_scale": round(s, 3),
				"downscaled": s < 0.999,
				"glyph_px": round(glyph_px * s, 1) if glyph_px else None,
			}
		)
	return {"fit": "Fixed", "kind": kind, "glyph_px_source": glyph_px and round(glyph_px, 1), "sent": sent}


def dpi_for(glyph_px_at, dpi_at, page_width_at, kind):
	"""A render DPI that gives MIN_GLYPH_PX digits (at most MAX_DPI, and not
	wider than the provider reads), from a first render at dpi_at."""
	if not glyph_px_at or glyph_px_at >= MIN_GLYPH_PX:
		return dpi_at
	dpi = min(MAX_DPI, dpi_at * MIN_GLYPH_PX / glyph_px_at)
	if kind == "anthropic":
		dpi = min(dpi, dpi_at * ANTHROPIC_LONG_EDGE / page_width_at)
	elif kind == "openai":
		dpi = min(dpi, dpi_at * OPENAI_FIT / page_width_at)
	return int(max(dpi_at, dpi))


def jpeg(image, max_side=ANTHROPIC_LONG_EDGE):
	"""{"mime", "data"} as kashef_chat's image_to_jpeg, without its 2000 px cap."""
	image = image.convert("RGB") if image.mode not in ("RGB", "L") else image.copy()
	image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
	out = io.BytesIO()
	image.save(out, format="JPEG", quality=JPEG_QUALITY, optimize=True)
	return {"mime": "image/jpeg", "data": base64.b64encode(out.getvalue()).decode("ascii")}
