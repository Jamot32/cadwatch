"""Tiny solid-modelling helpers for the built-in demo, on trimesh alone.

trimesh needs an extra engine (manifold3d or Blender) for booleans, and cadwatch must not depend
on one just for its demo. So holes are never cut: a plate is meshed directly around its cutouts.
"""

from __future__ import annotations
