from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from privacyfw.admission import AdmissionController
from privacyfw.state import InMemoryClusterState

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def state() -> InMemoryClusterState:
    return InMemoryClusterState()


@pytest.fixture
def controller(state: InMemoryClusterState) -> AdmissionController:
    return AdmissionController(state)


@pytest.fixture(scope="session")
def certs(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Throw-away CA + serving cert from the real script (also tests the script)."""
    if shutil.which("openssl") is None:
        pytest.skip("openssl not available")
    out = tmp_path_factory.mktemp("certs")
    subprocess.run([str(ROOT / "scripts" / "gen_certs.sh"), str(out)], check=True,
                   capture_output=True, text=True, timeout=60)
    return out
