#!/usr/bin/env python3
# SPDX-License-Identifier: EPL-2.0

from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'main/resources/unfiltered/pkg/bin'))
import kura_recovery_input as stage
import kura_recovery_launch as launch
import kura_recovery_main_command as commands
import kura_native_recovery_input as native
import kura_native_recovery_main as native_main
from kura_key_service import Failure, Lifecycle, Manager


@unittest.skipUnless(sys.platform == 'linux', 'Linux atomic publication required')
class RecoveryInputTest(unittest.TestCase):
    identity = 'rec-11111111-1111-4111-8111-111111111111'
    binding = 'a' * 64
    contents = b'fixture snapshot for a separately tested validator'
    sha = hashlib.sha256(contents).hexdigest()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.manager = Manager(self.root, os.geteuid())
        self.lifecycle = Lifecycle(self.root, os.geteuid())
        for lock in ('/var/lib/kura-key-service/admission.lock', '/etc/kura/credentials/.provision.lock'):
            path = self.lifecycle.path(lock)
            self.lifecycle.directory(path.parent, private=True, create=True)
            self.lifecycle.create(path, b'')
        self.manager.maintenance = Mock()
        self.manager.settled = Mock()
        self.validator = Mock()
        self.validator.binding.return_value = ({}, self.binding)
        self.manager.validation_component = Mock(return_value=self.validator)
        self.stage = stage.RecoveryInput(self.manager, self.lifecycle)
        self.input = self.root / 'input'
        self.lifecycle.create(self.input, self.contents)

    def submit(self, *, expected=None):
        with self.input.open('rb') as content:
            return self.stage.stage(self.identity, content.fileno(), expected or self.sha,
                                    'aes-gcm', 'authenticated', self.binding)

    def test_stage_is_immutable_and_original_checks_stored_artifact(self):
        self.assertEqual('RECOVERY_INPUT_ABSENT', self.stage.original(self.identity)['state'])
        result = self.submit()
        self.assertEqual('RECOVERY_INPUT_STAGED', result['state'])
        self.assertEqual(result, self.stage.original(self.identity))
        self.assertEqual(self.sha, result['snapshotSha256'])
        artifact = self.stage.spool / self.identity / stage.ARTIFACT
        self.assertEqual(self.contents, artifact.read_bytes())
        self.assertEqual(0o600, artifact.stat().st_mode & 0o777)
        with self.assertRaisesRegex(Failure, 'RECOVERY_INPUT_EXISTS'):
            self.submit()
        self.validator.validate.assert_called_once()
        artifact.write_bytes(b'bad data')
        with self.assertRaisesRegex(Failure, 'UNSAFE_FILESYSTEM'):
            self.stage.original(self.identity)

    def test_receipt_ready_interruption_resumes_only_on_same_binding_without_revalidation(self):
        with patch.object(stage, 'rename_no_replace', side_effect=OSError):
            with self.assertRaisesRegex(Failure, 'UNKNOWN'):
                self.submit()
        ready = self.stage.original(self.identity)
        self.assertEqual('RECOVERY_INPUT_READY', ready['state'])
        self.assertEqual(self.sha, ready['snapshotSha256'])
        source = self.stage.spool / ('.pending-' + self.identity) / stage.ARTIFACT
        inode = source.stat().st_ino
        self.input.unlink()
        with self.assertRaisesRegex(Failure, 'RECOVERY_INPUT_EXISTS'):
            with source.open('rb') as content:
                self.stage.stage(self.identity, content.fileno(), self.sha, 'aes-gcm', 'authenticated', self.binding)
        self.validator.binding.return_value = ({}, 'b' * 64)
        with self.assertRaisesRegex(Failure, 'COHORT_CHANGED'):
            self.stage.continue_ready(self.identity)
        self.validator.binding.return_value = ({}, self.binding)
        result = self.stage.continue_ready(self.identity)
        self.assertEqual(result, self.stage.original(self.identity))
        self.assertEqual(inode, (self.stage.spool / self.identity / stage.ARTIFACT).stat().st_ino)
        self.validator.validate.assert_called_once()

    def test_wrong_digest_and_maintenance_never_publish(self):
        with self.assertRaisesRegex(Failure, 'RECOVERY_INPUT_CHANGED'):
            self.submit(expected='e' * 64)
        self.assertEqual('RECOVERY_INPUT_ABSENT', self.stage.original(self.identity)['state'])
        self.manager.maintenance.side_effect = Failure('MAINTENANCE')
        with self.assertRaisesRegex(Failure, 'MAINTENANCE'):
            self.submit()
        self.assertEqual('RECOVERY_INPUT_ABSENT', self.stage.original(self.identity)['state'])
        self.validator.validate.assert_not_called()

    def test_writable_input_and_incomplete_reservation_cannot_publish(self):
        with self.input.open('r+b') as content:
            with self.assertRaisesRegex(Failure, 'UNSAFE_RECOVERY_INPUT'):
                self.stage.stage(self.identity, content.fileno(), self.sha, 'plain', 'legacy', self.binding)
        pending = self.stage.spool / ('.pending-' + self.identity)
        pending.mkdir(mode=0o700)
        self.assertEqual('RECOVERY_INPUT_PENDING', self.stage.original(self.identity)['state'])
        with self.assertRaisesRegex(Failure, 'UNSAFE_FILESYSTEM'):
            self.stage.continue_ready(self.identity)
        self.assertTrue(pending.is_dir())
        self.validator.validate.assert_not_called()

    def delegation(self):
        options = dict(restoreId=self.identity, snapshotSha256=self.sha, size=len(self.contents),
                       mode='aes-gcm', passwordPolicy='authenticated', bindingSha256=self.binding)
        peer = dict(schema=1, purpose='test-peer', invocationId='a' * 32, bootId='test-boot',
                    rootDevice=1, rootInode=1, identitySha256='b' * 64)
        result = native.grant(self.stage, options, lambda: peer)
        self.assertEqual('RECOVERY_INPUT_GRANTED', result['state'])
        return dict(schema=1, action='recovery-input-stage', **options), peer

    def test_delegation_must_match_every_field_and_the_granted_invocation(self):
        request, peer = self.delegation()
        original = dict(schema=1, action='recovery-input-original', restoreId=self.identity)
        with self.input.open('rb') as artifact:
            for changed, authenticate in ((request | {'size': request['size'] + 1}, lambda: peer),
                                          (request, lambda: peer | {'invocationId': 'c' * 32})):
                with self.assertRaisesRegex(Failure, 'FORBIDDEN'):
                    native.handle(self.stage, changed, artifact.fileno(), self.manager.owner, authenticate)
            self.assertEqual('RECOVERY_INPUT_GRANTED',
                native.handle(self.stage, original, None, self.manager.owner, lambda: peer)['state'])
            with self.assertRaisesRegex(Failure, 'RECOVERY_INPUT_EXISTS'):
                self.submit()
            receipt = native.handle(self.stage, request, artifact.fileno(), self.manager.owner, lambda: peer)
        self.assertEqual('RECOVERY_INPUT_STAGED', receipt['state'])
        self.assertEqual(receipt, native.handle(self.stage, original, None, self.manager.owner,
                                                lambda: peer | {'invocationId': 'c' * 32}))
        with self.assertRaisesRegex(Failure, 'FORBIDDEN'):
            native.handle(self.stage, original, None, self.manager.owner, lambda: peer | {'rootInode': 2})
        self.validator.validate.assert_called_once()

    def test_failed_submission_leaves_attempt_and_never_admits_a_second_descriptor(self):
        request, peer = self.delegation()
        self.validator.validate.side_effect = Failure('VALIDATION_REJECTED')
        with self.input.open('rb') as artifact:
            with self.assertRaisesRegex(Failure, 'VALIDATION_REJECTED'):
                native.handle(self.stage, request, artifact.fileno(), self.manager.owner, lambda: peer)
            self.assertEqual('RECOVERY_INPUT_ATTEMPTED', self.stage.original(self.identity)['state'])
            with self.assertRaisesRegex(Failure, 'RECOVERY_INPUT_EXISTS'):
                native.handle(self.stage, request, artifact.fileno(), self.manager.owner, lambda: peer)
        self.validator.validate.assert_called_once()

    def test_an_ungranted_request_before_the_spool_exists_is_forbidden(self):
        peer = lambda: dict(schema=1, purpose='test-peer', invocationId='a' * 32, bootId='test-boot',
                            rootDevice=1, rootInode=1, identitySha256='b' * 64)
        original = dict(schema=1, action='recovery-input-original', restoreId=self.identity)
        request = dict(schema=1, action='recovery-input-stage', restoreId=self.identity, snapshotSha256=self.sha,
                       size=len(self.contents), mode='aes-gcm', passwordPolicy='authenticated',
                       bindingSha256=self.binding)
        self.assertFalse(os.path.lexists(self.stage.spool))
        with self.input.open('rb') as artifact:
            with self.assertRaisesRegex(Failure, 'FORBIDDEN'):
                native.handle(self.stage, original, None, self.manager.owner, peer)
            with self.assertRaisesRegex(Failure, 'FORBIDDEN'):
                native.handle(self.stage, request, artifact.fileno(), self.manager.owner, peer)
        self.assertFalse(os.path.lexists(self.stage.spool))
        self.validator.validate.assert_not_called()


