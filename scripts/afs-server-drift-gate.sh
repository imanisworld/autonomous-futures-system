#!/usr/bin/env bash
# Server-side AFS drift gate for curated immutable releases.
#
# RED/exit 1 means the live tree no longer matches its own release manifest or
# durable release pins. A newer repository main is NOT runtime drift; it is
# reported separately as informational release lag.
#
# Read-only: never deploys, restarts, promotes, seeds, or edits a release.
set -euo pipefail

QUIET=0
for arg in "$@"; do
  case "$arg" in
    --quiet) QUIET=1 ;;
    --seed)
      echo "REFUSED: --seed is unsupported; fix/redeploy the curated release instead." >&2
      exit 64
      ;;
    -h|--help)
      echo "usage: $0 [--quiet]" >&2
      exit 0
      ;;
    *)
      echo "usage: $0 [--quiet]" >&2
      exit 64
      ;;
  esac
done

LIVE="${AFS_LIVE_ROOT:-/root/autonomous-futures-system}"
SHARED="${AFS_SHARED_DIR:-/root/afs-shared}"
ENV_FILE="${AFS_ENV_FILE:-$SHARED/.env}"
LOG="${AFS_DRIFT_LOG:-/root/afs-drift-gate.log}"
REPO_URL="${AFS_REPO_URL:-https://github.com/imanisworld/autonomous-futures-system.git}"
PYTHON="${AFS_PYTHON:-$LIVE/.venv/bin/python}"
INFO_MAIN="${AFS_DRIFT_MAIN_INFO:-1}"

log_line() {
  local message="$1"
  printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$message" | tee -a "$LOG"
}

env_value() {
  local key="$1"
  [[ -f "$ENV_FILE" ]] || return 1
  python3 - "$ENV_FILE" "$key" <<'PY'
from pathlib import Path
import sys
path, key = Path(sys.argv[1]), sys.argv[2]
for raw in path.read_text(encoding="utf-8").splitlines():
    line = raw.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    name, value = line.split("=", 1)
    if name.strip() == key:
        print(value.strip().strip('"').strip("'"))
        raise SystemExit(0)
raise SystemExit(1)
PY
}

manifest_value() {
  local key="$1"
  python3 - "$LIVE/release_manifest.json" "$key" <<'PY'
import json, sys
path, key = sys.argv[1], sys.argv[2]
try:
    data = json.load(open(path, encoding="utf-8"))
except Exception:
    raise SystemExit(2)
if key == "commit":
    print((data.get("repo") or {}).get("commit") or "")
elif key == "fingerprint":
    print(data.get("fingerprint_sha256") or "")
else:
    raise SystemExit(2)
PY
}

release_integrity_check() {
  # -B: checking a release must never write __pycache__ into it.
  # Since #1056 ops.release_integrity reads EXPECTED_RELEASE_FINGERPRINT from
  # the process environment and reports a matching-but-unpinned tree as
  # UNPINNED (exit 1). Cron does not carry the .env, so hand the durable pin
  # from $ENV_FILE to the check explicitly. A missing pin stays UNPINNED.
  local expected_fp
  expected_fp="$(env_value EXPECTED_RELEASE_FINGERPRINT 2>/dev/null || true)"
  EXPECTED_RELEASE_FINGERPRINT="$expected_fp" PYTHONPATH="$LIVE" "$PYTHON" -B -m ops.release_integrity --repo-root "$LIVE"
}

