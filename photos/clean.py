"""A photo that someone took at home -> the pack alone, on white. Or nothing, when it does not come out clean.

Two networks find the pack, each in its own way. Where they agree the cut is nearly always good.
"""
from io import BytesIO
from pathlib import Path

import numpy as np
import onnxruntime as ort
from ai_edge_litert.interpreter import Interpreter
from PIL import Image, ImageOps
from scipy import ndimage

SIZE = 192
AGREE = 0.85
MODELS = Path(__file__).with_name("models")


def network(name: str):
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    return ort.InferenceSession(str(MODELS / name), options, providers=["CPUExecutionProvider"])


class Cutter:
    def __init__(self):
        self.isnet, self.u2net = network("isnet-general-use.onnx"), network("u2net.onnx")
        self.people = Interpreter(str(MODELS / "selfie_multiclass_256x256.tflite"), num_threads=1)
        self.people.allocate_tensors()

    @staticmethod
    def run(net, im: Image.Image, side: int, mean, std) -> np.ndarray:
        x = np.asarray(im.resize((side, side), Image.LANCZOS), np.float32) / 255
        x = ((x - mean) / std).transpose(2, 0, 1)[None].astype(np.float32)
        m = net.run(None, {net.get_inputs()[0].name: x})[0][0, 0]
        m = (m - m.min()) / (m.max() - m.min() + 1e-6)
        return np.asarray(Image.fromarray((m * 255).astype(np.uint8)).resize(im.size, Image.LANCZOS), np.float32) / 255

    def skin(self, im: Image.Image) -> np.ndarray:
        given, result = self.people.get_input_details()[0]["index"], self.people.get_output_details()[0]["index"]
        self.people.set_tensor(given, np.asarray(im.resize((256, 256)), np.float32)[None] / 255)
        self.people.invoke()
        kind = self.people.get_tensor(result)[0].argmax(-1)
        found = np.isin(kind, (2, 3)).astype(np.uint8) * 255  # skin of the body and of the face
        return np.asarray(Image.fromarray(found).resize(im.size)) > 127

    def masks(self, im: Image.Image) -> tuple:
        return (self.run(self.isnet, im, 1024, 0.5, 1.0),
                self.run(self.u2net, im, 320, (0.485, 0.456, 0.406), (0.229, 0.224, 0.225)) > 0.5)

    def cut(self, im: Image.Image) -> tuple:
        """(how good it seems, up to 1, the pack on white), or (0, None)."""
        mask, other = self.masks(im)
        found = self.judge(im, mask, other)
        if found[1]:
            return found
        # When the pack fills the photo, they see only the print on it. With white around it they see the pack.
        # Then they take all of the photo easily, so what they saw before has to reach from side to side.
        seen = (mask > 0.5) | other
        if min(seen.any(0).mean(), seen.any(1).mean()) < 0.7:
            return 0, None
        wide = ImageOps.expand(im, max(im.size) // 8, "white")
        agree, page = self.judge(wide, *self.masks(wide))
        return agree * 0.9, page

    def judge(self, im: Image.Image, mask: np.ndarray, other: np.ndarray) -> tuple:
        on = mask > 0.5
        if on.mean() < 0.05:
            return 0, None
        agree = float((on & other).sum() / (on | other).sum())
        parts, count = ndimage.label(on)
        sizes = ndimage.sum(on, parts, range(1, count + 1))
        pack = ndimage.binary_fill_holes(parts == 1 + int(np.argmax(sizes)))
        rows, cols = np.where(pack)
        box = (cols.min(), rows.min(), cols.max() + 1, rows.max() + 1)
        if (agree < AGREE
                or sizes.max() < 0.88 * sizes.sum()  # pieces of the print on the pack
                or on.sum() < 0.8 * pack.sum()  # holes
                or pack.sum() < 0.55 * (box[2] - box[0]) * (box[3] - box[1])  # not the shape of a pack
                or (self.skin(im) & pack).sum() > 0.03 * pack.sum()):  # fingers
            return 0, None
        alpha = np.where(pack, np.maximum(mask, ndimage.binary_erosion(pack, iterations=2)), 0)
        out = brighten(im, pack)
        out.putalpha(Image.fromarray((alpha * 255).astype(np.uint8)))
        out = out.crop(box)
        out.thumbnail((SIZE, SIZE), Image.LANCZOS)
        page = Image.new("RGB", (SIZE, SIZE), "white")
        page.paste(out, ((SIZE - out.width) // 2, (SIZE - out.height) // 2), out)
        return agree, page


def brighten(im: Image.Image, pack: np.ndarray) -> Image.Image:
    """Kitchens are dark. The brightest parts of the pack become nearly white, within reason."""
    x = np.asarray(im, np.float32)
    top = np.percentile(x[pack].max(-1), 97)
    return Image.fromarray(np.clip(x * min(1.5, max(1.0, 245 / top)), 0, 255).astype(np.uint8))


def prepare(im: Image.Image, part: list) -> Image.Image:
    im = im.convert("RGB").rotate(-part[0], expand=True)
    return im.crop(part[1:]) if len(part) > 1 else im


def best(cutter: Cutter, photos) -> Image.Image | None:
    """The first photo that is cut very well, or else the best of them."""
    found = (0, None)
    for im in photos:
        found = max(found, cutter.cut(im), key=lambda f: f[0])
        if found[0] > 0.95:
            break
    return found[1]


def webp(im: Image.Image) -> bytes:
    data = BytesIO()
    im.save(data, "WEBP", quality=78, method=6)
    return data.getvalue()
