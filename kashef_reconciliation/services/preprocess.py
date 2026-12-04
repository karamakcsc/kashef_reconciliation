"""Page image preparation before a vision reading, with Pillow only (no OpenCV,
no numpy). Off by default (Kashef Reconciliation Settings > image_preprocessing);
tools_eval measures it against the plain rendering.

prepare(image)      grayscale, contrast stretch, deskew, crop to the written area
quiet_cuts(...)     where to cut a page into strips: at the least-inked row near
                    each even cut, so a cut doesn't run through a handwritten row

EXIF orientation is already applied when a photo is loaded
(file_reader.load_image); PDF pages are rendered upright.
"""

from PIL import Image, ImageOps

DESKEW_MAX = 5.0  # degrees; a copied or photographed page is rarely tilted more
DESKEW_STEP = 0.25
DESKEW_MIN = 0.2  # below this, rotating only blurs
WORK_WIDTH = 600  # the analysis runs on a copy this wide
INK = 110  # 0-255 gray level counted as ink after the contrast stretch
MARGIN = 0.015  # kept around the written area, share of each side


def prepare(image):
	"""(prepared image, {"angle", "crop"}) for one page image."""
	im = ImageOps.autocontrast(image.convert("L"), cutoff=1)
	angle = skew_angle(im)
	if abs(angle) >= DESKEW_MIN:
		im = im.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=255)
	box = content_box(im)
	if box:
		im = im.crop(box)
	return im, {"angle": angle, "crop": box}


def _ink(im, width=WORK_WIDTH):
	"""Small inverted copy: ink bright, paper black."""
	scale = width / im.width
	small = im.resize((width, max(1, int(im.height * scale))), Image.Resampling.BILINEAR)
	return ImageOps.invert(small).point(lambda v: 255 if v > 255 - INK else 0), scale


def _row_profile(ink):
	"""Mean ink per pixel row (a 1-pixel-wide BOX resize averages each row)."""
	return list(ink.resize((1, ink.height), Image.Resampling.BOX).getdata())


def _col_profile(ink):
	return list(ink.resize((ink.width, 1), Image.Resampling.BOX).getdata())


def _variance(values):
	n = len(values) or 1
	mean = sum(values) / n
	return sum((v - mean) ** 2 for v in values) / n


def skew_angle(im):
	"""The rotation (degrees) that makes the rows of writing most horizontal:
	the angle whose horizontal ink profile has the sharpest peaks."""
	ink, _ = _ink(im)
	best, best_score = 0.0, -1.0
	steps = int(DESKEW_MAX / DESKEW_STEP)
	for k in range(-steps, steps + 1):
		angle = k * DESKEW_STEP
		rotated = ink.rotate(angle, resample=Image.Resampling.BILINEAR, fillcolor=0) if angle else ink
		score = _variance(_row_profile(rotated))
		if score > best_score:
			best, best_score = angle, score
	return best


def content_box(im):
	"""(left, top, right, bottom) of the written area plus a margin, or None.
	Rows and columns with almost no ink (specks, scanner edges) are ignored."""
	ink, scale = _ink(im)
	rows, cols = _row_profile(ink), _col_profile(ink)

	def span(profile):
		# Two ink pixels are enough: a faint margin note must stay in.
		on = [i for i, v in enumerate(profile) if v > 0.6]
		return (on[0], on[-1] + 1) if on else None

	r, c = span(rows), span(cols)
	if not r or not c:
		return None
	w, h = im.size
	mx, my = int(w * MARGIN), int(h * MARGIN)
	box = (
		max(0, int(c[0] / scale) - mx),
		max(0, int(r[0] / scale) - my),
		min(w, int(c[1] / scale) + mx),
		min(h, int(r[1] / scale) + my),
	)
	# Never crop away more than a quarter of the page: a mostly blank scan
	# with one mark would otherwise become a thumbnail.
	if (box[2] - box[0]) * (box[3] - box[1]) < 0.25 * w * h:
		return None
	return box


def quiet_cuts(image, n, window=0.06):
	"""n-1 y positions to cut the page into n strips: near each even cut, the
	row with the least ink once vertical rules (table borders) are masked."""
	ink, scale = _ink(image)
	cols = _col_profile(ink)
	rules = [x for x, v in enumerate(cols) if v > 255 * 0.25]
	if rules:
		masked = ink.copy()
		for x in rules:
			masked.paste(0, (max(0, x - 1), 0, min(ink.width, x + 2), ink.height))
		ink = masked
	rows = _row_profile(ink)
	h = len(rows)
	cuts = []
	for k in range(1, n):
		centre = int(k * h / n)
		lo, hi = max(1, centre - int(window * h)), min(h - 1, centre + int(window * h))
		y = min(range(lo, hi), key=lambda i: (rows[i], abs(i - centre)))
		cuts.append(int(y / scale))
	return cuts
