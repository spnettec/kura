#!/usr/bin/env python3
# SPDX-License-Identifier: EPL-2.0
"""Optional, machine-local, read-only Equinox parent and HotSpot dynamic archive."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys

CACHE = Path('/var/cache/kura-startup-v1')
PRIVATE = Path('/var/cache/kura-main-framework')
CASCADE = b'osgi.configuration.cascaded=false'
ENTRY = re.compile(r'org\.eclipse\.osgi/(?:framework\.info\.\d+|\.manager/\.fileTable\.\d+|'
                   r'\d+/0/\.cp/(?:[\w.+-]+/)*[\w.+-]+\.jar)')


def stamp(path):
    path = path.resolve(strict=True)
    value = path.stat()
    if not stat.S_ISREG(value.st_mode):
        raise ValueError('Expected regular startup input')
    return str(path), value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns


def generation(home, packages, configuration, bundles):
    # The paired loader and API checks still run on EVERY start. The reference
    # paths, their order and the JDK must match the clean training launch.
    if (packages.get('kura-core', ('',))[0] != 'installed'
            or any(state not in ('installed', 'not-installed', 'config-files') for state, _ in packages.values())
            or configuration.count(CASCADE + b"\n") != 1
            or configuration.splitlines().count(b'osgi.clean=true') != 1):
        raise ValueError('Not a clean, fully configured Debian installation')
    java = Path(shutil.which('java') or '/missing-java').resolve(strict=True)
    lib = java.parents[1] / 'lib'
    inputs = [java, lib / 'modules', lib / 'server/libjvm.so', lib / 'server/classes.jsa',
              home / 'bin/start_kura_background.sh', *sorted((home / 'plugins').glob('*.jar')), *bundles]
    identity = json.dumps([packages, [stamp(path) for path in inputs]], sort_keys=True).encode()
    return hashlib.sha256(identity + b'\0' + configuration).hexdigest()


def checksum(path):
    with path.open('rb') as source:
        digest = hashlib.sha256()
        while block := source.read(1024 * 1024):
            digest.update(block)
        return digest.hexdigest()


def payload(directory, sealed):
    hashes = {}
    def visit(parent):
        for path in parent.iterdir():
            item = path.lstat()
            if sealed and (item.st_uid or item.st_mode & 0o022):
                raise ValueError('Writable or untrusted startup cache')
            if stat.S_ISDIR(item.st_mode):
                visit(path)
                continue
            name = path.relative_to(directory).as_posix()
            if not stat.S_ISREG(item.st_mode) or item.st_nlink != 1 or not item.st_size:
                raise ValueError('Invalid startup file')
            if name == 'index.json':
                continue
            if name != 'kura.jsa' and not ENTRY.fullmatch(name):
                raise ValueError('Unexpected startup file')
            hashes[name] = checksum(path)
    visit(directory)
    required = ('org.eclipse.osgi/framework.info.', 'org.eclipse.osgi/.manager/.fileTable.')
    if not all(any(k.startswith(key) for k in hashes) for key in required):
        raise ValueError('Incomplete Equinox parent')
    return hashes


def select(home, packages, configuration, bundles):
    try:
        for directory in (CACHE.parent, CACHE):
            item = directory.lstat()
            if not stat.S_ISDIR(item.st_mode) or item.st_uid or item.st_mode & 0o022:
                raise ValueError('Untrusted startup directory')
        index = CACHE / 'index.json'
        item = index.lstat()
        if (not stat.S_ISREG(item.st_mode) or item.st_uid or item.st_mode & 0o022
                or item.st_nlink != 1 or item.st_size > 262144):
            raise ValueError('Invalid startup index')
        expected = json.loads(index.read_bytes())
        if not isinstance(expected, dict) or expected.get('generation') != generation(home, packages, configuration, bundles):
            raise ValueError('Startup inputs changed')
        files = payload(CACHE, True)
        if files != expected.get('files'):
            raise ValueError('Startup file mismatch')
        return 'combined' if 'kura.jsa' in files else 'equinox'
    except (OSError, ValueError, RuntimeError) as error:
        print(f'Ignoring optional startup cache: {error}', file=sys.stderr)
        return ''


def prepare(home, with_cds):
    # Never run an installed loader as root to prepare a cache. Publication is
    # a separate administrative operation on a stopped, trusted gateway.
    import pwd
    if os.geteuid() == 0 or pwd.getpwuid(os.geteuid()).pw_name != 'kurad':
        raise ValueError('Run as the stopped service account kurad')
    sys.path.insert(0, str(home / 'bin'))
    import kura_framework_config as framework
    packages = framework.native_package_states(home)
    generated = framework.generate_bundle_list(home, packages)
    bundles = framework.check_api_bundles(home, generated)
    config = (home / 'framework/config.ini').read_bytes() + generated
    source = PRIVATE / 'configuration'
    if config != (source / 'config.ini').read_bytes():
        raise ValueError('Train with the ordinary clean configuration first')
    key = generation(home, packages, config, bundles)
    target = PRIVATE / 'candidate'
    target.mkdir(mode=0o700)
    for path in (source / 'org.eclipse.osgi').rglob('*'):
        relative = path.relative_to(source)
        if ENTRY.fullmatch(relative.as_posix()) and stat.S_ISREG(path.lstat().st_mode):
            (target / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target / relative)
    if with_cds:
        shutil.copyfile(PRIVATE / 'training.jsa', target / 'kura.jsa')
    files = payload(target, False)
    (target / 'index.json').write_text(json.dumps(dict(generation=key, files=files), sort_keys=True))
    print(f'Prepared {len(files)} read-only startup files in {target}')


if __name__ == '__main__':
    if sys.argv[1:] not in (['prepare'], ['prepare', '--appcds']):
        sys.exit('Usage: kura_startup_cache.py prepare [--appcds]')
    prepare(Path('/opt/eclipse/kura'), '--appcds' in sys.argv)
