"""Lightweight offline OCR wrapper using rapidocr-onnxruntime."""

from __future__ import annotations

from typing import Sequence

import cv2
import numpy as np
from rapidocr_onnxruntime import RapidOCR


class OCREngine:
    """Singleton-friendly RapidOCR wrapper with fast batched single-line recognition."""

    _instance: "OCREngine | None" = None

    def __init__(self) -> None:
        self._ocr = RapidOCR()

    @classmethod
    def get(cls) -> "OCREngine":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @staticmethod
    def _prep_crop(crop: np.ndarray, target_height: int = 48) -> np.ndarray:
        """Normalize crop height to ~48px (native PP-OCRv4 CRNN height) for 720p~4K consistency."""
        if crop is None or crop.size == 0:
            return np.full((32, 32, 3), 255, dtype=np.uint8)
        h, w = crop.shape[:2]
        if h != target_height and h > 0:
            scale = target_height / float(h)
            interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC
            crop = cv2.resize(
                crop,
                (max(1, int(round(w * scale))), target_height),
                interpolation=interp,
            )
        return crop

    def recognize_batch(
        self, crops: Sequence[np.ndarray], target_height: int = 48
    ) -> list[tuple[str, float]]:
        """Run CRNN text recognition directly on pre-cropped single-line ROIs in one batch."""
        if not crops:
            return []
        prepped = [self._prep_crop(c, target_height=target_height) for c in crops]
        # rapidocr-onnxruntime >=1.4 renamed `text_recognizer` to `text_rec`
        recognizer = getattr(self._ocr, "text_rec", None) or getattr(self._ocr, "text_recognizer", None)
        if recognizer is not None:
            res, _ = recognizer(prepped)
        else:
            res = []
            for img in prepped:
                single, _ = self._ocr(img, use_det=False, use_cls=False, use_rec=True)
                if single and isinstance(single[0], (list, tuple)) and len(single[0]) >= 2:
                    res.append((single[0][0], single[0][1]))
                else:
                    res.append(("", 0.0))
        out: list[tuple[str, float]] = []
        if not res:
            return [("", 0.0)] * len(crops)
        for item in res:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                out.append((str(item[0]).strip(), float(item[1])))
            else:
                out.append(("", 0.0))
        while len(out) < len(crops):
            out.append(("", 0.0))
        return out

    def recognize_one(self, crop: np.ndarray, target_height: int = 48) -> tuple[str, float]:
        return self.recognize_batch([crop], target_height=target_height)[0]

    def detect_and_recognize(
        self, crop: np.ndarray, target_height: int = 96
    ) -> list[tuple[str, float]]:
        """Full det+rec fallback when text box may contain multiple lines."""
        prepped = self._prep_crop(crop, target_height=target_height)
        res, _ = self._ocr(prepped)
        if not res:
            return []
        return [(str(r[1]).strip(), float(r[2])) for r in res]
