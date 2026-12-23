#!/usr/bin/env python3
"""Assemble and run the same real Equinox JAR runtime from Maven, IDEA and CLI."""
import argparse
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape
from xml.dom import minidom
from xml.parsers.expat import ExpatError
from generate_pom import DEFAULT_UI, UI_MODES, filename, selected_bundles
from network_profiles import PROVIDERS, profile_spec

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / 'target/runtime'


def profile_name(value):
    if value == 'auto':
        value = {'Darwin': 'macos', 'Linux': 'linux'}.get(platform.system())
    if value not in ('macos', 'linux'):
        raise ValueError('Supported development profiles: macos, linux')
    return value


def runtime_directory(network_provider='none'):
    if network_provider not in PROVIDERS:
        raise ValueError('Supported network providers: none, netplan')
    return RUNTIME if network_provider == 'none' else RUNTIME.with_name('runtime-' + network_provider)


def data_home(profile, network_provider='none'):
    suffix = '' if network_provider == 'none' else '-' + network_provider
    path = Path(os.environ.get('KURA_DEV_HOME', str(Path.home() / '.kura-dev' / (profile + suffix)))).expanduser().resolve()
    if path.is_relative_to(ROOT / 'target'):
        raise ValueError('KURA_DEV_HOME must be outside target: Maven clean must not remove development data')
    return path


PORT_PROPERTIES = {'KURA_HTTP_PORT': 'http.ports', 'KURA_HTTPS_PORT': 'https.ports',
                   'KURA_CLIENT_AUTH_PORT': 'https.client.auth.ports'}
REST_PID = 'org.eclipse.kura.internal.rest.provider.RestService'


def snapshot(home, directory='user/snapshots'):
    candidates = sorted((p for p in (home / directory).glob('snapshot_*.xml')
                         if re.fullmatch(r'snapshot_\d+\.xml', p.name)),
                        key=lambda p: int(p.stem.split('_')[1]), reverse=True)
    for path in candidates:
        try:
            return path, minidom.parse(str(path))
        except (ExpatError, UnicodeError):
            continue  # Kura retains malformed snapshots as .bad and falls back itself.
    if candidates:
        raise ValueError('No readable plaintext development snapshot; export/decrypt it before importing')
    return None, None


def http_properties(document):
    if document is None:
        return {}
    for node in document.getElementsByTagName('*'):
        if node.localName == 'configuration' and node.getAttribute('pid') == 'org.eclipse.kura.http.server.manager.HttpService':
            return {prop.getAttribute('name'): prop for prop in node.getElementsByTagName('*')
                    if prop.localName == 'property'}
    return {}


def ports(home=None, *, check=False):
    # Only a fresh home gets defaults. HttpService treats an empty array as a disabled connector.
    defaults = {'KURA_HTTP_PORT': 8080, 'KURA_HTTPS_PORT': 8443, 'KURA_CLIENT_AUTH_PORT': 8444}
    document = snapshot(home)[1] if home else None
    properties = http_properties(document)
    listeners = {}
    for key, name in PORT_PROPERTIES.items():
        if document is None:
            entries = [defaults[key]]
        elif name in properties:
            entries = [int(n.firstChild.nodeValue) for n in properties[name].getElementsByTagName('*')
                       if n.localName == 'value' and n.firstChild]
        else:
            entries = []
        if key in os.environ:
            entries[:1] = [int(os.environ[key])]
        listeners[key] = entries
    active = [p for entries in listeners.values() for p in entries]
    if any(p < 1 or p > 65535 for p in active) or len(set(active)) != len(active):
        raise ValueError('HTTP, HTTPS and client-auth ports must be distinct integers in 1..65535')
    if check:
        for key, entries in listeners.items():
            for port in entries:
                check_ports({key: port})
    # The launch descriptor and legacy JVM property report the primary port, if any.
    return {key: entries[0] if entries else None for key, entries in listeners.items()}


