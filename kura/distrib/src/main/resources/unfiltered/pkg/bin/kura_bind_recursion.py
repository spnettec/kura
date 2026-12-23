# SPDX-License-Identifier: EPL-2.0
"""Maintain only the standalone Debian BIND root include, never named.conf."""
import fcntl
from ipaddress import ip_address
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import tempfile

if __name__ == '__main__':
    sys.path.insert(0, '/usr/libexec/kura-bind-service')
import kura_bind_service as broker
from kura_modem_cohort import protected, snapshot, stamp

config = broker.configuration
STATE = Path('/var/lib/kura-bind-recursion')
DISABLED = Path('/etc/kura/bind-recursion.disabled')
# Exact, previously issued site snippets (IPv4 hints and the IPv4 mirror).
LEGACY = frozenset(('d1e9faf813f0071ee20c9ea6635145a372f312a9d66be17701f5d1cdd51b57ec',
                    'cf3c78a55c8693255cc8a19f13b01b1f6a96269a6871a96ab579dc87451b3c60'))
# BIND 9.20 _default_iana_root_zone_primaries. Keep both families on dual
# stack using BIND's own list. Single-family views must not attempt the other
# family's transfers. DNSSEC verification remains BIND's responsibility.
SOURCES = {
    4: ('192.0.32.132', '192.0.47.132', '170.247.170.2', '192.33.4.12',
        '192.5.5.241', '192.112.36.4', '193.0.14.129'),
    6: ('2620:0:2d0:202::132', '2620:0:2830:202::132', '2801:1b8:10::b',
        '2001:500:2::c', '2001:500:2f::f', '2001:500:12::d0d', '2001:7fd::1'),
}
HINT = re.compile(rb'zone\s+"\."\s*(?:IN\s*)?\{\s*type\s+hint\s*;\s*'
                  rb'file\s+"/usr/share/dns/root.hints"\s*;\s*\}\s*;')
FAMILIES = ('ipv4', 'ipv6', 'dual')


class Unmanaged(Exception):
    """Leave an unsupported resolver alone."""


def expect(condition, message):
    if not condition:
        raise Unmanaged(message)


def usable(route, family):
    if (route.get('type', 'unicast') != 'unicast' or not route.get('dev') or route['dev'] == 'lo'
            or set(route.get('flags', ())).intersection(('linkdown', 'dead', 'unresolved'))):
        return False
    source = route.get('prefsrc') or route.get('src')
    if not source:
        return False
    addr = ip_address(source)
    if addr.version != family or addr.is_unspecified or addr.is_multicast or addr.is_loopback or addr.is_link_local:
        return False
    # Private IPv4 is commonly NATed. A link-local next hop is normal for
    # IPv6, but an interface that only has ULA/link-local addresses isn't an
    # Internet source. Never infer upstream reachability from an AAAA answer.
    return family == 4 or (addr.is_global and addr.ipv4_mapped is None)


def route_to(family, dest, uid):
    result = subprocess.run(['/usr/bin/ip', '-j', '-' + str(family), 'route', 'get', dest, 'uid', str(uid)],
                            env=broker.ENVIRONMENT, timeout=2, capture_output=True)
    if result.returncode:
        expect(result.returncode == 2 and result.stderr.strip() in (
            b'RTNETLINK answers: Network is unreachable', b'RTNETLINK answers: No route to host',
            b'RTNETLINK answers: Permission denied', b'RTNETLINK answers: Invalid argument',
            b'RTNETLINK answers: Address family not supported by protocol'), 'route lookup failed')
        return False
    records = json.loads(result.stdout)
    expect(isinstance(records, list) and len(records) == 1, 'ambiguous route')
    return usable(records[0], family)


