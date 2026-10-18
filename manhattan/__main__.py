"""``python -m manhattan`` entry point."""

from __future__ import annotations

import sys
from pathlib import Path

# Allow running from a checkout without installation: the sibling
# ``knowledge`` package must be importable.
_PROJECT_ROOT = Path(__file__).resolve().parent.parent

if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from manhattan.cli.app import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
