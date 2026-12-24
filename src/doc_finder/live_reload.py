"""Live Hot-Reload Dev Runner for RecallDesk UI/UX side-by-side editing."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def _watch_dir() -> Path:
    return Path(__file__).resolve().parent


def snapshot_mtimes(root: Path | None = None) -> dict[Path, int]:
    """Return {path: st_mtime_ns} for all Python files in doc_finder."""
    target = root or _watch_dir()
    state: dict[Path, int] = {}
    for py_file in sorted(target.rglob("*.py")):
        if py_file.name == "live_reload.py":
            continue
        try:
            state[py_file] = py_file.stat().st_mtime_ns
        except OSError:
            continue
    return state


def check_syntax(files: list[Path]) -> tuple[bool, str]:
    """Verify all modified Python files parse cleanly before restarting preview."""
    for path in files:
        try:
            src = path.read_text(encoding="utf-8")
            compile(src, str(path), "exec")
        except SyntaxError as exc:
            return False, f"SyntaxError in {path.name} (line {exc.lineno}): {exc.msg}"
        except Exception as exc:
            return False, f"Error reading {path.name}: {exc}"
    return True, ""


def _spawn_preview(signal_path: Path, state_path: Path) -> subprocess.Popen:
    env = os.environ.copy()
    env["RECALLDESK_LIVE_DEV"] = "1"
    env["RECALLDESK_DEV_SIGNAL"] = str(signal_path)
    env["RECALLDESK_DEV_STATE"] = str(state_path)
    return subprocess.Popen(
        [sys.executable, "-m", "doc_finder.app"],
        env=env,
        cwd=str(Path(__file__).resolve().parents[2]),
    )


def _stop_preview(proc: subprocess.Popen | None, signal_path: Path) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        signal_path.write_text("reload", encoding="utf-8")
        proc.wait(timeout=1.8)
    except Exception:
        try:
            proc.terminate()
            proc.wait(timeout=1.5)
        except Exception:
            proc.kill()
    finally:
        try:
            signal_path.unlink(missing_ok=True)
        except OSError:
            pass


def run_live_loop() -> int:
    watch_root = _watch_dir()
    dev_dir = Path(tempfile.gettempdir()) / "recalldesk_live_dev"
    dev_dir.mkdir(parents=True, exist_ok=True)
    signal_path = dev_dir / "reload.signal"
    state_path = dev_dir / "ui_state.json"
    signal_path.unlink(missing_ok=True)

    print("=" * 64)
    print(" RecallDesk Live UI/UX Hot-Reload Mode")
    print(f" Watching : {watch_root}")
    print(f" Edit UI  : {watch_root / 'ui.py'}")
    print(" Save any .py file (Ctrl+S) to reload the preview window.")
    print(" Close the preview window or press Ctrl+C here to exit.")
    print("=" * 64)

    mtimes = snapshot_mtimes(watch_root)
    proc = _spawn_preview(signal_path, state_path)
    waiting_after_error = False

    try:
        while True:
            time.sleep(0.30)

            # Check if preview exited unexpectedly or by user clicking X
            code = proc.poll() if proc is not None else None
            if proc is not None and code is not None and not waiting_after_error:
                if code == 0:
                    print("[LiveDev] Preview window closed cleanly. Exiting.")
                    return 0
                print(f"[LiveDev] Preview crashed (exit code {code}). Fix code and press Ctrl+S to reload.")
                waiting_after_error = True

            current = snapshot_mtimes(watch_root)
            changed = [
                p for p, mt in current.items() if mtimes.get(p) != mt
            ] + [p for p in mtimes if p not in current]

            if not changed:
                continue

            # Brief debounce for atomic editor saves (write temp + rename)
            time.sleep(0.12)
            current = snapshot_mtimes(watch_root)
            mtimes = current

            ok, err = check_syntax(list(current.keys()))
            if not ok:
                print(f"[LiveDev] {err} (keeping active preview open)")
                continue

            names = ", ".join(p.name for p in changed[:4])
            print(f"[LiveDev] Detected save in {names} -> Reloading preview...")
            _stop_preview(proc, signal_path)
            proc = _spawn_preview(signal_path, state_path)
            waiting_after_error = False
    except KeyboardInterrupt:
        print("\n[LiveDev] Stopping...")
        _stop_preview(proc, signal_path)
        return 0


if __name__ == "__main__":
    raise SystemExit(run_live_loop())