def align_rest_ports(document, http, values):
    # Migrate only the legacy pair of TLS connectors. An HTTP listener never implies REST consent.
    # Leave disabled connectors and non-standard site layouts as configured.
    for key in ('KURA_HTTPS_PORT', 'KURA_CLIENT_AUTH_PORT'):
        prop = http.get(PORT_PROPERTIES[key])
        if not values[key] or prop is None or len(prop.getElementsByTagNameNS('*', 'value')) != 1:
            return False

    def elements(parent, name):
        return [node for node in parent.getElementsByTagName('*') if node.localName == name]

    def rest_config(doc):
        return next((c for c in elements(doc, 'configuration') if c.getAttribute('pid') == REST_PID), None)

    def allowed(config):
        return next((p for p in elements(config, 'property') if p.getAttribute('name') == 'allowed.ports'), None)

    config = rest_config(document)
    ports = allowed(config) if config is not None else None
    desired = [str(values['KURA_HTTPS_PORT']), str(values['KURA_CLIENT_AUTH_PORT'])]
    if ports is not None:
        current = [node.firstChild.nodeValue for node in elements(ports, 'value') if node.firstChild]
        previous = [node.firstChild.nodeValue for name in ('https.ports', 'https.client.auth.ports')
                    if name in http for node in elements(http[name], 'value') if node.firstChild]
        if not current or current == desired or current not in (['443', '4443'], previous):
            return False  # Preserve custom restrictions, including a deliberately empty list.

    template = minidom.parse(str(ROOT / 'src/main/resources/snapshot_0.xml'))
    replacement = document.importNode(rest_config(template), True)
    for node, value in zip(elements(allowed(replacement), 'value'), desired):
        node.firstChild.nodeValue = value
    if config is None:
        parent, new = document.documentElement, replacement
    else:
        sections = elements(config, 'properties')
        if len(sections) != 1:
            raise ValueError('Cannot align development HTTPS ports: invalid RestService properties')
        parent, new = sections[0], allowed(replacement)
    if parent.prefix != new.prefix:
        new.setAttribute('xmlns:esf', new.namespaceURI)
    if ports is None:
        parent.appendChild(new)
    else:
        parent.replaceChild(new, ports)
    return True


def apply_port_overrides(home, values, react=False):
    if not react and not any(key in os.environ for key in PORT_PROPERTIES):
        return
    path, document = snapshot(home)
    if document is None:
        raise ValueError('No readable development snapshot, restore it or choose a fresh KURA_DEV_HOME')
    properties = http_properties(document)
    changed = react and align_rest_ports(document, properties, values)
    for key, name in PORT_PROPERTIES.items():
        if key not in os.environ:
            continue
        if name not in properties:
            raise ValueError(f'Cannot override {key}: snapshot has no HttpService {name}')
        prop = properties[name]
        node = next((n for n in prop.getElementsByTagName('*') if n.localName == 'value'), None)
        if node is None:
            tag = f'{prop.prefix}:value' if prop.prefix else 'value'
            node = prop.appendChild(document.createElementNS(prop.namespaceURI, tag))
        if not node.firstChild:
            node.appendChild(document.createTextNode(str(values[key])))
            changed = True
        elif node.firstChild.nodeValue != str(values[key]):
            node.firstChild.nodeValue = str(values[key])
            changed = True
    if changed:
        # Preserve the original snapshot and CDATA; Kura selects the highest ID.
        ids = [int(m.group(1)) for p in path.parent.iterdir()
               if (m := re.fullmatch(r'snapshot_(\d+)\.xml(?:\.bad)?', p.name))]
        destination = path.parent / f'snapshot_{max(ids) + 1}.xml'
        with tempfile.NamedTemporaryFile(dir=path.parent) as stream:
            stream.write(document.toxml(encoding='utf-8'))
            stream.flush()
            os.link(stream.name, destination)