def profile():
    uid = pwd.getpwnam('bind').pw_uid
    # Kernel FIB lookups include policy routing for named's actual UID.
    # No packets are sent and early boot does not depend on working DNS.
    def routed(version):
        return any(route_to(version, server, uid) for server in (SOURCES[version][0], SOURCES[version][-1]))
    v6, v4 = routed(6), routed(4)
    if v6 and v4:
        return 'dual'
    if v6 or v4:
        return 'ipv6' if v6 else 'ipv4'
    return None


def render(kind, original, *, server_rule=False):
    expect(kind in FAMILIES, 'unknown address family')
    legacy = config.sha(original) in LEGACY
    if not legacy:
        expect(len(HINT.findall(original)) == 1, 'unrecognized root zone')
    extra = b'' if legacy else HINT.sub(b'', original).strip()
    lines = ['// Managed by kura-core for standalone recursion. See /etc/kura/bind-recursion.disabled.',
             'view "site-recursion" IN {']
    if kind != 'dual':
        # BIND 9.18 has no "none" query source. Its server policy excludes
        # peers of the unavailable family without disabling client listeners.
        if server_rule:
            peer = '::/0' if kind == 'ipv4' else '0.0.0.0/0'
            lines.append(f'\tserver {peer} {{ bogus yes; }};')
        else:
            lines.append('\tquery-source-v6 none;' if kind == 'ipv4' else '\tquery-source none;')
    lines.extend(('\tzone "." {', '\t\ttype mirror;', '\t\tfile "site-root.db";',
                  '\t\tnotify no;', '\t\tallow-transfer { none; };'))
    if kind != 'dual':
        lines.append('\t\tprimaries {')
        lines.extend(f'\t\t\t{item};' for item in SOURCES[4 if kind == 'ipv4' else 6])
        lines.append('\t\t};')
    lines.append('\t};')
    # Debian releases using default-zones also carry localhost/reverse zones.
    return ('\n'.join(lines) + '\n').encode('ascii') + (extra + b'\n' if extra else b'') + b'};\n'


def read(path):
    return snapshot(path, config.LIMIT, lambda stream: stream.read())


def candidates(kind, original):
    yield render(kind, original)
    if kind != 'dual':
        yield render(kind, original, server_rule=True)


def inspect_site():
    files = config.conffiles(broker.ENVIRONMENT)
    identity, main = config.read_current()
    expect(files.get(str(config.CONFIG)) == config.md5(main), 'site or broker owns named.conf')
    includes = config.get_includes(main)
    names = [name for name in includes if name in ('named.conf.root-hints', 'named.conf.default-zones')]
    expect(len(names) == 1, 'unsupported root include layout')
    path = config.CONFIG.parent / names[0]
    for file in [config.ENV_FILE, *(config.CONFIG.parent / name for name in includes if name != path.name)]:
        expect(files.get(str(file)) == config.md5(read(file)), 'site launch, options or local zones')
    options = [s.strip() for s in read(config.ENV_FILE).splitlines() if s.strip().startswith(b'OPTIONS')]
    expect(options == [b'OPTIONS="-u bind"'], 'custom named launch')
    meta = protected(path)
    expect(meta.st_gid == identity[3] and stat.S_IMODE(meta.st_mode) == 0o644
           and not os.listxattr(path, follow_symlinks=False), 'custom root include metadata')
    current = read(path)
    saved = STATE / (path.name + '.original')
    original = read(saved) if os.path.lexists(saved) else current
    expect((files.get(str(path)) == config.md5(original) or
            (path.name == 'named.conf.root-hints' and config.sha(original) in LEGACY)), 'site owns root include')
    expect(current == original or any(current in candidates(kind, original) for kind in FAMILIES),
           'root include changed since installation')
    return path, saved, original, current, main, stamp(meta)


