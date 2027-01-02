"""A pack that was cut out of a photo taken at home -> as in a shop: straight, flat, and in clean light."""
import cv2
import numpy as np
from PIL import Image, ImageDraw

SIZE = 192
MARGIN = 5


def corners(mask: np.ndarray) -> np.ndarray | None:
    """The four corners of a pack that is a rectangle seen at an angle, from the top left and clockwise."""
    outline = max(cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0], key=cv2.contourArea)
    hull = cv2.convexHull(outline)
    for loose in np.arange(0.015, 0.12, 0.005):
        four = cv2.approxPolyDP(hull, loose * cv2.arcLength(hull, True), True)
        if len(four) <= 4:
            break
    if len(four) != 4:
        return None
    drawn = np.zeros_like(mask)
    cv2.fillConvexPoly(drawn, four, 1)
    if (drawn & mask).sum() < 0.955 * (drawn | mask).sum():
        return None
    p = four[:, 0].astype(np.float32)
    total, side = p.sum(1), p[:, 0] - p[:, 1]
    p = p[[total.argmin(), side.argmax(), total.argmax(), side.argmin()]]
    return p if len({tuple(x) for x in p}) == 4 else None


def flatten(rgb: np.ndarray, p: np.ndarray) -> tuple:
    """As if photographed from the front, with slightly round corners."""
    length = lambda a, b: np.linalg.norm(p[a] - p[b])
    w, h = length(0, 1) + length(3, 2), length(0, 3) + length(1, 2)
    w, h = int(420 * w / max(w, h)), int(420 * h / max(w, h))
    out, r = 5, 8  # a little of the edge is left out: there is background in it
    to = np.array([[-out, -out], [w + out, -out], [w + out, h + out], [-out, h + out]], np.float32)
    rgb = cv2.warpPerspective(rgb, cv2.getPerspectiveTransform(p, to), (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    alpha = np.zeros((h, w), np.float32)
    cv2.rectangle(alpha, (r, r), (w - r - 1, h - r - 1), 1, -1)
    return rgb, cv2.dilate(alpha, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1)))


def straighten(rgb: np.ndarray, alpha: np.ndarray) -> tuple:
    mask = alpha > 0.5
    (x, y), (w, h), angle = cv2.minAreaRect(np.argwhere(mask)[:, ::-1].astype(np.float32))
    angle = (angle + 45) % 90 - 45
    # Only when it is long enough, and close enough to a rectangle, to know which way is up.
    if 1 < abs(angle) <= 22 and max(w, h) > 1.12 * min(w, h) and mask.sum() > 0.72 * w * h:
        side = int(np.hypot(*alpha.shape)) + 4
        turn = cv2.getRotationMatrix2D((x, y), angle, 1)
        turn[:, 2] += side / 2 - x, side / 2 - y
        rgb = cv2.warpAffine(rgb, turn, (side, side), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
        alpha = cv2.warpAffine(alpha, turn, (side, side))
    alpha = cv2.GaussianBlur(alpha, (0, 0), max(alpha.shape) / 170)
    return rgb, np.clip((alpha - 0.55) / 0.3, 0, 1)


def light(rgb: np.ndarray, pack: np.ndarray) -> np.ndarray:
    """Takes out the yellow of a kitchen lamp, and spreads the brightness from dark to white."""
    L, a, b = cv2.split(cv2.cvtColor((np.clip(rgb, 0, 255) / 255).astype(np.float32), cv2.COLOR_RGB2LAB))
    white = pack & (L >= min(np.percentile(L[pack], 88), 97)) & (np.hypot(a, b) < 22)
    if white.sum() > 0.015 * pack.sum():
        a, b = a - np.clip(np.median(a[white]), 0, 8), b - np.clip(np.median(b[white]), 0, 14)
    dark, bright = min(np.percentile(L[pack], 1), 18), np.percentile(L[pack], 99)
    L = np.clip((L - dark) * 94 / max(bright - dark, 45) + 4, 0, 100)
    middle = np.median(L[pack]) / 100
    if middle < 0.5:
        L = (L / 100) ** np.clip(np.log(0.5) / np.log(max(middle, 0.05)), 0.72, 1) * 100
    local = cv2.createCLAHE(1.4, (4, 4)).apply((L * 2.55).astype(np.uint8)) / 2.55
    L = ((L + local) / 2).astype(np.float32)
    L = np.clip(L + 0.5 * (L - cv2.GaussianBlur(L, (0, 0), 1.2)), 0, 100)
    lab = cv2.merge([L, (a * 1.08).astype(np.float32), (b * 1.08).astype(np.float32)])
    return np.clip(cv2.cvtColor(lab, cv2.COLOR_LAB2RGB) * 255, 0, 255)


def outlined(photo: Image.Image, outline: list) -> Image.Image:
    """Cut by hand, where the networks failed. outline: x, y, x, y... in pixels of the photo."""
    mask = Image.new("L", photo.size)
    ImageDraw.Draw(mask).polygon(outline, fill=255)
    photo = photo.convert("RGB")
    photo.putalpha(mask)
    return photo


def finish(pack: Image.Image, studio=False) -> Image.Image:
    """pack: with transparency. studio: the photo was a good one to begin with."""
    x = np.asarray(pack).astype(np.float32)
    rgb, alpha = x[..., :3], x[..., 3] / 255
    p = None if studio else corners((alpha > 0.5).astype(np.uint8))
    rgb, alpha = straighten(rgb, alpha) if p is None else flatten(rgb, p)
    if not studio:
        rgb = light(rgb, alpha > 0.9)
    out = Image.fromarray(np.dstack([rgb.clip(0, 255), alpha * 255]).astype(np.uint8))
    out = out.crop(Image.fromarray(alpha > 0.3).getbbox())
    scale = (SIZE - 2 * MARGIN) / max(out.size)
    out = out.resize((max(1, round(out.width * scale)), max(1, round(out.height * scale))), Image.LANCZOS)
    page = Image.new("RGB", (SIZE, SIZE), "white")
    page.paste(out, ((SIZE - out.width) // 2, (SIZE - out.height) // 2), out)
    return page
