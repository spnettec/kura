#!/usr/bin/env python3
# SPDX-License-Identifier: EPL-2.0
"""Publish a staged Core snapshot under the original retired network writer's authority."""
from contextlib import contextmanager
import fcntl
import grp
import ipaddress
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from xml.etree import ElementTree as ET

from kura_key_service import Failure, digest, encode, fields, rename_no_replace, require
from kura_recovery_main_command import Controller
from kura_snapshot_publication import SnapshotPublication
import kura_recovery_launch as launch


WRITER = Path('/var/lib/kura-management-nm-writer')
AGENT = '/usr/bin/yofc-management-agent'
NS = '{http://eurotech.com/esf/2.0}'
PID = 'org.eclipse.kura.net.admin.NetworkConfigurationService'
STABLE = ('operationId', 'matrixOperationId', 'matrixReceiptSha256', 'profileIntentSha256',
          'originalInverseSha256', 'retirementSha256', 'writerRoot')


def signature(value):
    return launch.digest(launch.canonical(value))


def operation(value):
    require(str(uuid.UUID(value)) == value and uuid.UUID(value).int > 0)
    return value


def one(items):
    items = list(items)
    require(len(items) == 1, 'NM_PROJECTION_UNSUPPORTED')
    return items[0]


def manual(settings):
    ip = dict(settings['ipv4'])
    require(ip['method'] == {'type': 's', 'data': 'manual'}, 'NM_PROJECTION_UNSUPPORTED')
    addresses = ip.pop('address-data')
    require(addresses['type'] == 'aa{sv}', 'NM_PROJECTION_UNSUPPORTED')
    row = one(addresses['data'])
    fields(row, {'address', 'prefix'})
    require(row['address']['type'] == 's' and row['prefix']['type'] == 'u'
            and type(row['prefix']['data']) is int, 'NM_PROJECTION_UNSUPPORTED')
    value = ipaddress.IPv4Interface((row['address']['data'], row['prefix']['data']))
    if 'addresses' in ip:
        legacy = ip.pop('addresses')
        gateway = ip.get('gateway', {}).get('data', '0.0.0.0')
        require(legacy == {'type': 'aau', 'data': [[int.from_bytes(value.ip.packed, sys.byteorder),
                value.network.prefixlen, int.from_bytes(ipaddress.IPv4Address(gateway).packed, sys.byteorder)]]},
                'NM_PROJECTION_UNSUPPORTED')
    if ip.get('dns') == {'type': 'au', 'data': []}:
        del ip['dns']
    return value, settings | {'ipv4': ip}


def require_projection(source, candidate, action):
    """All non-address settings and all other Core properties must survive the handback."""
    def xml(raw):
        require(b'<!DOCTYPE' not in raw.upper() and len(raw) <= launch.MAX_SNAPSHOT, 'INVALID_SNAPSHOT')
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
        return ET.fromstring(raw, parser)
    old = xml(source)
    new = xml(candidate)
    config = one(c for c in old.findall(NS + 'configuration') if c.get('pid') == PID)
    props = one(config.findall(NS + 'properties'))
    names = set()
    changed = []
    for row in action['profiles']:
        dev = row['interface']
        require(re.fullmatch(r'[a-zA-Z0-9_.-]{1,15}', dev) and dev not in names, 'NM_PROJECTION_UNSUPPORTED')
        names.add(dev)
        before, after = None, None
        for previous, wanted in [('sourceSettings', 'settings'), ('sourceApplied', 'applied')]:
            a, left = manual(row[previous])
            b, right = manual(row[wanted])
            require(left == right and (before is None or (before, after) == (a, b)), 'NM_PROJECTION_UNSUPPORTED')
            before, after = a, b
        def scalar(suffix):
            prop = one(p for p in props.findall(NS + 'property') if p.get('name') == f'net.interface.{dev}.config.{suffix}')
            require(prop.get('array') == 'false' and prop.get('encrypted') == 'false', 'NM_PROJECTION_UNSUPPORTED')
            return one(prop.findall(NS + 'value'))
        require(scalar('dhcpClient4.enabled').text == 'false' and scalar('ip4.status').text in
                ('netIPv4StatusEnabledLAN', 'netIPv4StatusEnabledWAN'), 'NM_PROJECTION_UNSUPPORTED')
        for key, prev, target in [('address', str(before.ip), str(after.ip)),
                                  ('prefix', str(before.network.prefixlen), str(after.network.prefixlen))]:
            element = scalar('ip4.' + key)
            require(element.text == prev, 'NM_SNAPSHOT_SOURCE_CHANGED')
            if prev != target:
                element.text = target
                changed.append(f'net.interface.{dev}.config.ip4.{key}')
    require(bool(changed) and ET.tostring(old) == ET.tostring(new), 'NM_SNAPSHOT_PROJECTION_MISMATCH')
    return sorted(changed)


