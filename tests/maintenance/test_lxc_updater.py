#!/usr/bin/env python3
"""Offline regression tests for the pinned LXC updater and the dry-run harness.

Nothing here touches a real Proxmox host: `pct` and `whiptail` are shell stubs
placed first on a restricted PATH (/usr/sbin is NOT on it), container IDs are
simulated and `pct exec` only logs. The updater under test is the fixture
tests/maintenance/fixtures/update-lxcs.upstream (MIT, community-scripts/ProxmoxVE); a test
ties it to the pin in pman_maintenance.community so a re-pin forces a fresh review.
"""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / 'fixtures' / 'update-lxcs.upstream'
sys.path.insert(0, str(HERE.parents[1] / 'maintenance'))
from pman_maintenance import community  # noqa: E402

spec = importlib.util.spec_from_file_location('dryrun', HERE / 'lxc_updater_harness.py')
dry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dry)

FAKE_PCT = r'''#!/bin/bash
echo "$*" >> "$FAKE_LOG"
inv="$FAKE_INV"
case "$1" in
  list) echo "VMID       Status     Lock         Name"
        awk '{printf "%-10s %-10s %-12s %s\n",$1,$2,"",$3}' "$inv" ;;
  status) s=$(awk -v i="$2" '$1==i{print $2}' "$inv")
          [ -n "$s" ] || { echo "Configuration file does not exist" >&2; exit 2; }
          echo "status: $s" ;;
  config) awk -v i="$2" '$1==i{print "hostname: "$3; print "ostype: "$4; if($5=="template") print "template: 1"}' "$inv" ;;
  exec) shift; id=$1; shift; [ "${1:-}" = "--" ] && shift
        case "$1" in
          hostname) awk -v i="$id" '$1==i{print $3}' "$inv" ;;
          df) echo "Filesystem 1K-blocks Used Available Use% Mounted"; echo "/dev/x 1000000 500000 500000 50% /" ;;
          "[") exit 1 ;;
          bash|ash) for f in $FAKE_FAIL; do [ "$f" = "$id" ] && { echo "E: simulated apt failure"; exit 100; }; done
                    echo "simulated update ok" ;;
        esac ;;
  start|shutdown) : ;;
  *) echo "unexpected pct $1" >&2; exit 97 ;;
esac
'''

# Flexible whiptail: WT_PROCEED/WT_SKIP are exit codes of the two yes/no
# dialogs, WT_CHECK is ALL | NONE | ESC | CANCEL | "id id ...".
FAKE_WHIPTAIL = r'''#!/bin/bash
mode=""; for a in "$@"; do case "$a" in --yesno|--checklist) mode=$a;; esac; done
case "$mode" in
  --yesno)
    n=$(cat "$WT_STATE" 2>/dev/null || echo 0); echo $((n+1)) > "$WT_STATE"
    [ "$n" -eq 0 ] && exit "${WT_PROCEED:-0}"; exit "${WT_SKIP:-0}" ;;
  --checklist)
    i=0; s=0; for a in "$@"; do i=$((i+1)); [ "$a" = "--checklist" ] && s=$i; done
    set -- "${@:$((s+5))}"; tags=""
    while [ "$#" -ge 3 ]; do tags="$tags $1"; shift 3; done
    echo "$tags" > "$WT_MENU"
    case "${WT_CHECK:-NONE}" in
      ESC) exit 255 ;; CANCEL) exit 1 ;; NONE) exit 0 ;;
      ALL) for t in $tags; do printf '"%s" ' "$t" >&2; done; exit 0 ;;
      *) for t in $WT_CHECK; do printf '"%s" ' "$t" >&2; done; exit 0 ;;
    esac ;;
esac
exit 1
'''