options_scanner_release_check() {
  local pid runtime_root configured_root scanner_python commit integrity scanner_fp

  command -v systemctl >/dev/null 2>&1 || return 0
  systemctl is-active --quiet options-scanner 2>/dev/null || return 0

  pid="$(systemctl show options-scanner -p MainPID --value 2>/dev/null || true)"
  [[ -n "$pid" && "$pid" != "0" ]] || {
    echo "options-scanner active but MainPID unavailable"
    return 1
  }

  runtime_root="$(readlink -f "/proc/$pid/cwd" 2>/dev/null || true)"
  configured_root="$(systemctl show options-scanner -p WorkingDirectory --value 2>/dev/null || true)"
  [[ -n "$runtime_root" && -d "$runtime_root" ]] || {
    echo "options-scanner runtime cwd unavailable"
    return 1
  }

  if [[ -n "$configured_root" ]]; then
    configured_root="$(readlink -f "$configured_root" 2>/dev/null || printf '%s' "$configured_root")"
    if [[ "$runtime_root" != "$configured_root" ]]; then
      echo "options-scanner cwd mismatch: runtime=$runtime_root configured=$configured_root"
      return 1
    fi
  fi

  [[ -f "$runtime_root/release_manifest.json" ]] || {
    echo "options-scanner release manifest missing: $runtime_root"
    return 1
  }

  scanner_python="$runtime_root/.venv/bin/python"
  [[ -x "$scanner_python" ]] || scanner_python="$runtime_root/.venv/bin/python3"
  [[ -x "$scanner_python" ]] || {
    echo "options-scanner release python missing: $runtime_root/.venv/bin"
    return 1
  }

  # The scanner tree has its own pin. EXPECTED_RELEASE_FINGERPRINT is the futures
  # pin and must not satisfy this check. A missing scanner pin stays UNPINNED.
  # Scanner release 47ae01ac accepts only --repo-root, --manifest, and --json.
  # Run this futures tree's checker and point --repo-root at the scanner
  # release. Do not invent a pin, and do not pass the new flag to that old CLI.
  scanner_fp="$(env_value OPTIONS_SCANNER_EXPECTED_RELEASE_FINGERPRINT 2>/dev/null || true)"
  if ! integrity="$({ cd "$LIVE" && OPTIONS_SCANNER_EXPECTED_RELEASE_FINGERPRINT="$scanner_fp" PYTHONPATH="$LIVE" "$PYTHON" -B -m ops.release_integrity --repo-root "$runtime_root" --fingerprint-pin-env OPTIONS_SCANNER_EXPECTED_RELEASE_FINGERPRINT; } 2>&1)"; then
    printf '%s\n' "$integrity"
    return 1
  fi

  commit="$(python3 - "$runtime_root/release_manifest.json" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
print((data.get("repo") or {}).get("commit") or "")
PY
)"
  [[ -n "$commit" ]] || {
    echo "options-scanner manifest commit missing"
    return 1
  }

  printf 'OK options-scanner release-integrity: %s (%s)\n' "${commit:0:12}" "$runtime_root"
}

discord_hook() {
  env_value DISCORD_ROUTE_DEPLOYMENT 2>/dev/null \
    || env_value DISCORD_ROUTE_ERROR 2>/dev/null \
    || env_value DISCORD_WEBHOOK_URL 2>/dev/null \
    || true
}

post_red_alert() {
  local title="$1" body="$2" hook payload
  hook="$(discord_hook)"
  [[ -n "$hook" ]] || return 0
  payload="$(printf '%s\n%s' "$title" "$body" \
    | python3 -c 'import json,sys; print(json.dumps({"content": sys.stdin.read()[:1900]}))')"
  curl -sS -f -X POST -H 'Content-Type: application/json' -d "$payload" "$hook" >/dev/null \
    || log_line "WARN drift alert delivery failed"
}

# Plain-English red alert for a phone: title, one line on what it means, what to
# do, then the raw technical detail (pins, SHAs, hashes) as small "-#" lines.
post_plain_alert() {
  local title="$1" what="$2" todo="$3" raw="$4" detail
  detail="$(printf '%s\n' "$raw" | sed -n '1,8p' | sed 's/^/-# /')"
  post_red_alert "$title" "$(printf '%s\nWhat to do: %s\n%s\n-# READ ONLY · this check never installs or restarts anything' \
    "$what" "$todo" "$detail")"
}

file_filter() {
  grep -E '\.(py|ya?ml|json|html|j2)$|(^|/)requirements[^/]*\.txt$' \
    | grep -Ev '^(tests|scripts|docs|\.github|interactive-course|data)/' \
    | grep -Ev 'fixture' | LC_ALL=C sort
}

tree_hashes() {
  local root="$1" list="$2" out="$3" f
  : > "$out"
  while IFS= read -r f; do
    [[ -f "$root/$f" ]] || continue
    printf '%s %s\n' "$f" "$(md5sum "$root/$f" | awk '{print $1}')" >> "$out"
  done < "$list"
}

