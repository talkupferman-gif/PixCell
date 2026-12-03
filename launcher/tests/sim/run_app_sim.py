"""Runs the real Tk + app-window flow against the fake cluster (see setup.sh)."""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
import pixcell_launcher as L  # noqa: E402

L.setup_logging(True)
config = dict(L.DEFAULT_CONFIG)
config.update(ssh_host="sim", ssh_command=str(HERE / "fake_ssh.cmd"),
              project_dir="/tmp/pixsim/proj", port=18781)
L.run_app(config, "/")
print("run_app returned")
