#!/usr/bin/env python3
# SPDX-License-Identifier: EPL-2.0
"""Publish the installed Equinox configuration before starting a JVM."""
import fcntl
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipfile


API = 'org.eclipse.kura.api'
API_PACKAGES = frozenset('org.eclipse.kura.' + name for name in ('channel', 'comm', 'driver', 'message'))
API_VERSION = '2.0.0'
BUNDLE_ENTRY = rb'reference\\:file\\:(.+)@[0-9](?:\\:start)?'
HEADER_SEPARATOR = re.compile(r'"(?:[^"\\]|\\.)*"|[,;]')
DEBIAN_HOME = Path('/opt/eclipse/kura')
DPKG_QUERY = Path('/usr/bin/dpkg-query')


def native_package_states(home):
    if home.resolve() != DEBIAN_HOME.resolve() or not DPKG_QUERY.exists():
        return {}
    result = subprocess.run([DPKG_QUERY, '--admindir=/var/lib/dpkg', '-W',
                             '-f=${Package} ${db:Status-Status} ${Version}\n', 'kura-*'],
                            capture_output=True, text=True)
    if result.returncode == 1 and not result.stdout:
        return {}  # A dpkg-extracted runtime can use the same location.
    result.check_returncode()
    packages = {}
    for line in result.stdout.splitlines():
        package, status, version = line.split(' ', 2)
        packages[package] = (status, version)
    return packages if 'kura-core' in packages else {}


def pending_siblings(packages):
    # Native sibling packages use their directory name after kura-, apart
    # from kura-firewall-only. Core and the external Agent have separate gates.
    return sorted('firewall' if package == 'kura-firewall-only' else package.removeprefix('kura-')
                  for package, (status, _) in packages.items()
                  if package not in ('kura-core', 'kura-management-agent')
                  and status != 'installed')


def generate_bundle_list(home, packages):
    siblings = home / 'siblings'
    command = [home / 'bin/gen_config_ini.sh', os.devnull, home / 'plugins']
    pending = set(pending_siblings(packages))
    if not pending or not siblings.is_dir():
        return subprocess.check_output([*command, siblings])

    # Keep the independently paired loader byte-identical. Its candidates must
    # be filtered before it applies the installed registry order and deduplicates.
    physical = siblings.resolve()
    with tempfile.TemporaryDirectory(prefix='kura-siblings-') as staged:
        view = Path(staged).resolve()
        for path in physical.iterdir():
            if not path.is_dir():
                continue
            if path.name in pending:
                print(f"Debian sibling '{path.name}' is not configured; deferring its bundles", file=sys.stderr)
            else:
                (view / path.name).symlink_to(path, target_is_directory=True)
        configured = subprocess.check_output([*command, view])
        reference = rb'reference\:file\:'
        return configured.replace(reference + os.fsencode(view) + b'/',
                                  reference + os.fsencode(physical) + b'/')


def manifest_clauses(header):
    """Return clauses with their quoted attribute values kept intact."""
    clause = []
    start = 0
    for match in HEADER_SEPARATOR.finditer(header):
        separator = match.group()
        if separator not in (',', ';'):
            continue
        clause.append(header[start:match.start()].strip())
        start = match.end()
        if separator == ',':
            yield clause
            clause = []
    clause.append(header[start:].strip())
    yield clause


def package_clauses(header):
    for clause in manifest_clauses(header):
        names, attributes = [], {}
        for entry in clause:
            name, sep, value = entry.partition('=')
            if sep:
                attributes[name.strip()] = value.strip().strip('"')
            elif not attributes:
                names.append(name)
        for name in API_PACKAGES.intersection(names):
            yield name, attributes


def version(value):
    match = re.fullmatch(r'(\d+)(?:\.(\d+)(?:\.(\d+)(?:\.([A-Za-z0-9_-]+))?)?)?', value)
    if match is None:
        raise ValueError(f'Invalid OSGi package version {value!r}')
    major, minor, micro, qualifier = match.groups()
    return int(major), int(minor or '0'), int(micro or '0'), qualifier or ''


def accepts(requirement, exported):
    current = version(exported)
    if requirement[0] not in '[(':
        return current >= version(requirement)
    match = re.fullmatch(r'([\[(])\s*([^,]+?)\s*,\s*([^,]+?)\s*([\])])', requirement)
    if match is None:
        raise ValueError(f'Invalid OSGi package range {requirement!r}')
    low_bound, low, high, high_bound = match.groups()
    low, high = version(low), version(high)
    return (low < current or low == current and low_bound == '[') and (
        current < high or current == high and high_bound == ']')