def check_ports(values):
    for key, port in values.items():
        with socket.socket() as sock:
            try:
                sock.bind(('0.0.0.0', port))
            except OSError as exc:
                raise ValueError(f'{key}={port} is unavailable: {exc}') from exc


def read_manifest(path):
    with zipfile.ZipFile(path) as jar:
        value = jar.read('META-INF/MANIFEST.MF').decode().replace('\r\n', '\n')
        value = re.sub(r'\n ', '', value).split('\n\n', 1)[0]
        headers = dict(line.split(': ', 1) for line in value.splitlines() if ': ' in line)
        for entry in headers.get('Bundle-ClassPath', '.').split(','):
            entry = entry.strip().strip('"')
            if entry != '.' and entry not in jar.namelist() and not any(n.startswith(entry.rstrip('/') + '/') for n in jar.namelist()):
                raise ValueError(f'{path.name}: missing Bundle-ClassPath {entry}')
    return headers


def digest(path):
    value = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(chunk)
    return value.hexdigest()


def guard(profile=None, network_provider=None):
    # Port checks alone miss a JVM suspended before Jetty starts (IDEA Debug).
    processes = subprocess.run(['ps', '-axo', 'pid=,command='], check=True, capture_output=True, text=True)
    directories = [runtime_directory(p) for p in PROVIDERS] if network_provider is None else [runtime_directory(network_provider)]
    for line in processes.stdout.splitlines():
        if ' -jar ' in line and any(str(directory / 'launcher.jar') in line for directory in directories):
            pid = line.strip().split(None, 1)[0]
            raise ValueError(f'Runtime is in use by JVM {pid}; stop Run/Debug before building or cleaning')



def seed_https(security, seed, text, password):
    # Jetty can listen with an empty keystore, but the first TLS handshake then fails.
    store = security / 'httpskeystore.ks'
    if store.is_symlink() or store.exists():
        raise ValueError(f'Existing HTTPS keystore without a snapshot: {store}. '
                         'Restore the matching snapshot or choose a fresh KURA_DEV_HOME.')
    keytool = Path(os.environ['JAVA_HOME']) / 'bin/keytool' if os.environ.get('JAVA_HOME') else 'keytool'
    with tempfile.TemporaryDirectory(dir=security) as tmp:
        generated = Path(tmp) / store.name
        result = subprocess.run([
            keytool, '-genkeypair', '-alias', 'localhost', '-keyalg', 'RSA', '-keysize', '2048',
            '-dname', 'CN=localhost, OU=Kura Development', '-validity', '365',
            '-ext', 'SAN=dns:localhost,ip:127.0.0.1,ip:::1', '-ext', 'EKU=serverAuth',
            '-storetype', 'PKCS12', '-keystore', str(generated), '-storepass:env', 'KURA_DEV_STOREPASS',
            '-noprompt'], env={**os.environ, 'KURA_DEV_STOREPASS': password},
            stdin=subprocess.DEVNULL, capture_output=True)
        if result.returncode:
            raise ValueError('Failed to generate the development HTTPS certificate with JDK keytool')
        generated.chmod(0o600)
        # Publish only complete files and never replace a concurrent initializer's data.
        with tempfile.NamedTemporaryFile(mode='w', dir=seed.parent, encoding='utf-8') as snapshot:
            snapshot.write(text)
            snapshot.flush()
            os.link(generated, store)
            try:
                os.link(snapshot.name, seed)
            except OSError:
                if not store.is_symlink() and store.samefile(generated):
                    store.unlink()
                raise


