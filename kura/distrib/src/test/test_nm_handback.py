# SPDX-License-Identifier: EPL-2.0
import copy
import os
import tempfile
from types import SimpleNamespace
import uuid
from unittest.mock import patch
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'main/resources/unfiltered/pkg/bin'))
import kura_nm_handback as handback
import kura_recovery_launch as launch
from kura_key_service import Lifecycle, Manager
from kura_nm_handback import Failure, PID, require_projection


def settings(addr):
    return {'ipv4': {'method': {'type':'s','data':'manual'}, 'address-data': {'type':'aa{sv}','data':[
        {'address': {'type':'s','data':addr}, 'prefix': {'type':'u','data':24}}]}}}


def projection_example():
    props = [('ip4.status','netIPv4StatusEnabledLAN'), ('dhcpClient4.enabled','false'),
             ('ip4.address','192.0.2.10'), ('ip4.prefix','24')]
    source = (f'<configurations xmlns="http://eurotech.com/esf/2.0"><configuration pid="{PID}"><properties>'
                   + ''.join(f'<property name="net.interface.eth1.config.{k}" array="false" encrypted="false">'
                             f'<value>{v}</value></property>' for k,v in props)
                   + '</properties></configuration><configuration pid="other"><properties/></configuration></configurations>').encode()
    a, b = settings('192.0.2.10'), settings('192.0.2.12')
    row = {'interface':'eth1','sourceSettings':a,'sourceApplied':a,'settings':b,'applied':b}
    target = source.replace(b'192.0.2.10', b'192.0.2.12')
    return source, target, row


class HandbackProjectionTest(unittest.TestCase):
    def setUp(self):
        self.source, self.target, self.row = projection_example()

    def test_exact_archived_address_change(self):
        self.assertEqual(['net.interface.eth1.config.ip4.address'],
                         require_projection(self.source,self.target,{'profiles':[self.row]}))

    def test_original_bindings_and_other_configuration(self):
        for source, target in [(self.source.replace(b'.10',b'.15'),self.target),
                               (self.source,self.target.replace(b'pid="other"',b'pid="changed"')),
                               (self.source,self.target.replace(b'.12',b'.13'))]:
            with self.subTest(), self.assertRaises(Failure):
                require_projection(source,target,{'profiles':[self.row]})

    def test_disagreeing_applied_or_unrepresentable_change(self):
        for replacement in [settings('192.0.2.14'), self.row['applied'] | {'proxy':{'dummy':'changed'}}]:
            with self.subTest(), self.assertRaises(Failure):
                require_projection(self.source,self.target,{'profiles':[self.row | {'applied':replacement}]})

    def test_reject_duplicate_rows(self):
        with self.assertRaises(Failure):
            require_projection(self.source,self.target,{'profiles':[self.row,copy.deepcopy(self.row)]})


