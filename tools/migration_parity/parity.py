"""直接脚本入口；命令行逻辑只在 cli.py 维护。"""

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.migration_parity.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
