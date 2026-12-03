"""Shared fixtures for ``tests/github/`` tests."""

from __future__ import annotations

import importlib.util
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest


@pytest.fixture
def load_gh_script(request: pytest.FixtureRequest) -> Callable[[str], ModuleType]:
    """Load a Python script module from ``.github/scripts/<name>.py``."""

    def _loader(name: str) -> ModuleType:
        script_path = (
            Path(request.config.rootpath) / ".github" / "scripts" / f"{name}.py"
        )
        spec = importlib.util.spec_from_file_location(name, script_path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    return _loader