main_ahead_report() {
  local tmp main_files main_hash live_hash drift count
  tmp="$(mktemp -d /tmp/afs_main_ahead.XXXXXX)"

  if ! git clone -q --depth 1 "$REPO_URL" "$tmp/main" 2>>"$LOG"; then
    log_line "WARN main-ahead comparison unavailable: clone failed"
    rm -rf "$tmp"
    return 0
  fi
  main_files="$tmp/main_files"
  git -C "$tmp/main" ls-tree -r --name-only HEAD | file_filter > "$main_files"
  main_hash="$tmp/main_hash"
  live_hash="$tmp/live_hash"
  drift="$tmp/drift"

  tree_hashes "$tmp/main" "$main_files" "$main_hash"
  tree_hashes "$LIVE" "$main_files" "$live_hash"

  awk '
    NR == FNR { main[$1] = $2; next }
    { live[$1] = $2 }
    END {
      for (p in main) {
        if (!(p in live)) print "MISSING " p
        else if (main[p] != live[p]) print "DIFFER " p " " main[p] " " live[p]
      }
    }
  ' "$main_hash" "$live_hash" | LC_ALL=C sort -k2,2 > "$drift"

  count="$(wc -l < "$drift" | tr -d ' ')"
  if [[ "$count" -eq 0 ]]; then
    [[ "$QUIET" -eq 1 ]] || log_line "INFO main-vs-primary-release: primary futures release matches current main for compared runtime files"
    rm -rf "$tmp"
    return 0
  fi

  log_line "INFO main-vs-primary-release: $count difference(s); informational only, service-specific releases may legitimately differ"
  if [[ "$QUIET" -ne 1 ]]; then
    sed -n '1,20p' "$drift"
    if [[ "$count" -gt 20 ]]; then
      echo "... $((count - 20)) more"
    fi
  fi
  rm -rf "$tmp"
}

run_gate() {
  local integrity expected_commit manifest_commit expected_fp manifest_fp body
  local options_integrity failed=0 primary_ok=1

  if [[ ! -d "$LIVE" || ! -f "$LIVE/release_manifest.json" ]]; then
    body="live release tree/manifest unavailable: $LIVE"
    log_line "ALARM release-drift: $body"
    post_plain_alert "🚨 Can't confirm which version the server is running" \
      "The installed version's record file is missing, so the server can't prove it runs the approved version." \
      "Check what's installed before trusting any new results" "$body"
    failed=1
    primary_ok=0
  else
    if ! integrity="$(release_integrity_check 2>&1)"; then
      body="$integrity"
      log_line "ALARM release-drift: release integrity FAILED"
      printf '%s\n' "$body"
      post_plain_alert "🚨 Server files don't match the installed version" \
        "Some of the bot's files on the server changed after the version was installed." \
        "Don't trust new results until the approved version is reinstalled" "$body"
      failed=1
      primary_ok=0
    fi
  fi

  # The pins and options-scanner are separate proofs: report all failures even
  # if the release manifest is missing or the primary integrity check fails.
  expected_commit="$(env_value EXPECTED_LIVE_COMMIT 2>/dev/null || true)"
  manifest_commit="$(manifest_value commit 2>/dev/null || true)"
  if [[ -z "$expected_commit" || -z "$manifest_commit" || "$expected_commit" != "$manifest_commit" ]]; then
    body="EXPECTED_LIVE_COMMIT=${expected_commit:-<missing>} manifest_commit=${manifest_commit:-<missing>}"
    log_line "ALARM release-drift: pinned commit mismatch"
    post_plain_alert "🚨 Server is running a different version than expected" \
      "The installed version isn't the one the server's settings say should be running." \
      "Check which version was meant to be installed" "$body"
    failed=1
    primary_ok=0
  fi

  expected_fp="$(env_value EXPECTED_RELEASE_FINGERPRINT 2>/dev/null || true)"
  manifest_fp="$(manifest_value fingerprint 2>/dev/null || true)"
  if [[ -z "$expected_fp" || -z "$manifest_fp" || "$expected_fp" != "$manifest_fp" ]]; then
    body="EXPECTED_RELEASE_FINGERPRINT=${expected_fp:-<missing>} manifest_fingerprint=${manifest_fp:-<missing>}"
    log_line "ALARM release-drift: pinned fingerprint mismatch"
    post_plain_alert "🚨 Server is running a different version than expected" \
      "The installed files don't match the fingerprint the server's settings expect." \
      "Check which version was meant to be installed" "$body"
    failed=1
    primary_ok=0
  fi

  if [[ "$primary_ok" -eq 1 && "$QUIET" -ne 1 ]]; then
    log_line "OK release-integrity: ${manifest_commit:0:12} matches manifest and durable pins"
  fi

  if ! options_integrity="$(options_scanner_release_check 2>&1)"; then
    body="$options_integrity"
    log_line "ALARM release-drift: options-scanner release integrity FAILED"
    printf '%s\n' "$body"
    post_plain_alert "🚨 Options scanner files don't match its installed version" \
      "Some of the options scanner's files changed after its version was installed." \
      "Don't trust new options alerts until the approved version is reinstalled" "$body"
    failed=1
  fi
  if [[ -n "$options_integrity" && "$QUIET" -ne 1 ]]; then
    printf '%s\n' "$options_integrity" | tee -a "$LOG"
  fi

  if [[ "$INFO_MAIN" == "1" ]]; then
    main_ahead_report
  fi
  return "$failed"
}

if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
  run_gate
fi