class Handback(SnapshotPublication):
    def __init__(self, recovery, parent, matrix, restore):
        super().__init__(Controller(recovery))
        self.parent = operation(parent)
        self.matrix = operation(matrix)
        require(launch.IDENTITY.fullmatch(restore))
        self.restore = restore
        self.folder = self.manager.state / 'nm-handbacks' / self.parent

    def record(self, name):
        path = self.folder / (name + '.json')
        if not os.path.lexists(path):
            return None
        self.manager.directory(self.folder.parent, private=True)
        self.manager.directory(self.folder, private=True)
        value = json.loads(self.manager.read(path, 65536))
        require(value['restoreId'] == self.restore and value['operationId'] == self.parent
                and value['matrixId'] == self.matrix and value['systemRoot'] == launch.root_identity(self.lifecycle.root),
                'CONFLICT')
        return value

    def save(self, name, data):
        self.manager.atomic(self.folder / (name + '.json'), encode(data), no_replace=True)

    def records(self):
        intent, ready, receipt = (self.record(key) for key in ('intent', 'ready', 'receipt'))
        if intent is None:
            require(ready is None and receipt is None, 'CONFLICT')
            return None, None, None
        require(intent['state'] == 'NM_HANDBACK_INTENT' and signature(intent['review']) == intent['approvalSha256']
                and intent['review']['restoreId'] == self.restore and intent['review']['operationId'] == self.parent
                and intent['review']['matrixId'] == self.matrix and intent['review']['systemRoot'] == intent['systemRoot']
                and intent['directory'] == intent['review']['directory'], 'CONFLICT')
        launch.snapshot_number(intent['snapshotId'])
        if ready is None:
            require(receipt is None, 'CONFLICT')
        else:
            require(ready == intent | {'state':'NM_HANDBACK_READY', 'file':ready['file']}, 'CONFLICT')
            if receipt:
                require(receipt == ready | {'state':'NM_HANDBACK_PUBLISHED'}, 'CONFLICT')
        return intent, ready, receipt

    def paths(self, identity, number):
        launch.snapshot_number(number)
        return self.directory / ('.nm-handback-' + self.parent + '.pending'), self.directory / f'snapshot_{number}.xml'

    def source(self, fd, token):
        result = subprocess.run([AGENT, 'native-nm-startup', self.parent, 'retired-handback-source-fd',
                                 self.matrix, str(fd)], cwd='/', env={'PATH':'/usr/sbin:/usr/bin:/sbin:/bin','LC_ALL':'C'},
                                group=grp.getgrnam('kura-management').gr_gid, extra_groups=[], pass_fds=(fd,),
                                input=token, capture_output=True, timeout=65)
        require(result.returncode == 0 and len(result.stdout) <= 8192, 'NM_HANDBACK_SOURCE_REFUSED')
        proof = json.loads(result.stdout)
        claimed = proof.pop('sourceProofSha256')
        require(signature(proof) == claimed and proof['state'] == 'RETIRED_HANDBACK_SOURCE_VERIFIED'
                and proof['ownerGrant'] is False and proof['operationId'] == self.parent
                and proof['matrixOperationId'] == self.matrix, 'NM_HANDBACK_SOURCE_REFUSED')
        return proof | {'sourceProofSha256':claimed}

    def image(self, path):
        stat = path.lstat()
        data = launch.read(path, self.core.pw_uid, self.core.pw_gid, 0o600, launch.MAX_SNAPSHOT)
        require(os.path.samestat(stat, path.lstat()), 'CONFLICT')
        return {'name':path.name,'file':launch.root_identity(path),'size':len(data),'sha256':launch.digest(data)}

    def catalog(self, skip=None):
        rows = []
        for p in self.directory.glob('snapshot_*.xml'):
            launch.snapshot_number(p.name[9:-4])
            if p != skip:
                rows.append(self.image(p))
        return sorted(rows, key=lambda row: int(row['name'][9:-4]))

    def xml_source(self, path, plan, mode, sha):
        if mode == 'plain':
            if path.name == launch.SNAPSHOT and path.parent.name == self.restore:
                data = launch.read(path, 0, self.core.pw_gid, 0o440, launch.MAX_SNAPSHOT)
            else:
                data = launch.read(path, self.core.pw_uid, self.core.pw_gid, 0o600, launch.MAX_SNAPSHOT)
            require(launch.digest(data) == sha, 'CONFLICT')
            return data
        return self.convert(path, plan | {'mode':mode,'snapshotSha256':sha}, 'plain')

    def observation(self, intent, ready, receipt):
        if receipt:
            return receipt
        if intent is None:
            return {'state':'NM_HANDBACK_ABSENT'}
        if ready is not None:
            current = self.observed(self.restore, intent, ready)
            if current['state'] == 'ORDINARY_SNAPSHOT_PUBLISHED_UNCONFIRMED':
                return ready | {'state':'NM_HANDBACK_PUBLISHED_UNCONFIRMED'}
            if current['state'] == 'NM_HANDBACK_READY':
                return ready
        return intent | {'state':'NM_HANDBACK_UNKNOWN'}

    def run(self, action, expected=None):
        manager = self.manager
        if action == 'status':
            with manager.lock(manager.state / 'admission.lock', False):
                return self.observation(*self.records())
        token = sys.stdin.buffer.read(1025)
        require(0 < len(token) <= 1024)
        with self.lock() as fd:
            proof = self.source(fd, token)
            with manager.lock(manager.state / 'admission.lock', True):
                manager.maintenance()
                manager.settled()
                component, cohort = manager.generation_component()
                with manager.lock(manager.store.path('/etc/kura/credentials/.provision.lock'), False):
                    with manager.exclusive_writers():
                        return self.locked(action, expected, fd, token, proof, component, cohort)

    @contextmanager
    def lock(self):
        fd = os.open(WRITER / 'system-change.lock', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield fd
        finally:
            os.close(fd)

    def locked(self, action, expected, lock, token, proof, component, cohort):
        ctl = self.controller
        path, plan = ctl.projection(self.restore)
        require(ctl.inspect(path, plan)['state'] == 'MAIN_LAUNCH_PREPARED'
                and not os.path.lexists(ctl.base / launch.SELECTION), 'MAIN_SELECTION_EXISTS')
        ctl.verify_guarded_credential(plan, cohort)
        ctl.ensure_stopped(component, plan['ringSha256'] is not None)
        policy, policy_sha = self.policy(plan)
        directory = self.directory_identity()
        intent, ready, receipt = self.records()
        if action == 'continue':
            require(intent and intent['approvalSha256'] == expected and not receipt, 'CONFLICT')
        else:
            require(intent is None, 'NM_HANDBACK_EXISTS')
        target = self.paths(self.restore, intent['snapshotId'])[1] if intent else None
        observed = self.observation(intent, ready, receipt)
        committed = observed['state'] == 'NM_HANDBACK_PUBLISHED_UNCONFIRMED'
        if intent:
            require(committed or observed['state'] == 'NM_HANDBACK_READY', 'UNKNOWN')
        catalog = self.catalog(target if committed else None)
        require(catalog, 'CONFLICT')
        old = catalog[-1]
        source = self.xml_source(self.directory / old['name'], plan, policy, old['sha256'])
        candidate = self.xml_source(path / launch.SNAPSHOT, plan, plan['mode'], plan['snapshotSha256'])
        archive = self.lifecycle.read(WRITER / 'nm/history' / (self.matrix + '.profile.intent.json'), limit=1<<20)
        require(launch.digest(archive) == proof['profileIntentSha256'], 'NM_HANDBACK_SOURCE_REFUSED')
        changes = require_projection(source, candidate, json.loads(archive))
        review = dict(schema=1, restoreId=self.restore, operationId=self.parent, matrixId=self.matrix,
                      systemRoot=plan['root'],directory=directory,base=old,catalogSha256=signature(catalog),
                      policySha256=policy_sha,planSha256=signature(plan),candidateSha256=plan['snapshotSha256'],
                      changes=changes,network=proof)
        if action == 'review':
            return review | {'reviewSha256':signature(review)}
        if intent:
            original = intent['review']
            require(review | {'network':original['network']} == original and
                    all(proof[key] == original['network'][key] for key in STABLE), 'CONFLICT')
            if not committed:
                require(proof == original['network'], 'CONFLICT')
        else:
            require(action == 'publish' and signature(review) == expected, 'CONFLICT')
        fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            met = os.fstat(fd)
            require(directory == {'device':str(met.st_dev),'inode':str(met.st_ino)}, 'CONFLICT')
            if not intent:
                number = str(time.time_ns() // 1_000_000)
                require(launch.snapshot_number(number) > self.latest(), 'SNAPSHOT_CLOCK_BEHIND')
                pending, target = self.paths(self.restore, number)
                require(not os.path.lexists(pending) and not os.path.lexists(target), 'CONFLICT')
                staged = path / launch.SNAPSHOT
                if policy == plan['mode']:
                    payload = launch.read(staged, 0, self.core.pw_gid, 0o440, launch.MAX_SNAPSHOT)
                    require(len(payload) == plan['size'] and launch.digest(payload) == plan['snapshotSha256'],
                            'NM_HANDBACK_CANDIDATE_CHANGED')
                else:
                    payload = self.convert(staged, plan, policy)
                require(self.source(lock, token) == proof and self.catalog() == catalog, 'CONFLICT')
                intent = dict(schema=1,systemRoot=plan['root'],restoreId=self.restore,operationId=self.parent,
                              matrixId=self.matrix, state='NM_HANDBACK_INTENT', review=review, approvalSha256=expected,
                              snapshotId=number, publishedSha256=launch.digest(payload),publishedSize=len(payload),
                              publishedMode=policy,directory=directory)
                for parent in (self.folder.parent, self.folder):
                    if not os.path.lexists(parent):
                        parent.mkdir(mode=0o700)
                        self.lifecycle.sync(parent.parent)
                    self.manager.directory(parent, private=True)
                self.save('intent', intent)
                self.write_pending(fd, pending.name, path / launch.SNAPSHOT, payload)
                ready = intent | {'state':'NM_HANDBACK_READY','file':self.fingerprint(pending, intent)}
                self.save('ready', ready)
            pending, target = self.paths(self.restore, intent['snapshotId'])
            require(self.source(lock, token) == proof and self.directory_identity() == directory
                    and self.catalog(target if committed else None) == catalog, 'CONFLICT')
            if not committed:
                require(self.fingerprint(pending, intent) == ready['file']
                        and self.latest() < int(intent['snapshotId']), 'CONFLICT')
                rename_no_replace(pending.name, target.name, directory_fd=fd)
            os.fsync(fd)
            require(self.source(lock, token) == proof, 'NM_HANDBACK_SOURCE_CHANGED')
            require(self.fingerprint(target, intent) == ready['file'] and self.latest() == int(intent['snapshotId'])
                    and self.directory_identity() == directory and self.catalog(target) == catalog, 'CONFLICT')
            result = ready | {'state':'NM_HANDBACK_PUBLISHED'}
            self.save('receipt', result)
            return result
        finally:
            os.close(fd)


def command(recovery, action, args):
    require(action in ('review','publish','continue','status') and len(args) == 3 + int(action in ('publish','continue')))
    restore, parent, matrix, *approval = args
    if approval:
        digest(approval[0])
    try:
        return Handback(recovery, parent, matrix, restore).run(action, approval[0] if approval else None)
    except (KeyError, TypeError, ValueError, ET.ParseError):
        raise Failure('NM_HANDBACK_INVALID_SOURCE') from None