def check_api_bundles(home, configured):
    """Check the exact bundle list from the paired loader before publishing it."""
    sys.path.insert(0, str(home / 'bin'))
    from kura_key_cohort import Refused, headers

    lines = [line for line in configured.splitlines() if line.startswith(b'osgi.bundles=')]
    if len(lines) != 1:
        raise ValueError('Expected one Equinox bundle list')
    archives = []
    paths = []
    for entry in lines[0].removeprefix(b'osgi.bundles=').split(b','):
        match = re.fullmatch(BUNDLE_ENTRY, entry)
        if match is None:
            raise ValueError('Invalid generated Equinox bundle entry')
        path = Path(os.fsdecode(match[1]))
        paths.append(path)
        try:
            with zipfile.ZipFile(path) as archive:
                try:
                    attributes = archive.getinfo('META-INF/MANIFEST.MF')
                except KeyError:
                    continue
                with archive.open(attributes) as stream:
                    manifest = headers(stream.read(65537))
        except (zipfile.BadZipFile, Refused) as error:
            raise ValueError(f'Cannot inspect bundle {path}: {error}') from error
        bundle = manifest.get('bundle-symbolicname', '').split(';', 1)[0].strip()
        archives.append((path, bundle, manifest))

    providers = [(path, manifest) for path, bundle, manifest in archives if bundle == API]
    if len(providers) != 1:
        raise ValueError(f'Expected one {API} exporter')
    api, manifest = providers[0]
    if not api.resolve().is_relative_to((home / 'plugins').resolve()):
        raise ValueError(f'{API} must come from Core plugins')
    exports = dict(package_clauses(manifest.get('export-package', '')))
    if set(exports) != API_PACKAGES or any(
        attributes.get('version') != API_VERSION for attributes in exports.values()
    ):
        raise ValueError(f'{API} must export the four Kura API packages at {API_VERSION}')

    for path, bundle, manifest in archives:
        if not bundle:
            continue
        for package, attributes in package_clauses(manifest.get('import-package', '')):
            if attributes.get('resolution:') == 'optional':
                continue
            requirement = attributes.get('version', attributes.get('specification-version', '0'))
            if not requirement or not accepts(requirement, API_VERSION):
                raise ValueError(f'{path.name} requires {package} {requirement}, '
                                 f'incompatible with Core {API_VERSION}')

    return paths


def publish(home, directory, use_cache=False):
    selected = ''
    recovery = None
    if 'KURA_CONTROLLED_RECOVERY_ID' in os.environ or os.path.lexists('/var/lib/kura-recovery-launch'):
        sys.path.insert(0, str(home / 'bin'))
        import kura_recovery_launch as launch
        recovery = launch.selected(home)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        # Only the lock holder may discard a previous incomplete configuration.
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pending = directory / '.config.ini.pending'
        pending.unlink(missing_ok=True)
        try:
            fd = os.open(pending, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, 'wb') as output:
                template = (home / 'framework/config.ini').read_bytes()
                package_states = native_package_states(home)
                configured = generate_bundle_list(home, package_states)
                bundles = check_api_bundles(home, configured)
                if use_cache and recovery is None:
                    import kura_startup_cache as cache
                    selected = cache.select(home, package_states, template + configured, bundles)
                    if selected:
                        template = template.replace(cache.CASCADE + b'\n', b'osgi.configuration.cascaded=true\n')
                output.write(template)
                if recovery is not None:
                    marker = b'\nosgi.bundles='
                    launch.require(configured.count(marker) == 1)
                    entry = ('reference\\:file\\:' + str(home / launch.BOOTSTRAP) + '@1\\:start,').encode()
                    configured = configured.replace(marker, marker + entry, 1)
                output.write(configured)
                os.fsync(output.fileno())
            if package_states and package_states != native_package_states(home):
                raise ValueError('Kura Debian package state changed while generating the bundle list')
            os.replace(pending, directory / 'config.ini')
            os.fsync(lock)
        finally:
            pending.unlink(missing_ok=True)
    finally:
        os.close(lock)
    return selected


if __name__ == '__main__':
    try:
        if sys.argv[1] == '--check-api':
            check_api_bundles(Path(sys.argv[2]), sys.stdin.buffer.read())
        else:
            selected = publish(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:] == ['--startup-cache'])
            if selected:
                print(selected)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f'Cannot publish Equinox configuration: {error}')
