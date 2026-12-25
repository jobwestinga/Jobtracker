"""Quitting while the network hangs ends the process cleanly."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = """
import sys, time
from PySide6.QtCore import QCoreApplication
from jobtracker.sync import qt_worker
import main
qt_worker._SyncTask.run = lambda self: time.sleep(20)
app = QCoreApplication(sys.argv)
controller = qt_worker.SyncController(sys.argv[1], "mac")
assert controller.request("https://example.invalid", "synthetic-token")
controller.wait_for_idle(200)
assert controller.busy
main.leave(3, controller)
"""


def test_a_hanging_sync_does_not_crash_the_app_on_quit(tmp_path):
    result = subprocess.run([sys.executable, "-c", SCRIPT, str(tmp_path / "x.db")], cwd=ROOT, capture_output=True, timeout=15)
    assert result.returncode == 3, result.stderr.decode()
