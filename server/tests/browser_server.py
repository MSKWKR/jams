"""Start an ephemeral server with a single local account for Playwright."""

from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn

from jams.main import bootstrap_admin, create_app

if __name__ == "__main__":
    with TemporaryDirectory() as root:
        data = Path(root)
        bootstrap_admin(data / "jams.sqlite3", "tester", "local test account")
        uvicorn.run(
            create_app(data_dir=data, run_worker=False),
            host="127.0.0.1",
            port=8186,
            access_log=False,
        )
