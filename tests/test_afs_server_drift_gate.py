import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from ops.release_integrity import manifest_fingerprint

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "afs-server-drift-gate.sh"


def _fixture(tmp: str, *, expected="abc123", manifest="abc123"):
    root = Path(tmp)
    live = root / "live"
    shared = root / "shared"
    live.mkdir()
    shared.mkdir()
    (live / "release_manifest.json").write_text(
        json.dumps({"repo": {"commit": manifest}, "fingerprint_sha256": "fp123"})
    )
    (shared / ".env").write_text(
        f"EXPECTED_LIVE_COMMIT={expected}\nEXPECTED_RELEASE_FINGERPRINT=fp123\n"
    )
    return root, live, shared


def _run_sourced(root, live, shared, body, *, info_main="0", repo_url=None):
    env = [
        f'export AFS_LIVE_ROOT="{live}"',
        f'export AFS_SHARED_DIR="{shared}"',
        f'export AFS_ENV_FILE="{shared / ".env"}"',
        f'export AFS_DRIFT_LOG="{root / "drift.log"}"',
        f'export AFS_DRIFT_MAIN_INFO={info_main}',
    ]
    if repo_url is not None:
        env.append(f'export AFS_REPO_URL="{repo_url}"')
    harness = "\n".join(env) + f'\nsource "{SCRIPT}"\n' + body
    return subprocess.run(["bash", "-c", harness], capture_output=True, text=True)


def test_server_gate_is_read_only_and_seed_is_refused():
    text = SCRIPT.read_text()
    assert "systemctl restart" not in text
    assert "atomic_release" not in text
    assert "git pull" not in text

    result = subprocess.run(["bash", str(SCRIPT), "--seed"], capture_output=True, text=True)
    assert result.returncode == 64
    assert "REFUSED" in result.stderr

def test_clean_release_uses_manifest_and_pins_not_main():
    with tempfile.TemporaryDirectory() as tmp:
        root, live, shared = _fixture(tmp)
        result = _run_sourced(
            root,
            live,
            shared,
            'release_integrity_check(){ echo "release integrity: OK"; }\nrun_gate\n',
        )
        assert result.returncode == 0, result.stderr + result.stdout
        assert "OK release-integrity: abc123" in result.stdout
        assert "ALARM" not in result.stdout


def test_manifest_integrity_failure_is_red_alarm():
    with tempfile.TemporaryDirectory() as tmp:
        root, live, shared = _fixture(tmp)
        result = _run_sourced(
            root,
            live,
            shared,
            'release_integrity_check(){ echo "hash mismatch: webhook/app.py"; return 1; }\n'
            'post_red_alert(){ echo "RED_ALERT:$1"; }\nrun_gate\n',
        )
        assert result.returncode == 1
        assert "ALARM release-drift: release integrity FAILED" in result.stdout
        assert "RED_ALERT:" in result.stdout
        assert "hash mismatch: webhook/app.py" in result.stdout


def test_expected_commit_mismatch_is_red_alarm():
    with tempfile.TemporaryDirectory() as tmp:
        root, live, shared = _fixture(tmp, expected="wrong", manifest="abc123")
        result = _run_sourced(
            root,
            live,
            shared,
            'release_integrity_check(){ echo "release integrity: OK"; }\n'
            'post_red_alert(){ echo "RED_ALERT:$1:$2"; }\nrun_gate\n',
        )
        assert result.returncode == 1
        assert "pinned commit mismatch" in result.stdout
        assert "EXPECTED_LIVE_COMMIT=wrong manifest_commit=abc123" in result.stdout
        assert "RED_ALERT:" in result.stdout
        # Discord text: plain headline first; pin names and SHAs only as a small "-#" detail line
        assert "RED_ALERT:🚨 Server is running a different version than expected:" in result.stdout
        assert "-# EXPECTED_LIVE_COMMIT=wrong manifest_commit=abc123" in result.stdout
        assert "-# READ ONLY" in result.stdout

