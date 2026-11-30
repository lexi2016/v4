"""Shared fenced workspace for fixture-only capture/admission checks."""
import json

import pytest

from v4_core.runner import native_capture_scope as scope


@pytest.fixture
def capture_home(tmp_path, monkeypatch):
    workspace = tmp_path.resolve()
    home = workspace / "capture"
    home.mkdir(mode=0o700)
    marker = home / scope.MARKER_NAME
    marker.write_text(json.dumps({"schema": scope.MARKER_SCHEMA, "workspace": str(workspace), "home": str(home),
                                  "purpose": scope.PURPOSE, "production_allowed": False}), encoding="utf-8")
    marker.chmod(0o600)
    monkeypatch.setattr(scope, "_trusted_workspace", lambda: workspace)
    return home
