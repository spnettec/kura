# SPDX-License-Identifier: EPL-2.0
import fcntl
import hashlib
import importlib.util
import os
import shutil
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import test_key_service_lifecycle as fixtures
import test_postinst_configure as postinst_tests


module = Path(__file__).resolve().parents[2] / 'kura-core/preinst-upgrade-copy.py'
spec = importlib.util.spec_from_file_location('preinst_upgrade_copy', module)
upgrade = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upgrade)


# The last release without a per-installation config.ini.dist shipped this
# template. It is the ancestor for three-way upgrades, not a runtime pin.
LEGACY = module.with_name('framework-legacy.ini').read_bytes()
CURRENT = (module.parents[1] / 'src/main/resources/unfiltered/pkg/framework/config.ini').read_bytes()


class UpgradeCopyTest(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.LifecycleTest('runTest')
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.policy = self.fixture.policy
        self.fence = self.policy.enter('upgrade')
        self.control = self.policy.path('/var/lib/dpkg/tmp.ci/preinst')
        self.fixture.write(self.control, b'incoming preinst', 0o750)
        self.release_hooks = {hook: ('incoming ' + hook).encode() for hook in ('postinst', 'prerm', 'postrm')}
        self.boot = self.policy.path('/proc/sys/kernel/random/boot_id')
        self.fixture.write(self.boot, b'196840f8-e95f-41ce-8507-312ffe0400b9\n')
        self.copy = self.controller()
        self.original = self.fixture.physical / 'user/snapshots/snapshot_1.xml'
        self.fixture.write(self.original, b'original retained data')

    def controller(self, successor='6.0.0-2', predecessor='6.0.0-1'):
        payload = b'incoming package body'
        controls = {name: hashlib.sha256(raw).hexdigest() for name, raw in self.release_hooks.items()}
        return upgrade.UpgradeCopy(fixtures.lifecycle, self.policy, self.control, predecessor, successor,
                                   dict(home=self.fixture.physical.name, directories=['install'],
                                        files={'install/payload': (len(payload), hashlib.sha256(payload).hexdigest())},
                                        controls=controls))

    settings = (b'kura.configuration.revision.large.pids=org.eclipse.kura.wire.WireAsset\n'
                b'kura.snapshots.full.interval=20\n')

    def framework_fixture(self, *, fenced=True, legacy=False, released=False):
        home = self.fixture.physical
        frame = home / 'framework'
        if fenced:
            for name in fixtures.lifecycle.FRAMEWORK_FENCES:
                self.fixture.write(frame / name, b'owner')
        old = b'osgi.framework=old.jar\n'
        new = b'osgi.framework=new.jar\n'
        if legacy or released:
            old, new = LEGACY, CURRENT
        if legacy:
            embedded = patch.object(postinst_tests.configure, 'CORE_LEGACY_FRAMEWORK', old, create=True)
            embedded.start()
            self.addCleanup(embedded.stop)
        else:
            self.fixture.write(home / 'framework/config.ini.dist', old)
        self.copy.payload_files['framework/config.ini'] = (len(new), hashlib.sha256(new).hexdigest())
        self.fixture.write(frame / 'config.ini', old + self.settings)
        self.fixture.write(frame / 'obsolete', b'old')
        binding = fixtures.lifecycle.framework_fence_binding(self.policy, frame)
        stage = self.copy.prepare()
        for name in ('kura_encryption_key', 'provisioned.json'):
            self.fixture.write(stage / 'encryption' / name,
                               (self.policy.path('/etc/kura/credentials') / name).read_bytes())
        with patch.object(upgrade.os, 'sync'):
            self.copy.publish(stage)
        with patch.object(self.policy, 'command', return_value='ActiveState=inactive\nMainPID=0\nControlPID=0\n'):
            self.copy.arrange_source(restore=False)
        self.fixture.write(home / 'framework/config.ini.dist', new)
        self.fixture.write(frame / 'config.ini', new, 0o640)
        self.fixture.write(frame / 'new', b'successor only')
        logical = self.copy.base / 'kura'
        if not logical.is_symlink():
            logical.symlink_to(home.name)
        config = postinst_tests.configure.Configure(fixtures.lifecycle, self.policy, home, '6.0.0-2', '1' * 64, '2' * 64)
        secret = self.policy.read(self.policy.state / 'journal.key', limit=32)
        return frame, binding, lambda: config.restore_framework_fences(self.fence['id'], self.copy.destination, secret)

    def verify_framework_interrupt(self, boundary):
        frame, binding, restore = self.framework_fixture()
        module = postinst_tests.configure
        rename = module.rename_package_entry
        def interrupt(src, dst, flags):
            rename(src, dst, flags)
            if boundary(src, dst, flags):
                raise InterruptedError('after framework rename')
        with patch.object(module, 'rename_package_entry', side_effect=interrupt):
            with self.assertRaises(InterruptedError):
                restore()
        restore()
        restore()
        self.assertEqual(binding, fixtures.lifecycle.framework_fence_binding(self.policy, frame))
        self.assertEqual(b'osgi.framework=new.jar\n' + self.settings, (frame / 'config.ini').read_bytes())
        self.assertTrue((frame / 'new').is_file())
        self.assertFalse((frame / 'obsolete').exists())

    @unittest.skipUnless(sys.platform == 'linux', 'Linux directory handoff')
    def test_upgrade_from_packaged_framework_dist_preserves_site_settings(self):
        frame, _, restore = self.framework_fixture(released=True)
        restore()
        restore()
        self.assertEqual(CURRENT + self.settings, (frame / 'config.ini').read_bytes())
        self.assertEqual(CURRENT, (frame / 'config.ini.dist').read_bytes())

    def test_framework_jar_is_upgraded_alongside_site_settings(self):
        merge = postinst_tests.configure.merge_framework_config
        previous_jar = rb'osgi.framework=file\:plugins/org.eclipse.osgi-3.24.100.jar'
        self.assertIn(previous_jar, LEGACY.splitlines())
        self.assertNotIn(previous_jar, CURRENT.splitlines())
        # Both installs lacking a .dist and installs with the previous
        # factory .dist must follow the framework actually in the new deb.
        self.assertEqual(CURRENT + self.settings, merge(LEGACY + self.settings, LEGACY, CURRENT))
        custom = LEGACY.replace(previous_jar, b'osgi.framework=file:site.jar') + self.settings
        self.assertIn(b'osgi.framework=file:site.jar', merge(custom, LEGACY, CURRENT).splitlines())

    def test_only_unchanged_factory_lines_are_rebased(self):
        merge = postinst_tests.configure.merge_framework_config
        old = b'a=1\nb=2\nc=3\n'
        new = b'a=4\nb=5\nd=6\n'
        custom = b'# site\\\r\na=1\r\nb=9\nc=3\nvalue=\\\na=1\nd=8\n'
        self.assertEqual(b'd=6\n# site\\\r\na=4\r\nb=9\nvalue=\\\na=1\nd=8\n', merge(custom, old, new))
        self.assertEqual(custom, merge(custom, old, old))
        self.assertEqual(new, merge(old, old, new))

    def test_refuse_linked_settings_before_moving_the_original_home(self):
        frame = self.fixture.physical / 'framework'
        frame.mkdir(exist_ok=True)
        settings = frame / 'config.ini'
        self.copy.payload_files['framework/config.ini'] = (3, hashlib.sha256(b'x=1').hexdigest())
        settings.symlink_to(self.original)
        with self.assertRaises((OSError, fixtures.lifecycle.Refused)):
            self.copy.prepare()
        settings.unlink()
        os.link(self.original, settings)
        with self.assertRaises(fixtures.lifecycle.Refused):
            self.copy.prepare()
        self.assertFalse(self.copy.destination.exists())

    @unittest.skipUnless(sys.platform == 'linux', 'Linux directory handoff')
    def test_legacy_config_without_agent_fences_survives_interrupted_retry(self):
        frame, _, restore = self.framework_fixture(fenced=False, legacy=True)
        with patch.object(postinst_tests.configure.os, 'fsync', side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                restore()
        restore()
        restore()
        self.assertEqual(CURRENT + self.settings,
                         (frame / 'config.ini').read_bytes())
        self.assertEqual(0o640, (frame / 'config.ini').stat().st_mode & 0o777)

    @unittest.skipUnless(sys.platform == 'linux', 'Linux directory handoff')
    def test_refuse_modified_old_config_before_exchange(self):
        frame, _, restore = self.framework_fixture()
        old = self.copy.destination / '.old-home/framework/config.ini'
        old.write_bytes(b'a=1\n')
        with self.assertRaisesRegex(fixtures.lifecycle.Refused, 'Original framework settings changed'):
            restore()
        self.assertEqual(b'osgi.framework=new.jar\n', (frame / 'config.ini').read_bytes())

    @unittest.skipUnless(sys.platform == 'linux', 'Linux directory exchange')
    def test_framework_resume_while_parking_old_entries(self):
        self.verify_framework_interrupt(lambda src, dst, flags: dst.parent.name == '.framework-prior')

    @unittest.skipUnless(sys.platform == 'linux', 'Linux directory exchange')
    def test_framework_resume_while_installing_successor_entries(self):
        self.verify_framework_interrupt(lambda src, dst, flags: dst.parent.parent.name == '.old-home')

    @unittest.skipUnless(sys.platform == 'linux', 'Linux directory exchange')
    def test_framework_resume_after_directory_exchange(self):
        self.verify_framework_interrupt(lambda src, dst, flags: flags == 2)

    @unittest.skipUnless(sys.platform == 'linux', 'Linux directory exchange')
    def test_framework_rejects_same_bytes_on_replacement_inode(self):
        frame, _, restore = self.framework_fixture()
        marker = self.copy.destination / '.old-home/framework/network-owner-agent'
        marker.rename(marker.with_suffix('.original'))
        self.fixture.write(marker, b'owner')
        with self.assertRaisesRegex(fixtures.lifecycle.Refused, 'Original framework fences changed'):
            restore()
        self.assertFalse((frame / 'network-owner-agent').exists())
        self.assertFalse((self.copy.destination / '.framework-handoff.json').exists())

    @unittest.skipUnless(sys.platform == 'linux', 'Linux directory exchange')
    def test_completed_job_keeps_original_directory_after_interrupted_exchange(self):
        home = self.fixture.physical
        packages = home / 'packages'
        done = packages / ('.dpa.properties.install-' + 'a' * 64 + '.done')
        self.fixture.write(done, b'completed job')
        self.fixture.write(packages / 'dpa.properties', b'original registry')
        original = packages.stat().st_ino
        receipt_inode = done.stat().st_ino
        stage = self.copy.prepare()
        shutil.copytree(packages, stage / 'packages')
        for name in ('kura_encryption_key', 'provisioned.json'):
            value = self.policy.path('/etc/kura/credentials') / name
            self.fixture.write(stage / 'encryption' / name, value.read_bytes())
        with patch.object(upgrade.os, 'sync'):
            self.copy.publish(stage)
        with patch.object(self.policy, 'command', return_value='ActiveState=inactive\nMainPID=0\nControlPID=0\n'):
            self.copy.arrange_source(restore=False)
        self.fixture.write(packages / 'dpa.properties', b'factory registry')
        self.fixture.write(packages / 'new.dp', b'factory package')
        fresh = packages.stat().st_ino
        parked = self.copy.destination / '.old-home/packages'
        logical = self.copy.base / 'kura'
        if not logical.is_symlink():
            logical.symlink_to(home.name)
        module = postinst_tests.configure
        config = module.Configure(fixtures.lifecycle, self.policy, home, '6.0.0-2', '1' * 64, '2' * 64)
        secret = self.policy.read(self.policy.state / 'journal.key', limit=32)
        factory = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in packages.iterdir()}
        rename = module.rename_package_entry

        def interrupt(source, destination, flags):
            rename(source, destination, flags)
            if flags == 2:
                raise InterruptedError('after exchange')

        with patch.object(module, 'CORE_CONFIGURE_FACTORY_PACKAGES', factory, create=True):
            with patch.object(module, 'rename_package_entry', side_effect=interrupt):
                with self.assertRaises(InterruptedError):
                    config.restore_package_history(self.fence['id'], 'upgrade', secret)
            self.assertEqual(original, packages.stat().st_ino)
            self.assertEqual(fresh, parked.stat().st_ino)
            parked.rename(parked.with_name('independent'))
            parked.mkdir()
            with self.assertRaisesRegex(fixtures.lifecycle.Refused, 'directories changed'):
                config.restore_package_history(self.fence['id'], 'upgrade', secret)
            parked.rmdir()
            parked.with_name('independent').rename(parked)
            self.assertEqual('PRESERVED', config.restore_package_history(self.fence['id'], 'upgrade', secret))
        self.assertEqual(original, packages.stat().st_ino)
        self.assertEqual(receipt_inode, done.stat().st_ino)
        self.assertEqual(b'original registry', (packages / 'dpa.properties').read_bytes())
        self.assertEqual(b'factory package', (packages / 'new.dp').read_bytes())

    @unittest.skipUnless(sys.platform == 'linux', 'Linux directory exchange')
    def test_runtime_data_handoff_keeps_enrollment_inodes_when_exchange_is_interrupted(self):
        home = self.fixture.physical
        data = home / 'data'
        receipt = data / 'management-enrollment' / 'identity-receipt'
        self.fixture.write(receipt, b'original identity receipt')
        old_data = data.stat()
        old_receipt = receipt.stat()
        stage = self.copy.prepare()
        shutil.copytree(data, stage / 'data')
        for name in ('kura_encryption_key', 'provisioned.json'):
            value = self.policy.path('/etc/kura/credentials') / name
            self.fixture.write(stage / 'encryption' / name, value.read_bytes())
        with patch.object(upgrade.os, 'sync'):
            self.copy.publish(stage)
        with patch.object(self.policy, 'command', return_value='ActiveState=inactive\nMainPID=0\nControlPID=0\n'):
            self.copy.arrange_source(restore=False)
        home.mkdir()
        data.mkdir()
        logical = self.copy.base / 'kura'
        if not logical.is_symlink():
            logical.symlink_to(home.name)
        module = postinst_tests.configure
        config = module.Configure(fixtures.lifecycle, self.policy, home, '6.0.0-2', '1' * 64, '2' * 64)
        directory = config.state / self.fence['id']
        directory.mkdir(parents=True, mode=0o700)
        secret = self.policy.read(self.policy.state / 'journal.key', limit=32)
        factory_file = data / 'unknown'
        factory_file.write_text('preserve unreviewed incoming data')
        with self.assertRaisesRegex(fixtures.lifecycle.Refused, 'must be empty'):
            config.restore_runtime_data(self.fence['id'], 'upgrade', secret)
        factory_file.unlink()
        rename = module.rename_package_entry

        def interrupt(source, destination, flags):
            rename(source, destination, flags)
            raise InterruptedError('after data exchange')

        with patch.object(module, 'rename_package_entry', side_effect=interrupt):
            with self.assertRaisesRegex(InterruptedError, 'after data exchange'):
                config.restore_runtime_data(self.fence['id'], 'upgrade', secret)
        self.assertFalse((directory / 'runtime-data-handoff.json').exists())
        self.assertEqual('PRESERVED', config.restore_runtime_data(self.fence['id'], 'upgrade', secret))
        self.assertEqual(old_data.st_ino, data.stat().st_ino)
        current = receipt.stat()
        self.assertEqual((old_receipt.st_ino, old_receipt.st_ctime_ns), (current.st_ino, current.st_ctime_ns))
        recovery = fixtures.lifecycle.decode((directory / 'runtime-data-handoff.json').read_bytes())['recovery']
        self.assertEqual(old_data.st_ctime_ns, recovery['originalDirectory']['ctimeNs'])
        self.assertEqual(data.stat().st_ctime_ns, recovery['installedCtimeNs'])

    @unittest.skipUnless(sys.platform == 'linux', 'Linux upgrade publication')
    def test_registered_writer_blocks_capture_and_detach_and_stale_order_is_never_published(self):
        framework = self.fixture.physical / 'framework'
        registry = framework / 'sibling-install-order'
        self.fixture.write(registry, b'deployment\nwires\n')
        lock = framework / 'sibling-install-order.lock'
        self.fixture.write(lock, b'')
        with lock.open('rb') as holder:
            fcntl.flock(holder, fcntl.LOCK_EX)
            with self.assertRaisesRegex(fixtures.lifecycle.Refused, 'registry is in use'):
                self.copy.prepare()
            self.assertFalse(list(self.copy.base.glob('.kura-preserve.tmp.*')))
            fcntl.flock(holder, fcntl.LOCK_UN)
            stage = self.copy.prepare()
            (stage / 'framework').mkdir()
            saved = stage / 'framework' / registry.name
            shutil.copy2(registry, saved)
            for name in ('kura_encryption_key', 'provisioned.json'):
                item = self.policy.path('/etc/kura/credentials') / name
                self.fixture.write(stage / 'encryption' / name, item.read_bytes())
            registry.write_bytes(b'wires\ndeployment\n')
            with self.assertRaisesRegex(fixtures.lifecycle.Refused, 'differs from the staged'):
                self.copy.publish(stage)
            self.assertFalse(self.copy.destination.exists())
            shutil.copy2(registry, saved)
            with patch.object(upgrade.os, 'sync'):
                self.copy.publish(stage)
            with patch.object(self.policy, 'command', return_value='ActiveState=inactive\nMainPID=0\nControlPID=0\n'):
                fcntl.flock(holder, fcntl.LOCK_EX)
                with self.assertRaisesRegex(fixtures.lifecycle.Refused, 'registry is in use'):
                    self.copy.arrange_source(restore=False)
                fcntl.flock(holder, fcntl.LOCK_UN)
                registry.write_bytes(b'wires\n')
                with self.assertRaisesRegex(fixtures.lifecycle.Refused, 'differs from the staged'):
                    self.copy.arrange_source(restore=False)
            self.assertTrue(self.original.exists())
            self.assertFalse((self.copy.destination / '.old-home').exists())
            self.assertFalse((self.copy.destination / '.payload-issued.json').exists())
            self.assertEqual(self.fence, self.policy.fence())

    def test_retries_only_the_authenticated_unpublished_copy_from_the_intact_source(self):
        partial = self.copy.prepare()
        self.fixture.write(partial / 'user/snapshots/snapshot_1.xml', b'original')
        self.assertFalse(self.copy.destination.exists())
        self.assertEqual(b'original retained data', self.original.read_bytes())
        self.assertEqual(self.fence, self.policy.fence())
        with self.assertRaisesRegex(fixtures.lifecycle.Refused, 'another source, package or Root'):
            self.controller('6.0.0-3').prepare()
        self.assertTrue(partial.exists())
        again = self.controller().prepare()
        self.assertNotEqual(partial, again)
        self.assertFalse(partial.exists())
        self.assertFalse(self.copy.destination.exists())
        self.assertEqual(b'original retained data', self.original.read_bytes())
        self.assertEqual(self.fence, self.policy.fence())

    def test_existing_historical_copy_blocks_even_with_an_original_fence(self):
        self.fixture.write(self.copy.destination / 'data', b'historical')
        with self.assertRaisesRegex(fixtures.lifecycle.Refused, 'Existing recovery copy'):
            self.copy.prepare()
        with self.assertRaises(FileNotFoundError):
            self.copy.arrange_source(restore=True)
        self.assertEqual(b'historical', (self.copy.destination / 'data').read_bytes())

    @unittest.skipUnless(sys.platform == 'linux', 'Linux package uses atomic no-replace rename')
    def test_published_copy_reattaches_the_exact_old_tree_only_on_the_original_boot(self):
        staged = self.copy.prepare()
        for name in ('kura_encryption_key', 'provisioned.json'):
            credential = self.policy.path('/etc/kura/credentials') / name
            self.fixture.write(staged / 'encryption' / name, credential.read_bytes())
        with patch.object(upgrade.os, 'sync'):
            self.copy.publish(staged)
        old = self.original.lstat()
        with patch.object(self.policy, 'command', return_value='ActiveState=inactive\nMainPID=0\nControlPID=0\n'):
            self.copy.arrange_source(restore=False)
            parked = self.copy.destination / '.old-home'
            self.assertFalse(self.original.exists())
            self.assertEqual(old.st_ino, (parked / self.original.relative_to(self.fixture.physical)).stat().st_ino)
            with self.assertRaisesRegex(fixtures.lifecycle.Refused, 'source, package, boot or Root'):
                self.controller('6.0.0-3').arrange_source(restore=True)
            original_boot = self.boot.read_bytes()
            self.fixture.write(self.boot, b'4aa07f18-4fd4-46a0-9233-a680c8cbc65f\n')
            with self.assertRaisesRegex(fixtures.lifecycle.Refused, 'source, package, boot or Root'):
                self.copy.arrange_source(restore=True)
            self.fixture.write(self.boot, original_boot)
            self.fixture.physical.mkdir(mode=0o750)
            with patch.object(upgrade.UpgradeCopy, 'dpkg_payload_state'), self.assertRaisesRegex(
                    fixtures.lifecycle.Refused, 'Interrupted dpkg payload has no incoming file evidence'):
                self.copy.arrange_source(restore=True)
            self.fixture.physical.rmdir()
            self.copy.arrange_source(restore=True)
        self.assertEqual(old.st_ino, self.original.stat().st_ino)
        self.assertEqual(b'original retained data', self.original.read_bytes())
        self.assertFalse(parked.exists())
        self.assertTrue((self.copy.destination / '.capture.json').exists())
        self.assertEqual(self.fence, self.policy.fence())

    @unittest.skipUnless(sys.platform == 'linux', 'Linux package uses atomic no-replace rename')
    def test_partial_payload_is_held_across_old_source_checks_and_returned_without_replacement(self):
        stage = self.copy.prepare()
        for name in ('kura_encryption_key', 'provisioned.json'):
            credential = self.policy.path('/etc/kura/credentials') / name
            self.fixture.write(stage / 'encryption' / name, credential.read_bytes())
        with patch.object(upgrade.os, 'sync'):
            self.copy.publish(stage)
        old_inode = self.original.stat().st_ino
        with (patch.object(self.policy, 'command', return_value='ActiveState=inactive\nMainPID=0\nControlPID=0\n'),
              patch.object(upgrade.UpgradeCopy, 'dpkg_payload_state')):
            self.copy.arrange_source(restore=False)
            incoming = self.fixture.physical / 'install/payload.dpkg-new'
            self.fixture.write(incoming, b'incoming pack')
            self.fixture.write(incoming.with_name('payload'), b'incoming package body')
            intruder = incoming.with_name('site-file')
            self.fixture.write(intruder, b'preserve')
            with self.assertRaisesRegex(fixtures.lifecycle.Refused, 'Unexpected file'):
                self.copy.arrange_source(restore=True)
            self.assertEqual(b'preserve', intruder.read_bytes())
            self.assertTrue(incoming.exists())
            intruder.unlink()
            partial_inode = incoming.stat().st_ino
            backup = incoming.with_name('payload.dpkg-tmp')
            self.fixture.write(backup, b'incoming package body')
            with self.assertRaisesRegex(fixtures.lifecycle.Refused, 'Unexpected file'):
                self.copy.arrange_source(restore=True)
            backup.unlink()
            self.copy.arrange_source(restore=True)
            self.copy.arrange_source(restore=True)
            self.assertEqual(old_inode, self.original.stat().st_ino)
            self.assertFalse(incoming.exists())
            held = self.copy.destination / '.partial-payload/install/payload.dpkg-new'
            self.assertEqual(partial_inode, held.stat().st_ino)
            self.copy.arrange_source(restore=False)
            self.assertEqual(partial_inode, incoming.stat().st_ino)
            self.assertEqual(b'incoming pack', incoming.read_bytes())
            self.assertFalse(held.exists())
            self.assertFalse(self.original.exists())
            self.assertEqual(self.fence, self.policy.fence())

    @unittest.skipUnless(sys.platform == 'linux', 'Linux package uses atomic no-replace rename')
    def test_reinstreq_of_incoming_version_requires_original_control_and_keeps_the_capture(self):
        stage = self.copy.prepare()
        for name in ('kura_encryption_key', 'provisioned.json'):
            credential = self.policy.path('/etc/kura/credentials') / name
            self.fixture.write(stage / 'encryption' / name, credential.read_bytes())
        with patch.object(upgrade.os, 'sync'):
            self.copy.publish(stage)
        old_ino = self.original.lstat().st_ino
        original_record = (self.copy.destination / '.capture.json').read_bytes()
        with patch.object(self.policy, 'command', return_value='ActiveState=inactive\nMainPID=0\nControlPID=0\n'):
            self.copy.arrange_source(restore=False)
            incoming = self.fixture.physical / 'install/payload'
            self.fixture.write(incoming, b'incoming package body')
            incoming_inode = incoming.lstat().st_ino
            info = self.policy.path('/var/lib/dpkg/info')
            self.fixture.write(info / 'kura-core.preinst', self.control.read_bytes(), 0o750)
            for hook, raw in self.release_hooks.items():
                self.fixture.write(info / ('kura-core.' + hook), raw, 0o750)

            resumed = self.controller(predecessor='6.0.0-2')
            with (patch.object(upgrade.subprocess, 'check_output', return_value='6.0.0-2 half-installed ok'),
                  self.assertRaisesRegex(fixtures.lifecycle.Refused, 'does not require reinstalling')):
                resumed.arrange_source(restore=True)
            postinst = info / 'kura-core.postinst'
            self.fixture.write(postinst, b'replaced postinst', 0o750)
            with patch.object(upgrade.subprocess, 'check_output', return_value='6.0.0-2 half-installed reinstreq'):
                with self.assertRaisesRegex(fixtures.lifecycle.Refused, 'do not match'):
                    resumed.arrange_source(restore=True)
                self.assertEqual(incoming_inode, incoming.lstat().st_ino)
                self.fixture.write(postinst, self.release_hooks['postinst'], 0o750)
                # An earlier retry already returned this same payload to dpkg.
                resumed.arrange_source(restore=True)
                resumed.arrange_source(restore=False)
                backup = incoming.with_suffix('.dpkg-tmp')
                self.fixture.write(backup, b'tampered package body')
                with self.assertRaisesRegex(fixtures.lifecycle.Refused, 'differs from the incoming payload'):
                    resumed.arrange_source(restore=True)
                self.assertEqual(b'tampered package body', backup.read_bytes())
                self.fixture.write(backup, incoming.read_bytes())
                backup_inode = backup.lstat().st_ino
                resumed.arrange_source(restore=True)
                self.assertEqual(old_ino, self.original.lstat().st_ino)
                self.controller(predecessor='6.0.0-2').arrange_source(restore=False)
                self.assertEqual(backup_inode, backup.lstat().st_ino)
                backup.unlink()
                os.link(incoming, backup)
                third = self.copy.destination / 'outside-payload'
                os.link(incoming, third)
                with self.assertRaisesRegex(fixtures.lifecycle.Refused, 'Unsafe entry'):
                    resumed.arrange_source(restore=True)
                self.assertEqual(3, incoming.lstat().st_nlink)
                third.unlink()
                backup.rename(third)
                self.fixture.write(backup, incoming.read_bytes())
                with self.assertRaisesRegex(fixtures.lifecycle.Refused, 'Unexpected dpkg rollback hardlink'):
                    resumed.arrange_source(restore=True)
                backup.unlink()
                third.rename(backup)
                resumed.arrange_source(restore=True)
                resumed.arrange_source(restore=False)
                self.assertEqual(incoming_inode, backup.lstat().st_ino)
                self.assertEqual(2, backup.lstat().st_nlink)
            self.assertEqual(incoming_inode, incoming.lstat().st_ino)
            self.assertEqual(original_record, (self.copy.destination / '.capture.json').read_bytes())
            self.assertEqual(self.fence, self.policy.fence())

    @unittest.skipUnless(sys.platform == 'linux', 'Linux package uses atomic no-replace rename')
    def test_sync_failure_leaves_the_original_unpublished_copy_and_never_replaces_a_destination(self):
        stage = self.copy.prepare()
        payload = stage / 'user/snapshots/snapshot_1.xml'
        self.fixture.write(payload, self.original.read_bytes())
        before = stage.stat().st_ino
        with patch.object(upgrade.os, 'sync', side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.copy.publish(stage)
        self.assertFalse(self.copy.destination.exists())
        self.assertEqual(b'original retained data', payload.read_bytes())
        with patch.object(upgrade.os, 'sync'):
            self.copy.publish(stage)
        self.assertEqual(before, self.copy.destination.stat().st_ino)
        self.assertEqual(b'original retained data', (self.copy.destination / payload.relative_to(stage)).read_bytes())
        self.assertEqual(b'original retained data', self.original.read_bytes())
        with self.assertRaisesRegex(fixtures.lifecycle.Refused, 'Existing recovery copy'):
            self.copy.prepare()
