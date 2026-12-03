#!/usr/bin/env python3
# SPDX-License-Identifier: EPL-2.0
"""Fixed-unit generation publication. Original uncertain dispatches are never retried."""
import contextlib
import errno
import fcntl
import grp
import hashlib
import hmac
import os
from pathlib import Path
import pwd
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time

from kura_key_service import (Failure, require, fields, digest, operation_id, encode, decode, rename_no_replace,
                              KEY_PATH, RECEIPT_PATH, RING_PATH, GENERATION_RECEIPT_PATH,
                              GENERATION_FORMAT, key_generations)
from kura_key_store import (GENERATION_CREDENTIALS_DIRECTORY, NETWORKING_DROPIN, Refused as CredentialRefused,
                            credential_reader_acl)
from kura_key_service_lifecycle import (CONTAINER_ADAPTER_DROPIN, Lifecycle, Refused, validate_generation_metadata,
    validate_publication, published_cohort_matches,
    handoff_revocations, handoff_revocation_view, HANDOFF_REVOCATION_PURPOSE, HANDOFF_REVOCATION_CONTEXT,
    validate_start_lease, START_LEASE_CONTEXT, handoff_operation_request)

DROPIN = '/etc/systemd/system/kura.service.d/40-kura-key-generations.conf'
TEMPLATE = 'share/key-management/key-generations.conf'
CURRENT = 'generation-current.json'
PURPOSE = 'yofc-kura-published-generation-v1'
RECOVERY = 'publication-recovery.json'
RECOVERY_PURPOSE = 'yofc-kura-publication-recovery-v1'
RECOVERY_CONTEXT = b'yofc-kura-publication-recovery-v1\0'
PROPERTIES = ('Id', 'LoadState', 'ActiveState', 'SubState', 'MainPID', 'ControlPID', 'User', 'Group',
              'KillMode', 'FragmentPath', 'DropInPaths', 'NeedDaemonReload', 'ControlGroup', 'InvocationID')
SYSTEMCTL = ('/usr/bin/systemctl', '--system', '--no-ask-password', '--no-pager')
START = ('/usr/bin/busctl', '--system', '--timeout=15s', 'call', 'org.freedesktop.systemd1',
         '/org/freedesktop/systemd1', 'org.freedesktop.systemd1.Manager', 'StartUnit', 'ss', 'kura.service', 'fail')
LEGACY_AGENT = 'kura-management-agent.service'
LEGACY_AGENT_VENDOR = '/usr/lib/systemd/system/' + LEGACY_AGENT
LEGACY_AGENT_SHA = 'f6dadc58e2dec0297aa2a0649e240cea42aafa80e8b31030f55c1c0e38befa85'
NATIVE_AGENT = 'kura-management-agent-v2.service'
NATIVE_AGENT_UNIT = '/usr/lib/systemd/system/' + NATIVE_AGENT
NATIVE_AGENT_PROGRAM = '/usr/bin/yofc-management-agent'
# The reviewed Agent release that takes system-change.lock for all recovery writers.
NATIVE_AGENT_UNIT_SHA = '1292acb990bb33332a478e8ac48dcf1a7cf4efbb6b43bbb45e424fb6475363dc'
NATIVE_AGENT_PROGRAM_SHAS = frozenset((
    'c14ea7de8785e4c452ddaf91cec2aeeb8e4b6e42c5918d3827e8c99e17a358c6',
    # 30d02f5, ARM64 native-nonroot-v1 from the paired R181 release.
    '1558a0b91d29516e291aef30241acfd4888ef0d16f9aff4d18ad17fd22bc388e',
    # ARM64 native-nonroot-v1 executable from R248, retained by the R260 package.
    'd858bba57513d6a268097c228f703427efb8d6882bf8a5c82c12c32944d7b05b',
))
NATIVE_AGENT_CONFIG = '/etc/kura-management-agent-runtime'
NATIVE_AGENT_IDENTITY = '/etc/kura-management-runtime/agent.json'
NATIVE_AGENT_ADMIN = '/var/lib/kura-management-agent-admin'
NATIVE_AGENT_STATE = '/var/lib/kura-management-agent-runtime'
NATIVE_AGENT_LOCK = '/run/lock/kura-management-agent-setup.lock'
NATIVE_AGENT_ACCOUNT = 'kura-management-agent'
NATIVE_AGENT_GROUP = 'kura-management'
NATIVE_AGENT_PENDING = ('.initialization-pending', '.source-update-pending.json', '.kura-peer-pending.json',
                        '.material-pending.json', '.kura-remote-switch-pending.json',
                        '.transport-endpoint-pending.json', '.retained-removal-pending.json')
NATIVE_AGENT_PROPERTIES = ('Id', 'LoadState', 'ActiveState', 'MainPID', 'ControlPID', 'Job', 'FragmentPath',
                           'DropInPaths', 'NeedDaemonReload', 'ControlGroup', 'InvocationID', 'User', 'Group')
LEGACY_AGENT_PROPERTIES = dict(Id=LEGACY_AGENT, Names=LEGACY_AGENT, LoadState='loaded',
    FragmentPath=LEGACY_AGENT_VENDOR, SourcePath='', Transient='no', NeedDaemonReload='no',
    UnitFileState='disabled', ActiveState='inactive', SubState='dead', Job='', MainPID='0', ControlPID='0')


