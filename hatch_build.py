"""Hatch build hook: bundle the built UI (web/dist) into the wheel as cadwatch/static."""

from __future__ import annotations

from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class CustomBuildHook(BuildHookInterface):
    def initialize(self, version, build_data):
        dist = Path(self.root, "web", "dist")
        # A plain force-include fails when web/dist is missing, and the UI is built separately.
        if version != "editable" and dist.is_dir():
            build_data["force_include"][str(dist)] = "cadwatch/static"
