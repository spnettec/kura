# SPDX-License-Identifier: EPL-2.0
from pathlib import Path
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_bind_config import STOCK
import kura_bind_recursion as service

HINT = b'zone "." { type hint; file "/usr/share/dns/root.hints"; };\n'
LOCAL = b'zone "localhost" { type primary; file "/etc/bind/db.local"; };\n'


class Routes(unittest.TestCase):
    def test_require_internet_source_with_kernel_route(self):
        for addr in ('::1', '::', 'fe80::1', 'fdb2:1::1', 'ff02::1', '::ffff:192.0.2.1', '127.0.0.1'):
            self.assertFalse(service.usable(dict(dev='eth0', prefsrc=addr), 6))
        route = dict(dev='enp0s5', gateway='fe80::1', prefsrc='2001:7fd::2')
        self.assertTrue(service.usable(route, 6))
        self.assertTrue(service.usable(dict(dev='enp0s5', prefsrc='10.1.1.1'), 4))
        for amendment in (dict(dev='lo'), dict(type='unreachable'), dict(flags=['linkdown']), dict(prefsrc=None)):
            self.assertFalse(service.usable(dict(route, **amendment), 6))

    def test_unavailable_ip_command_is_not_evidence_for_ipv4(self):
        failed = subprocess.CompletedProcess(['ip'], 1, stderr=b'unknown option')
        with patch.object(service.subprocess, 'run', return_value=failed):
            with self.assertRaises(service.Unmanaged):
                service.route_to(6, '2001:7fd::1', 42)

    def test_routes_use_named_uid_and_support_both_families_independently(self):
        for families, wanted in (({4}, 'ipv4'), ({6}, 'ipv6'), ({4, 6}, 'dual'), (set(), None)):
            def lookup(version, address, uid):
                self.assertIn(address, service.SOURCES[version])
                self.assertEqual(77, uid)
                return version in families
            with patch.object(service.pwd, 'getpwnam') as user, patch.object(service, 'route_to', lookup):
                user.return_value.pw_uid = 77
                self.assertEqual(wanted, service.profile())

    def test_preserve_default_zones_and_client_protocols(self):
        for kind in service.FAMILIES:
            raw = service.render(kind, HINT + LOCAL)
            self.assertIn(LOCAL, raw)
            self.assertEqual(1, raw.count(b'type mirror;'))
            self.assertEqual(kind == 'ipv4', b'query-source-v6 none;' in raw)
            self.assertEqual(kind == 'ipv6', b'query-source none;' in raw)
            self.assertEqual(kind != 'dual', b'primaries {' in raw)
            for item in (b'dnssec-validation no', b'forwarders', b'listen-on', b'type hint;'):
                self.assertNotIn(item, raw)
        with self.assertRaises(service.Unmanaged):
            service.render('dual', LOCAL)


class Publication(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.root = base / 'named.conf.root-hints'
        self.root.write_bytes(HINT)
        self.root.chmod(0o644)
        self.applied = []
        self.saved = base / (self.root.name + '.original')

        def site():
            current = self.root.read_bytes()
            return self.root, self.saved, HINT, current, STOCK, service.stamp(self.root.stat())

        for subject, field, value in (
                (service, 'STATE', base), (service, 'DISABLED', base / 'off'),
                (service.broker, 'STATE', base / 'broker'),
                (service, 'profile', lambda: 'ipv4'), (service, 'inspect_site', site),
                (service.broker, 'target', lambda: ('fixed', 'active', '1')),
                (service, 'validate', lambda *_: None),
                (service, 'reload', lambda: self.applied.append(self.root.read_bytes()))):
            self.enterContext(patch.object(subject, field, value))
        # Non-root hosts do not use root's group for this isolated fixture.
        atomic = service.atomic
        self.enterContext(patch.object(service, 'atomic',
                                       lambda p, b, m, c, _gid: atomic(p, b, m, c, base.stat().st_gid)))

    def test_initial_migration_switch_and_opt_out(self):
        service.reconcile(False)
        inode = self.root.stat().st_ino
        self.assertEqual(HINT, self.saved.read_bytes())
        self.assertEqual(0o600, self.saved.stat().st_mode & 0o777)
        service.reconcile(False)
        self.assertEqual(inode, self.root.stat().st_ino)
        with patch.object(service, 'profile', lambda: 'dual'):
            service.reconcile(False)
        with patch.object(service, 'profile', lambda: None):
            service.reconcile(False)
        service.DISABLED.touch()
        service.reconcile(False)
        self.assertEqual([service.render('ipv4', HINT), service.render('dual', HINT), HINT], self.applied)
        self.assertEqual(HINT, self.root.read_bytes())

    def test_reload_failure_rolls_back(self):
        with patch.object(service, 'reload', side_effect=[OSError(), None]):
            with self.assertRaises(OSError):
                service.reconcile(False)
        self.assertEqual(HINT, self.root.read_bytes())

    def test_stopped_named_is_never_started(self):
        with patch.object(service.broker, 'target', return_value=('fixed', 'inactive', '')):
            service.reconcile(False)
        self.assertEqual([], self.applied)

    def test_conflict_and_invalid_candidate_leave_site_untouched(self):
        with patch.object(service, 'validate', side_effect=ValueError):
            with self.assertRaises(ValueError):
                service.reconcile(False)
        self.assertEqual(HINT, self.root.read_bytes())
        def change(*_):
            self.root.write_bytes(LOCAL)
        with patch.object(service, 'validate', change):
            with self.assertRaises(service.Unmanaged):
                service.reconcile(False)
        self.assertEqual(LOCAL, self.root.read_bytes())
        self.assertFalse(os.path.lexists(self.saved))
        self.assertFalse(list(self.root.parent.glob('.kura-recursion-*')))

    def test_prior_broker_activity_prevents_adoption(self):
        service.broker.STATE.mkdir()
        (service.broker.STATE / 'lock').touch()
        with self.assertRaises(service.Unmanaged):
            service.reconcile(False)
        self.assertEqual(HINT, self.root.read_bytes())
        self.assertFalse(self.saved.exists())