class Generations:
    def __init__(self, manager, runner=None):
        self.manager = manager
        self.runner = subprocess.run if runner is None else runner

    def command(self, command, *, timeout=15):
        result = self.runner(list(command), capture_output=True, text=True, timeout=timeout,
                             check=False, close_fds=True, cwd='/', env={'PATH': '/usr/bin:/bin', 'LANG': 'C'})
        require(result.returncode == 0 and isinstance(result.stdout, str) and len(result.stdout) <= 8192,
                'SYSTEMD_UNAVAILABLE')
        return result.stdout

    def unit(self, *, generation_mode, recovery=False):
        raw = self.command((*SYSTEMCTL, 'show', 'kura.service', *['--property=' + p for p in PROPERTIES]))
        lines = raw.splitlines()
        require(len(lines) == len(PROPERTIES) and all('=' in line for line in lines), 'UNMANAGED_CORE')
        result = dict(line.split('=', 1) for line in lines)
        require(set(result) == set(PROPERTIES), 'UNMANAGED_CORE')
        require(all(result[k] == v for k, v in dict(Id='kura.service', LoadState='loaded', User='kurad', Group='kurad',
                                                  KillMode='control-group').items())
                and result['NeedDaemonReload'] in (('no', 'yes') if recovery else ('no',)), 'UNMANAGED_CORE')
        require(result['FragmentPath'] in ('/lib/systemd/system/kura.service', '/usr/lib/systemd/system/kura.service')
                and self.manager.store.path(result['FragmentPath']).resolve(strict=True)
                == self.manager.store.path('/lib/systemd/system/kura.service').resolve(strict=True), 'UNMANAGED_CORE')
        dropins = result['DropInPaths'].split()
        result['ContainerAdapter'] = CONTAINER_ADAPTER_DROPIN in dropins
        if result['ContainerAdapter']:
            try:
                Lifecycle(self.manager.root, self.manager.owner).check_container_adapter()
            except (OSError, Refused) as error:
                raise Failure('UNMANAGED_CORE') from error
            dropins.remove(CONTAINER_ADAPTER_DROPIN)
        networking = [path for path in dropins if path in (NETWORKING_DROPIN, NETWORKING_DROPIN.removeprefix('/usr'))]
        require(len(networking) <= 1, 'UNMANAGED_CORE')
        if networking:
            path = networking[0]
            try:
                self.manager.store.check_networking_dropin(self.manager.store.path(path))
            except (OSError, CredentialRefused) as error:
                raise Failure('UNMANAGED_CORE') from error
            dropins.remove(path)
        # Recovery uses this value to decide whether the generation drop-in
        # still needs to be loaded. The paired dependency and platform drop-ins
        # are independent of the generation mode.
        result['DropInPaths'] = ' '.join(dropins)
        allowed = ('', DROPIN) if recovery else (DROPIN if generation_mode else '',)
        require(result['DropInPaths'] in allowed, 'UNMANAGED_CORE')
        require(all(re.fullmatch(r'[0-9]{1,10}', result[k]) is not None for k in ('MainPID', 'ControlPID')), 'UNMANAGED_CORE')
        require(result['ControlGroup'] in ('', '/system.slice/kura.service')
                and re.fullmatch(r'(?:[0-9a-f]{32})?', result['InvocationID']) is not None, 'UNMANAGED_CORE')
        return result

    def dropin(self, *, generation_mode):
        manager = self.manager
        path = manager.store.path(DROPIN)
        manager.directory(path.parent, private=True)
        names = [p.name for p in path.parent.iterdir()]
        require(names == [path.name] if generation_mode else not names, 'UNMANAGED_CORE')
        home = manager.store.path('/opt/eclipse/kura').resolve(strict=True)
        template = Lifecycle(manager.root, manager.owner).read(home / TEMPLATE, private=False)
        require(template == b'[Service]\nLoadCredential=kura_encryption_keyring:/etc/kura/credentials/kura_encryption_keyring\n'
                            b'LoadCredential=key-generations.json:/etc/kura/credentials/key-generations.json\n', 'COHORT_UNAVAILABLE')
        if generation_mode:
            require(manager.read(path, 4096) == template, 'UNMANAGED_CORE')
        return template

    @staticmethod
    def process_group(pid):
        raw = (Path('/proc') / str(pid) / 'cgroup').read_text()
        lines = raw.splitlines()
        require(len(lines) == 1 and lines[0].startswith('0::/'), 'UNSUPPORTED_CGROUP')
        return lines[0][3:]

    def no_foreign_processes(self, uid):
        # The whole managed control group is drained. Same-UID processes outside it
        # could still carry old credentials and must be rejected before publication.
        require(type(uid) is int and uid > 0, 'UNMANAGED_CORE')
        for path in Path('/proc').iterdir():
            if not path.name.isdigit():
                continue
            try:
                if path.stat().st_uid != uid:
                    continue
                group = self.process_group(int(path.name))
            except FileNotFoundError:
                continue
            require(group == '/system.slice/kura.service' or group.startswith('/system.slice/kura.service/'), 'UNMANAGED_WRITER')

    def cgroup_empty(self, *, required=False):
        base = self.manager.store.path('/sys/fs/cgroup')
        require((base / 'cgroup.controllers').is_file(), 'UNSUPPORTED_CGROUP')
        path = base / 'system.slice/kura.service'
        if not path.exists():
            require(not required, 'UNMANAGED_CORE')
            return True
        try:
            events = (path / 'cgroup.events').read_text()
            processes = (path / 'cgroup.procs').read_text()
        except FileNotFoundError:
            # Called after a successful synchronous StopUnit, never to settle a lost dispatch.
            if not required and not path.exists():
                return True
            raise
        require(len(events) <= 256 and len(processes) <= 65536, 'UNSUPPORTED_CGROUP')
        entries = [line.split() for line in events.splitlines()]
        require(entries and all(len(row) == 2 for row in entries), 'UNSUPPORTED_CGROUP')
        values = dict(entries)
        require(len(values) == len(entries) and values.get('populated') in ('0', '1'), 'UNSUPPORTED_CGROUP')
        return values['populated'] == '0' and not processes.strip()

    def check_legacy_agent(self):
        manager = self.manager
        unavailable = 'AGENT_GENERATION_UNAVAILABLE'
        roots = ('/etc/systemd/system', '/run/systemd/system', '/lib/systemd/system', '/usr/lib/systemd/system')
        socket_unit = 'kura-management-agent.socket'
        require(self.command((*SYSTEMCTL, 'show', socket_unit, '--property=LoadState')).strip()
                == 'LoadState=not-found'
                and not any(os.path.lexists(manager.store.path(root + '/' + socket_unit)) for root in roots), unavailable)
        raw = self.command((*SYSTEMCTL, 'show', LEGACY_AGENT, '--property=LoadState')).strip()
        paths = [manager.store.path(root + '/' + LEGACY_AGENT) for root in roots]
        if raw == 'LoadState=not-found':
            require(not any(os.path.lexists(path) for path in paths), unavailable)
            return
        require(raw == 'LoadState=loaded' and not any(os.path.lexists(path) for path in paths[:2]), unavailable)
        # The modern package also ships the old unit. Only its disabled,
        # unprovisioned vendor copy is eligible, never a legacy runtime.
        vendor = manager.store.path(LEGACY_AGENT_VENDOR)
        try:
            require(vendor.resolve(strict=True) == vendor
                    and all(not os.path.lexists(path) or path.resolve(strict=True) == vendor for path in paths[2:])
                    and not any(os.path.lexists(manager.store.path(path)) for path in (
                        '/etc/kura-management-agent/agent.env', '/var/lib/kura-management-agent', '/run/kura-management-agent')),
                    unavailable)
            lifecycle = Lifecycle(manager.root, manager.owner)
            require(hashlib.sha256(lifecycle.read(vendor, limit=4096, private=False)).hexdigest()
                    == LEGACY_AGENT_SHA, unavailable)
            output = self.command((*SYSTEMCTL, 'show', LEGACY_AGENT, '--all',
                                   '--property=' + ','.join((*LEGACY_AGENT_PROPERTIES, 'DropInPaths'))))
            rows = output.splitlines()
            require(len(rows) == len(LEGACY_AGENT_PROPERTIES) + 1 and all('=' in row for row in rows), unavailable)
            properties = dict(row.split('=', 1) for row in rows)
            dropins = properties.pop('DropInPaths', None)
            require(properties == LEGACY_AGENT_PROPERTIES and dropins in ('', CONTAINER_ADAPTER_DROPIN), unavailable)
            if dropins:
                lifecycle.check_container_adapter()
        except (OSError, Refused) as error:
            raise Failure(unavailable) from error

    def current(self):
        manager = self.manager
        value = decode(manager.read(manager.state / CURRENT, 8192))
        try:
            validate_publication(value)
        except Refused:
            raise Failure('UNSAFE_JOURNAL') from None
        raw = encode(value)
        immutable = manager.state / 'generations' / value['preparationId'] / 'publication.json'
        require(manager.read(immutable, 8192) == raw, 'UNSAFE_JOURNAL')
        record = manager.record(value['operationId'])
        require(record is not None and record['action'] == 'generation-publish' and record['state'] == 'SUCCEEDED', 'UNRESOLVED_OPERATION')
        response = record['response']
        require(response['publicationSha256'] == hashlib.sha256(raw).hexdigest()
                and all(response[k] == value[k] for k in ('preparationId', 'verificationId', 'cohortSha256'))
                and response['ringSha256'] == value['generation']['ringSha256']
                and response['activeKeySha256'] == value['generation']['activeKeySha256'], 'UNSAFE_JOURNAL')
        return value

    def require_start(self, source, cohort):
        manager = self.manager
        publications = [manager.record(p.name[:-5]) for p in manager.operations.iterdir()]
        publications = [r for r in publications if r['action'] == 'generation-publish']
        if not publications and not os.path.lexists(manager.state / CURRENT):
            return  # Pre-existing original-set restoration profile; never fabricate a publication.
        current = self.current()
        require(source == dict(keySha256=current['generation']['activeKeySha256'], ringSha256=current['generation']['ringSha256']), 'CONFLICT')
        self.dropin(generation_mode=True)
        matches = [manager.record(p.name[:-5]) for p in manager.operations.iterdir()]
        matches = [r for r in matches if r['action'] == 'generation-core-start' and r['state'] == 'SUCCEEDED'
                   and r['response']['publicationId'] == current['operationId']]
        require(len(matches) == 1, 'GENERATION_START_REQUIRED')
        response = matches[0]['response']
        require(response['ringSha256'] == source['ringSha256'] and response['activeKeySha256'] == source['keySha256']
                and response['cohortSha256'] == current['cohortSha256']
                and published_cohort_matches(current['cohortSha256'], cohort), 'COHORT_CHANGED')
        if response['cohortSha256'] != cohort['cohortSha256']:
            try:
                Lifecycle(manager.root, manager.owner).completed_generation_successor(
                    cohort['manifestSha256'], source['keySha256'])
            except (OSError, Refused):
                raise Failure('COHORT_CHANGED') from None

    def prepared(self, request):
        manager = self.manager
        raw, history, prepared = manager.prepared_generation(request['preparationId'])
        manager.require_open_preparation(request['preparationId'])
        verification = manager.record(request['verificationId'])
        require(verification is not None and verification['action'] == 'generation-backup-verify'
                and verification['state'] == 'SUCCEEDED', 'BACKUP_NOT_VERIFIED')
        response = verification['response']
        require(response['preparationId'] == request['preparationId']
                and response['ringSha256'] == request['expectedRingSha256'] == history['generation']['ringSha256']
                and response['backupSha256'] == history['backupSha256'], 'BACKUP_NOT_VERIFIED')
        _, _, _, metadata, proof, source = manager.generation_source()
        require(history['source'] == source and history['sourceReceipt'] == proof
                and history['sourceGenerationReceipt'] == metadata, 'CONFLICT')
        cohort = manager.require_generation_cohort()
        template = self.dropin(generation_mode=source['ringSha256'] is not None)
        self.check_legacy_agent()
        return raw, history, prepared, source, cohort, template

    def active_core(self, source, cohort):
        manager = self.manager
        unit = self.unit(generation_mode=source['ringSha256'] is not None)
        require(unit['ActiveState'] == 'active' and unit['SubState'] == 'running'
                and int(unit['MainPID']) > 0 and unit['ControlPID'] == '0'
                and unit['ControlGroup'] == '/system.slice/kura.service'
                and len(unit['InvocationID']) == 32, 'CORE_NOT_ACTIVE')
        pid = int(unit['MainPID'])
        writer = manager.writer_registration(pid)
        require(all(writer[k] == source[k] for k in source) and writer['cohortSha256'] == cohort['cohortSha256'], 'COHORT_CHANGED')
        fd = manager.writer_lock()
        try:
            metadata = os.fstat(fd)
            require((metadata.st_dev, metadata.st_ino) == (writer['lockDevice'], writer['lockInode']), 'UNSAFE_WRITER_STATE')
        finally:
            os.close(fd)
        require(writer['uid'] == pwd.getpwnam('kurad').pw_uid
                and self.process_group(pid) == unit['ControlGroup'], 'UNMANAGED_CORE')
        self.no_foreign_processes(writer['uid'])
        require(not self.cgroup_empty(required=True), 'CORE_NOT_ACTIVE')
        return unit, writer

    def stopped(self, *, generation_mode, uid, recovery=False):
        unit = self.unit(generation_mode=generation_mode, recovery=recovery)
        require(unit['ActiveState'] == 'inactive' and unit['SubState'] == 'dead'
                and unit['MainPID'] == '0' and unit['ControlPID'] == '0' and self.cgroup_empty(), 'CORE_NOT_DRAINED')
        self.no_foreign_processes(uid)
        return unit

    def publication_paths(self):
        manager = self.manager
        return dict(ring=manager.store.path(RING_PATH), activeKey=manager.store.path(KEY_PATH),
                    provisioned=manager.store.path(RECEIPT_PATH), generationReceipt=manager.store.path(GENERATION_RECEIPT_PATH),
                    dropin=manager.store.path(DROPIN), current=manager.state / CURRENT)

    def file_snapshot(self, path):
        return self.manager.file_snapshot(path)

    def recovery_receipt(self, identity):
        manager = self.manager
        records = manager.record(identity)
        require(records is not None and records['action'] == 'generation-publish', 'CONFLICT')
        # Find only the checkpoint belonging to this original operation. No path
        # or replacement publication/preparation ID is accepted from the caller.
        matches = []
        for preparation in manager.preparation_ids(manager.preparation_records()):
            path = manager.state / 'generations' / preparation / RECOVERY
            if not os.path.lexists(path):
                continue
            raw = manager.read(path, 8192)
            value = decode(raw)
            fields(value, {'schema', 'purpose', 'publication', 'sourceFiles', 'writerUid', 'receiptTag'})
            require(type(value['schema']) is int and value['schema'] == 1
                    and value['purpose'] == RECOVERY_PURPOSE and raw == encode(value), 'UNSAFE_JOURNAL')
            digest(value['receiptTag'])
            body = {key: item for key, item in value.items() if key != 'receiptTag'}
            secret = manager.read(manager.state / 'journal.key', 32)
            require(len(secret) == 32 and hmac.compare_digest(value['receiptTag'],
                    hmac.new(secret, RECOVERY_CONTEXT + encode(body), hashlib.sha256).hexdigest()), 'UNSAFE_JOURNAL')
            try:
                publication = validate_publication(value['publication'])
            except Refused:
                raise Failure('UNSAFE_JOURNAL') from None
            require(publication['preparationId'] == preparation and stat.S_IMODE(path.lstat().st_mode) == 0o400,
                    'UNSAFE_JOURNAL')
            files = value['sourceFiles']
            fields(files, set(self.publication_paths()))
            require(type(value['writerUid']) is int and value['writerUid'] >= 0, 'UNSAFE_JOURNAL')
            for name, metadata in files.items():
                if metadata is None:
                    require(name not in ('activeKey', 'provisioned'), 'UNSAFE_JOURNAL')
                    continue
                fields(metadata, {'device', 'inode', 'uid', 'gid', 'mode', 'nlink', 'size', 'mtimeNs', 'ctimeNs', 'sha256'})
                digest(metadata['sha256'])
                require(all(type(metadata[key]) is int and metadata[key] >= 0 for key in metadata if key != 'sha256')
                        and metadata['inode'] > 0 and metadata['uid'] == manager.owner and metadata['nlink'] == 1
                        and metadata['mode'] in (0o400, 0o600) and metadata['size'] <= 8192, 'UNSAFE_JOURNAL')
            if publication['operationId'] == identity:
                request = dict(schema=1, action='generation-publish', operationId=identity,
                               preparationId=preparation, verificationId=publication['verificationId'],
                               expectedRingSha256=publication['generation']['ringSha256'],
                               expectedCohortSha256=publication['cohortSha256'])
                require(hmac.compare_digest(records['requestTag'],
                        hmac.new(secret, encode(request), hashlib.sha256).hexdigest()), 'UNSAFE_JOURNAL')
                matches.append((raw, value, request))
        require(len(matches) <= 1, 'UNSAFE_JOURNAL')
        return matches[0] if matches else None

    def publication_read(self, request):
        fields(request, {'schema', 'action', 'operationId'})
        require(type(request['schema']) is int and request['schema'] == 1
                and request['action'] == 'generation-publication-read', 'INVALID_ARGUMENT')
        identity = operation_id(request['operationId'])
        manager = self.manager
        with manager.lock(manager.state / 'admission.lock', False):
            manager.maintenance()
            record = manager.record(identity)
            require(record is not None and record['action'] == 'generation-publish', 'CONFLICT')
            with manager.lock(manager.store.path('/etc/kura/credentials/.provision.lock'), False):
                receipt = self.recovery_receipt(identity)
                return dict(schema=1, action=request['action'], operationId=identity,
                            state='SUCCEEDED' if record['state'] == 'SUCCEEDED' else 'UNKNOWN',
                            scope='ORIGINAL_PUBLICATION_ONLY',
                            recoveryReceiptSha256=hashlib.sha256(receipt[0]).hexdigest() if receipt else None,
                            originalResult=manager.public_record(record), startupAuthorized=False)

    def publication_targets(self, value, raw, history, template):
        active, metadata = key_generations(raw)
        publication = encode(value)
        return dict(ring=(raw, 0o400), activeKey=(active, 0o400), provisioned=(encode(history['provisioned']), 0o600),
                    generationReceipt=(encode(dict(schema=1, purpose=GENERATION_FORMAT, **metadata)), 0o600),
                    dropin=(template, 0o400), current=(publication, 0o600))

    def project_credentials(self, targets, history, uid):
        # The reviewed adapter clears LoadCredential. Keep the projection
        # Root-owned and grant only the managed account traversal and read.
        manager = self.manager
        require(uid > 0, 'UNMANAGED_CORE')
        directory = manager.store.path(GENERATION_CREDENTIALS_DIRECTORY)
        manager.directory(directory.parent)
        directory.mkdir(mode=0o700, exist_ok=True)
        manager.directory(directory)
        acl = credential_reader_acl(uid, 7, 1)
        mode = stat.S_IMODE(directory.lstat().st_mode)
        require(mode == 0o700 or mode == 0o710
                and os.getxattr(directory, 'system.posix_acl_access') == acl, 'UNSAFE_FILESYSTEM')
        stage = directory / '.pending'
        stage.mkdir(mode=0o700, exist_ok=True)
        manager.directory(stage, private=True)
        previous = history['sourceGenerationReceipt']
        previous_proof = encode(dict(schema=1, purpose=GENERATION_FORMAT, **previous)) if previous is not None else None
        sources = ((KEY_PATH, 'activeKey', history['source']['keySha256']),
                   (RING_PATH, 'ring', history['source']['ringSha256']),
                   (GENERATION_RECEIPT_PATH, 'generationReceipt',
                    hashlib.sha256(previous_proof).hexdigest() if previous_proof is not None else None))
        for source, name, prior_digest in sources:
            # Only the original or already published bytes can occupy a leaf
            # during continuation. The canonical source stays in the journal.
            path = directory / Path(source).name
            data = targets[name][0]
            if os.path.lexists(path):
                require(stat.S_IMODE(path.lstat().st_mode) == 0o440, 'UNSAFE_FILESYSTEM')
                current = manager.store.read(path, private=True, limit=2048, loaded_for_uid=uid)
                if current == data:
                    continue
                require(prior_digest is not None and hashlib.sha256(current).hexdigest() == prior_digest, 'CONFLICT')
            candidate = stage / path.name
            if not os.path.lexists(candidate):
                manager.atomic(candidate, data, mode=0o400, no_replace=True)
            require(manager.store.read(candidate, private=True, limit=2048, loaded_for_uid=uid) == data, 'CONFLICT')
            fd = os.open(candidate, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
            try:
                os.setxattr(fd, 'system.posix_acl_access', credential_reader_acl(uid, 4, 4))
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(candidate, path)
            manager.sync(stage)
        os.setxattr(directory, 'system.posix_acl_access', acl)
        manager.sync(directory)
        manager.sync(directory.parent)

    def publication_progress(self, value, targets, source_files):
        manager = self.manager
        paths = self.publication_paths()
        paths['publication'] = manager.state / 'generations' / value['preparationId'] / 'publication.json'
        expected = dict(targets, publication=(encode(value), 0o400))
        states = {}
        old_seen = False
        for name in ('ring', 'activeKey', 'provisioned', 'generationReceipt', 'dropin', 'publication', 'current'):
            current = self.file_snapshot(paths[name])
            data, mode = expected[name]
            before = source_files.get(name)
            new = current is not None and current['sha256'] == hashlib.sha256(data).hexdigest() and current['mode'] == mode
            old = current == before
            require(new or old, 'CONFLICT')
            # Durable operations have a fixed order. A later receipt cannot
            # authorize filling a foreign gap in an earlier completed step.
            if new and not old:
                require(not old_seen, 'UNSAFE_JOURNAL')
            elif old and not new:
                old_seen = True
            states[name] = new
        return paths, expected, states

    def finish_publication(self, value, raw, history, cohort, template, record, source_files, uid, *, recovering=False):
        manager = self.manager
        self.check_legacy_agent()
        targets = self.publication_targets(value, raw, history, template)
        paths, expected, done = self.publication_progress(value, targets, source_files)
        for name in ('ring', 'activeKey', 'provisioned', 'generationReceipt', 'dropin'):
            if not done[name]:
                data, mode = expected[name]
                manager.atomic(paths[name], data, mode=mode, no_replace=source_files[name] is None)
        if recovering:
            unit = self.unit(generation_mode=True, recovery=True)
            reload_needed = unit['NeedDaemonReload'] == 'yes' or unit['DropInPaths'] != DROPIN
        else:
            reload_needed = True
        if reload_needed:
            self.command((*SYSTEMCTL, 'daemon-reload'))
        unit = self.stopped(generation_mode=True, uid=uid)
        require(manager.generations()[1] == value['generation'] and manager.require_generation_cohort() == cohort, 'COHORT_CHANGED')
        self.dropin(generation_mode=True)
        if unit['ContainerAdapter']:
            try:
                self.project_credentials(targets, history, uid)
            except CredentialRefused as error:
                raise Failure('UNSAFE_FILESYSTEM') from error
        for name in ('publication', 'current'):
            if not done[name]:
                data, mode = expected[name]
                manager.atomic(paths[name], data, mode=mode, no_replace=name == 'publication' or source_files.get(name) is None)
        # Reconcile a visible rename whose directory sync was interrupted.
        for directory in {path.parent for path in paths.values()}:
            manager.sync(directory)
        publication = encode(value)
        response = dict(schema=1, operationId=value['operationId'], action='generation-publish', state='SUCCEEDED',
                        preparationId=value['preparationId'], verificationId=value['verificationId'],
                        ringSha256=value['generation']['ringSha256'], activeKeySha256=value['generation']['activeKeySha256'],
                        cohortSha256=cohort['cohortSha256'], publicationSha256=hashlib.sha256(publication).hexdigest(),
                        coreStopped=True, requiresExplicitStart=True)
        record.update(state='SUCCEEDED', response=response)
        manager.atomic(manager.operations / (value['operationId'] + '.json'), encode(record))
        return response

    def recover_publication(self, request):
        fields(request, {'schema', 'action', 'operationId', 'expectedRecoveryReceiptSha256'})
        require(type(request['schema']) is int and request['schema'] == 1
                and request['action'] == 'generation-publication-recover', 'INVALID_ARGUMENT')
        identity = operation_id(request['operationId'])
        digest(request['expectedRecoveryReceiptSha256'])
        manager = self.manager
        with manager.lock(manager.state / 'admission.lock', True):
            manager.maintenance()
            with manager.lock(manager.store.path('/etc/kura/credentials/.provision.lock'), True):
                record = manager.record(identity)
                require(record is not None and record['action'] == 'generation-publish', 'CONFLICT')
                receipt = self.recovery_receipt(identity)
                if receipt is None:
                    return manager.public_record(record)  # Never fabricate a stop/lock handoff proof.
                receipt_raw, checkpoint, _ = receipt
                require(hashlib.sha256(receipt_raw).hexdigest() == request['expectedRecoveryReceiptSha256'], 'CONFLICT')
                if record['state'] == 'SUCCEEDED':
                    return manager.public_record(record)
                manager.settled(recovering_publication=identity)
                value = checkpoint['publication']
                raw, history, prepared = manager.prepared_generation(value['preparationId'])
                require(prepared['historySha256'] == value['historySha256']
                        and history['generation'] == value['generation'] and history['source'] == value['source'], 'CONFLICT')
                directory = manager.state / 'generations' / value['preparationId']
                require(not os.path.lexists(directory / 'cancellation.json'), 'CONFLICT')
                verification = manager.record(value['verificationId'])
                require(verification is not None and verification['action'] == 'generation-backup-verify'
                        and verification['state'] == 'SUCCEEDED'
                        and verification['response']['preparationId'] == value['preparationId']
                        and verification['response']['ringSha256'] == value['generation']['ringSha256']
                        and verification['response']['backupSha256'] == history['backupSha256'], 'BACKUP_NOT_VERIFIED')
                files = checkpoint['sourceFiles']
                require(hashlib.sha256(manager.read(directory / 'source-active-key', 32)).hexdigest()
                        == files['activeKey']['sha256'] == value['source']['keySha256'], 'CONFLICT')
                proof = manager.read(directory / 'source-provisioned.json', 8192)
                require(hashlib.sha256(proof).hexdigest() == files['provisioned']['sha256']
                        and decode(proof) == history['sourceReceipt'], 'CONFLICT')
                generation = value['source']['ringSha256'] is not None
                require((files['ring'] is not None) == (files['generationReceipt'] is not None) == generation
                        and (files['dropin'] is not None) == generation, 'CONFLICT')
                if generation:
                    old_ring = manager.read(directory / 'source-keyring', 512)
                    old_receipt = manager.read(directory / 'source-generation-receipt.json', 2048)
                    require(hashlib.sha256(old_ring).hexdigest() == files['ring']['sha256'] == value['source']['ringSha256']
                            and hashlib.sha256(old_receipt).hexdigest() == files['generationReceipt']['sha256']
                            and decode(old_receipt) == dict(schema=1, purpose=GENERATION_FORMAT,
                                                           **history['sourceGenerationReceipt']), 'CONFLICT')
                cohort = manager.require_generation_cohort()
                require(cohort['cohortSha256'] == value['cohortSha256'], 'COHORT_CHANGED')
                self.check_legacy_agent()
                template = self.dropin(generation_mode=os.path.lexists(manager.store.path(DROPIN)))
                require(value['stoppedWriter']['bootId'] == Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                        'UNSAFE_WRITER_STATE')
                uid = checkpoint['writerUid']
                require(uid == pwd.getpwnam('kurad').pw_uid, 'UNMANAGED_CORE')
                self.stopped(generation_mode=generation, uid=uid, recovery=True)
                with manager.exclusive_writers() as locked:
                    require((locked.st_dev, locked.st_ino) == (value['stoppedWriter']['lockDevice'],
                            value['stoppedWriter']['lockInode']), 'UNSAFE_WRITER_STATE')
                    self.stopped(generation_mode=generation, uid=uid, recovery=True)
                    self.publication_progress(value, self.publication_targets(value, raw, history, template), files)
                    try:
                        manager.sync(directory)
                        return self.finish_publication(value, raw, history, cohort, template, record, files, uid, recovering=True)
                    except (OSError, Failure, Refused, subprocess.TimeoutExpired, ValueError, KeyError):
                        raise Failure('UNKNOWN') from None

    def request(self, request, *, start=False, expected_owner=None):
        manager = self.manager
        plan = request['action'] == 'generation-publication-plan'
        require(request['action'] in ('generation-publication-plan', 'generation-publish', 'generation-core-start')
                and start == (request['action'] == 'generation-core-start'), 'INVALID_ARGUMENT')
        names = {'schema', 'action', 'expectedRingSha256'} | ({'publicationId'} if start else {'preparationId', 'verificationId'})
        if not plan:
            names |= {'operationId', 'expectedCohortSha256'}
        fields(request, names)
        require(type(request['schema']) is int and request['schema'] == 1, 'INVALID_ARGUMENT')
        for name in ('publicationId',) if start else ('preparationId', 'verificationId'):
            operation_id(request[name])
        digest(request['expectedRingSha256'])
        if not plan:
            identity = operation_id(request['operationId'])
            digest(request['expectedCohortSha256'])
        with manager.lock(manager.state / 'admission.lock', not plan):
            manager.maintenance()
            if not plan:
                manager.require_unrevoked_operation(identity)
                secret = manager.read(manager.state / 'journal.key', 32)
                require(len(secret) == 32, 'UNSAFE_JOURNAL')
                tag = hmac.new(secret, encode(request), hashlib.sha256).hexdigest()
                prior = manager.record(identity)
                if prior is not None:
                    require(hmac.compare_digest(prior['requestTag'], tag), 'CONFLICT')
                    return manager.public_record(prior)
            manager.settled()
            if not plan:
                manager.journal_admission(request)
            with manager.lock(manager.store.path('/etc/kura/credentials/.provision.lock'), not plan and not start):
                if start:
                    return self.start(request, identity, tag, expected_owner=expected_owner)
                raw, history, prepared, source, cohort, template = self.prepared(request)
                unit, writer = self.active_core(source, cohort)
                if expected_owner is not None:
                    require(all(writer[name] == expected_owner[name] for name in
                                ('pid', 'uid', 'startTicks', 'bootId', 'lockDevice', 'lockInode'))
                            and unit['InvocationID'] == expected_owner['invocationId'], 'OWNER_CHANGED')
                if plan:
                    return dict(schema=1, state='PUBLICATION_PLAN', preparationId=request['preparationId'],
                                verificationId=request['verificationId'], ringSha256=history['generation']['ringSha256'],
                                cohortSha256=cohort['cohortSha256'], corePid=writer['pid'], requiresExplicitCommit=True)
                require(request['expectedCohortSha256'] == cohort['cohortSha256'], 'COHORT_CHANGED')
                require(not os.path.lexists(manager.state / 'generations' / request['preparationId'] / 'publication.json'), 'ALREADY_PUBLISHED')
                record = dict(schema=1, operationId=identity, action=request['action'], requestTag=tag, state='INTENT', response=None)
                phase = 'intent'
                try:
                    manager.atomic(manager.operations / (identity + '.json'), encode(record))
                    phase = 'preserve-source'
                    directory = manager.state / 'generations' / request['preparationId']
                    # Preserve exact old bytes before any stop or canonical replacement.
                    manager.atomic(directory / 'source-active-key', manager.read(manager.store.path(KEY_PATH), 32), mode=0o400, no_replace=True)
                    manager.atomic(directory / 'source-provisioned.json', manager.read(manager.store.path(RECEIPT_PATH), 8192), mode=0o400, no_replace=True)
                    if source['ringSha256'] is not None:
                        manager.atomic(directory / 'source-generation-receipt.json', manager.read(manager.store.path(GENERATION_RECEIPT_PATH), 2048), mode=0o400, no_replace=True)
                    # Synchronous StopUnit completion is mandatory, once for this original UUID.
                    phase = 'stop'
                    self.command((*SYSTEMCTL, '--job-mode=fail', 'stop', 'kura.service'), timeout=50)
                    phase = 'drain'
                    self.stopped(generation_mode=source['ringSha256'] is not None, uid=writer['uid'])
                    with manager.exclusive_writers() as locked:
                        require((locked.st_dev, locked.st_ino) == (writer['lockDevice'], writer['lockInode']), 'UNSAFE_WRITER_STATE')
                        again = self.prepared(request)
                        require(again[:5] == (raw, history, prepared, source, cohort), 'COHORT_CHANGED')
                        self.stopped(generation_mode=source['ringSha256'] is not None, uid=writer['uid'])
                        active, metadata = key_generations(raw)
                        value = dict(schema=1, purpose=PURPOSE, operationId=identity,
                                     preparationId=request['preparationId'], verificationId=request['verificationId'],
                                     historySha256=prepared['historySha256'], source=source, generation=metadata,
                                     cohortSha256=cohort['cohortSha256'], stoppedWriter=dict(pid=writer['pid'],
                                     startTicks=writer['startTicks'], bootId=writer['bootId'], invocationId=unit['InvocationID'],
                                     lockDevice=writer['lockDevice'], lockInode=writer['lockInode']))
                        # Only a completed original StopUnit plus the exclusive
                        # kernel writer handoff may authorize local continuation.
                        # A crash before this immutable proof stays UNKNOWN.
                        phase = 'stop-receipt'
                        source_files = {name: self.file_snapshot(path) for name, path in self.publication_paths().items()}
                        checkpoint = dict(schema=1, purpose=RECOVERY_PURPOSE, publication=value,
                                          sourceFiles=source_files, writerUid=writer['uid'])
                        checkpoint['receiptTag'] = hmac.new(secret, RECOVERY_CONTEXT + encode(checkpoint), hashlib.sha256).hexdigest()
                        manager.atomic(directory / RECOVERY, encode(checkpoint), mode=0o400, no_replace=True)
                        # Canonical state stays boot-fenced by this same original
                        # INTENT until all fixed steps and the final result sync.
                        phase = 'publish'
                        return self.finish_publication(value, raw, history, cohort, template, record, source_files, writer['uid'])
                except (OSError, Failure, Refused, subprocess.TimeoutExpired, ValueError, KeyError) as error:
                    reason = error.reason if isinstance(error, Failure) else type(error).__name__
                    print(f'Kura key publication {identity} stopped at {phase} ({reason}); preserve original receipt',
                          file=sys.stderr, flush=True)
                    raise Failure('UNKNOWN') from None

    def start(self, request, identity, tag, *, expected_owner=None):
        manager = self.manager
        current = self.current()
        require(request['publicationId'] == current['operationId']
                and request['expectedRingSha256'] == current['generation']['ringSha256'], 'CONFLICT')
        _, metadata, _ = manager.generations()
        cohort = manager.require_generation_cohort()
        require(metadata == current['generation'] and request['expectedCohortSha256'] == cohort['cohortSha256'] == current['cohortSha256'], 'COHORT_CHANGED')
        self.check_legacy_agent(); self.dropin(generation_mode=True)
        self.stopped(generation_mode=True, uid=pwd.getpwnam('kurad').pw_uid)
        for path in manager.operations.iterdir():
            prior = manager.record(path.name[:-5])
            require(prior['action'] != 'generation-core-start' or prior['response']['publicationId'] != current['operationId'], 'START_ALREADY_AUTHORIZED')
        with manager.exclusive_writers() as locked:
            if expected_owner is not None:
                require((locked.st_dev, locked.st_ino) == (expected_owner['lockDevice'], expected_owner['lockInode'])
                        and expected_owner['bootId'] == Path('/proc/sys/kernel/random/boot_id').read_text().strip()
                        and expected_owner['uid'] == pwd.getpwnam('kurad').pw_uid, 'UNSAFE_WRITER_STATE')
            self.stopped(generation_mode=True, uid=pwd.getpwnam('kurad').pw_uid)
            record = dict(schema=1, operationId=identity, action=request['action'], requestTag=tag, state='INTENT', response=None)
            try:
                manager.atomic(manager.operations / (identity + '.json'), encode(record))
                raw = self.command(START, timeout=18)
                match = re.fullmatch(r'o "(/org/freedesktop/systemd1/job/[0-9]+)"\n?', raw)
                require(match is not None, 'UNKNOWN')
                response = dict(schema=1, operationId=identity, action=request['action'], state='SUCCEEDED',
                                publicationId=current['operationId'], ringSha256=metadata['ringSha256'],
                                activeKeySha256=metadata['activeKeySha256'], cohortSha256=cohort['cohortSha256'],
                                scope='SYSTEMD_JOB_ACCEPTED', jobPath=match[1])
                record.update(state='SUCCEEDED', response=response)
                manager.atomic(manager.operations / (identity + '.json'), encode(record))
                return response
            except (OSError, Failure, Refused, subprocess.TimeoutExpired, ValueError, KeyError):
                raise Failure('UNKNOWN') from None


HANDOFF_PURPOSE = 'yofc-kura-generation-handoff-v1'
HANDOFF_RECEIPT = b'yofc-kura-generation-handoff-receipt-v1\0'
HANDOFF_TOKEN = b'yofc-kura-generation-handoff-token-v1\0'
HANDOFF_REQUEST = frozenset(('schema', 'action', 'handoffId', 'preparationId', 'verificationId',
                             'publicationId', 'startOperationId', 'expectedRingSha256', 'expectedCohortSha256', 'operator'))


class Handoffs:
    """A recorded authority delegates only two preselected original operations.

    It is not a key-operation result or a general recovery credential. Bearer
    bytes are derived on demand and never stored in the authorization record.
    """
    def __init__(self, manager):
        self.manager = manager
        self.generations = Generations(manager)
        self.clock = lambda: time.clock_gettime_ns(time.CLOCK_BOOTTIME)

    def secret(self):
        value = self.manager.read(self.manager.state / 'journal.key', 32)
        require(len(value) == 32, 'UNSAFE_JOURNAL')
        return value

    @staticmethod
    def validate_request(value):
        fields(value, HANDOFF_REQUEST)
        require(type(value['schema']) is int and value['schema'] == 1
                and value['action'] == 'generation-handoff-create', 'INVALID_ARGUMENT')
        names = ('handoffId', 'preparationId', 'verificationId', 'publicationId', 'startOperationId')
        require(len({operation_id(value[name]) for name in names}) == len(names), 'INVALID_ARGUMENT')
        digest(value['expectedRingSha256']); digest(value['expectedCohortSha256'])
        operator = value['operator']
        require(isinstance(operator, str), 'INVALID_ARGUMENT')
        try:
            size = len(operator.encode('utf-8'))
        except UnicodeError:
            raise Failure('INVALID_ARGUMENT') from None
        require(operator.strip() and size <= 128
                and all(ord(char) >= 32 and not 127 <= ord(char) <= 159 for char in operator), 'INVALID_ARGUMENT')

    def load(self, identity):
        manager = self.manager
        parent = manager.state / 'handoffs'
        if not os.path.lexists(parent):
            return None
        manager.directory(parent, private=True)
        path = parent / (operation_id(identity) + '.json')
        try:
            raw = manager.read(path, 8192)
        except FileNotFoundError:
            return None
        value = decode(raw)
        fields(value, {'schema', 'purpose', 'request', 'requestTag', 'owner', 'source', 'generation',
                       'historySha256', 'nonce', 'issuedBoottimeNs', 'expiresBoottimeNs', 'issuedAt', 'expiresAt', 'receiptTag'})
        require(type(value['schema']) is int and value['schema'] == 1 and value['purpose'] == HANDOFF_PURPOSE
                and raw == encode(value) and stat.S_IMODE(path.lstat().st_mode) == 0o400, 'UNSAFE_JOURNAL')
        self.validate_request(value['request'])
        require(value['request']['handoffId'] == identity, 'UNSAFE_JOURNAL')
        for name in ('requestTag', 'historySha256', 'nonce', 'receiptTag'):
            digest(value[name])
        secret = self.secret()
        require(hmac.compare_digest(value['requestTag'], hmac.new(secret, encode(value['request']), hashlib.sha256).hexdigest())
                and hmac.compare_digest(value['receiptTag'], hmac.new(secret, HANDOFF_RECEIPT
                    + encode({key: item for key, item in value.items() if key != 'receiptTag'}), hashlib.sha256).hexdigest()),
                'UNSAFE_JOURNAL')
        source = value['source']; fields(source, {'keySha256', 'ringSha256'})
        digest(source['keySha256'])
        if source['ringSha256'] is not None:
            digest(source['ringSha256'])
        try:
            validate_generation_metadata(value['generation'])
        except Refused:
            raise Failure('UNSAFE_JOURNAL') from None
        owner = value['owner']
        fields(owner, {'pid', 'uid', 'startTicks', 'bootId', 'invocationId', 'lockDevice', 'lockInode'})
        require(all(type(owner[name]) is int and owner[name] >= 0 for name in ('pid', 'uid', 'lockDevice', 'lockInode'))
                and owner['pid'] > 0 and owner['lockInode'] > 0 and isinstance(owner['startTicks'], str)
                and owner['startTicks'].isdigit() and isinstance(owner['invocationId'], str)
                and re.fullmatch(r'[0-9a-f]{32}', owner['invocationId']) is not None, 'UNSAFE_JOURNAL')
        operation_id(owner['bootId'])
        require(all(type(value[name]) is int and value[name] >= 0 for name in
                    ('issuedBoottimeNs', 'expiresBoottimeNs', 'issuedAt', 'expiresAt'))
                and value['expiresBoottimeNs'] - value['issuedBoottimeNs'] == 900_000_000_000
                and value['expiresAt'] - value['issuedAt'] == 900
                and value['generation']['ringSha256'] == value['request']['expectedRingSha256'], 'UNSAFE_JOURNAL')
        return value

    def metadata(self, value):
        request = value['request']
        revocation = self.revocation(value)
        state = 'GRANT_RECORDED' if revocation is None else ('GRANT_REVOKED' if
            all(item['state'] == 'NOT_ADMITTED' for item in self.unused_admissions(value)) else 'GRANT_REVOKING')
        return dict(schema=1, state=state, scope='ORIGINAL_AUTHORIZATION_ONLY',
                    handoffId=request['handoffId'], operator=request['operator'], preparationId=request['preparationId'],
                    verificationId=request['verificationId'], publicationId=request['publicationId'],
                    startOperationId=request['startOperationId'], ringSha256=request['expectedRingSha256'],
                    cohortSha256=request['expectedCohortSha256'], historySha256=value['historySha256'],
                    issuedAt=value['issuedAt'], expiresAt=value['expiresAt'], mutationWindowOpen=revocation is None and self.window_open(value),
                    startupAuthorized=False)

    def revocation(self, value):
        try:
            revoked = handoff_revocations(self.manager)
        except Refused:
            raise Failure('UNSAFE_JOURNAL') from None
        result = revoked.get(value['request']['handoffId'])
        require(result is None or result[1] == value, 'UNSAFE_JOURNAL')
        return result

    def unused_admissions(self, value):
        manager = self.manager; targets = {self.operation_request(value)['operationId']: self.operation_request(value),
            self.operation_request(value, start=True)['operationId']: self.operation_request(value, start=True)}
        for identity in targets:
            for directory in ('operations', 'startups', 'handoffs'):
                require(not os.path.lexists(manager.state/directory/(identity+'.json')), 'UNRESOLVED_OPERATION')
        matches = []
        for item in manager.sender_admissions.records():
            target = item['target']
            if target['operationId'] not in targets: continue
            native = targets[target['operationId']]
            require(target == dict(directory='operations', operationId=native['operationId'], action=native['action'],
                requestTag=manager.sender_admissions.tag(native), continuation=False)
                and item['state'] in ('RESERVED', 'NOT_ADMITTED'), 'UNRESOLVED_OPERATION')
            matches.append(item)
        return matches

    def revocation_read(self, value):
        result = self.revocation(value)
        require(result is not None and all(item['state'] == 'NOT_ADMITTED' for item in self.unused_admissions(value)),
            'UNRESOLVED_OPERATION')
        return handoff_revocation_view(result)

    def revoke(self, token, pid, uid, daemon, recovery):
        manager = self.manager
        if uid == daemon: manager.gwt_sender_owner(pid, uid, daemon)
        elif recovery is not None and uid == recovery: manager.recovery_sender_owner(pid, uid)
        else: require(uid == 0, 'FORBIDDEN')
        # Same lock order as native intake. Revocation cannot race a reserved sender-command.
        with manager.sender_admissions.locked(), manager.lock(manager.state/'admission.lock', True):
            manager.maintenance(); value = self.authenticate(token)
            matches = self.unused_admissions(value)
            if self.revocation(value) is None:
                with manager.lock(manager.store.path('/etc/kura/credentials/.provision.lock'), False):
                    # Absence alone is not a no-dispatch proof for historical grants. The
                    # exact original live Core/writer/source must still own the prepared round.
                    self.owner(value['request'], 0, 0, daemon, expected=value)
                    receipt = dict(schema=1, purpose=HANDOFF_REVOCATION_PURPOSE, handoffId=value['request']['handoffId'],
                        grantSha256=hashlib.sha256(encode(value)).hexdigest(),
                        namespaceSha256=manager.gwt_namespace()['namespaceSha256'], revokedAt=int(time.time()), revokedByUid=uid)
                    receipt['receiptTag'] = hmac.new(self.secret(), HANDOFF_REVOCATION_CONTEXT + encode(receipt), hashlib.sha256).hexdigest()
                    parent = manager.state/'handoff-revocations'
                    parent.mkdir(mode=0o700, exist_ok=True); manager.directory(parent, private=True); manager.sync(manager.state)
                    # The permanent fence is durable before sealing any old reservation.
                    manager.atomic(parent/(value['request']['handoffId']+'.json'), encode(receipt), mode=0o400, no_replace=True)
            for item in matches:
                if item['state'] == 'RESERVED': manager.sender_admissions.write(dict(item, state='NOT_ADMITTED'))
            return self.revocation_read(value)

    def window_open(self, value):
        return value['owner']['bootId'] == Path('/proc/sys/kernel/random/boot_id').read_text().strip() \
            and value['issuedBoottimeNs'] <= self.clock() <= value['expiresBoottimeNs']

    def token(self, value):
        signature = hmac.new(self.secret(), HANDOFF_TOKEN + encode(value), hashlib.sha256).hexdigest()
        return 'KURA-HANDOFF-1.' + value['request']['handoffId'] + '.' + signature

    def authenticate(self, token):
        require(isinstance(token, str) and len(token) <= 128, 'FORBIDDEN')
        parts = token.split('.')
        require(len(parts) == 3 and parts[0] == 'KURA-HANDOFF-1', 'FORBIDDEN')
        identity = operation_id(parts[1]); digest(parts[2])
        value = self.load(identity)
        require(value is not None and hmac.compare_digest(token, self.token(value)), 'FORBIDDEN')
        return value

    def owner(self, request, pid, uid, daemon, *, expected=None):
        require(uid == 0 or uid == daemon, 'FORBIDDEN')
        raw, history, prepared, source, cohort, _ = self.generations.prepared(request)
        require(cohort['cohortSha256'] == request['expectedCohortSha256'], 'COHORT_CHANGED')
        unit, writer = self.generations.active_core(source, cohort)
        require(uid == 0 or pid == writer['pid'] and uid == writer['uid'] == daemon, 'FORBIDDEN')
        current = {name: writer[name] for name in ('pid', 'uid', 'startTicks', 'bootId', 'lockDevice', 'lockInode')}
        current['invocationId'] = unit['InvocationID']
        if expected is not None:
            require(current == expected['owner'] and source == expected['source']
                    and history['generation'] == expected['generation']
                    and prepared['historySha256'] == expected['historySha256'], 'OWNER_CHANGED')
        return current, source, history, prepared

    def create(self, request, pid, uid, daemon):
        require(uid == 0 or uid == daemon, 'FORBIDDEN')
        self.validate_request(request)
        require(sys_platform_linux() and hasattr(time, 'CLOCK_BOOTTIME'), 'UNSUPPORTED')
        manager = self.manager
        with manager.sender_admissions.locked(), manager.lock(manager.state / 'admission.lock', True):
            manager.maintenance(); manager.settled()
            with manager.lock(manager.store.path('/etc/kura/credentials/.provision.lock'), False):
                existing = self.load(request['handoffId'])
                if existing is not None:
                    require(existing['request'] == request, 'CONFLICT')
                    self.owner(request, pid, uid, daemon, expected=existing)
                    return dict(self.metadata(existing), token=self.token(existing))
                parent = manager.state / 'handoffs'
                if os.path.lexists(parent):
                    manager.directory(parent, private=True)
                    files = list(parent.iterdir())
                    require(manager.active_records('handoffs',[operation_id(p.name[:-5]) for p in files if p.name.endswith('.json')]) < 32, 'CAPACITY')
                    for path in files:
                        require(path.name.endswith('.json'), 'UNSAFE_JOURNAL')
                        prior = self.load(operation_id(path.name[:-5]))
                        require(prior is not None, 'UNSAFE_JOURNAL')
                        old_ids = {prior['request'][key] for key in
                            ('handoffId', 'preparationId', 'verificationId', 'publicationId', 'startOperationId')}
                        require(not old_ids & {request[key] for key in ('handoffId', 'publicationId', 'startOperationId')}, 'HANDOFF_EXISTS')
                        if prior['request']['preparationId'] == request['preparationId']:
                            require(self.revocation(prior) is not None, 'HANDOFF_EXISTS')
                            self.revocation_read(prior)
                            require(all(prior['request'][key] == request[key] for key in
                                ('verificationId', 'operator', 'expectedRingSha256', 'expectedCohortSha256')), 'CONFLICT')
                            self.owner(request, pid, uid, daemon, expected=prior)
                for name in ('publicationId', 'startOperationId'):
                    manager.require_not_archive_id(request[name])
                    require(manager.record(request[name]) is None
                            and not os.path.lexists(manager.state / 'startups' / (request[name] + '.json')), 'CONFLICT')
                manager.sender_admissions.require_capacity(handoff=request)
                manager.require_not_archive_id(request['handoffId'])
                owner, source, history, prepared = self.owner(request, pid, uid, daemon)
                issued = self.clock(); wall = int(time.time())
                value = dict(schema=1, purpose=HANDOFF_PURPOSE, request=dict(request),
                             requestTag=hmac.new(self.secret(), encode(request), hashlib.sha256).hexdigest(),
                             owner=owner, source=source, generation=history['generation'], historySha256=prepared['historySha256'],
                             nonce=secrets.token_hex(32), issuedBoottimeNs=issued, expiresBoottimeNs=issued + 900_000_000_000,
                             issuedAt=wall, expiresAt=wall + 900)
                value['receiptTag'] = hmac.new(self.secret(), HANDOFF_RECEIPT + encode(value), hashlib.sha256).hexdigest()
                parent.mkdir(mode=0o700, exist_ok=True); manager.directory(parent, private=True); manager.sync(manager.state)
                manager.atomic(parent / (request['handoffId'] + '.json'), encode(value), mode=0o400, no_replace=True)
                return dict(self.metadata(value), token=self.token(value))

    def read(self, request, pid, uid, daemon, *, token=False):
        fields(request, {'schema', 'action', 'handoffId'})
        require(type(request['schema']) is int and request['schema'] == 1
                and request['action'] == ('generation-handoff-token-read' if token else 'generation-handoff-read'), 'INVALID_ARGUMENT')
        require(uid == 0 or uid == daemon, 'FORBIDDEN')
        identity = operation_id(request['handoffId']); manager = self.manager
        with manager.lock(manager.state / 'admission.lock', False):
            manager.maintenance()
            with manager.lock(manager.store.path('/etc/kura/credentials/.provision.lock'), False):
                value = self.load(identity)
                if value is None:
                    return dict(schema=1, handoffId=identity, state='NOT_RECORDED', scope='ORIGINAL_AUTHORIZATION_ONLY')
                if token:
                    self.owner(value['request'], pid, uid, daemon, expected=value)
                result = self.metadata(value)
                if token:
                    result['token'] = self.token(value)
                return result

    @staticmethod
    def operation_request(value, *, start=False):
        return handoff_operation_request(value, start=start)

    def original(self, value, *, start=False):
        identity = value['request']['startOperationId' if start else 'publicationId']
        action = 'generation-core-start' if start else 'generation-publish'
        manager = self.manager
        with manager.lock(manager.state / 'admission.lock', False):
            manager.maintenance()
            record = manager.record(identity)
            require(record is None or record['action'] == action, 'CONFLICT')
            if record is not None:
                require(hmac.compare_digest(record['requestTag'], hmac.new(self.secret(),
                    encode(self.operation_request(value, start=start)), hashlib.sha256).hexdigest()), 'CONFLICT')
            return record

    def publication_matches(self, value, publication):
        request = value['request']
        require(publication['operationId'] == request['publicationId']
                and publication['preparationId'] == request['preparationId']
                and publication['verificationId'] == request['verificationId']
                and publication['historySha256'] == value['historySha256']
                and publication['source'] == value['source'] and publication['generation'] == value['generation']
                and publication['cohortSha256'] == request['expectedCohortSha256']
                and publication['stoppedWriter'] == {key: item for key, item in value['owner'].items() if key != 'uid'}, 'CONFLICT')

    @staticmethod
    def renewal_request(value, request):
        identity = operation_id(request.get('operationId')); digest(request.get('expectedPublicationSha256'))
        require(identity not in {value['request'][key] for key in
            ('handoffId','preparationId','verificationId','publicationId','startOperationId')}, 'CONFLICT')
        return dict(schema=1, action='generation-start-lease', operationId=identity,
            handoffId=value['request']['handoffId'], expectedPublicationSha256=request['expectedPublicationSha256'])

    def lease_record(self, value, identity):
        record = self.manager.record(operation_id(identity))
        if record is None: return None
        require(record['action'] == 'generation-start-lease' and record['intent']['handoffId'] == value['request']['handoffId'], 'CONFLICT')
        native = self.renewal_request(value, dict(operationId=identity,
            expectedPublicationSha256=record['intent']['expectedPublicationSha256']))
        require(hmac.compare_digest(record['requestTag'], self.manager.sender_admissions.tag(native)), 'CONFLICT')
        if record['state'] == 'SUCCEEDED':
            lease = record['response']
            try: validate_start_lease(lease, identity)
            except Refused: raise Failure('UNSAFE_JOURNAL') from None
            require(lease['grantSha256'] == hashlib.sha256(encode(value)).hexdigest()
                and lease['namespaceSha256'] == self.manager.gwt_namespace()['namespaceSha256']
                and lease['bootId'] == value['owner']['bootId']
                and all(lease[key] == value['request'][key] for key in ('handoffId','publicationId','startOperationId'))
                and hmac.compare_digest(lease['receiptTag'], hmac.new(self.secret(), START_LEASE_CONTEXT
                    + encode({key:item for key,item in lease.items() if key != 'receiptTag'}), hashlib.sha256).hexdigest()), 'UNSAFE_JOURNAL')
        return record

    def leases(self, value):
        result = []
        for path in self.manager.operations.iterdir():
            require(path.name.endswith('.json'), 'UNSAFE_JOURNAL')
            record = self.manager.record(path.name[:-5])
            if record['action'] == 'generation-start-lease' and record['intent']['handoffId'] == value['request']['handoffId']:
                result.append(self.lease_record(value, record['operationId']))
        return result

    def start_window(self, value):
        return any(row['state'] == 'SUCCEEDED' and row['response']['bootId'] == Path('/proc/sys/kernel/random/boot_id').read_text().strip()
            and row['response']['issuedBoottimeNs'] <= self.clock() <= row['response']['expiresBoottimeNs'] for row in self.leases(value))

    def renewal_preflight(self, value):
        manager = self.manager; request = value['request']; component = self.generations
        require(self.revocation(value) is None, 'HANDOFF_REVOKED')
        require(value['owner']['bootId'] == Path('/proc/sys/kernel/random/boot_id').read_text().strip(), 'OWNER_CHANGED')
        original = manager.record(request['publicationId'])
        require(original is not None and original['action'] == 'generation-publish' and original['state'] == 'SUCCEEDED'
            and hmac.compare_digest(original['requestTag'], manager.sender_admissions.tag(self.operation_request(value))), 'UNRESOLVED_OPERATION')
        publication = component.current(); self.publication_matches(value, publication)
        manager.sender_admissions.require_no_native(request['startOperationId'])
        require(not any(row['target']['operationId'] == request['startOperationId'] for row in manager.sender_admissions.records()), 'UNRESOLVED_OPERATION')
        manager.settled()
        _, metadata, _ = manager.generations(); cohort = manager.require_generation_cohort()
        require(metadata == publication['generation'] and cohort['cohortSha256'] == publication['cohortSha256']
            == request['expectedCohortSha256'], 'COHORT_CHANGED')
        component.check_legacy_agent(); component.dropin(generation_mode=True)
        uid = pwd.getpwnam('kurad').pw_uid
        require(value['owner']['uid'] == uid, 'OWNER_CHANGED')
        component.stopped(generation_mode=True, uid=uid)
        for path in manager.operations.iterdir():
            row = manager.record(path.name[:-5])
            require(row['action'] != 'generation-core-start' or row['response']['publicationId'] != request['publicationId'], 'START_ALREADY_AUTHORIZED')
        with manager.exclusive_writers() as locked:
            require((locked.st_dev, locked.st_ino) == (value['owner']['lockDevice'], value['owner']['lockInode']), 'UNSAFE_WRITER_STATE')
            component.stopped(generation_mode=True, uid=uid)
        return original['response']['publicationSha256']

    def lease_status(self, value):
        rows = self.leases(value)
        active = [row for row in rows if row['state'] == 'SUCCEEDED' and row['response']['issuedBoottimeNs'] <= self.clock()
            <= row['response']['expiresBoottimeNs'] and row['response']['bootId'] == Path('/proc/sys/kernel/random/boot_id').read_text().strip()]
        publication = None; valid = False
        try:
            with self.manager.lock(self.manager.store.path('/etc/kura/credentials/.provision.lock'), False):
                publication = self.renewal_preflight(value); valid = True
        except (Failure, Refused, OSError): pass
        latest = max(active, key=lambda row: row['response']['issuedBoottimeNs']) if active else None
        return dict(schema=1, state='START_LEASE_STATUS', scope='ORIGINAL_FIRST_START_ONLY',
            handoffId=value['request']['handoffId'], publicationId=value['request']['publicationId'],
            startOperationId=value['request']['startOperationId'], publicationSha256=publication,
            renewalOperationId=latest['operationId'] if latest and valid else None,
            windowOpen=bool(latest and valid), renewalAllowed=valid and not active and self.clock() > value['expiresBoottimeNs'])

    def renew_start(self, value, request):
        manager = self.manager; native = self.renewal_request(value, request); identity = native['operationId']
        with manager.sender_admissions.locked(), manager.lock(manager.state/'admission.lock', True):
            manager.maintenance()
            prior = self.lease_record(value, identity)
            if prior is not None:
                require(prior['intent']['expectedPublicationSha256'] == request['expectedPublicationSha256'], 'CONFLICT')
                return manager.public_record(prior)  # Never extend this original lease or retry its metadata intent.
            for path in (manager.state/'handoffs').iterdir():
                require(path.name.endswith('.json'), 'UNSAFE_JOURNAL')
                authority = self.load(operation_id(path.name[:-5]))
                require(identity not in {authority['request'][key] for key in
                    ('handoffId','preparationId','verificationId','publicationId','startOperationId')}, 'CONFLICT')
            manager.sender_admissions.require_no_native(identity)
            require(self.clock() > value['expiresBoottimeNs'] and not self.start_window(value), 'HANDOFF_WINDOW_OPEN')
            with manager.lock(manager.store.path('/etc/kura/credentials/.provision.lock'), False):
                published = self.renewal_preflight(value)
                require(published == request['expectedPublicationSha256'], 'CONFLICT')
                manager.journal_admission(native)
                issued = self.clock(); wall = int(time.time())
                lease = dict(schema=1, operationId=identity, action='generation-start-lease', state='SUCCEEDED',
                    purpose='yofc.kura.generation-start-lease.v1', scope='ORIGINAL_FIRST_START_ONLY',
                    handoffId=value['request']['handoffId'], publicationId=value['request']['publicationId'],
                    startOperationId=value['request']['startOperationId'], publicationSha256=published,
                    grantSha256=hashlib.sha256(encode(value)).hexdigest(), namespaceSha256=manager.gwt_namespace()['namespaceSha256'],
                    bootId=value['owner']['bootId'], issuedBoottimeNs=issued, expiresBoottimeNs=issued+900_000_000_000,
                    issuedAt=wall, expiresAt=wall+900, credentialsChanged=False, startRequested=False)
                lease['receiptTag'] = hmac.new(self.secret(), START_LEASE_CONTEXT+encode(lease), hashlib.sha256).hexdigest()
                record = dict(schema=1, operationId=identity, action='generation-start-lease',
                    requestTag=manager.sender_admissions.tag(native), intent={key:native[key] for key in ('handoffId','expectedPublicationSha256')},
                    state='INTENT', response=None)
                try:
                    manager.atomic(manager.operations/(identity+'.json'), encode(record), no_replace=True)
                    record.update(state='SUCCEEDED', response=lease)
                    manager.atomic(manager.operations/(identity+'.json'), encode(record))
                    return lease
                except (Failure, Refused, OSError): raise Failure('UNKNOWN') from None

    def command(self, request, pid, uid, daemon, recovery):
        command = request.get('command')
        require(command in ('info', 'publication-read', 'publish', 'continue', 'start-read', 'start',
              'revoke', 'revocation-read', 'start-renew', 'start-lease-read', 'start-lease-status'), 'INVALID_ARGUMENT')
        extra = {'expectedRecoveryReceiptSha256'} if command == 'continue' else {'operationId','expectedPublicationSha256'} if command == 'start-renew' else {'operationId'} if command == 'start-lease-read' else set()
        fields(request, {'schema', 'action', 'token', 'command'} | extra)
        require(type(request['schema']) is int and request['schema'] == 1
                and request['action'] == 'generation-handoff-command', 'INVALID_ARGUMENT')
        if command == 'continue':
            digest(request['expectedRecoveryReceiptSha256'])
        require(uid == 0 or uid == daemon or recovery is not None and uid == recovery, 'FORBIDDEN')
        if command in ('publish', 'continue', 'start', 'start-renew'):
            require(uid == 0 or recovery is not None and uid == recovery, 'FORBIDDEN')
        manager = self.manager
        if command == 'revoke':
            return self.revoke(request['token'], pid, uid, daemon, recovery)
        if command == 'start-renew' and uid != 0: manager.recovery_sender_owner(pid, uid)
        if command == 'start-lease-status':
            with manager.sender_admissions.locked(), manager.lock(manager.state/'admission.lock', False):
                manager.maintenance()
                return self.lease_status(self.authenticate(request['token']))
        with manager.lock(manager.state / 'admission.lock', False):
            manager.maintenance()
            value = self.authenticate(request['token'])
            if command == 'revocation-read': return self.revocation_read(value)
            if command == 'info': return self.metadata(value)
            if command == 'start-lease-read':
                record = self.lease_record(value, request['operationId'])
                return manager.public_record(record) if record else dict(schema=1, operationId=operation_id(request['operationId']),
                    state='NOT_RECORDED', scope='ORIGINAL_OPERATION_ONLY')
            if command in ('publish', 'continue', 'start', 'start-renew'):
                require(self.revocation(value) is None, 'HANDOFF_REVOKED')
        if command == 'start-renew': return self.renew_start(value, request)
        original = value['request']
        start = command in ('start', 'start-read')
        record = self.original(value, start=start)
        if command == 'publication-read' and record is not None:
            return self.generations.publication_read(dict(schema=1, action='generation-publication-read',
                                                          operationId=original['publicationId']))
        if command in ('publication-read', 'start-read') or record is not None and (
                command in ('publish', 'start') or record['state'] == 'SUCCEEDED'):
            return manager.public_record(record) if record is not None else dict(schema=1,
                operationId=original['startOperationId' if start else 'publicationId'], state='NOT_RECORDED',
                scope='ORIGINAL_OPERATION_ONLY')
        if command == 'continue':
            if record is None:
                return dict(schema=1, operationId=original['publicationId'], state='NOT_RECORDED', scope='ORIGINAL_OPERATION_ONLY')
            receipt = self.generations.recovery_receipt(original['publicationId'])
            if receipt is not None:
                self.publication_matches(value, receipt[1]['publication'])
            return self.generations.recover_publication(dict(schema=1, action='generation-publication-recover',
                operationId=original['publicationId'], expectedRecoveryReceiptSha256=request['expectedRecoveryReceiptSha256']))
        require(self.window_open(value) or command == 'start' and self.start_window(value), 'HANDOFF_EXPIRED')
        # The recorded authority is synced before a new key operation can be
        # admitted. Reading a grant never concludes a remote operation succeeded.
        manager.sync(manager.state / 'handoffs')
        if command == 'publish':
            return self.generations.request(self.operation_request(value), expected_owner=value['owner'])
        self.publication_matches(value, self.generations.current())
        return self.generations.request(self.operation_request(value, start=True), start=True, expected_owner=value['owner'])


def sys_platform_linux():
    # Kept local to this attested module; no environment-selected clock fallback.
    import sys
    return sys.platform == 'linux'


class ProviderStoreRewrap:
    """Stopped-Main rewrap with durable source bytes and an inode-bound successor."""
    LIMIT = 1024 * 1024
    CONTEXT = b'yofc-kura-provider-store-rewrap-v1\0'
    DIRECTORY = ('data',)
    TARGET = 'store.save'
    HISTORY = '/var/lib/kura-provider-rewrap'
    WORKER = 'ProviderStoreRewrap'
    HEAP = '96m'

    def __init__(self, manager, identity, namespace):
        self.manager = manager
        self.identity = operation_id(identity)
        self.namespace = digest(namespace)
        self.history = manager.store.path(self.HISTORY)
        self.slot = self.history / self.identity
        self.pending = manager.state / 'provider-rewrap-pending.json'

    def selection(self):
        return {}

    def check_profile(self, policy, core, locks):
        return {}

    def check_original(self, original):
        pass

    @staticmethod
    def identity_of(info):
        return dict(device=info.st_dev, inode=info.st_ino)

    def signed(self, fields, secret, phase):
        body = dict(fields, phase=phase)
        return encode(dict(body, tag=hmac.new(secret, self.CONTEXT + encode(body), hashlib.sha256).hexdigest()))

    def record(self, secret, phase):
        raw = self.manager.read(self.slot / (phase + '.json'), 4096)
        body = decode(raw)
        body.pop('phase')
        body.pop('tag')
        require(raw == self.signed(body, secret, phase) and body['schema'] == 1
                and body['operationId'] == self.identity and body['namespaceSha256'] == self.namespace
                and all(body[key] == value for key, value in self.selection().items()),
                'UNSAFE_PROVIDER_REWRAP')
        return body

    @contextlib.contextmanager
    def data_directory(self, home, account):
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        with contextlib.ExitStack() as stack:
            handle = os.open(home, flags)
            stack.callback(os.close, handle)
            opened = []
            for name in self.DIRECTORY:
                child = os.open(name, flags, dir_fd=handle)
                stack.callback(os.close, child)
                meta = os.fstat(child)
                require(stat.S_IMODE(meta.st_mode) == 0o700
                        and (meta.st_uid, meta.st_gid) == (account.pw_uid, account.pw_gid), 'UNSAFE_PROVIDER_STORE')
                opened.append((handle, name, meta))
                handle = child
            yield handle
            for parent, name, original in opened:
                require(os.path.samestat(original, os.stat(name, dir_fd=parent, follow_symlinks=False)),
                        'PROVIDER_STORE_CHANGED')

    def store_file(self, directory, name, account):
        def fingerprint(info):
            require(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
                    and (info.st_uid, info.st_gid) == (account.pw_uid, account.pw_gid)
                    and 0 < info.st_size <= self.LIMIT, 'UNSAFE_PROVIDER_STORE')
            return dict(self.identity_of(info), size=info.st_size, mtimeNs=info.st_mtime_ns, ctimeNs=info.st_ctime_ns)

        with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory), 'rb') as stream:
            before = fingerprint(os.fstat(stream.fileno()))
            require(not os.listxattr(stream.fileno()), 'REVIEW_PROVIDER_STORE_METADATA')
            raw = stream.read(self.LIMIT + 1)
            require(len(raw) == before['size'] and before == fingerprint(os.fstat(stream.fileno()))
                    == fingerprint(os.stat(name, dir_fd=directory, follow_symlinks=False)), 'PROVIDER_STORE_CHANGED')
        return raw, dict(before, sha256=hashlib.sha256(raw).hexdigest())

    def prepare(self, directory, account, binding, home, source, secret):
        manager = self.manager
        original, original_stamp = self.store_file(directory, self.TARGET, account)
        self.check_original(original_stamp)
        jar = home / 'libexec/key-recovery/kura-offline-recovery.jar'
        worker = subprocess.run(['/usr/bin/java', '-Xms16m', '-Xmx' + self.HEAP, '-XX:MaxMetaspaceSize=64m',
            '-XX:ActiveProcessorCount=1', '-XX:+DisableAttachMechanism', '-XX:+PerfDisableSharedMem',
            '-cp', str(jar), 'org.eclipse.kura.tools.recovery.' + self.WORKER,
            source['keySha256'], source['ringSha256']], input=original, capture_output=True, timeout=30,
            check=False, close_fds=True, cwd='/', env={'PATH': '/usr/bin:/bin', 'LANG': 'C'})
        candidate = worker.stdout
        require(worker.returncode == 0 and not worker.stderr and 0 < len(candidate) <= self.LIMIT,
                'PROVIDER_STORE_AUTHENTICATION_FAILED')
        if not os.path.lexists(self.history):
            self.history.mkdir(mode=0o700)
            manager.sync(self.history.parent)
        manager.directory(self.history, private=True)
        require(os.fstat(directory).st_dev == self.history.stat().st_dev, 'ATOMIC_PROVIDER_STORE_MOVE_UNAVAILABLE')
        with tempfile.TemporaryDirectory(prefix='.' + self.identity + '-', dir=self.history) as staging:
            private = Path(staging)
            manager.atomic(private / 'original.save', original, mode=0o400, no_replace=True)
            replacement_stamp = None
            if original != candidate:
                staged = private / 'replacement.save'
                manager.atomic(staged, candidate, no_replace=True)
                fd = os.open(staged, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
                try:
                    os.fchown(fd, account.pw_uid, account.pw_gid)
                    os.utime(fd, ns=(original_stamp['mtimeNs'], original_stamp['mtimeNs']))
                    os.fsync(fd)
                finally:
                    os.close(fd)
                base = os.open(private, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    _, replacement_stamp = self.store_file(base, staged.name, account)
                finally:
                    os.close(base)
            intent = dict(binding, original=original_stamp, replacement=replacement_stamp)
            manager.atomic(private / 'intent.json', self.signed(intent, secret, 'intent'), no_replace=True)
            require(self.store_file(directory, self.TARGET, account)[1] == original_stamp, 'PROVIDER_STORE_CHANGED')
            rename_no_replace(private, self.slot)
            manager.sync(self.history)
        return intent

    def finish(self, directory, account, intent, secret):
        manager = self.manager
        raw = manager.read(self.slot / 'original.save', self.LIMIT)
        require(hashlib.sha256(raw).hexdigest() == intent['original']['sha256'], 'ORIGINAL_PROVIDER_STORE_CHANGED')
        pending = encode(dict(schema=1, operationId=self.identity,
                              intentSha256=hashlib.sha256(self.signed(intent, secret, 'intent')).hexdigest()))
        manager.settled(provider_rewrap_intent=pending)
        result_path = self.slot / 'completed.json'
        replacement = intent['replacement']
        if os.path.lexists(result_path):
            result = self.record(secret, 'completed')
            require(os.path.lexists(self.pending), 'PROVIDER_REWRAP_ALREADY_COMPLETED')
            current = self.store_file(directory, self.TARGET, account)[1]
            expected = intent['original'] if replacement is None else dict(replacement, ctimeNs=current['ctimeNs'])
            require(current == expected and result['intentSha256'] == decode(pending)['intentSha256']
                    and result['currentSha256'] == current['sha256'], 'UNSAFE_PROVIDER_REWRAP')
        else:
            if not os.path.lexists(self.pending):
                manager.atomic(self.pending, pending, no_replace=True)
            current = self.store_file(directory, self.TARGET, account)[1]
            if replacement is None:
                require(current == intent['original'], 'PROVIDER_STORE_CHANGED')
            else:
                with contextlib.ExitStack() as stack:
                    base = os.open(self.slot, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                    stack.callback(os.close, base)
                    if current == intent['original']:
                        stage = self.store_file(base, 'replacement.save', account)[1]
                        require(stage == replacement, 'STAGED_PROVIDER_STORE_CHANGED')
                        os.replace('replacement.save', self.TARGET, src_dir_fd=base, dst_dir_fd=directory)
                        current = self.store_file(directory, self.TARGET, account)[1]
                    # A crash after rename can only conclude from the original staged inode.
                    require(not os.path.lexists(self.slot / 'replacement.save')
                            and current == dict(replacement, ctimeNs=current['ctimeNs']), 'PROVIDER_STORE_CHANGED')
                    os.fsync(directory)
                    os.fsync(base)
            result = dict(schema=1, state='SUCCEEDED', operationId=self.identity, namespaceSha256=self.namespace,
                          intentSha256=decode(pending)['intentSha256'], publicationId=intent['publicationId'],
                          originalSha256=intent['original']['sha256'], currentSha256=current['sha256'],
                          changed=replacement is not None, **self.selection())
            manager.atomic(result_path, self.signed(result, secret, 'completed'), no_replace=True)
        require(manager.read(self.pending, 4096) == pending, 'UNSAFE_PROVIDER_REWRAP')
        self.pending.unlink()
        manager.sync(manager.state)
        return result

    def run(self, action):
        require(action in ('apply', 'continue', 'read'))
        manager = self.manager
        policy = Lifecycle(manager.root, manager.owner)
        with contextlib.ExitStack() as locks:
            if action != 'read':
                locks.enter_context(policy.recovery_locked())
            locks.enter_context(manager.lock(manager.state / 'admission.lock', action != 'read'))
            manager.require_namespace(dict(expectedNamespaceSha256=self.namespace))
            secret = manager.read(manager.state / 'journal.key', 32)
            if action == 'read':
                if os.path.lexists(self.slot / 'completed.json'):
                    return self.record(secret, 'completed')
                if os.path.lexists(self.slot):
                    self.record(secret, 'intent')
                    return dict(schema=1, operationId=self.identity, namespaceSha256=self.namespace, state='UNKNOWN')
                raise Failure('NOT_FOUND')
            manager.maintenance()
            require(os.path.lexists(self.slot) == (action == 'continue'), 'PROVIDER_REWRAP_ID_CONFLICT')
            if action == 'apply':
                manager.settled()
            locks.enter_context(manager.lock(manager.store.path('/etc/kura/credentials/.provision.lock'), False))
            policy.no_overrides()
            policy.check_pending_keystore_passwords()
            core, cohort = manager.generation_component()
            profile = self.check_profile(policy, core, locks)
            publication = core.current()
            _, _, _, generation, _, source = manager.generation_source()
            require(generation == publication['generation'], 'COHORT_CHANGED')
            core.require_start(source, cohort)
            account = pwd.getpwnam('kurad')
            locks.enter_context(manager.exclusive_writers())
            unit = core.unit(generation_mode=True)
            require(unit['ActiveState'] == 'inactive' and unit['MainPID'] == unit['ControlPID'] == '0'
                    and core.cgroup_empty(), 'CORE_NOT_STOPPED')
            core.no_foreign_processes(account.pw_uid)
            home = manager.store.path('/opt/eclipse/kura').resolve(strict=True)
            directory = locks.enter_context(self.data_directory(home, account))
            binding = dict(schema=1, operationId=self.identity, namespaceSha256=self.namespace,
                           publicationId=publication['operationId'], cohortSha256=cohort['cohortSha256'],
                           data=self.identity_of(os.fstat(directory)), **source, **self.selection(), **profile)
            if action == 'apply':
                intent = self.prepare(directory, account, binding, home, source, secret)
            else:
                intent = self.record(secret, 'intent')
                require(all(key in intent and intent[key] == value for key, value in binding.items())
                        and intent.get('agentState') == binding.get('agentState'), 'PROVIDER_REWRAP_INPUT_CHANGED')
            return self.finish(directory, account, intent, secret)


class SnapshotRewrap(ProviderStoreRewrap):
    LIMIT = (32 * 1024 * 1024 // 3 + 1) * 4 + 128
    CONTEXT = b'yofc-kura-snapshot-rewrap-v1\0'
    DIRECTORY = ('user', 'snapshots')
    HISTORY = '/var/lib/kura-snapshot-rewrap'
    WORKER = 'SnapshotRewrap'
    HEAP = '384m'

    def __init__(self, manager, identity, namespace, snapshot, expected_source=None):
        super().__init__(manager, identity, namespace)
        require(re.fullmatch(r'[1-9][0-9]{0,18}', snapshot) is not None and int(snapshot) <= 2**63 - 1)
        self.snapshot = snapshot
        self.TARGET = f'snapshot_{snapshot}.xml'
        self.expected_source = digest(expected_source) if expected_source is not None else None

    def selection(self):
        return dict(snapshotId=self.snapshot)

    @staticmethod
    def native_unit(core):
        raw = core.command((*SYSTEMCTL, 'show', NATIVE_AGENT, '--all',
                            '--property=' + ','.join(NATIVE_AGENT_PROPERTIES)))
        rows = raw.splitlines()
        require(len(rows) == len(NATIVE_AGENT_PROPERTIES) and all('=' in row for row in rows),
                'AGENT_GENERATION_UNAVAILABLE')
        unit = dict(row.split('=', 1) for row in rows)
        require(set(unit) == set(NATIVE_AGENT_PROPERTIES), 'AGENT_GENERATION_UNAVAILABLE')
        return unit

    @staticmethod
    @contextlib.contextmanager
    def agent_lock(path, owner, *, setup=False, package=False):
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
        if setup:
            flags |= os.O_CREAT
        if package:
            flags = (flags & ~os.O_RDONLY) | os.O_RDWR
        fd = os.open(path, flags, 0o600)
        try:
            meta = os.fstat(fd)
            mode = (0o640, 0o600) if package else (0o600,)
            require(stat.S_ISREG(meta.st_mode) and meta.st_uid == owner and meta.st_nlink == 1
                    and stat.S_IMODE(meta.st_mode) in mode and meta.st_size == 0,
                    'AGENT_GENERATION_UNAVAILABLE')
            try:
                lock = fcntl.lockf if package else fcntl.flock
                lock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EAGAIN):
                    raise
                raise Failure('AGENT_WRITERS_ACTIVE') from None
            require(os.path.samestat(meta, path.lstat()), 'AGENT_GENERATION_UNAVAILABLE')
            yield meta
        finally:
            os.close(fd)

    @staticmethod
    def agent_directory(path, uid, gid):
        meta = path.lstat()
        require(stat.S_ISDIR(meta.st_mode) and stat.S_IMODE(meta.st_mode) == 0o700
                and (meta.st_uid, meta.st_gid) == (uid, gid), 'AGENT_GENERATION_UNAVAILABLE')
        return meta

    def require_agent_history_unreferenced(self, state, uid, gid):
        # Old restore plans and receipts bind the complete inventory, not just their target.
        require(not os.path.lexists(state / 'ordinary-boot'), 'SNAPSHOT_HISTORY_REFERENCED')
        history = state / 'recovery'
        if not os.path.lexists(history):
            return
        self.agent_directory(history, uid, gid)
        for path in history.iterdir():
            require(path.name in ('staging', 'backups', 'receipts'), 'SNAPSHOT_HISTORY_REFERENCED')
            self.agent_directory(path, uid, gid)
            require(next(path.iterdir(), None) is None, 'SNAPSHOT_HISTORY_REFERENCED')

    @staticmethod
    def check_agent_process(policy, unit, binary, state, lock, uid):
        require(unit['Job'] == '' and unit['ControlPID'] == '0'
                and unit['ActiveState'] in ('active', 'inactive'), 'AGENT_GENERATION_UNAVAILABLE')
        if unit['ActiveState'] == 'inactive':
            require(unit['MainPID'] == '0', 'AGENT_GENERATION_UNAVAILABLE')
            return
        pid = unit['MainPID']
        group = '/system.slice/' + NATIVE_AGENT
        require(re.fullmatch('[1-9][0-9]{0,9}', pid) is not None and int(pid) > 1
                and unit['ControlGroup'] == group and re.fullmatch('[0-9a-f]{32}', unit['InvocationID'])
                and unit['InvocationID'] != '0' * 32, 'AGENT_GENERATION_UNAVAILABLE')
        proc = policy.path('/proc/' + pid)
        process_state = proc / 'root' / NATIVE_AGENT_STATE.lstrip('/')
        environment = (proc / 'environ').read_bytes().split(b'\0')
        expected = {b'AGENT_RUNTIME_IDENTITY=' + NATIVE_AGENT_IDENTITY.encode(),
                    b'AGENT_STATE_DB=' + (NATIVE_AGENT_STATE + '/results.sqlite').encode()}
        selected = {value for value in environment
                    if value.split(b'=', 1)[0] in (b'AGENT_RUNTIME_IDENTITY', b'AGENT_STATE_DB')}
        require(proc.stat().st_uid == uid and os.path.samestat((proc / 'exe').stat(), binary)
                and os.path.samestat(process_state.stat(), state)
                and os.path.samestat((process_state / 'system-change.lock').stat(), lock)
                and (proc / 'cgroup').read_text().splitlines() == ['0::' + group]
                and selected == expected, 'AGENT_GENERATION_UNAVAILABLE')

    def check_native_agent(self, policy, core, locks):
        path = policy.path
        owner = self.manager.owner
        vendor = path(NATIVE_AGENT_UNIT)
        profile_paths = (NATIVE_AGENT_CONFIG, '/etc/kura-management-runtime', NATIVE_AGENT_ADMIN, NATIVE_AGENT_STATE)

        # Hold the dpkg backend lock even for an absent Agent. The setup lock
        # covers direct native administration outside package maintenance.
        package_lock = path('/var/lib/dpkg/lock')
        policy.directory(package_lock.parent)
        locks.enter_context(self.agent_lock(package_lock, owner, package=True))
        locks.enter_context(self.agent_lock(path(NATIVE_AGENT_LOCK), owner, setup=True))
        unit = self.native_unit(core)
        if unit['LoadState'] == 'not-found':
            require(not any(os.path.lexists(path(name)) for name in (*profile_paths, NATIVE_AGENT_UNIT)),
                    'AGENT_GENERATION_UNAVAILABLE')
            return {}

        require(unit['LoadState'] == 'loaded' and unit['Id'] == NATIVE_AGENT
                and unit['User'] == NATIVE_AGENT_ACCOUNT and unit['Group'] == NATIVE_AGENT_GROUP
                and unit['FragmentPath'] == NATIVE_AGENT_UNIT and unit['NeedDaemonReload'] == 'no'
                and unit['DropInPaths'] in ('', CONTAINER_ADAPTER_DROPIN), 'AGENT_GENERATION_UNAVAILABLE')
        if unit['DropInPaths']:
            policy.check_container_adapter()
        require(hashlib.sha256(policy.read(vendor, 4096, private=False)).hexdigest() == NATIVE_AGENT_UNIT_SHA,
                'AGENT_GENERATION_UNAVAILABLE')
        if not any(os.path.lexists(path(name)) for name in profile_paths):
            require(unit['ActiveState'] == 'inactive' and unit['MainPID'] == unit['ControlPID'] == '0'
                    and unit['Job'] == '', 'AGENT_GENERATION_UNAVAILABLE')
            return {}

        identity_raw = policy.read(path(NATIVE_AGENT_IDENTITY), 8192, private=False)
        try:
            identity = decode(identity_raw)
        except Failure as error:
            raise Failure('AGENT_GENERATION_UNAVAILABLE') from error
        account = pwd.getpwnam(NATIVE_AGENT_ACCOUNT)
        gid = grp.getgrnam(NATIVE_AGENT_GROUP).gr_gid
        binary_sha = identity.get('binarySha256')
        require(all(type(identity.get(name)) is int for name in ('schemaVersion', 'uid', 'gid'))
                and identity['schemaVersion'] == 1 and identity.get('profile') == 'native-nonroot-v1'
                and identity.get('user') == NATIVE_AGENT_ACCOUNT
                and identity['uid'] == account.pw_uid > 0 and identity['gid'] == gid > 0
                and identity.get('stateDirectory') == NATIVE_AGENT_STATE
                and identity.get('unitSha256') == NATIVE_AGENT_UNIT_SHA
                and isinstance(binary_sha, str) and binary_sha in NATIVE_AGENT_PROGRAM_SHAS,
                'AGENT_GENERATION_UNAVAILABLE')
        admin = path(NATIVE_AGENT_ADMIN)
        initialized = policy.read(admin / 'initialization.json', 8192)
        try:
            initialization = decode(initialized)
        except Failure as error:
            raise Failure('AGENT_GENERATION_UNAVAILABLE') from error
        require(initialization.get('identity') == identity
                and not any(os.path.lexists(admin / name) for name in NATIVE_AGENT_PENDING),
                'AGENT_GENERATION_UNAVAILABLE')
        program = path(NATIVE_AGENT_PROGRAM)
        binary = program.lstat()
        require(hashlib.sha256(policy.read(program, 24 * 1024 * 1024, private=False)).hexdigest()
                == binary_sha and os.path.samestat(binary, program.lstat()),
                'AGENT_GENERATION_UNAVAILABLE')
        state_path = path(NATIVE_AGENT_STATE)
        state = self.agent_directory(state_path, account.pw_uid, gid)
        lock = locks.enter_context(self.agent_lock(state_path / 'system-change.lock', account.pw_uid))
        require(lock.st_gid == gid and os.path.samestat(state, state_path.lstat()), 'AGENT_GENERATION_UNAVAILABLE')
        self.check_agent_process(policy, unit, binary, state, lock, account.pw_uid)
        require(self.native_unit(core) == unit, 'AGENT_GENERATION_UNAVAILABLE')
        self.require_agent_history_unreferenced(state_path, account.pw_uid, gid)
        return {'agentState': dict(directory=self.identity_of(state), lock=self.identity_of(lock),
                                   profileSha256=hashlib.sha256(identity_raw).hexdigest())}

    def check_profile(self, policy, core, locks):
        core.check_legacy_agent()
        protected = ('/etc/kura/ordinary-boot-policy.json', '/var/lib/kura-management-agent',
                     '/var/lib/kura-key-recovery/pending.json')
        require(not any(os.path.lexists(policy.path(path)) for path in protected), 'SNAPSHOT_HISTORY_REFERENCED')
        try:
            profile = self.check_native_agent(policy, core, locks)
        except (OSError, Refused, KeyError, ValueError) as error:
            raise Failure('AGENT_GENERATION_UNAVAILABLE') from error
        # Setup may have been in progress before the native locks were taken.
        core.check_legacy_agent()
        require(not any(os.path.lexists(policy.path(path)) for path in protected), 'SNAPSHOT_HISTORY_REFERENCED')
        return profile

    def check_original(self, original):
        require(original['sha256'] == self.expected_source, 'SNAPSHOT_SOURCE_CHANGED')