def test_combined_failures_are_all_reported_without_early_exit():
    with tempfile.TemporaryDirectory() as tmp:
        root, live, shared = _fixture(tmp, expected="wrong", manifest="abc123")
        result = _run_sourced(
            root, live, shared,
            'release_integrity_check(){ echo "source drift"; return 1; }\n'
            'options_scanner_release_check(){ echo "options drift"; return 1; }\n'
            'post_red_alert(){ :; }\nrun_gate\n',
        )
        assert result.returncode == 1
        alarm_lines = [
            line for line in result.stdout.splitlines()
            if "ALARM release-drift:" in line
        ]
        assert len(alarm_lines) == 3, result.stdout
        assert any("release integrity FAILED" in line for line in alarm_lines)
        assert any("pinned commit mismatch" in line for line in alarm_lines)
        assert any("options-scanner release integrity FAILED" in line for line in alarm_lines)


def test_fingerprint_and_options_checks_survive_primary_integrity_failure():
    with tempfile.TemporaryDirectory() as tmp:
        root, live, shared = _fixture(tmp)
        (shared / ".env").write_text(
            "EXPECTED_LIVE_COMMIT=abc123\n"
            "EXPECTED_RELEASE_FINGERPRINT=wrong-fingerprint\n"
        )
        result = _run_sourced(
            root, live, shared,
            'release_integrity_check(){ echo "source drift"; return 1; }\n'
            'options_scanner_release_check(){ echo "options drift"; return 1; }\n'
            'post_red_alert(){ :; }\nrun_gate\n',
        )
        assert result.returncode == 1
        alarms = [line for line in result.stdout.splitlines() if "ALARM release-drift:" in line]
        assert len(alarms) == 3, result.stdout
        assert any("release integrity FAILED" in alarm for alarm in alarms)
        assert any("pinned fingerprint mismatch" in alarm for alarm in alarms)
        assert any("options-scanner release integrity FAILED" in alarm for alarm in alarms)


def test_missing_manifest_still_checks_options_scanner():
    with tempfile.TemporaryDirectory() as tmp:
        root, live, shared = _fixture(tmp)
        (live / "release_manifest.json").unlink()
        result = _run_sourced(
            root, live, shared,
            'options_scanner_release_check(){ echo "options drift"; return 1; }\n'
            'post_red_alert(){ :; }\nrun_gate\n',
        )
        assert result.returncode == 1
        assert "live release tree/manifest unavailable" in result.stdout
        assert "options-scanner release integrity FAILED" in result.stdout


def test_main_ahead_is_informational_and_non_failing():
    with tempfile.TemporaryDirectory() as tmp:
        root, live, shared = _fixture(tmp)
        repo = root / "repo"
        (repo / "webhook").mkdir(parents=True)
        (repo / "webhook" / "app.py").write_text("new main\n")
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "t@example.invalid"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
        subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", "seed"], cwd=repo, check=True)

        (live / "webhook").mkdir()
        (live / "webhook" / "app.py").write_text("deployed release\n")

        result = _run_sourced(
            root,
            live,
            shared,
            'release_integrity_check(){ echo "release integrity: OK"; }\nrun_gate\n',
            info_main="1",
            repo_url=repo,
        )
        assert result.returncode == 0, result.stderr + result.stdout
        assert "INFO main-vs-primary-release: 1 difference(s)" in result.stdout
        assert "DIFFER webhook/app.py" in result.stdout
        assert "ALARM" not in result.stdout
        assert "UNEXPECTED drift" not in result.stdout


def test_missing_manifest_fails_closed():
    with tempfile.TemporaryDirectory() as tmp:
        root, live, shared = _fixture(tmp)
        (live / "release_manifest.json").unlink()
        result = _run_sourced(root, live, shared, 'post_red_alert(){ :; }\nrun_gate\n')
        assert result.returncode == 1
        assert "integrity proof unavailable" not in result.stdout  # Discord title only
        assert "live release tree/manifest unavailable" in result.stdout


def test_options_scanner_release_integrity_failure_is_red_alarm():
    with tempfile.TemporaryDirectory() as tmp:
        root, live, shared = _fixture(tmp)
        result = _run_sourced(
            root,
            live,
            shared,
            'release_integrity_check(){ echo "release integrity: OK"; }\n'
            'options_scanner_release_check(){ echo "options hash mismatch"; return 1; }\n'
            'post_red_alert(){ echo "RED_ALERT:$1:$2"; }\nrun_gate\n',
        )
        assert result.returncode == 1
        assert "options-scanner release integrity FAILED" in result.stdout
        assert "options hash mismatch" in result.stdout
        assert "RED_ALERT:" in result.stdout


