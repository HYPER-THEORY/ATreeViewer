"""Core data layer: .atree parsing, decoding and the read-only data model.

Owner: dev1. Nothing in this package may import PySide6 or wgpu, and it must
import with no Qt present at all.
"""

from __future__ import annotations

from .camera import OrbitCamera
from .errors import AtreeError, AtreeFormatError, AtreeIoError
from .materials import (
    DEFAULT_ALPHA_CLIP,
    MaterialParams,
    MaterialTable,
)
from .model import Geometry, RepresentationId
from .resource import AtreeResource, find_assets, representation_dict

__all__ = [
    "AtreeError",
    "AtreeFormatError",
    "AtreeIoError",
    "AtreeResource",
    "DEFAULT_ALPHA_CLIP",
    "Geometry",
    "MaterialParams",
    "MaterialTable",
    "OrbitCamera",
    "RepresentationId",
    "find_assets",
    "representation_dict",
]
