"""Release filters must ship web modules while excluding private inputs."""
import gzip
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
RSYNC = shutil.which("rsync")
pytestmark = pytest.mark.skipif(RSYNC is None, reason="rsync deployment tool unavailable")


def test_deployment_ships_every_web_asset_including_data_modules(tmp_path):
    subprocess.run([RSYNC, "-a", "--exclude-from=" + str(ROOT / "deploy/.rsync-exclude"),
                    str(ROOT / "web"), str(tmp_path)], check=True, capture_output=True)
    for source in (ROOT / "web").rglob("*"):
        if source.is_file() and source.name != ".DS_Store":
            target = tmp_path / "web" / source.relative_to(ROOT / "web")
            assert target.is_file(), f"Deployment excluded {source.relative_to(ROOT)}"
            assert target.read_bytes() == source.read_bytes()


def test_deployment_filter_excludes_private_data_and_configuration(tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    for name in ("data/private.db", "deploy/server.env", "web/data/outbox.js", "server/app.py"):
        file = source / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("synthetic fixture")
    target.mkdir()
    subprocess.run([RSYNC, "-a", "--exclude-from=" + str(ROOT / "deploy/.rsync-exclude"),
                    str(source) + "/", str(target)], check=True, capture_output=True)
    assert not (target / "data").exists()
    assert not (target / "deploy/server.env").exists()
    assert (target / "web/data/outbox.js").is_file()
    assert (target / "server/app.py").is_file()


def test_deployment_filter_drops_exports_backups_and_databases_left_in_the_tree(tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    stray = ("web/weight-data.csv", "web/jobtracker_backup.json", "web/features/export.zip", "server/jobtracker.db",
             "server/jobtracker.db-wal", "jobtracker/debug.log", "web/.env", "web/sheet.xlsx")
    for name in (*stray, "web/manifest.webmanifest", "web/app.js"):
        file = source / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("synthetic fixture")
    target.mkdir()
    subprocess.run([RSYNC, "-a", "--exclude-from=" + str(ROOT / "deploy/.rsync-exclude"),
                    str(source) + "/", str(target)], check=True, capture_output=True)
    for name in stray:
        assert not (target / name).exists(), name
    assert (target / "web/manifest.webmanifest").is_file()
    assert (target / "web/app.js").is_file()


def test_server_backup_removes_only_expired_copies_including_uncompressed_leftovers(tmp_path):
    for folder in ("data", "backups", "venv/bin"):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / "venv/bin/python").symlink_to(sys.executable)
    with sqlite3.connect(tmp_path / "data/jobtracker.db") as conn:
        conn.execute("CREATE TABLE sample(value)")
        conn.execute("INSERT INTO sample VALUES (42)")
    conn.close()
    backups = tmp_path / "backups"
    ages = {"jobtracker-20260101-030000.db": 40, "jobtracker-20260102-030000.db.gz": 40,
            "jobtracker-20260201-030000.db": 5, "jobtracker-20260202-030000.db.gz": 5, "unrelated.db": 40}
    for name, days in ages.items():
        (backups / name).write_text("synthetic fixture")
        os.utime(backups / name, (time.time() - days * 86400,) * 2)
    subprocess.run(["bash", str(ROOT / "deploy/backup-jobtracker.sh")], check=True, capture_output=True,
                   env={**os.environ, "JT_ROOT": str(tmp_path)})
    left = {path.name for path in backups.iterdir()}
    kept = {"jobtracker-20260201-030000.db", "jobtracker-20260202-030000.db.gz", "unrelated.db"}
    assert left & set(ages) == kept
    (new,) = left - kept
    assert new.endswith(".db.gz")
    (tmp_path / "restored.db").write_bytes(gzip.decompress((backups / new).read_bytes()))
    restored = sqlite3.connect(tmp_path / "restored.db")
    assert restored.execute("SELECT value FROM sample").fetchone() == (42,)
    restored.close()


def test_a_full_disk_still_removes_expired_backups_and_reports_the_failure(tmp_path):
    for folder in ("data", "backups", "venv/bin", "bin"):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / "venv/bin/python").symlink_to(sys.executable)
    (tmp_path / "bin/gzip").write_text("#!/bin/sh\nexit 7\n")
    (tmp_path / "bin/gzip").chmod(0o755)
    sqlite3.connect(tmp_path / "data/jobtracker.db").close()
    old = tmp_path / "backups/jobtracker-20260101-030000.db"
    old.write_text("synthetic fixture")
    os.utime(old, (time.time() - 40 * 86400,) * 2)
    result = subprocess.run(["bash", str(ROOT / "deploy/backup-jobtracker.sh")], capture_output=True,
                            env={**os.environ, "JT_ROOT": str(tmp_path), "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"})
    assert result.returncode == 7
    assert not old.exists() and len(list((tmp_path / "backups").iterdir())) == 1
