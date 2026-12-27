"""Start the tool: `python -m job_finder` or `python <repo>/job_finder`."""

import sys
from pathlib import Path

if not __package__:
    # Started as a folder: Python put this folder on the path, but the
    # imports need the repo folder that contains it.
    sys.path[0] = str(Path(__file__).resolve().parent.parent)

from job_finder.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