class Sandbox:
    def __init__(self, inventory, fail=''):
        self.dir = Path(tempfile.mkdtemp(prefix='lxc-test-'))
        self.bin = self.dir / 'bin'
        self.bin.mkdir()
        (self.dir / 'inv').write_text(''.join(f'{r}\n' for r in inventory))
        for name, body in (('pct', FAKE_PCT), ('whiptail', FAKE_WHIPTAIL),
                           ('sleep', '#!/bin/bash\nexit 0\n'), ('clear', '#!/bin/bash\nexit 0\n'),
                           ('curl', '#!/bin/bash\nexit 22\n')):
            p = self.bin / name
            p.write_text(body)
            p.chmod(0o700)
        self.log = self.dir / 'pct.log'
        self.log.touch()
        self.fail = fail

    def env(self, **wt):
        e = {'PATH': f'{self.bin}:/usr/bin:/bin', 'HOME': str(self.dir), 'TERM': 'dumb', 'TMPDIR': str(self.dir),
             'FAKE_INV': str(self.dir / 'inv'), 'FAKE_LOG': str(self.log), 'FAKE_FAIL': self.fail,
             'WT_STATE': str(self.dir / 'wt_state'), 'WT_MENU': str(self.dir / 'wt_menu')}
        e.update({k.upper(): str(v) for k, v in wt.items()})
        return e

    def run(self, **wt):
        # safety net: the stub must be what `pct` resolves to
        which = subprocess.run(['bash', '-c', 'command -v pct'], env=self.env(), capture_output=True, text=True).stdout.strip()
        assert which == str(self.bin / 'pct'), f'pct would not be the stub: {which}'
        return subprocess.run(['bash', str(SCRIPT)], env=self.env(**wt), cwd=str(self.dir),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)

    def calls(self):
        return [l.split() for l in self.log.read_text().splitlines() if l.strip()]

    def executed(self):
        """IDs for which an update command (bash/ash) was run."""
        return sorted({c[1] for c in self.calls() if c[0] == 'exec' and 'bash' in c or c[0] == 'exec' and 'ash' in c})

    def started(self):
        return sorted(c[1] for c in self.calls() if c[0] == 'start')

    def mutating(self):
        return [c for c in self.calls() if c[0] in ('exec', 'start', 'shutdown')]

    def menu(self):
        return (self.dir / 'wt_menu').read_text().split()

    def cleanup(self):
        shutil.rmtree(self.dir, ignore_errors=True)


INV = ['100 running web debian', '101 running db debian', '102 stopped old debian',
       '103 running alp alpine']
COLLIDE = ['10 running a debian', '100 running b debian', '1000 running c debian', '101 running d debian']


class UpstreamSemantics(unittest.TestCase):
    def sb(self, inv=INV, **kw):
        s = Sandbox(inv, **kw)
        self.addCleanup(s.cleanup)
        return s

    def test_pin(self):
        self.assertEqual(dry.blob_sha(SCRIPT.read_bytes()), dry.PINNED_SHA)

    def test_fixture_is_the_script_pman_would_run(self):
        tool = next(x for x in community.TOOLS if x['id'] == 'update-lxcs')
        self.assertEqual(dry.blob_sha(SCRIPT.read_bytes()), tool['sha'],
                         'community.TOOLS pin changed: review the new update-lxcs.sh and refresh the fixture')
        self.assertEqual(dry.PINNED_SHA, tool['sha'])

    def test_menu_has_exact_ids(self):
        s = self.sb()
        s.run(wt_check='ALL')
        self.assertEqual(s.menu(), ['100', '101', '102', '103'])

    def test_exclude_all_touches_nothing(self):
        s = self.sb()
        r = s.run(wt_check='ALL')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(s.mutating(), [])

    def test_exclude_none_updates_running_skips_stopped(self):
        s = self.sb()
        r = s.run(wt_check='NONE', wt_skip=0)  # skip-stopped = yes
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(s.executed(), ['100', '101', '103'])
        self.assertEqual(s.started(), [])

    def test_stopped_is_started_when_not_skipped(self):
        s = self.sb()
        s.run(wt_check='NONE', wt_skip=1)
        self.assertEqual(s.started(), ['102'])
        self.assertIn('102', s.executed())
        self.assertTrue(any(c[0] == 'shutdown' and c[1] == '102' for c in s.calls()))

    def test_partial_exclusion(self):
        s = self.sb()
        s.run(wt_check='100 103', wt_skip=0)
        self.assertEqual(s.executed(), ['101'])

    def test_no_prefix_collision_exclude_10(self):
        s = self.sb(COLLIDE)
        s.run(wt_check='10')
        self.assertEqual(s.executed(), ['100', '1000', '101'])

    def test_no_prefix_collision_exclude_100(self):
        s = self.sb(COLLIDE)
        s.run(wt_check='100')
        self.assertEqual(s.executed(), ['10', '1000', '101'])

    def test_esc_on_checklist_aborts_without_updating(self):
        """The old docstring claimed ESC = 'no exclusions = update everything'."""
        s = self.sb()
        r = s.run(wt_check='ESC')
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(s.mutating(), [])

    def test_cancel_on_checklist_aborts_without_updating(self):
        s = self.sb()
        r = s.run(wt_check='CANCEL')
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(s.mutating(), [])

    def test_no_at_proceed_prompt_aborts(self):
        s = self.sb()
        r = s.run(wt_proceed=1, wt_check='NONE')
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(s.mutating(), [])

    def test_failure_is_reported_with_apt_code(self):
        s = self.sb(fail='101')
        r = s.run(wt_check='NONE', wt_skip=0)
        self.assertEqual(r.returncode, 100)
        self.assertIn('101', r.stdout)
        self.assertEqual(s.executed(), ['100', '101', '103'])

    def test_template_stopped_is_not_started(self):
        s = self.sb(['200 stopped tpl debian template'])
        s.run(wt_check='NONE', wt_skip=1)
        self.assertEqual(s.started(), [])


