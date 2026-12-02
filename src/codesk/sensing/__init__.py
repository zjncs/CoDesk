"""Sensing layer: screen capture, visual diff, local OCR, and optional macOS AX tree."""

from codesk.sensing.ax_tree import AXWindowSnapshot, MacAXExtractor
from codesk.sensing.frame_diff import BBox, FrameDiffDetector, VisualChangeResult
from codesk.sensing.ocr import LocalOCREngine, OCRResult
from codesk.sensing.screen_capture import CapturedFrame, ScreenCaptureService

__all__ = [
    "AXWindowSnapshot",
    "BBox",
    "CapturedFrame",
    "FrameDiffDetector",
    "LocalOCREngine",
    "MacAXExtractor",
    "OCRResult",
    "ScreenCaptureService",
    "VisualChangeResult",
]