def initialize(home, values):
    for name in ['data', 'data/packages', 'user/security', 'user/snapshots', 'framework', 'load', 'tmp', 'logs']:
        (home / name).mkdir(parents=True, exist_ok=True)
    seed = home / 'user/snapshots/snapshot_0.xml'
    # Any snapshot (including .bad) or explicit import counts as existing user data.
    if not any((home / 'user/snapshots').glob('snapshot_*')):
        text = (ROOT / 'src/main/resources/snapshot_0.xml').read_text()
        password = secrets.token_urlsafe(24)
        replacements = {'@KURA_DEV_HOME@': escape(str(home)), '@KEYSTORE_PASSWORD@': password,
                        '@HTTP_PORT@': str(values['KURA_HTTP_PORT']), '@HTTPS_PORT@': str(values['KURA_HTTPS_PORT']),
                        '@CLIENT_AUTH_PORT@': str(values['KURA_CLIENT_AUTH_PORT'])}
        for key, value in replacements.items():
            text = text.replace(key, value)
        seed_https(home / 'user/security', seed, text, password)


def import_data(profile, source, old_home=None, network_provider='none'):
    guard(profile, network_provider)
    home = data_home(profile, network_provider)
    source_argument = Path(source).expanduser().absolute()
    source = source_argument.resolve()
    if home.exists() and any(home.iterdir()):
        raise ValueError(f'Import requires an empty KURA_DEV_HOME: {home}')
    if source == home or source in home.parents or home in source.parents:
        raise ValueError('Import source and destination must be separate directories')
    snapshot_directories = [name for name in ('user/snapshots', 'snapshots') if (source / name).is_dir()]
    if len(snapshot_directories) != 1:
        raise ValueError('Import source must contain exactly one snapshot directory: user/snapshots or snapshots')
    snapshot_directory = snapshot_directories[0]
    _, document = snapshot(source, snapshot_directory)
    if document is None:
        raise ValueError('Import source has no readable development snapshot')
    home.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix='.kura-import-', dir=home.parent))
    try:
        # Do not import the old framework cache, PDE workspace or executable bundles.
        for name in ('user', 'data', 'camel'):
            directory = source / name
            if directory.exists():
                if directory.is_symlink() or any(p.is_symlink() for p in directory.rglob('*')):
                    raise ValueError(f'Import source contains symlinks: {directory}')
                shutil.copytree(directory, staging / name)
        if snapshot_directory == 'snapshots':
            directory = source / snapshot_directory
            if directory.is_symlink() or any(p.is_symlink() for p in directory.rglob('*')):
                raise ValueError(f'Import source contains symlinks: {directory}')
            (staging / 'user').mkdir(exist_ok=True)
            shutil.copytree(directory, staging / 'user/snapshots')
        replacements = {str(source): str(home), str(source_argument): str(home)}
        if old_home:
            replacements[str(Path(old_home).expanduser())] = str(home)
        if snapshot_directory == 'snapshots':
            replacements.update({old + '/snapshots': str(home / 'user/snapshots')
                                 for old in tuple(replacements)})
        for path in (staging / 'user/snapshots').glob('snapshot_*.xml'):
            try:
                text = path.read_text()
                minidom.parseString(text)
            except (ExpatError, UnicodeError):
                continue  # Preserve malformed historical snapshots verbatim.
            for old, new in sorted(replacements.items(), key=lambda item: -len(item[0])):
                text = text.replace(escape(old), escape(new))
            path.write_text(text)
            path.chmod(0o600)
        # Routes and initialization scripts are user data referenced by snapshots.
        # Relocate their own file references as well, without rewriting binary assets.
        for path in (staging / 'camel').rglob('*'):
            if not path.is_file():
                continue
            try:
                text = path.read_text()
            except UnicodeError:
                continue
            if '\0' in text:
                continue
            for old, new in sorted(replacements.items(), key=lambda item: -len(item[0])):
                text = text.replace(old, new)
            path.write_text(text)
        for path in (staging / 'user/security').rglob('*'):
            path.chmod(0o700 if path.is_dir() else 0o600)
        (staging / 'import.json').write_text(json.dumps({
            'source': str(source), 'oldHome': old_home, 'snapshotDirectory': snapshot_directory,
        }, indent=2) + '\n')
        if home.exists():
            home.rmdir()  # Already checked empty; fail if it changed during import.
        staging.rename(home)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    print(f'Imported data into {home}; the original data was not modified')