def test_options_scanner_release_integrity_success_is_reported():
    with tempfile.TemporaryDirectory() as tmp:
        root, live, shared = _fixture(tmp)
        result = _run_sourced(
            root,
            live,
            shared,
            'release_integrity_check(){ echo "release integrity: OK"; }\n'
            'options_scanner_release_check(){ echo "OK options-scanner release-integrity: deadbeefcafe (/release)"; }\n'
            'run_gate\n',
        )
        assert result.returncode == 0, result.stderr + result.stdout
        assert "OK options-scanner release-integrity: deadbeefcafe" in result.stdout
        assert "ALARM" not in result.stdout


def test_release_integrity_check_never_writes_bytecode_into_the_release():
    # 2026-10-02: the gate's own import of ops.release_integrity wrote
    # ops/__pycache__/release_integrity.cpython-314.pyc into the live release,
    # which every later integrity check (and the bot's startup gate) refuses.
    repo = SCRIPT.parent.parent
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        live = root / "live"
        (live / "ops").mkdir(parents=True)
        shutil.copy(repo / "ops" / "__init__.py", live / "ops" / "__init__.py")
        shutil.copy(repo / "ops" / "release_integrity.py", live / "ops" / "release_integrity.py")
        # cd away from the checkout so `-m ops.release_integrity` resolves via
        # PYTHONPATH to the live copy, as on the box.
        env_python = (
            f'cd "{root}"\nPYTHON="{sys.executable}"\n'
            "unset PYTHONDONTWRITEBYTECODE PYTHONPYCACHEPREFIX\n"
        )
        # Only release_integrity_check runs, so no pins file is needed.
        result = _run_sourced(root, live, root / "shared", env_python + "release_integrity_check\n")
        # The module really ran against the live copy (it fails: no manifest).
        assert "release integrity" in (result.stdout + result.stderr).lower(), result.stdout + result.stderr
        assert "Traceback" not in result.stderr, result.stderr
        assert not list(live.rglob("__pycache__")), result.stdout + result.stderr


def test_release_integrity_check_passes_durable_fingerprint_pin():
    # 2026-10-02..04: cron runs the gate without the .env in its environment.
    # ops.release_integrity (#1056) reads EXPECTED_RELEASE_FINGERPRINT from the
    # process environment and treats a matching-but-unpinned tree as UNPINNED
    # (exit 1), so an intact release alarmed daily. The gate must hand the
    # durable pin from $ENV_FILE to the check.
    with tempfile.TemporaryDirectory() as tmp:
        root, live, shared = _fixture(tmp)
        stub = root / "python-stub.sh"
        stub.write_text('#!/bin/bash\nprintf "pin=%s args=%s\\n" "${EXPECTED_RELEASE_FINGERPRINT-<unset>}" "$*"\n')
        stub.chmod(0o755)
        result = _run_sourced(
            root, live, shared, f'PYTHON="{stub}"\nrelease_integrity_check\n'
        )
        assert result.returncode == 0, result.stderr + result.stdout
        assert "pin=fp123 " in result.stdout, result.stdout
        assert "-B -m ops.release_integrity" in result.stdout

        # No pin in the env file -> the check still runs, unpinned on purpose.
        (shared / ".env").write_text("EXPECTED_LIVE_COMMIT=abc123\n")
        result = _run_sourced(
            root, live, shared, f'PYTHON="{stub}"\nrelease_integrity_check\n'
        )
        assert result.returncode == 0, result.stderr + result.stdout
        assert "pin= " in result.stdout, result.stdout


def test_scanner_integrity_uses_its_own_fingerprint_pin():
    text = SCRIPT.read_text()
    start = text.index("options_scanner_release_check()")
    futures = text[text.index("release_integrity_check()"):start]
    body = text[start:text.index("\ndiscord_hook()", start)]
    assert "OPTIONS_SCANNER_EXPECTED_RELEASE_FINGERPRINT" in body
    assert "--fingerprint-pin-env OPTIONS_SCANNER_EXPECTED_RELEASE_FINGERPRINT" in body
    assert 'EXPECTED_RELEASE_FINGERPRINT="$expected_fp"' not in body
    assert "EXPECTED_RELEASE_FINGERPRINT" in futures
    assert "OPTIONS_SCANNER_EXPECTED_RELEASE_FINGERPRINT" not in futures


