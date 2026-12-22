"""Build the native Mac app with its bundled engine, outside iCloud, and sign it.

Stages under ~/Library/Caches/JobTracker/builds/native-*:

1. Freeze ``jobtracker.desktop`` with PyInstaller (onedir, no Qt) into
   ``Contents/Resources/engine/`` (sealed as resources; every Mach-O inside is
   signed individually). A normal launch needs no system
   Python, checkout or download.
2. Build the SwiftUI app in release mode with SwiftPM.
3. Assemble the bundle, sign every nested Mach-O inside-out, then the app,
   and verify with ``codesign --verify --deep --strict``.
4. Smoke-test the frozen helper from a neutral folder on a disposable store.

The default ``pilot`` identity is a separate app (``com.jobtracker.native-pilot``)
on an isolated pilot store. ``production`` keeps the established identity
and Application Support store, and uses the guarded installer for production updates. This
script never installs anything.
"""
from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SWIFT_SCRATCH = Path.home() / "Library/Caches/JobTracker/native-build"
NATIVE_VERSION = "2.1.3"
IDENTITIES = {
    "pilot": {"bundle_id": "com.jobtracker.native-pilot", "name": "JobTracker Native Pilot",
              "mode": "isolated", "folder": "JobTracker Native Pilot"},
    "production": {"bundle_id": "com.jobtracker.app", "name": "JobTracker", "mode": "production", "folder": "JobTracker"},
}
ENGINE_EXCLUDES = ("PySide6", "shiboken6", "tkinter", "fastapi", "starlette", "uvicorn", "httpx", "pytest", "server")
MACH_O_MAGIC = {b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xfe\xed\xfa\xcf"}


KEEP_STAGES = 3
RECENT_STAGE_SECONDS = 3600


def prune_stages(current: Path, *, prefix: str = "native-", keep: int = KEEP_STAGES,
                 recent: float = RECENT_STAGE_SECONDS, now: float | None = None) -> list[str]:
    """Remove older staged builds beside ``current`` after a successful build.

    Stages are disposable: installs copy the bundle into their own update folder
    first. Keep ``current``, the newest others up to ``keep`` in total, and any
    stage changed within ``recent`` seconds, which may belong to a running build.
    """
    root = current.parent
    now = time.time() if now is None else now
    others = [path for path in root.iterdir()
              if path.name.startswith(prefix) and path != current and path.is_dir() and not path.is_symlink()]
    others.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    removed = []
    for path in others[max(keep - 1, 0):]:
        if now - path.stat().st_mtime < recent:
            continue
        shutil.rmtree(path)
        removed.append(path.name)
    return removed


def _stage_root(build_root: Path | None) -> Path:
    root = Path(build_root or Path.home() / "Library/Caches/JobTracker/builds").expanduser().resolve()
    cloud = Path.home() / "Library/Mobile Documents"
    if root == PROJECT_ROOT or PROJECT_ROOT in root.parents or cloud == root or cloud in root.parents:
        raise ValueError("Native build staging must be outside the repository and iCloud Drive")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return Path(tempfile.mkdtemp(prefix="native-", dir=root))


def freeze_engine(python: str, stage: Path, run=subprocess.run) -> Path:
    source = stage / "engine-source"
    source.mkdir()
    shutil.copytree(PROJECT_ROOT / "jobtracker", source / "jobtracker",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store", "ui"))
    (source / "engine_main.py").write_text(
        "from jobtracker.desktop.__main__ import run\n\nif __name__ == \"__main__\":\n    run()\n")
    command = [python, "-m", "PyInstaller", "--noconfirm", "--onedir", "--console", "--name", "jobtracker-engine",
               "--distpath", str(stage / "engine-dist"), "--workpath", str(stage / "engine-work"),
               "--specpath", str(stage), "--paths", str(source), "--collect-submodules", "jobtracker",
               "--exclude-module", "jobtracker.ui", "--exclude-module", "jobtracker.sync.qt_worker"]
    for module in ENGINE_EXCLUDES:
        command += ["--exclude-module", module]
    run(command + [str(source / "engine_main.py")], cwd=source, check=True)
    helper = stage / "engine-dist/jobtracker-engine"
    if not (helper / "jobtracker-engine").is_file():
        raise RuntimeError("PyInstaller did not produce the engine helper")
    return helper


def build_swift(run=subprocess.run) -> Path:
    run(["swift", "build", "-c", "release", "--package-path", str(PROJECT_ROOT / "native/macos"),
         "--scratch-path", str(SWIFT_SCRATCH), "--product", "JobTracker"], check=True)
    binary = SWIFT_SCRATCH / "release/JobTracker"
    if not binary.is_file():
        raise RuntimeError("Swift build did not produce the JobTracker executable")
    return binary


def build_widget(run=subprocess.run) -> Path:
    run(["swift", "build", "-c", "release", "--package-path", str(PROJECT_ROOT / "native/macos"),
         "--scratch-path", str(SWIFT_SCRATCH), "--product", "JobTrackerGoalsWidget"], check=True)
    binary = SWIFT_SCRATCH / "release/JobTrackerGoalsWidget"
    if not binary.is_file():
        raise RuntimeError("Swift build did not produce the goals widget")
    return binary


def widget_entitlements(identity_name: str) -> dict:
    # This locally distributed Mac app has no Apple team/App Group. Grant the
    # sandboxed, read-only widget exactly one display-cache file, never the DB.
    return {"com.apple.security.app-sandbox": True,
            "com.apple.security.temporary-exception.files.home-relative-path.read-only": [
                f"/Library/Application Support/JobTracker Widget/{identity_name}/goals.json"]}


def widget_info(identity_name: str, version: str) -> dict:
    identity = IDENTITIES[identity_name]
    return {"CFBundleIdentifier": identity["bundle_id"] + ".GoalsWidget",
            "CFBundleName": identity["name"] + " Goals", "CFBundleDisplayName": identity["name"] + " Goals",
            "CFBundleExecutable": "JobTrackerGoalsWidget", "CFBundlePackageType": "XPC!",
            "CFBundleVersion": version, "CFBundleShortVersionString": version,
            "LSMinimumSystemVersion": "14.0", "JTWidgetChannel": identity_name,
            "NSExtension": {"NSExtensionPointIdentifier": "com.apple.widgetkit-extension"}}


def info_plist(identity: dict, version: str) -> dict:
    channel = "production" if identity["mode"] == "production" else "pilot"
    return {
        "CFBundleIdentifier": identity["bundle_id"],
        "CFBundleName": identity["name"],
        "CFBundleDisplayName": identity["name"],
        "CFBundleExecutable": "JobTracker",
        "CFBundlePackageType": "APPL",
        "CFBundleIconFile": "icon",
        "CFBundleShortVersionString": version,
        "CFBundleVersion": version,
        "LSMinimumSystemVersion": "12.0",
        "NSHighResolutionCapable": True,
        "NSPrincipalClass": "NSApplication",
        "NSCalendarsUsageDescription": "JobTracker reads recent events to suggest time entries for your review.",
        "NSCalendarsFullAccessUsageDescription": "JobTracker reads recent events to suggest time entries for your review.",
        "JTEngineMode": identity["mode"],
        "JTStoreFolder": identity["folder"],
        "JTWidgetChannel": channel,
        "CFBundleURLTypes": [{"CFBundleURLName": identity["bundle_id"] + ".goals",
                              "CFBundleURLSchemes": ["jobtracker" if channel == "production" else "jobtracker-pilot"]}],
    }


def _is_mach_o(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(4) in MACH_O_MAGIC
    except OSError:
        return False


def sign(application: Path, run=subprocess.run) -> None:
    run(["xattr", "-cr", str(application)], check=True, capture_output=True)
    nested = [path for path in (application / "Contents/Resources/engine").rglob("*")
              if path.is_file() and not path.is_symlink() and _is_mach_o(path)]
    # Inside-out: deepest code first, the app bundle last.
    for path in sorted(nested, key=lambda item: len(item.parts), reverse=True):
        run(["codesign", "--force", "--sign", "-", "--timestamp=none", str(path)], check=True, capture_output=True)
    for extension in sorted((application / "Contents/PlugIns").glob("*.appex")):
        with (extension / "Contents/Info.plist").open("rb") as source:
            channel = plistlib.load(source)["JTWidgetChannel"]
        with tempfile.NamedTemporaryFile(suffix=".entitlements", mode="wb") as entitlements:
            plistlib.dump(widget_entitlements(channel), entitlements)
            entitlements.flush()
            run(["codesign", "--force", "--sign", "-", "--timestamp=none", "--entitlements", entitlements.name,
                 str(extension)], check=True, capture_output=True)
    run(["codesign", "--force", "--sign", "-", "--timestamp=none", str(application)], check=True, capture_output=True)
    run(["codesign", "--verify", "--deep", "--strict", str(application)], check=True, capture_output=True)


def assemble(stage: Path, binary: Path, helper: Path, identity_name: str, version: str, widget: Path | None = None) -> Path:
    identity = IDENTITIES[identity_name]
    application = stage / "dist" / f"{identity['name']}.app"
    contents = application / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    (contents / "Resources").mkdir()
    shutil.copy2(binary, contents / "MacOS/JobTracker")
    shutil.copytree(helper, contents / "Resources/engine", symlinks=True)
    shutil.copy2(PROJECT_ROOT / "assets/icon.icns", contents / "Resources/icon.icns")
    with (contents / "Info.plist").open("wb") as handle:
        plistlib.dump(info_plist(identity, version), handle)
    if widget is not None:
        extension = contents / "PlugIns/JobTrackerGoalsWidget.appex/Contents"
        (extension / "MacOS").mkdir(parents=True)
        shutil.copy2(widget, extension / "MacOS/JobTrackerGoalsWidget")
        (extension / "Info.plist").write_bytes(plistlib.dumps(widget_info(identity_name, version)))
    (contents / "PkgInfo").write_text("APPL????")
    return application


def smoke_helper(application: Path, run=subprocess.run) -> dict:
    """Run the frozen helper from a neutral folder on a disposable store."""
    helper = application / "Contents/Resources/engine/jobtracker-engine"
    with tempfile.TemporaryDirectory(prefix="jobtracker-helper-smoke-") as directory:
        env = {"HOME": os.environ.get("HOME", directory), "PATH": "/usr/bin:/bin",
               "JOBTRACKER_LOCK_DIR": str(Path(directory) / "locks")}
        frame = json.dumps({"protocol_version": 1, "kind": "command", "request_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                            "command": "engine.info", "params": {}}) + "\n"
        result = run([str(helper), "--mode", "isolated", "--db", str(Path(directory) / "smoke.db")], input=frame,
                     capture_output=True, text=True, cwd=directory, env=env, timeout=120)
        lines = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
        if result.returncode != 0 or not lines or lines[0].get("kind") != "hello":
            raise RuntimeError(f"Frozen engine smoke test failed ({result.returncode}): {result.stderr[-800:]}")
        info = next((line for line in lines if line.get("kind") == "response"), {})
        if info.get("outcome") != "ok" or info["result"].get("qt_loaded"):
            raise RuntimeError("Frozen engine answered incorrectly or loaded Qt")
        return {"hello": True, "qt_loaded": False, "commands": len(lines[0].get("commands", []))}


def smoke_widget(application: Path, run=subprocess.run) -> dict:
    """Reject plain executables and stripped widgets before installation.

    Registration alone cannot prove WidgetKit can launch an extension. Its OS
    entry must be Foundation's XPC bootstrap, with Swift's entry retained for
    WidgetKit to call after bootstrap. Direct execution must refuse to run.
    """
    binary = application / "Contents/PlugIns/JobTrackerGoalsWidget.appex/Contents/MacOS/JobTrackerGoalsWidget"
    symbols = run(["nm", str(binary)], check=True, capture_output=True, text=True).stdout
    sections = run(["otool", "-l", str(binary)], check=True, capture_output=True, text=True).stdout
    if not any(line.strip() == "U _NSExtensionMain" for line in symbols.splitlines()):
        raise RuntimeError("Widget is missing its Foundation XPC bootstrap")
    # WidgetKit locates the Swift entry through this metadata, even when SwiftPM
    # renames its wrapper or the linker makes _main private. Symbol visibility
    # differs across supported toolchains and does not determine launchability.
    sizes = {name: int(size, 16) for name, size in re.findall(
        r"sectname\s+(\S+)\s+segname\s+__TEXT\s+addr\s+\S+\s+size\s+(0x[0-9a-fA-F]+)", sections)}
    if sizes.get("__swift5_entry", 0) < 8 or sizes.get("__text", 0) == 0:
        raise RuntimeError("Widget is missing retained Swift entry metadata or executable code")
    with tempfile.TemporaryDirectory(prefix="jobtracker-widget-smoke-") as directory:
        result = run([str(binary)], cwd=directory, capture_output=True, text=True, timeout=10)
    if result.returncode == 0 or "An XPC Service cannot be run directly." not in result.stderr:
        raise RuntimeError("Widget did not enter the macOS XPC bootstrap")
    return {"xpc_bootstrap": True, "swift_entry": True}


def architectures(path: Path, run=subprocess.run) -> str:
    return run(["lipo", "-archs", str(path)], capture_output=True, text=True, check=True).stdout.strip()


def build(python: str, *, identity: str = "pilot", version: str = NATIVE_VERSION, build_root: Path | None = None) -> dict:
    if identity not in IDENTITIES:
        raise ValueError(f"identity must be one of {', '.join(IDENTITIES)}")
    stage = _stage_root(build_root)
    helper = freeze_engine(python, stage)
    binary = build_swift()
    widget = build_widget()
    application = assemble(stage, binary, helper, identity, version, widget=widget)
    sign(application)
    smoke = smoke_helper(application)
    widget_smoke = smoke_widget(application)
    size = sum(path.stat().st_size for path in application.rglob("*") if path.is_file() and not path.is_symlink())
    pruned = prune_stages(stage)
    return {
        "status": "built",
        "identity": IDENTITIES[identity]["bundle_id"],
        "staged_app": str(application),
        "app_arch": architectures(application / "Contents/MacOS/JobTracker"),
        "helper_arch": architectures(application / "Contents/Resources/engine/jobtracker-engine"),
        "size_mb": round(size / 1048576, 1),
        "helper_smoke": smoke,
        "widget_smoke": widget_smoke,
        "widget": str(application / "Contents/PlugIns/JobTrackerGoalsWidget.appex"),
        "pruned_stages": len(pruned),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--python", default=os.environ.get("JOBTRACKER_PYTHON", sys.executable))
    parser.add_argument("--identity", choices=sorted(IDENTITIES), default="pilot")
    parser.add_argument("--version", default=NATIVE_VERSION)
    parser.add_argument("--build-root", type=Path)
    args = parser.parse_args(argv)
    if sys.platform != "darwin":
        parser.error("JobTracker packaging is supported on macOS")
    try:
        print(json.dumps(build(args.python, identity=args.identity, version=args.version, build_root=args.build_root), indent=2))
        return 0
    except (ValueError, OSError, subprocess.CalledProcessError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