def properties_escape(value):
    return str(value).replace('\\', '\\\\').replace(':', '\\:')


def stage_web2_icons(staging):
    # Web2's login HTML expects the icons normally installed by the UI package.
    # Copy only those images, never a skin script or a path into another checkout.
    source = ROOT.parent.parent / 'kura-management-ui/distrib/extra/console/skin'
    for name in ('favicon.ico', 'favicon-16x16.png', 'favicon-32x32.png', 'favicon-96x96.png'):
        icon = source / name
        if icon.is_file() and not icon.is_symlink():
            (staging / 'skin').mkdir(exist_ok=True)
            shutil.copyfile(icon, staging / 'skin' / name)


def bridge_options(network_provider):
    if network_provider != 'netplan':
        return []
    agent_socket = os.environ.get('KURA_MANAGEMENT_SOCKET', '/run/kura-management-agent/control.sock')
    if not Path(agent_socket).is_absolute() or '\n' in agent_socket or '\r' in agent_socket:
        raise ValueError('KURA_MANAGEMENT_SOCKET must be an absolute socket path')
    agent_user = os.environ.get('KURA_MANAGEMENT_AGENT_USER', 'root')
    if not re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_.-]*\$?', agent_user):
        raise ValueError('KURA_MANAGEMENT_AGENT_USER must be a local OS user name')
    return [f'-Dkura.management.socket={agent_socket}', f'-Dkura.management.agent.user={agent_user}']


def prepare(profile, network_provider='none'):
    guard(profile, network_provider)
    directory = runtime_directory(network_provider)
    _, framework_properties = profile_spec(network_provider, ROOT)
    agent_options = bridge_options(network_provider)
    saved = json.loads((directory / 'profile.json').read_text())
    if network_provider != 'none':
        # Never relabel a copied legacy runtime by adding only JVM flags.
        if saved.get('networkProvider') != network_provider:
            raise ValueError('Assemble the selected network profile before prepare/run')
        configuration = (directory / 'configuration/config.ini').read_text().splitlines()
        if any(f'{key}={value}' not in configuration for key, value in framework_properties.items()):
            raise ValueError('Assembled runtime is missing its network owner reservation')
    home = data_home(profile, network_provider)
    # Config Admin can replay the previous home's HTTP ports, accounts and session policy before
    # snapshot_0 is read. A regular assemble (including IDEA's before-run task) creates a fresh cache.
    launch = directory / 'launch.json'
    if (directory / 'configuration/org.eclipse.osgi').exists():
        previous = json.loads(launch.read_text()).get('dataHome') if launch.is_file() else None
        if previous != str(home):
            raise ValueError('Equinox cache belongs to another data home or its owner is unknown. '
                             'Reassemble the runtime for this KURA_DEV_HOME before reusing it.')
    values = ports(home, check=True)
    initialize(home, values)
    apply_port_overrides(home, values, react=saved.get('ui') in ('react', 'dual'))
    configuration = directory / 'configuration'
    configuration.mkdir(exist_ok=True)
    template = (ROOT / 'src/main/resources/kura.properties').read_text()
    template = template.replace('@KURA_DEV_HOME@', properties_escape(home))
    if (directory / 'skin').is_dir() and 'kura.style.dir' not in template:
        template += f'\nkura.style.dir={properties_escape(directory / "skin")}\n'
    if network_provider == 'netplan':
        template = template.replace('kura.have.net.admin=false', 'kura.have.net.admin=true')
    (configuration / 'kura.properties').write_text(template)
    shutil.copy2(ROOT / 'src/main/resources/log4j.xml', configuration / 'log4j.xml')
    mode = 'macosx' if profile == 'macos' else 'emulator'
    options = ['-Xms256m', '-Xmx2g', '-Dosgi.noShutdown=true', '-Declipse.ignoreApp=true',
               '-Dkura.have.net.admin=' + str(network_provider == 'netplan').lower(), '-Dlog4j2.disable.jmx=true',
               '-Dio.netty.tryReflectionSetAccessible=true', '-Dpolyglot.engine.WarnInterpreterOnly=false',
               '-Dorg.eclipse.equinox.http.jetty.customizer.class=org.eclipse.kura.jetty.customizer.KuraJettyCustomizer',
               f'-Dorg.eclipse.kura.mode={mode}', f'-Dkura.configuration={(configuration / "kura.properties").as_uri()}',
               f'-Dlog4j.configurationFile={(configuration / "log4j.xml").as_uri()}',
               f'-Ddpa.configuration={home / "framework/dpa.properties"}', f'-Dkura.home={home}',
               f'-Dkura.data={home / "data"}', f'-Dkura.snapshots={home / "user/snapshots"}',
               f'-Dfelix.fileinstall.dir={home / "load"}', '--add-modules=ALL-SYSTEM']
    if values['KURA_HTTP_PORT'] is not None:
        options.append(f'-Dorg.osgi.service.http.port={values["KURA_HTTP_PORT"]}')
    options += agent_options
    options += ['--add-opens=java.base/' + package + '=ALL-UNNAMED' for package in
                ['jdk.internal.misc', 'java.lang', 'javax.net.ssl', 'java.nio', 'java.security', 'java.io']]
    (directory / 'jvm.args').write_text('\n'.join('"' + option.replace('\\', '\\\\').replace('"', '\\"') + '"' for option in options) + '\n')
    launch.write_text(json.dumps({'profile': profile, 'networkProvider': network_provider,
                                  'dataHome': str(home), 'ports': values}, indent=2) + '\n')


