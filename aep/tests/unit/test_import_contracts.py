import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_AEP_DIR = Path(__file__).resolve().parents[2]
# The pack contract names `sample_pack`, which lint-imports finds only on the path (so does the Makefile).
PACK_PATH = {**os.environ, "PYTHONPATH": str(_AEP_DIR.parent / "domain_packs")}


def test_import_contracts_hold() -> None:
    script = Path(sys.executable).parent / "lint-imports"
    result = subprocess.run(
        [str(script)], cwd=_AEP_DIR, capture_output=True, text=True, check=False, env=PACK_PATH
    )
    assert result.returncode == 0, result.stdout + result.stderr