@unittest.skipUnless(sys.platform == 'linux' and os.geteuid() == 0, 'Linux Root fixture required')
class HandbackPublicationTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.manager = Manager(self.root)
        self.lifecycle = Lifecycle(self.root)
        self.manager.state.mkdir(mode=0o700, parents=True)
        self.restore = 'rec-' + str(uuid.uuid4())
        self.parent, self.matrix = str(uuid.uuid4()), str(uuid.uuid4())
        self.core = SimpleNamespace(pw_uid=12345, pw_gid=12345)
        self.writer = self.root / 'writer'
        self.enterContext(patch.object(handback, 'WRITER', self.writer))
        self.publisher = self.open_publisher()
        source, self.candidate, row = projection_example()
        history = self.writer / 'nm/history'
        history.mkdir(parents=True, mode=0o700)
        action = launch.canonical({'profiles': [row]})
        launch.write(history / (self.matrix + '.profile.intent.json'), action, 0o600)
        self.proof = dict(state='RETIRED_HANDBACK_SOURCE_VERIFIED', ownerGrant=False, operationId=self.parent,
                          matrixOperationId=self.matrix, profileIntentSha256=launch.digest(action),
                          matrixReceiptSha256='a'*64, originalInverseSha256='b'*64, retirementSha256='c'*64,
                          currentInverseSha256='d'*64, writerRoot=launch.root_identity(self.writer),
                          physicalEpoch={'bootId':str(uuid.uuid4())})
        base = self.publisher.controller.base
        self.stage = base / self.restore
        self.stage.mkdir(parents=True)
        for p in (base, self.stage):
            os.chown(p, 0, self.core.pw_gid)
            p.chmod(0o750)
        output = self.stage / launch.OUT
        output.mkdir(mode=0o700)
        os.chown(output, self.core.pw_uid, self.core.pw_gid)
        plan = dict(schema=1, restoreId=self.restore, root=launch.root_identity(self.root), bindingSha256='1'*64,
                    activeKeySha256='2'*64, cohortSha256='3'*64, bootstrapSha256='4'*64, ringSha256=None,
                    snapshotSha256=launch.digest(self.candidate), size=len(self.candidate), mode='plain',
                    passwordPolicy='authenticated')
        for name, raw in [(launch.PLAN, launch.canonical(plan)), (launch.SNAPSHOT, self.candidate),
                          (launch.REQUEST, launch.properties(self.stage, plan))]:
            launch.write(self.stage / name, raw, 0o440)
            os.chown(self.stage / name, 0, self.core.pw_gid)
        snapshots = self.publisher.directory
        snapshots.mkdir(parents=True, mode=0o700)
        os.chown(snapshots, self.core.pw_uid, self.core.pw_gid)
        self.base_snapshot = snapshots / 'snapshot_0.xml'
        launch.write(self.base_snapshot, source, 0o600)
        os.chown(self.base_snapshot, self.core.pw_uid, self.core.pw_gid)

    def open_publisher(self):
        recovery = SimpleNamespace(manager=self.manager, lifecycle=self.lifecycle)
        with patch('kura_recovery_main_command.pwd.getpwnam', return_value=self.core):
            return handback.Handback(recovery, self.parent, self.matrix, self.restore)

    def invoke(self, action, approval=None):
        p = self.publisher
        # Native authority and system services have separate installed tests.
        # The launch projection, catalog, rename and durable records are real.
        with patch.object(p, 'source', return_value=self.proof), patch.object(p, 'policy', return_value=('plain', '5'*64)), \
                patch.object(p.controller, 'ensure_stopped'), patch.object(p.controller, 'verify_guarded_credential'):
            return p.locked(action, approval, None, None, self.proof, None, None)

    def test_changed_staged_bytes_refused_before_original_intent(self):
        approval = self.invoke('review')['reviewSha256']
        def complete_projection(*args):
            changed = require_projection(*args)
            tmp = self.stage / 'subsequent-input'
            launch.write(tmp, self.candidate.replace(b'192.0.2.12', b'192.0.2.19'), 0o440)
            os.chown(tmp, 0, self.core.pw_gid)
            os.replace(tmp, self.stage / launch.SNAPSHOT)
            return changed
        with patch.object(handback, 'require_projection', side_effect=complete_projection), \
                self.assertRaisesRegex(Failure, 'NM_HANDBACK_CANDIDATE_CHANGED'):
            self.invoke('publish', approval)
        self.assertEqual(self.publisher.records(), (None, None, None))
        self.assertEqual(list(self.publisher.directory.iterdir()), [self.base_snapshot])

    def test_unpublished_ready_requires_the_approved_physical_source(self):
        approval = self.invoke('review')['reviewSha256']
        with patch.object(handback, 'rename_no_replace', side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.invoke('publish', approval)
        self.publisher = self.open_publisher()
        ready = self.publisher.observation(*self.publisher.records())
        self.assertEqual(ready['state'], 'NM_HANDBACK_READY')
        with patch.dict(self.proof, currentInverseSha256='e'*64), self.assertRaisesRegex(Failure, 'CONFLICT'):
            self.invoke('continue', approval)
        self.assertEqual(self.publisher.observation(*self.publisher.records()), ready)
        self.assertEqual(self.invoke('continue', approval)['file'], ready['file'])

    def test_same_bytes_at_another_inode_leave_publication_unknown(self):
        approval = self.invoke('review')['reviewSha256']
        with patch.object(handback, 'rename_no_replace', side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.invoke('publish', approval)
        self.publisher = self.open_publisher()
        intent, ready, _ = self.publisher.records()
        pending, target = self.publisher.paths(self.restore, intent['snapshotId'])
        pending.rename(pending.with_name('retained-original'))
        launch.write(target, self.candidate, 0o600)
        os.chown(target, self.core.pw_uid, self.core.pw_gid)
        self.assertNotEqual(launch.root_identity(target), ready['file'])
        self.assertEqual(self.publisher.observation(*self.publisher.records())['state'], 'NM_HANDBACK_UNKNOWN')
        with self.assertRaisesRegex(Failure, 'UNKNOWN'):
            self.invoke('continue', approval)
        self.assertIsNone(self.publisher.records()[2])

    def test_continuation_uses_the_published_inode_and_original_approval(self):
        p = self.publisher
        approval = self.invoke('review')['reviewSha256']
        save = p.save
        def interrupt(name, data):
            if name == 'receipt':
                raise InterruptedError('after publication')
            save(name, data)
        with patch.object(p, 'save', side_effect=interrupt), self.assertRaises(InterruptedError):
            self.invoke('publish', approval)
        self.publisher = self.open_publisher()
        state = self.publisher.observation(*self.publisher.records())
        self.assertEqual(state['state'], 'NM_HANDBACK_PUBLISHED_UNCONFIRMED')
        self.proof = self.proof | {'physicalEpoch':{'bootId':str(uuid.uuid4())}, 'currentInverseSha256':'e'*64}
        with self.assertRaisesRegex(Failure, 'CONFLICT'):
            self.invoke('continue', '0'*64)
        with patch.dict(self.proof, matrixReceiptSha256='f'*64), self.assertRaisesRegex(Failure, 'CONFLICT'):
            self.invoke('continue', approval)
        result = self.invoke('continue', approval)
        self.assertEqual(result, state | {'state':'NM_HANDBACK_PUBLISHED'})
        target = self.publisher.directory / ('snapshot_' + result['snapshotId'] + '.xml')
        self.assertEqual(launch.root_identity(target), state['file'])
        self.assertEqual(target.read_bytes(), self.candidate)
        self.assertEqual(self.publisher.records()[2], result)


if __name__ == '__main__':
    unittest.main()
