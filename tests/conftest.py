"""
Shared pytest fixtures.

CRITICAL: this module redirects the database away from real user data BEFORE any
``jobtracker`` module is imported. Importing ``jobtracker.core.database`` creates
a module-level ``Database()`` singleton; without this redirect that singleton
would open the developer's real ``data/jobtracker.db`` and run schema setup. Setting JOBTRACKER_DB_PATH here points the singleton at a
throwaway temp file instead.

Individual tests still get their own isolated ``Database`` via the ``database``
fixture, so they never share state with each other or with the singleton.
"""

import os
import pathlib
import sys
import tempfile

# Must happen before importing anything from jobtracker.
_TEST_DB_DIR = tempfile.mkdtemp(prefix="jobtracker-tests-")
os.environ["JOBTRACKER_DB_PATH"] = str(pathlib.Path(_TEST_DB_DIR) / "singleton.db")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from jobtracker.core.database import Database  # noqa: E402
from jobtracker.services.tracker_service import TrackerService  # noqa: E402


@pytest.fixture
def database(tmp_path):
    """A fresh, isolated SQLite database on a temp path (auto-closed)."""
    db = Database(tmp_path / "jobtracker_test.db")
    try:
        yield db
    finally:
        db.connection.close()


@pytest.fixture
def service(database):
    """A TrackerService bound to the isolated test database."""
    return TrackerService(database)


@pytest.fixture
def subject(service):
    """A single saved subject to attach sessions to."""
    return service.add_subject("Physics", "#3B82F6", "")


def _qt_app():
    widgets = sys.modules.get("PySide6.QtWidgets")
    return widgets.QApplication.instance() if widgets is not None else None


@pytest.fixture(autouse=True)
def _remove_test_windows():
    """Destroy the windows a test opened, without their closing questions.

    They used to stay alive for the whole run, and every theme change then
    restyled up to fifty main windows: the last tests seemed to hang.

    The application stylesheet is cleared as well, as in a freshly started app.
    A leftover one makes Qt style each new window twice.
    """
    app = _qt_app()
    before = set(app.topLevelWidgets()) if app is not None else set()
    yield
    app = _qt_app()
    if app is None:
        return
    from PySide6.QtCore import QCoreApplication, QEvent

    for widget in app.topLevelWidgets():
        if widget not in before:
            coordinator, controller = (getattr(widget, name, None) for name in ("_sync_coordinator", "_sync_controller"))
            if coordinator is not None:
                coordinator.close()
            if controller is not None:
                controller.wait_for_idle(5000)  # a running worker thread may not be destroyed
            widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    if app.styleSheet():
        app.setStyleSheet("")
