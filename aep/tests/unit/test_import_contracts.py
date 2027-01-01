import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_AEP_DIR = Path(__file__).resolve().parents[2]


def test_import_contracts_hold() -> None:
    script = Path(sys.executable).parent / "lint-imports"
    result = subprocess.run([str(script)], cwd=_AEP_DIR, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