class RecoveryInputUnitTest(unittest.TestCase):
    """The packaged services must be able to start on a fresh installation and own a writable state directory."""
    install = Path(__file__).resolve().parents[1] / 'main/resources/unfiltered/pkg/install'

    def test_recovery_input_service_owns_its_state_directory_and_is_not_gated_on_it(self):
        unit = (self.install / 'kura-recovery-input.service').read_text()
        self.assertNotIn('ConditionPathIsDirectory=', unit)
        self.assertIn('StateDirectory=kura-recovery-input\n', unit)
        self.assertIn('StateDirectoryMode=0700\n', unit)
        self.assertNotIn('ReadWritePaths=/var/lib/kura-recovery-input', unit)      # the state directory is read-write already
        self.assertIn('ExecStart=/usr/bin/python3 -I -B /opt/eclipse/kura/bin/kura_native_recovery_input.py\n', unit)
        self.assertIn('ConditionPathExists=!/var/lib/kura-key-service/maintenance.json\n', unit)
        self.assertIn('Requires=kura-recovery-input.socket\n', unit)

    def test_recovery_main_starts_before_its_selection_directory_exists(self):
        # /var/lib/kura-recovery-launch is the flag of a controlled recovery selection: kura.service's pre-start reads
        # it (kura_key_store.py) and refuses a normal start once the directory exists without a valid selection, so it
        # is never created eagerly (R395) - and never by this unit. The service is not conditioned on it either: on a
        # fresh installation it must start, answer FORBIDDEN and exit, otherwise the first request left the socket
        # unit failed with trigger-limit-hit (R396). Each request there starts an instance: no start limit.
        unit = (self.install / 'kura-recovery-main.service').read_text()
        self.assertNotIn('ConditionPathIsDirectory=', unit)
        self.assertIn('ConditionPathExists=!/var/lib/kura-key-service/maintenance.json\n', unit)
        self.assertIn('StartLimitIntervalSec=0\n', unit)
        # the path is tolerated when missing: without the '-' the instance dies with 226/NAMESPACE before it answers
        self.assertIn('ReadWritePaths=-/var/lib/kura-recovery-launch\n', unit)
        self.assertNotIn('StateDirectory=', unit)
        self.assertNotIn('Restart=', unit)
        self.assertIn('ExecStart=/usr/bin/python3 -I -B /opt/eclipse/kura/bin/kura_native_recovery_main.py\n', unit)
        self.assertNotIn('ConditionPathIsDirectory=', (self.install / 'kura-recovery-main.socket').read_text())

    def test_the_program_the_service_runs_creates_the_spool(self):
        source = (self.install.parent / 'bin/kura_native_recovery_input.py').read_text()
        self.assertIn('recovery.ensure_spool()', source)


