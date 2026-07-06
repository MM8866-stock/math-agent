"""Runtime paths for explicit ZJW Node scripts."""

from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPT_DIR = REPO_ROOT / "scripts" / "zjw"


def zjw_script_path(script_name: str) -> Path:
    """Return an absolute path to a ZJW Node runtime script."""

    return SCRIPT_DIR / script_name
