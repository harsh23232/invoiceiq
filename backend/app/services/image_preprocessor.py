"""OpenCV preprocessing for OCR.

Two variants, applied selectively (never "everything on every page"):
  basic     GRAYSCALE -> DESKEW (only if |skew| >= 0.3 deg)
            Keeps anti-aliased glyph edges, which protects decimal points and commas.
  enhanced  GRAYSCALE -> CONTRAST_CLAHE (only if contrast is low) -> DENOISE_MEDIAN
            -> ADAPTIVE_THRESHOLD -> DESKEW. Used as the retry when the basic pass is weak.
ORIENTATION_<deg> is applied only when Tesseract OSD reports a 90/180/270 rotation with
sufficient confidence.

Every geometric change is recorded as a 3x3 matrix mapping RENDER pixels -> PROCESSED pixels,
so OCR word boxes can be mapped back to PDF points (see to_page_points).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

MIN_DESKEW_DEG = 0.3
MAX_SKEW_DEG = 5.0


@dataclass
class Prepared:
    image: np.ndarray                    # 8-bit single channel
    operations: list[str] = field(default_factory=list)
    matrix: np.ndarray = field(default_factory=lambda: np.eye(3))  # render px -> processed px
    skew_angle: float = 0.0              # degrees applied (counter-clockwise positive)
    orientation: int = 0


def _affine3(m2x3: np.ndarray) -> np.ndarray:
    return np.vstack([m2x3, [0.0, 0.0, 1.0]])


def estimate_skew(gray: np.ndarray, max_angle: float = MAX_SKEW_DEG) -> float:
    """Projection-profile search: the rotation that makes text rows sharpest (max energy of the
    row-sum derivative). Returns the CCW correction angle in degrees."""
    h, w = gray.shape[:2]
    scale = min(1.0, 1000.0 / max(w, 1))
    small = cv2.resize(gray, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
    _, binary = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    sh, sw = binary.shape
    centre = (sw / 2, sh / 2)

    def score(angle: float) -> float:
        m = cv2.getRotationMatrix2D(centre, angle, 1.0)
        rot = cv2.warpAffine(binary, m, (sw, sh), flags=cv2.INTER_NEAREST, borderValue=0)
        proj = rot.sum(axis=1, dtype=np.float64)
        return float(np.sum(np.diff(proj) ** 2))

    coarse = np.arange(-max_angle, max_angle + 1e-9, 0.25)
    best = max(coarse, key=score)
    fine = np.arange(best - 0.25, best + 0.25 + 1e-9, 0.05)
    best = max(fine, key=score)
    return round(float(best), 2)


def rotate(gray: np.ndarray, angle: float) -> tuple[np.ndarray, np.ndarray]:
    h, w = gray.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    out = cv2.warpAffine(gray, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT,
                         borderValue=255)
    return out, _affine3(m)


def rotate_orientation(gray: np.ndarray, degrees: int) -> tuple[np.ndarray, np.ndarray]:
    """Rotate by a multiple of 90 deg clockwise; returns image and render->processed matrix."""
    h, w = gray.shape[:2]
    k = (degrees // 90) % 4
    if k == 0:
        return gray, np.eye(3)
    codes = {1: cv2.ROTATE_90_CLOCKWISE, 2: cv2.ROTATE_180, 3: cv2.ROTATE_90_COUNTERCLOCKWISE}
    out = cv2.rotate(gray, codes[k])
    mats = {1: [[0, -1, h - 1], [1, 0, 0]], 2: [[-1, 0, w - 1], [0, -1, h - 1]], 3: [[0, 1, 0], [-1, 0, w - 1]]}
    return out, _affine3(np.array(mats[k], dtype=float))


def _deskew(p: Prepared) -> Prepared:
    angle = estimate_skew(p.image)
    if abs(angle) >= MIN_DESKEW_DEG:
        p.image, m = rotate(p.image, angle)
        p.matrix = m @ p.matrix
        p.skew_angle = angle
        p.operations.append(f"DESKEW({angle:+.2f}deg)")
    else:
        p.operations.append(f"SKEW_CHECK({angle:+.2f}deg,not_applied)")
    return p


def to_gray(image: np.ndarray) -> np.ndarray:
    if image.ndim == 2:
        return image
    return cv2.cvtColor(image, cv2.COLOR_RGB2GRAY if image.shape[2] == 3 else cv2.COLOR_RGBA2GRAY)


def prepare_basic(image: np.ndarray, orientation: int = 0) -> Prepared:
    p = Prepared(to_gray(image), ["GRAYSCALE"])
    if orientation:
        p.image, m = rotate_orientation(p.image, orientation)
        p.matrix, p.orientation = m @ p.matrix, orientation
        p.operations.append(f"ORIENTATION({orientation}deg)")
    return _deskew(p)


def prepare_enhanced(image: np.ndarray, orientation: int = 0) -> Prepared:
    p = Prepared(to_gray(image), ["GRAYSCALE"])
    if orientation:
        p.image, m = rotate_orientation(p.image, orientation)
        p.matrix, p.orientation = m @ p.matrix, orientation
        p.operations.append(f"ORIENTATION({orientation}deg)")
    p = _deskew(p)  # deskew on greyscale before binarisation (better estimate, no jagged rotate)
    if float(p.image.std()) < 60:
        p.image = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(p.image)
        p.operations.append("CONTRAST_CLAHE")
    p.image = cv2.medianBlur(p.image, 3)
    p.operations.append("DENOISE_MEDIAN3")
    p.image = cv2.adaptiveThreshold(p.image, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 15)
    p.operations.append("ADAPTIVE_THRESHOLD")
    return p


def to_page_points(bbox_px: tuple[float, float, float, float], matrix: np.ndarray, dpi: int) -> list[float]:
    """Map a processed-image bbox back to PDF points (top-left origin): invert the recorded
    transform, take the axis-aligned box of the 4 corners, scale by 72/dpi."""
    x0, y0, x1, y1 = bbox_px
    inv = np.linalg.inv(matrix)
    pts = inv @ np.array([[x0, x1, x1, x0], [y0, y0, y1, y1], [1, 1, 1, 1]], dtype=float)
    s = 72.0 / dpi
    return [round(float(pts[0].min() * s), 2), round(float(pts[1].min() * s), 2),
            round(float(pts[0].max() * s), 2), round(float(pts[1].max() * s), 2)]