@unittest.skipUnless(sys.platform == 'linux', 'Linux socket credentials required')
class RecoveryMainBeforeLaunchTest(unittest.TestCase):
    """Before an administrator's delegate-main command creates the launch directory every request is un-granted."""
    identity = 'rec-11111111-1111-4111-8111-111111111111'
    peer = dict(schema=1, purpose='test-peer', invocationId='a' * 32, bootId='test-boot',
                rootDevice=1, rootInode=1, identitySha256='b' * 64)
    core = SimpleNamespace(pw_uid=1001, pw_gid=1001)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.policy = Lifecycle(self.root, os.geteuid())
        self.recovery = SimpleNamespace(manager=Mock(), lifecycle=self.policy)
        self.launch = self.policy.path(launch.ROOT)

    def test_every_request_before_the_launch_directory_exists_is_forbidden_and_creates_nothing(self):
        sha = 'c' * 64
        requests = [dict(schema=1, action=action, restoreId=self.identity) for action in (
            'main-original', 'main-application-original', 'main-guarded-original',
            'main-guarded-application-original', 'main-release-original')]
        requests += [dict(schema=1, action='main-' + action, restoreId=self.identity, expectedSha256=sha)
                     for action in ('start', 'stop')]
        requests.append(dict(schema=1, action='main-guarded-start', restoreId=self.identity,
                             expectedSha256=sha, snapshotId='0'))
        requests.append(dict(schema=1, action='main-release-issue', restoreId=self.identity, expectedSha256=sha,
                             healthReceiptSha256=sha, nonce=sha,
                             checks={'componentPids': ['1'], 'checkIds': ['check'], 'additionalSelfPids': []}))
        self.assertEqual(9, len(requests))
        self.assertFalse(os.path.lexists(self.launch))
        with patch.object(commands.pwd, 'getpwnam', return_value=self.core):
            for request in requests:
                with self.subTest(action=request['action']):
                    with self.assertRaisesRegex(Failure, 'FORBIDDEN'):
                        native_main.handle(self.recovery, request, None, lambda: self.peer)
        self.assertFalse(os.path.lexists(self.launch))
        self.recovery.manager.lock.assert_not_called()

    def test_the_instance_before_the_directory_answers_what_is_queued_and_returns(self):
        os.mkdir(self.root / 'run', 0o700)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        listener.bind(str(self.root / 'run' / 'main.sock'))
        listener.listen(8)
        listener.setblocking(False)
        patched = (patch.object(native_main, 'socket_peer',
                                side_effect=lambda connection: nullcontext((1, os.geteuid(), os.getgid(), -1))),
                   patch.object(native_main, 'live_agent', return_value=self.peer),
                   patch.object(commands.pwd, 'getpwnam', return_value=self.core))
        # nothing queued: the instance returns at once
        with patched[0], patched[1], patched[2]:
            native_main.serve_queued(listener, self.recovery)
        clients = []
        self.addCleanup(lambda: [client.close() for client in clients])
        sha = 'c' * 64
        for request in (dict(schema=1, action='main-original', restoreId=self.identity),
                        dict(schema=1, action='main-guarded-start', restoreId=self.identity,
                             expectedSha256=sha, snapshotId='0'),
                        dict(schema=1, action='main-release-issue', restoreId=self.identity, expectedSha256=sha,
                             healthReceiptSha256=sha, nonce=sha,
                             checks={'componentPids': ['1'], 'checkIds': ['check'], 'additionalSelfPids': []})):
            client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            clients.append(client)
            client.connect(listener.getsockname())
            payload = json.dumps(request).encode()
            client.sendall(struct.pack('!I', len(payload)) + payload)
            client.shutdown(socket.SHUT_WR)
        with patched[0], patched[1], patched[2]:
            native_main.serve_queued(listener, self.recovery)
        for client in clients:
            client.settimeout(5)
            length, = struct.unpack('!I', client.recv(4))
            self.assertEqual(dict(schema=1, error='FORBIDDEN'), json.loads(client.recv(length)))
            self.assertEqual(b'', client.recv(1))
        self.assertFalse(os.path.lexists(self.launch))


if __name__ == '__main__':
    unittest.main()