def sync_dir(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic(path, content, mode, check, gid):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.kura-recursion-', delete=False) as out:
        staged = Path(out.name)
        try:
            expect(os.fstat(out.fileno()).st_gid == gid, 'staging group changed')
            out.write(content)
            out.flush()
            os.fchmod(out.fileno(), mode)
            os.fsync(out.fileno())
            check()
            os.replace(staged, path)
            sync_dir(path.parent)
        finally:
            staged.unlink(missing_ok=True)


def validate(path, main, candidate):
    broker.validate_checker()
    token = b'include "' + os.fsencode(path) + b'";'
    expect(main.count(token) == 1, 'unexpected root include')
    # named-checkconf accepts a real file here. "-" is not stdin on all
    # supported distributions. Validate the entire configuration before rename.
    with tempfile.NamedTemporaryFile(dir=STATE) as staged:
        staged.write(main.replace(token, candidate))
        staged.flush()
        subprocess.run([str(config.CHECKER), '-z', staged.name], check=True, timeout=6,
                       env=broker.ENVIRONMENT, capture_output=True)


def reload():
    subprocess.run(['/usr/sbin/rndc', '-s', '127.0.0.1', '-k', '/etc/bind/rndc.key', 'reconfig'],
                   env=broker.ENVIRONMENT, check=True, timeout=8, capture_output=True)


def validate_choice(path, main, choices, kind):
    try:
        validate(path, main, choices[0])
        return choices[0]
    except subprocess.CalledProcessError as error:
        # Retry ONLY the parser's specific rejection of the new keyword.
        # Do not mask a broken zone, package check, reload or restore.
        family = b'IPv6' if kind == 'ipv4' else b'IPv4'
        reason = b': expected ' + family + b" address or '*' near 'none'"
        lines = (error.stdout or b'').splitlines() + (error.stderr or b'').splitlines()
        if (len(choices) != 2 or error.returncode != 1
                or error.cmd[:2] != [str(config.CHECKER), '-z']
                or len(lines) != 1 or not lines[0].endswith(reason)):
            raise
    validate(path, main, choices[1])
    return choices[1]


def reconcile(restore):
    restoring = restore or os.path.lexists(DISABLED)
    if restoring and not any(STATE.glob('named.conf.*.original')):
        return 'no managed root include'
    site = inspect_site()
    path, saved, original, current, main, meta = site
    if restoring and not os.path.lexists(saved):
        return 'no managed root include'
    kind = 'restore' if restoring else profile()
    if not kind:
        return 'no usable upstream route, retaining current settings'
    choices = (original,) if restoring else tuple(candidates(kind, original))
    if current in choices:
        return kind + ' unchanged'
    # Do not publish during a managed LAN operation or alongside local zone
    # edits. No broker journal entry, grant, main config or runtime flag changes.
    def unchanged():
        expect(inspect_site() == site, 'resolver changed during validation')
        expect(not broker.STATE.exists() or not any(broker.STATE.iterdir()), 'Kura broker state exists')
    unchanged()
    target = broker.target()
    candidate = validate_choice(path, main, choices, kind)
    if not os.path.lexists(saved):
        atomic(saved, original, 0o600, unchanged, 0)
    unchanged()
    expect(broker.target() == target, 'named changed during validation')
    atomic(path, candidate, 0o644, unchanged, meta[3])
    if target[1] == 'active':
        try:
            reload()
        except (OSError, subprocess.SubprocessError):
            failed = inspect_site()
            expect(failed[3] == candidate, 'site changed during reload')
            atomic(path, current, 0o644,
                   lambda: expect(inspect_site() == failed, 'site changed during rollback'), meta[3])
            reload()
            raise
    return kind + (' reconfigured' if target[1] == 'active' else ' prepared')


def main():
    if sys.argv[1:] not in (['apply'], ['restore']):
        return 2
    try:
        protected(STATE, directory=True)
        fd = os.open(STATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            print('Kura BIND:', reconcile(sys.argv[1] == 'restore'))
        finally:
            os.close(fd)
    except Unmanaged as error:
        print('Kura BIND: skipped,', error)
    except (OSError, broker.Refused, ValueError, KeyError, subprocess.SubprocessError) as error:
        print('Kura BIND: preserving resolver, check configuration:', type(error).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
