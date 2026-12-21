"""Spatial coordinate & transform conversion from Jianying to FCP7 XML (DaVinci Resolve)."""

from __future__ import annotations

from typing import List, Tuple

from .models import ClipTransform


def jianying_scale_to_fcp7_percent(scale_x: float, scale_y: float) -> Tuple[float, bool]:
    """Convert Jianying scale multipliers (1.0 = Fit) to FCP7 Basic Motion Scale (%).

    Returns (scale_percent, is_non_uniform).
    """
    non_uniform = abs(scale_x - scale_y) > 1e-3
    return scale_x * 100.0, non_uniform


def jianying_pos_to_fcp7_center(pos_x: float, pos_y: float) -> Tuple[float, float]:
    """Convert Jianying half-canvas normalized offset (+x right, +y up)
    to FCP7 Basic Motion Center (<horiz>, <vert>) in full-canvas fraction (+horiz right, +vert down).
    """
    return pos_x * 0.5, -pos_y * 0.5


def jianying_alpha_to_fcp7_opacity(alpha: float) -> float:
    """Convert Jianying 0..1 opacity to FCP7 Opacity 0..100."""
    return max(0.0, min(100.0, alpha * 100.0))


def describe_transform_notes(transform: ClipTransform) -> List[str]:
    """Return human-readable notes for transform properties that have caveats in FCP7 XML."""
    notes: List[str] = []
    if abs(transform.scale_x - transform.scale_y) > 1e-3:
        notes.append(
            f"Non-uniform scale in Jianying (x={transform.scale_x:.4f}, y={transform.scale_y:.4f}); "
            "FCP7 Basic Motion applies uniform scale_x — verify Zoom Y in Resolve."
        )
    if transform.flip_h or transform.flip_v:
        flips = []
        if transform.flip_h:
            flips.append("horizontal")
        if transform.flip_v:
            flips.append("vertical")
        notes.append(f"Jianying flip ({', '.join(flips)}) is not natively represented in FCP7 Basic Motion.")
    return notes
