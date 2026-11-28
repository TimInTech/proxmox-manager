#!/usr/bin/env bash
# Memory alert quality: a VM that reports no guest memory data (balloon off, guest agent not
# running) must not raise a memory alert from its host-side QEMU RSS, while real guest memory
# pressure, containers and failed lookups must still alert. Regression for VM 9000 (PVE 9.3.1).
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FIX="$ROOT_DIR/tests/fixtures"
SCRIPT="$ROOT_DIR/proxmox-manager.sh"
TEST_TMP="$(mktemp -d)"
trap 'rm -rf "$TEST_TMP"' EXIT
export PATH="$ROOT_DIR/tests/mock-bin:$PATH"
export HOME="$TEST_TMP/home" PROXMOX_MANAGER_ALLOW_NONROOT=1 NO_COLOR=1 LANG=C TERM=dumb
mkdir -p "$HOME"
export PMAN_MOCK_RESOURCES="$FIX/resources-vm-host-rss.json"
export PMAN_MOCK_QEMU_STATUS_DIR="$FIX/qemu-status"

failures=0
pass() { printf 'PASS %s\n' "$1"; }
fail() {
  printf 'FAIL %s\n' "$1" >&2
  failures=$((failures + 1))
}
# expect LABEL RC OUTPUT -- patterns...: every pattern is a fixed string that must appear;
# a pattern starting with "!" must NOT appear.
check() {
  local label="$1" got_rc="$2" want_rc="$3" out="$4" pat ok=1
  shift 4
  [[ "$got_rc" == "$want_rc" ]] || ok=0
  for pat in "$@"; do
    if [[ "$pat" == '!'* ]]; then
      ! grep -qF -- "${pat:1}" <<<"$out" || ok=0
    else
      grep -qF -- "$pat" <<<"$out" || ok=0
    fi
  done
  if ((ok)); then pass "$label"; else fail "$label (exit $got_rc, want $want_rc): ${out//$'\n'/ | }"; fi
}
new_state() { mktemp -d "$TEST_TMP/state.XXXXXX"; }
run() { # run ARGS... ; sets out/rc
  rc=0
  out="$("$@" 2>&1)" || rc=$?
}

# 1. --health: VM 9000 is n/a with an explicit note, no memory finding; others still alert.
run "$SCRIPT" --health --list
check "health: VM without guest data has no memory finding" "$rc" 0 "$out" \
  '!VM 9000 (vm-no-guest-data): memory' \
  'VM 9000 (vm-no-guest-data): MEM n/a, no guest memory data' 'host-side 100%'
check "health: guest-reported pressure on a VM still alerts" "$rc" 0 "$out" \
  '[CRIT] VM 200 (vm-guest-hot): memory 95%'
check "health: container memory still alerts" "$rc" 0 "$out" \
  '[CRIT] CT 100 (ct-hot): memory 96%'

# 2. JSON: mem is null (missing measurement), the reason and host value are explicit.
run "$SCRIPT" --health --json
if python3 -c '
import json, sys
d = json.loads(sys.stdin.read())
g = {x["id"]: x for x in d["guests"]}
assert g[9000]["mem"] is None and g[9000]["mem_note"] == "no-guest-data" and g[9000]["mem_host"] == 100
assert g[9000]["health"] == "OK" and not any(f["check"] == "mem" for f in g[9000]["findings"])
assert g[200]["mem"] == 95 and g[200]["mem_note"] is None and g[200]["health"] == "CRIT"
assert g[100]["mem"] == 96 and g[100]["mem_note"] is None
' <<<"$out"; then pass "json: missing guest memory is null with note and host value"; else fail "json fields: $out"; fi

# 3. --check: no alert for VM 9000, alerts for the real ones.
sd="$(new_state)"
run env HEALTH_STATE_DIR="$sd" "$SCRIPT" --check
check "check: VM 9000 raises no memory alert, real ones do" "$rc" 2 "$out" \
  '!VM 9000' 'VM 200 (vm-guest-hot): memory 95%' 'CT 100 (ct-hot): memory 96%'

# 4. Opt-in keeps the old host-side behaviour.
sd="$(new_state)"
run env HEALTH_STATE_DIR="$sd" HEALTH_MEM_HOST_ALERT=1 "$SCRIPT" --check
check "check: HEALTH_MEM_HOST_ALERT=1 restores the host-side alert" "$rc" 2 "$out" \
  'VM 9000 (vm-no-guest-data): memory 100%'

# 5. A failed or unreadable status lookup must never hide an alert.
for broken in empty unreadable; do
  dir="$TEST_TMP/status-$broken"
  mkdir -p "$dir"
  cp "$FIX/qemu-status/200.json" "$dir/"
  [[ "$broken" == unreadable ]] && cp "$FIX/qemu-status/9000-unreadable.json" "$dir/9000.json"
  sd="$(new_state)"
  run env HEALTH_STATE_DIR="$sd" PMAN_MOCK_QEMU_STATUS_DIR="$dir" "$SCRIPT" --check
  check "check: $broken status lookup keeps the memory alert" "$rc" 2 "$out" \
    'VM 9000 (vm-no-guest-data): memory 100%'
done

# 6. An alert raised earlier from host-side data is resolved explicitly, not left stale.
sd="$(new_state)"
run env HEALTH_STATE_DIR="$sd" HEALTH_MEM_HOST_ALERT=1 "$SCRIPT" --check
run env HEALTH_STATE_DIR="$sd" "$SCRIPT" --check
check "check: earlier host-side alert is resolved with a reason" "$rc" 2 "$out" \
  'no guest memory data'

# 7. Below the threshold no status query is made at all (no extra load for healthy VMs).
export PMAN_MOCK_PVESH_LOG="$TEST_TMP/pvesh.log"
: >"$PMAN_MOCK_PVESH_LOG"
HEALTH_MEM_WARN=0 HEALTH_MEM_CRIT=0 "$SCRIPT" --health --list >/dev/null 2>&1 || true
if ! grep -q 'status/current' "$PMAN_MOCK_PVESH_LOG"; then
  pass "no status query when memory alerts are disabled"
else
  fail "status query issued although memory alerts are disabled"
fi
: >"$PMAN_MOCK_PVESH_LOG"
"$SCRIPT" --health --list >/dev/null 2>&1 || true
queried="$(grep -c 'status/current' "$PMAN_MOCK_PVESH_LOG" || true)"
if [[ "$queried" == 2 ]] && ! grep -q 'qemu/100/' "$PMAN_MOCK_PVESH_LOG"; then
  pass "status is queried only for running VMs above the threshold"
else
  fail "unexpected status queries ($queried): $(tr '\n' ' ' <"$PMAN_MOCK_PVESH_LOG")"
fi

# 8. Invalid option value is rejected for --check.
rc=0
out="$(HEALTH_STATE_DIR="$(new_state)" HEALTH_MEM_HOST_ALERT=2 "$SCRIPT" --check 2>&1)" || rc=$?
check "config: HEALTH_MEM_HOST_ALERT must be 0 or 1" "$rc" 3 "$out" 'HEALTH_MEM_HOST_ALERT must be 0 or 1'

if ((failures > 0)); then
  printf '%d failure(s)\n' "$failures" >&2
  exit 1
fi
echo 'OK'
