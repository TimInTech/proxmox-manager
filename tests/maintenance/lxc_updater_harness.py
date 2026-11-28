"""Fail-closed dry-run harness for the pinned community-scripts LXC updater.

Test helper (not shipped). It can also be pointed at a real host with
`python3 tests/maintenance/lxc_updater_harness.py tests/maintenance/fixtures/update-lxcs.upstream --real-pct /usr/sbin/pct`;
that run only forwards list/status/config and refuses everything else.

Replaces the PTY/keystroke approach of /root/updater-dryrun.py. There is no
terminal, no screen scraping and no key injection:

* `whiptail` is a shim that answers Yes/Yes and returns EVERY tag it was
  offered in the checklist (exact string IDs taken from the script's own menu).
* `pct` is a shim that only forwards the read-only subcommands list/status/
  config to the real binary. Every other subcommand (exec, start, shutdown,
  set, ...) is refused with exit 99 and recorded.
* The script is run in its own session; on timeout the whole process group
  is killed (os.killpg), not only the direct child.
* The verdict is computed from the shim call log, not from terminal output.

Verdict VERIFIED only if ALL of:
  1. the script's git-blob SHA equals the pinned value,
  2. exit code 0,
  3. the checklist menu IDs == IDs of an independent `pct list` (exact set),
  4. the checklist answer == the menu (everything excluded),
  5. no refused (mutating) pct call was attempted,
  6. the only pct subcommand called after the menu was built is read-only.

Limitation: a script calling /usr/sbin/pct by absolute path would bypass the
shim. The pinned script uses bare `pct`; hash pinning is the control for that.
"""
import argparse
import hashlib
import os
import re
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

PINNED_SHA = '085be654751fd97487c1e73c16835ae38c15cebe'  # kept equal to community.TOOLS by a test
READ_ONLY = ('list', 'status', 'config')

PCT_SHIM = r'''#!/bin/bash
echo "$*" >> "$DRY_CALLS"
case "${1:-}" in
  list|status|config) exec "$REAL_PCT" "$@" ;;
esac
echo "$*" >> "$DRY_BLOCKED"
echo "dry-run: pct $1 refused" >&2
exit 99
'''

WHIPTAIL_SHIM = r'''#!/bin/bash
# whiptail writes its result to stderr; the updater swaps fds to capture it.
mode=""
for a in "$@"; do
  case "$a" in --yesno|--checklist) mode="$a" ;; esac
done
case "$mode" in
  --yesno) echo "yesno" >> "$DRY_WT"; exit 0 ;;
  --checklist)
    i=0; start=0
    for a in "$@"; do
      i=$((i+1)); [ "$a" = "--checklist" ] && start=$i
    done
    # args after --checklist: text height width listheight, then tag/item/status
    set -- "${@:$((start+5))}"
    out=""
    while [ "$#" -ge 3 ]; do
      echo "$1" >> "$DRY_MENU"
      out="$out\"$1\" "
      shift 3
    done
    echo "checklist-answer: $out" >> "$DRY_WT"
    printf '%s' "$out" >&2
    exit 0 ;;
  *) echo "unsupported whiptail mode" >> "$DRY_BLOCKED"; exit 99 ;;
esac
'''

NOOP = '#!/bin/bash\nexit 0\n'
FAIL = '#!/bin/bash\nexit 22\n'  # curl: disables telemetry, no network


def blob_sha(data: bytes) -> str:
    return hashlib.sha1(b'blob ' + str(len(data)).encode() + b'\0' + data).hexdigest()


def container_ids(real_pct: str) -> set:
    out = subprocess.run([real_pct, 'list'], capture_output=True, text=True, check=True).stdout
    return {line.split()[0] for line in out.splitlines()[1:] if line.strip()}


def run_dryrun(script: Path, real_pct: str, expected_sha: str = PINNED_SHA, timeout: int = 60):
    """Return (verdict, reasons, details). Never raises for verdict problems."""
    reasons = []
    data = Path(script).read_bytes()
    if blob_sha(data) != expected_sha:
        return 'FAILED', ['script hash does not match the pinned blob SHA'], {}
    expected = container_ids(real_pct)
    if not expected:
        return 'FAILED', ['no containers found'], {}

    with tempfile.TemporaryDirectory(prefix='lxc-dryrun-') as t:
        t = Path(t)
        shims = t / 'bin'
        shims.mkdir()
        for name, body in (('pct', PCT_SHIM), ('whiptail', WHIPTAIL_SHIM), ('sleep', NOOP),
                           ('clear', NOOP), ('curl', FAIL)):
            p = shims / name
            p.write_text(body)
            p.chmod(0o700)
        files = {k: t / k for k in ('calls', 'blocked', 'wt', 'menu')}
        for f in files.values():
            f.touch()
        env = {
            # real pct is NOT on PATH: only reachable through the shim
            'PATH': f'{shims}:/usr/bin:/bin',
            'HOME': str(t), 'TERM': 'dumb', 'LANG': 'C.UTF-8', 'TMPDIR': str(t),
            'REAL_PCT': real_pct,
            'DRY_CALLS': str(files['calls']), 'DRY_BLOCKED': str(files['blocked']),
            'DRY_WT': str(files['wt']), 'DRY_MENU': str(files['menu']),
        }
        proc = subprocess.Popen(['bash', str(script)], env=env, cwd=str(t), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                start_new_session=True)
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)  # whole group, not just the child
            proc.communicate()
            return 'FAILED', ['timeout; process group killed'], {}

        calls = [l.split()[0] for l in files['calls'].read_text().splitlines() if l.strip()]
        blocked = files['blocked'].read_text().splitlines()
        menu = [l for l in files['menu'].read_text().splitlines() if l]
        answer = re.findall(r'"([^"]*)"', next(
            (l for l in files['wt'].read_text().splitlines() if l.startswith('checklist-answer:')), ''))

        if proc.returncode != 0:
            reasons.append(f'exit code {proc.returncode}')
        if set(menu) != expected or len(menu) != len(set(menu)):
            reasons.append(f'menu IDs {sorted(menu)} != pct list {sorted(expected)}')
        if sorted(answer) != sorted(menu):
            reasons.append('checklist answer is not the full menu')
        if blocked:
            reasons.append(f'refused mutating/unknown calls attempted: {blocked}')
        bad = [c for c in calls if c not in READ_ONLY]
        if bad:
            reasons.append(f'non read-only pct subcommands called: {bad}')
        details = {'pct_calls': calls, 'menu': menu, 'exit': proc.returncode}
        return ('VERIFIED' if not reasons else 'FAILED'), reasons, details


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('script', help='path to the pinned update-lxcs.sh')
    ap.add_argument('--real-pct', default='/usr/sbin/pct')
    ns = ap.parse_args()
    verdict, reasons, details = run_dryrun(Path(ns.script), ns.real_pct)
    print(verdict)
    for r in reasons:
        print(' -', r)
    print(' pct calls:', details.get('pct_calls'))
    sys.exit(0 if verdict == 'VERIFIED' else 1)


if __name__ == '__main__':
    main()
