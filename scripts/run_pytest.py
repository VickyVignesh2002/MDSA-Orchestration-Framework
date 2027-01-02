"""
Safe pytest launcher for Windows environments that can hang in platform WMI calls.

Usage:
    python scripts/run_pytest.py -q
    python scripts/run_pytest.py tests/unit
"""

from __future__ import annotations

import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from mdsa.core.platform_compat import apply_windows_platform_patches


def main() -> int:
    apply_windows_platform_patches()
    import pytest

    return pytest.main(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
