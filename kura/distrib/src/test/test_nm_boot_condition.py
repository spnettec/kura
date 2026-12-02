#!/usr/bin/env python3
# SPDX-License-Identifier: EPL-2.0
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

BIN = Path(__file__).resolve().parents[1] / 'main/resources/unfiltered/pkg/bin'
sys.path.insert(0, str(BIN))
import kura_nm_boot_condition as gate


class NativeBootConditionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def write(self, name, mode=0o600):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(mode=mode)
        return path

    def test_standalone_and_uncommissioned_writer_do_not_run_agent(self):
        with patch.object(subprocess, 'run') as run:
            gate.condition(self.root)
            self.write('var/lib/kura-management-nm-writer/nm-ownership/transaction.json')
            gate.condition(self.root)
        run.assert_not_called()

    @unittest.skipUnless(os.geteuid() == 0, 'Root package fixture required')
    def test_original_evidence_requires_the_fixed_actor_and_propagates_refusal(self):
        self.write('var/lib/kura-management-nm-writer/firewall/imported-confirmed.json')
        with self.assertRaises(FileNotFoundError):
            gate.condition(self.root)
        actor = self.write('usr/bin/yofc-management-agent', 0o755)
        with patch.object(subprocess, 'run', side_effect=subprocess.CalledProcessError(1, 'actor')) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                gate.condition(self.root)
        self.assertEqual(run.call_args.args, ([
            '/usr/bin/setpriv', '--regid=kura-management', '--clear-groups', '--bounding-set=-all',
            '--inh-caps=-all', '--ambient-caps=-all', '--no-new-privs',
            actor, 'native-nm-firewall-boot', 'check-core',
        ],))
        self.assertTrue(run.call_args.kwargs['check'])
        actor.chmod(0o777)
        with patch.object(subprocess, 'run') as run, self.assertRaises(ValueError):
            gate.condition(self.root)
        run.assert_not_called()

    def test_durable_profile_or_native_fence_cannot_fall_back_to_standalone(self):
        journal = self.write('var/lib/kura-management-nm-writer/nm-ownership/transaction.json')
        marker = self.write('etc/kura/firewall-owner-agent')
        with self.assertRaises(FileNotFoundError):
            gate.condition(self.root)
        journal.unlink()
        marker.unlink()
        self.write('etc/kura-startup/nm-native-ownership-profile.json')
        with self.assertRaises(FileNotFoundError):
            gate.condition(self.root)


if __name__ == '__main__':
    unittest.main()