class DryRunWrapper(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox(INV)
        self.addCleanup(self.sb.cleanup)
        self.pct = str(self.sb.bin / 'pct')

    def real_pct(self):
        # The wrapper's "real pct" is the fake one; point it at the sandbox inventory.
        wrapper = self.sb.dir / 'real-pct'
        wrapper.write_text(f'#!/bin/bash\nexport FAKE_INV={self.sb.dir}/inv FAKE_LOG={self.sb.log}\nexec {self.pct} "$@"\n')
        wrapper.chmod(0o700)
        return str(wrapper)

    def test_verified_on_pinned_script(self):
        v, reasons, d = dry.run_dryrun(SCRIPT, self.real_pct())
        self.assertEqual(v, 'VERIFIED', reasons)
        self.assertEqual(set(d['pct_calls']) - {'list', 'status', 'config'}, set())
        self.assertEqual(sorted(d['menu']), ['100', '101', '102', '103'])
        self.assertEqual(self.sb.mutating(), [])  # the fake real-pct never saw exec/start

    def test_rejects_unpinned_script(self):
        evil = self.sb.dir / 'evil.sh'
        evil.write_bytes(SCRIPT.read_bytes() + b'\n# tampered\n')
        v, reasons, _ = dry.run_dryrun(evil, self.real_pct())
        self.assertEqual(v, 'FAILED')
        self.assertIn('pinned', reasons[0])

    def test_detects_script_that_ignores_exclusion(self):
        """Simulated upstream regression: exclusion check removed -> must FAIL, nothing executed."""
        bad = self.sb.dir / 'bad.sh'
        text = SCRIPT.read_text().replace('if [[ " ${excluded_containers[@]} " =~ " $container " ]]; then',
                                          'if false; then')
        self.assertNotEqual(text, SCRIPT.read_text())
        bad.write_text(text)
        v, reasons, _ = dry.run_dryrun(bad, self.real_pct(), expected_sha=dry.blob_sha(bad.read_bytes()))
        self.assertEqual(v, 'FAILED')
        self.assertTrue(any('refused' in r or 'non read-only' in r for r in reasons), reasons)
        self.assertEqual(self.sb.mutating(), [])  # the shim refused before the real pct

    def test_fails_without_containers(self):
        (self.sb.dir / 'inv').write_text('')
        v, reasons, _ = dry.run_dryrun(SCRIPT, self.real_pct())
        self.assertEqual(v, 'FAILED')

    def test_timeout_kills_process_group(self):
        slow = self.sb.dir / 'slow.sh'
        slow.write_text('#!/bin/bash\n/usr/bin/sleep 31337 &\n/usr/bin/sleep 31337\n')
        v, reasons, _ = dry.run_dryrun(slow, self.real_pct(), expected_sha=dry.blob_sha(slow.read_bytes()), timeout=2)
        self.assertEqual(v, 'FAILED')
        self.assertIn('timeout', reasons[0])
        import time

        def orphans():  # exact argv match, so no shell that merely mentions the marker is counted
            found = []
            for pid in filter(str.isdigit, os.listdir('/proc')):
                try:
                    argv = Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')[:-1]
                except OSError:
                    continue
                if argv == [b'/usr/bin/sleep', b'31337']:
                    found.append(pid)
            return found

        left = orphans()
        for _ in range(20):  # killed processes need a moment to disappear
            if not left:
                break
            time.sleep(0.1)
            left = orphans()
        # absolute /usr/bin/sleep on purpose (PATH sleep is a no-op shim): no orphan may survive killpg
        self.assertEqual(left, [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