def assemble(profile, network_provider='none', ui=DEFAULT_UI):
    guard(profile, network_provider)
    directory = runtime_directory(network_provider)
    bridge_options(network_provider)  # Validate before replacing a runtime or initializing data.
    ports(data_home(profile, network_provider), check=True)
    spec, framework_properties = profile_spec(network_provider, ROOT)
    spec['bundles'] = selected_bundles(spec['bundles'], ui)
    sources = {coordinate: ROOT / 'target/bundle-cache' / filename(coordinate) for coordinate in
               {x['coordinates'] for x in spec['bundles']} | {spec['framework'], spec['launcher']}}
    missing = [coordinate for coordinate, path in sources.items() if not path.is_file()]
    if missing:
        raise ValueError('Missing runtime artifacts:\n' + '\n'.join(missing))
    staging = Path(tempfile.mkdtemp(prefix='runtime-', dir=ROOT / 'target'))
    inventory = []
    try:
        (staging / 'plugins').mkdir()
        locations = []
        names = set()
        for bundle in spec['bundles']:
            source = sources[bundle['coordinates']]
            headers = read_manifest(source)
            name = headers['Bundle-SymbolicName'].split(';')[0]
            if name != bundle['symbolicName'] or name in names:
                raise ValueError(f'Unexpected or duplicate symbolic name {name}: {bundle["coordinates"]}')
            names.add(name)
            jar = filename(bundle['coordinates'])
            shutil.copy2(source, staging / 'plugins' / jar)
            suffix = f'@{bundle["startLevel"]}' + (':start' if bundle['start'] and 'Fragment-Host' not in headers else '')
            locations.append('reference:file:plugins/' + jar + suffix)
            inventory.append({**bundle, 'bundleVersion': headers['Bundle-Version'], 'sha256': digest(source),
                              'source': 'maven:' + bundle.get('sourceCoordinates', bundle['coordinates']),
                              'path': 'plugins/' + jar})
        for role in ('launcher', 'framework'):
            source = sources[spec[role]]
            shutil.copy2(source, staging / (role + '.jar'))
            headers = read_manifest(source)
            inventory.append({'role': role, 'coordinates': spec[role],
                              'symbolicName': headers['Bundle-SymbolicName'].split(';')[0],
                              'bundleVersion': headers['Bundle-Version'], 'sha256': digest(source),
                              'source': 'maven:' + spec[role], 'path': role + '.jar'})
        (staging / 'configuration').mkdir()
        if ui in ('dual', 'web2'):
            stage_web2_icons(staging)
        # Equinox resolves relative reference URLs against osgi.install.area.
        lines = ['osgi.bundles=' + ','.join(locations), 'osgi.framework=file:framework.jar',
                 'osgi.bundles.defaultStartLevel=' + str(spec['defaultStartLevel']),
                 'osgi.startLevel=' + str(spec['frameworkStartLevel']), 'osgi.configuration.cascaded=false',
                 'eclipse.ignoreApp=true', 'osgi.noShutdown=true']
        (staging / 'configuration/config.ini').write_text('\n'.join(lines) + '\n')
        with (staging / 'configuration/config.ini').open('a') as stream:
            stream.write(''.join(f'{key}={value}\n' for key, value in framework_properties.items()))
        (staging / 'profile.json').write_text(json.dumps({'schemaVersion': 1, 'networkProvider': network_provider, 'ui': ui}, indent=2) + '\n')
        (staging / 'inventory.json').write_text(json.dumps(inventory, indent=2) + '\n')
        if directory.exists():
            shutil.rmtree(directory)
        staging.rename(directory)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    prepare(profile, network_provider)
    print(f'Assembled {len(spec["bundles"])} bundles: {directory}; data: {data_home(profile, network_provider)}')


