"""Failure handling of the pinned community-tool launcher: abort, timeout, broken scripts.

Real `bash` runs harmless scripts written by the tests; no upstream tool is executed
and no network is used (downloads and source checks are replaced).
"""
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'maintenance'))

from pman_maintenance import community  # noqa: E402


def launch(script, core=b'# core\n', tool_id='fstrim'):
    return community.Launch(community.find_tool(tool_id), script, core)


class RunLaunchFailureTest(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(community, 'preflight', return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.marker_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.marker_dir.cleanup)
        self.marker = Path(self.marker_dir.name) / 'ran'

    def test_exit_code_is_returned_unchanged(self):
        self.assertEqual(community.run_launch(launch(b'#!/bin/bash\nexit 3\n')), 3)

    def test_syntax_error_in_upstream_script_is_a_nonzero_exit_not_a_crash(self):
        rc = community.run_launch(launch(b'#!/bin/bash\nif then fi (\n'))
        self.assertNotEqual(rc, 0)

    def test_script_killed_by_signal_reports_a_negative_status(self):
        self.assertEqual(community.run_launch(launch(b'#!/bin/bash\nkill -9 $$\n')), -9)

    def test_verified_bytes_are_what_runs_and_the_workdir_is_removed(self):
        script = ('#!/bin/bash\nprintf "%s" "$COMMUNITY_SCRIPTS_CORE_URL" >' + str(self.marker) + '\n').encode()
        self.assertEqual(community.run_launch(launch(script)), 0)
        url = self.marker.read_text()
        self.assertTrue(url.startswith('file://'))
        self.assertFalse(Path(url[len('file://'):]).exists(), 'temporary tool directory must be removed')

    def test_environment_is_not_inherited(self):
        out = Path(self.marker_dir.name) / 'env'
        script = ('#!/bin/bash\nenv >' + str(out) + '\n').encode()
        with patch.dict(os.environ, {'AWS_SECRET_ACCESS_KEY': 'must-not-leak', 'BASH_ENV': '/x', 'LD_PRELOAD': '/y'}):
            community.run_launch(launch(script))
        env = out.read_text()
        for leaked in ('must-not-leak', 'BASH_ENV', 'LD_PRELOAD'):
            self.assertNotIn(leaked, env)
        self.assertIn('PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin', env)

    def test_keyboard_interrupt_aborts_and_cleans_up(self):
        seen = {}

        def interrupted(*args, **kwargs):
            seen['root'] = kwargs['env']['COMMUNITY_SCRIPTS_CORE_URL'][len('file://'):]
            self.assertTrue(Path(seen['root']).exists())
            raise KeyboardInterrupt

        with patch.object(community.subprocess, 'run', side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt):
                community.run_launch(launch(b'#!/bin/bash\n'))
        self.assertFalse(Path(seen['root']).exists())

    def test_blocked_recheck_before_execution_runs_nothing(self):
        blocked = community.SourceBlocked('r', 'p', 'a' * 40, 'b' * 40, 'Upstream geändert')
        script = ('#!/bin/bash\ntouch ' + str(self.marker) + '\n').encode()
        with patch.object(community, 'preflight', side_effect=blocked):
            with self.assertRaises(community.SourceBlocked):
                community.run_launch(launch(script))
        self.assertFalse(self.marker.exists())


class DownloadFailureTest(unittest.TestCase):
    def opener(self, **behaviour):
        response = SimpleNamespace(read=lambda n: behaviour['body'][:n] if 'body' in behaviour else None,
                                   __enter__=lambda s: s, __exit__=lambda *a: False)

        class Opener:
            def open(self, request, timeout):
                if 'error' in behaviour:
                    raise behaviour['error']
                return _Ctx(response)

        return Opener()

    def test_oversized_upstream_file_is_rejected(self):
        with patch.object(community.urllib.request, 'build_opener',
                          return_value=self.opener(body=b'x' * (2 * 1024 * 1024 + 2))):
            with self.assertRaisesRegex(RuntimeError, 'Größe'):
                community._fetch('https://example.invalid/file')

    def test_network_timeout_stops_before_anything_runs(self):
        with patch.object(community, 'preflight', return_value=community.find_tool('fstrim')), \
             patch.object(community.urllib.request, 'build_opener', return_value=self.opener(error=socket.timeout('t'))), \
             patch.object(community.subprocess, 'run') as run:
            with self.assertRaises(socket.timeout):
                community.run_tool('fstrim')
        run.assert_not_called()

    def test_tampered_download_is_rejected_before_execution(self):
        tool = community.find_tool('fstrim')
        with patch.object(community, 'preflight', return_value=tool), \
             patch.object(community, '_fetch', return_value=b'#!/bin/bash\necho tampered\n'), \
             patch.object(community.subprocess, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, 'Prüfsumme'):
                community.run_tool('fstrim')
        run.assert_not_called()


class _Ctx:
    def __init__(self, response):
        self.response = response

    def __enter__(self):
        return self.response

    def __exit__(self, *args):
        return False


if __name__ == '__main__':
    unittest.main()
