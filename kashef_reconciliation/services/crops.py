"""Approximate per-line crops of a page image, so a reviewer sees the
handwriting next to the values read from it. Pure (Pillow only, no frappe).

The model returns no coordinates, and finding the rows from ink bands failed
on the Phase 1 sample (37/2/15 bands for 19/2/18 rows: ruled tables, margin
notes, rows written across two lines). So a line's place is estimated from its
order on the page: the written area (preprocess.content_box) is split into one
slot per line read from that page, and the crop takes the line's slot plus
MARGIN_ROWS slots above and below. The line is then near the middle of the
crop, but the crop is approximate: the forms say so.
"""

from PIL import Image, ImageOps

from kashef_reconciliation.services import preprocess

# Three rows above and below, not two: blank rows at the foot of a table (two
# on KST-2026-00008 page 3) put the estimate up to two rows off.
MARGIN_ROWS = 3
# A row is rarely taller than this share of the page. A page with a few lines
# in a tall ruled table (page 2: two lines) then starts at the table's top
# instead of spreading its lines over the empty rows.
ROW_MAX_SHARE = 0.06
RULE_MIN_SPAN = 0.3  # a rule runs at least this share of the page height
RULE_GAP = 0.01  # gaps up to this share of the height don't break a rule
MAX_WIDTH = 1400  # px; enough to read handwriting, small enough to load quickly
JPEG_QUALITY = 70


def row_box(size, area, k, n, margin=MARGIN_ROWS):
	"""(left, top, right, bottom) for row k (0-based) of n rows spread evenly
	over area (left, top, right, bottom) of an image of size (w, h), each at
	most ROW_MAX_SHARE of the height, plus `margin` rows above and below,
	clipped to the image."""
	w, h = size
	left, top, right, bottom = area or (0, 0, w, h)
	n = max(1, n)
	k = min(max(0, k), n - 1)
	slot = min((bottom - top) / n, ROW_MAX_SHARE * h)
	y0 = top + (k - margin) * slot
	y1 = top + (k + 1 + margin) * slot
	return (int(left), max(0, int(y0)), int(right), min(h, int(round(y1))))


def written_area(image):
	"""The written area of a page (content_box), or the whole page."""
	box = preprocess.content_box(image.convert("L"))
	return box or (0, 0, image.width, image.height)


def _trace(px, w, h, x0, min_len, gap):
	"""(top, bottom) of the longest near-vertical line through column x0: it
	may step one pixel sideways per row (a tilted page) and bridge gaps up to
	`gap` rows. None if shorter than min_len."""
	best, start, last, x = None, None, None, x0
	for y in range(h):
		hit = next((c for c in (x, x - 1, x + 1) if 0 <= c < w and px[c, y]), None)
		if hit is None:
			if start is not None and y - last > gap:
				start, x = None, x0
			continue
		if start is None:
			start = y
		x, last = hit, y
		if best is None or last - start > best[1] - best[0]:
			best = (start, last)
	return best if best and best[1] - best[0] >= min_len else None


def _rule_map(image, width=600):
	"""Small copy where a pixel is on if any ink fell in it: the page is
	binarized at full size first, so 1-2 px table rules survive the shrink."""
	gray = ImageOps.autocontrast(image.convert("L"), cutoff=1)
	ink = gray.point(lambda v: 255 if v < 255 - preprocess.INK else 0)
	scale = width / ink.width
	small = ink.resize((width, max(1, int(ink.height * scale))), Image.Resampling.BOX)
	small = small.point(lambda v: 255 if v > 40 else 0)
	return small, scale


def table_area(image):
	"""(left, top, right, bottom, header_rows) of a ruled table: the span of its
	vertical rules (column borders), which leaves out the letterhead and the
	footer. header_rows is 1 (the column titles sit inside the rules). A page
	without rules gives its written area and header_rows 0."""
	ink, scale = _rule_map(image)
	w, h = ink.size
	px = ink.load()
	runs = []
	# A tilted page (KST-2026-00008 page 2) moves a rule ~7 px sideways over
	# its length here, so each rule is traced, not read as one column.
	for x in range(w):
		run = _trace(px, w, h, x, RULE_MIN_SPAN * h, max(1, int(RULE_GAP * h)))
		if run:
			runs.append((x, run))
	if not runs:
		return (*written_area(image), 0)
	# Only the long rules count (a border that starts lower down, as on
	# KST-2026-00008 page 2, would pull a median down); the table runs from the
	# highest start to the lowest end among them. Their lowest end, not the
	# median: on page 3 some column rules stop above the last rows.
	longest = max(r[1][1] - r[1][0] for r in runs)
	runs = [r for r in runs if r[1][1] - r[1][0] >= 0.6 * longest]
	top, bottom = min(r[1][0] for r in runs), max(r[1][1] for r in runs)
	left, right = min(r[0] for r in runs), max(r[0] for r in runs)
	return (int(left / scale), int(top / scale), int((right + 1) / scale), int((bottom + 1) / scale), 1)


def page_crops(image, n, max_width=MAX_WIDTH, upscale=1.0):
	"""[crop image] for the n lines read from one page, in reading order. The
	crop keeps the page's full width (amounts are often written beside the
	table) and the table's rows: slot 0 is the column titles. upscale enlarges
	each crop (LANCZOS) before the max_width cap, for the zoomed check."""
	left, top, right, bottom, header = table_area(image)
	area = (0, top, image.width, bottom)
	out = []
	for k in range(n):
		crop = image.crop(row_box(image.size, area, k + header, n + header))
		width = min(max_width, int(crop.width * upscale))
		if width != crop.width:
			crop = crop.resize((width, max(1, int(crop.height * width / crop.width))), Image.Resampling.LANCZOS)
		out.append(crop)
	return out