def test_scanner_integrity_check_also_runs_without_bytecode():
    text = SCRIPT.read_text()
    calls = [line for line in text.splitlines() if "-m ops.release_integrity" in line]
    assert len(calls) == 2
    assert all(" -B -m ops.release_integrity" in line for line in calls)


# 47ae01ac ops/release_integrity.py: argparse accepts only these three flags.
_OLD_SCANNER_CHECKER = '''\
"""Scanner release 47ae01ac checker. Flags: --repo-root, --manifest, --json."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

_log = os.environ.get("OLD_CHECKER_LOG")
if _log:
    Path(_log).parent.mkdir(parents=True, exist_ok=True)
    Path(_log).write_text("argv=" + " ".join(sys.argv) + "\\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", default=None)
    parser.add_argument("--manifest", default=None)
    parser.add_argument("--json", action="store_true")
    parser.parse_args()
    print("release integrity: OK — old scanner checker")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_old_scanner_release(scanner: Path) -> str:
    """Build a stub scanner tree whose checker rejects --fingerprint-pin-env."""
    ops = scanner / "ops"
    ops.mkdir(parents=True)
    (ops / "__init__.py").write_text("", encoding="utf-8")
    checker = ops / "release_integrity.py"
    checker.write_text(_OLD_SCANNER_CHECKER, encoding="utf-8")
    venv_bin = scanner / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    scanner_python = venv_bin / "python"
    scanner_python.write_text(
        "#!/bin/bash\n"
        'printf \'%s\\n\' "$*" >> "${SCANNER_PYTHON_LOG:?}"\n'
        "exit 99\n",
        encoding="utf-8",
    )
    scanner_python.chmod(0o755)
    commit = "47ae01ac" + "0" * 32
    manifest = {
        "repo": {"branch": "main", "commit": commit},
        "source_files": {
            "ops/__init__.py": _sha256(ops / "__init__.py"),
            "ops/release_integrity.py": _sha256(checker),
        },
    }
    manifest["fingerprint_sha256"] = manifest_fingerprint(manifest)
    (scanner / "release_manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    return manifest["fingerprint_sha256"]


def _run_old_scanner_checker(scanner: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(scanner)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["OLD_CHECKER_LOG"] = str(scanner.parent / "direct-old-checker.log")
    env.pop("EXPECTED_RELEASE_FINGERPRINT", None)
    env.pop("OPTIONS_SCANNER_EXPECTED_RELEASE_FINGERPRINT", None)
    return subprocess.run(
        [sys.executable, "-B", "-m", "ops.release_integrity", "--repo-root", str(scanner), *extra],
        cwd=scanner,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _scanner_gate_body(root: Path, scanner: Path, *, python_log: Path, old_log: Path) -> str:
    wrapper = root / "futures-python.sh"
    wrapper.write_text(
        "#!/bin/bash\n"
        "{\n"
        '  printf \'cwd=%s\\n\' "$PWD"\n'
        '  printf \'PYTHONPATH=%s\\n\' "$PYTHONPATH"\n'
        '  printf \'pin=%s\\n\' "${OPTIONS_SCANNER_EXPECTED_RELEASE_FINGERPRINT-<unset>}"\n'
        '  printf \'args=%s\\n\' "$*"\n'
        '} >> "$PYTHON_LOG"\n'
        'exec "$REAL_PYTHON" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return f"""
export SCANNER_ROOT="{scanner}"
export EXPECTED_RELEASE_FINGERPRINT=fp123
export OLD_CHECKER_LOG="{old_log}"
export PYTHON_LOG="{python_log}"
export REAL_PYTHON="{sys.executable}"
export SCANNER_PYTHON_LOG="{root / "scanner-python.log"}"
PYTHON="{wrapper}"
systemctl() {{
  case "$1" in
    is-active) return 0 ;;
    show)
      case "$4" in
        MainPID) printf '%s\\n' 4242 ;;
        WorkingDirectory) printf '%s\\n' "$SCANNER_ROOT" ;;
      esac
      ;;
  esac
}}
readlink() {{
  if [[ "$1" == "-f" && "$2" == /proc/4242/cwd ]]; then
    printf '%s\\n' "$SCANNER_ROOT"
    return 0
  fi
  command readlink "$@"
}}
cd "$SCANNER_ROOT"
options_scanner_release_check
"""


def test_old_scanner_tree_is_checked_by_the_futures_checker():
    """Execute the gate against a 47ae01ac-style checker, not a text grep.

    That checker exits 2 on --fingerprint-pin-env. The gate must run the
    futures tree's checker with --repo-root set to the scanner release.
    """
    with tempfile.TemporaryDirectory() as tmp:
        root, live, shared = _fixture(tmp)
        scanner = root / "scanner"
        fingerprint = _write_old_scanner_release(scanner)
        (live / "ops").mkdir()
        repo = SCRIPT.parent.parent
        shutil.copy(repo / "ops" / "__init__.py", live / "ops" / "__init__.py")
        shutil.copy(repo / "ops" / "release_integrity.py", live / "ops" / "release_integrity.py")

        rejected = _run_old_scanner_checker(
            scanner, "--fingerprint-pin-env", "OPTIONS_SCANNER_EXPECTED_RELEASE_FINGERPRINT"
        )
        rejected_text = rejected.stdout + rejected.stderr
        assert rejected.returncode == 2, rejected_text
        assert "unrecognized arguments" in rejected_text
        assert "--fingerprint-pin-env" in rejected_text

        accepted = _run_old_scanner_checker(scanner)
        assert accepted.returncode == 0, accepted.stdout + accepted.stderr
        assert "old scanner checker" in accepted.stdout

        unpinned_log = root / "python-unpinned.log"
        unpinned_old = root / "old-unpinned.log"
        unpinned = _run_sourced(
            root, live, shared,
            _scanner_gate_body(root, scanner, python_log=unpinned_log, old_log=unpinned_old),
        )
        unpinned_text = unpinned.stdout + unpinned.stderr
        assert unpinned.returncode != 0, unpinned_text
        assert "UNPINNED" in unpinned_text
        assert "OPTIONS_SCANNER_EXPECTED_RELEASE_FINGERPRINT" in unpinned_text
        assert "unrecognized arguments" not in unpinned_text
        assert "EXPECTED_RELEASE_FINGERPRINT does not match" not in unpinned_text
        assert not unpinned_old.exists()
        assert not (root / "scanner-python.log").exists()
        unpinned_cmd = unpinned_log.read_text(encoding="utf-8")
        assert f"cwd={live}" in unpinned_cmd
        assert f"PYTHONPATH={live}" in unpinned_cmd
        assert "pin=\n" in unpinned_cmd or unpinned_cmd.endswith("pin=")
        assert f"--repo-root {scanner}" in unpinned_cmd
        assert "--fingerprint-pin-env OPTIONS_SCANNER_EXPECTED_RELEASE_FINGERPRINT" in unpinned_cmd
        assert "-B -m ops.release_integrity" in unpinned_cmd

        (shared / ".env").write_text(
            "EXPECTED_LIVE_COMMIT=abc123\n"
            "EXPECTED_RELEASE_FINGERPRINT=fp123\n"
            f"OPTIONS_SCANNER_EXPECTED_RELEASE_FINGERPRINT={fingerprint}\n",
            encoding="utf-8",
        )
        pinned_log = root / "python-pinned.log"
        pinned_old = root / "old-pinned.log"
        pinned = _run_sourced(
            root, live, shared,
            _scanner_gate_body(root, scanner, python_log=pinned_log, old_log=pinned_old),
        )
        pinned_text = pinned.stdout + pinned.stderr
        assert pinned.returncode == 0, pinned_text
        assert "OK options-scanner release-integrity: 47ae01ac0000" in pinned_text
        assert "UNPINNED" not in pinned_text
        assert "unrecognized arguments" not in pinned_text
        assert not pinned_old.exists()
        assert not (root / "scanner-python.log").exists()
        pinned_cmd = pinned_log.read_text(encoding="utf-8")
        assert f"cwd={live}" in pinned_cmd
        assert f"PYTHONPATH={live}" in pinned_cmd
        assert f"pin={fingerprint}" in pinned_cmd
        assert f"--repo-root {scanner}" in pinned_cmd
        assert "ALARM" not in pinned_text
        assert not list(scanner.rglob("__pycache__"))
        assert not list(live.rglob("__pycache__"))