def run(profile, debug_port, network_provider='none'):
    prepare(profile, network_provider)
    directory = runtime_directory(network_provider)
    java = Path(os.environ['JAVA_HOME']) / 'bin/java' if os.environ.get('JAVA_HOME') else Path(shutil.which('java') or 'java')
    command = [str(java), '@' + str(directory / 'jvm.args')]
    if debug_port:
        command.append(f'-agentlib:jdwp=transport=dt_socket,server=y,suspend=y,address=127.0.0.1:{debug_port}')
    command += ['-jar', str(directory / 'launcher.jar'), '-configuration', str(directory / 'configuration'),
                '-data', str(data_home(profile, network_provider) / 'data'), '-consoleLog', '-console']
    os.chdir(directory)
    os.execvpe(str(java), command, os.environ)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['assemble', 'prepare', 'run', 'guard', 'import-data'])
    parser.add_argument('--profile', default='auto')
    parser.add_argument('--network-provider', choices=PROVIDERS, default=os.environ.get('KURA_DEV_NETWORK_PROVIDER', 'none'))
    parser.add_argument('--ui', choices=UI_MODES, default=os.environ.get('KURA_UI_MODE'))
    parser.add_argument('--debug-port', type=int)
    parser.add_argument('--source', help='Explicit old Kura data home, used only by import-data')
    parser.add_argument('--old-home', help='Previous absolute data-home prefix to relocate during import')
    args = parser.parse_args()
    try:
        profile = profile_name(args.profile)
        if args.command in ('prepare', 'run') and args.ui:
            saved = json.loads((runtime_directory(args.network_provider) / 'profile.json').read_text())
            if saved.get('ui', 'web2') != args.ui:
                raise ValueError('Assemble the selected UI profile before prepare/run')
        if args.command == 'import-data':
            if not args.source:
                raise ValueError('import-data requires --source')
            import_data(profile, args.source, args.old_home, args.network_provider)
        elif args.command == 'run':
            run(profile, args.debug_port, args.network_provider)
        elif args.command == 'guard':
            guard(profile)  # Maven clean removes every output, so protect all variants.
        elif args.command == 'assemble':
            assemble(profile, args.network_provider, args.ui or DEFAULT_UI)
        else:
            prepare(profile, args.network_provider)
    except (ValueError, OSError, KeyError) as exc:
        print(f'Kura runtime: {exc}', file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == '__main__':
    main()
