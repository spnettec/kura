"""Protect persistent data and reject incomplete or already running runtimes."""
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
import zipfile

import runtime


class RuntimeSafetyTest(unittest.TestCase):
    def test_web2_icons_are_optional_and_do_not_include_skin_code(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(runtime, 'ROOT', root / 'kura/kura-dev-runtime'):
                runtime.stage_web2_icons(root)
                self.assertFalse((root / 'skin').exists())
                skin = root / 'kura-management-ui/distrib/extra/console/skin'
                skin.mkdir(parents=True)
                (skin / 'favicon.ico').write_bytes(b'icon')
                (skin / 'custom.js').write_bytes(b'script')
                (skin / 'favicon-16x16.png').symlink_to(skin / 'custom.js')
                runtime.stage_web2_icons(root)
                self.assertEqual(['favicon.ico'], [p.name for p in (root / 'skin').iterdir()])

    def test_initialization_never_replaces_existing_snapshot_or_key(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            values = {'KURA_HTTP_PORT': 18080, 'KURA_HTTPS_PORT': 18443, 'KURA_CLIENT_AUTH_PORT': 18444}
            runtime.initialize(home, values)
            snapshot = home / 'user/snapshots/snapshot_0.xml'
            text = snapshot.read_text()
            self.assertNotIn('@KURA_DEV_HOME@', text)
            self.assertNotIn('@KEYSTORE_PASSWORD@', text)
            self.assertIn('18443', text)
            self.assertEqual(snapshot.stat().st_mode & 0o777, 0o600)
            store = home / 'user/security/httpskeystore.ks'
            self.assertEqual(store.stat().st_mode & 0o777, 0o600)
            identity = store.read_bytes()
            password = ET.fromstring(text).findtext(
                ".//{*}configuration[@pid='HttpsKeystore']/{*}properties/{*}property[@name='keystore.password']/{*}value")
            keytool = Path(os.environ['JAVA_HOME']) / 'bin/keytool' if os.environ.get('JAVA_HOME') else 'keytool'
            cert = subprocess.check_output([keytool, '-exportcert', '-alias', 'localhost', '-keystore', store,
                                            '-storepass:env', 'KURA_DEV_STOREPASS'],
                                           env={**os.environ, 'KURA_DEV_STOREPASS': password})
            self.assertTrue(cert)
            snapshot.write_text('user modified snapshot')
            key = home / 'user/security/test.key'
            key.write_bytes(b'private user data')
            runtime.initialize(home, values)
            self.assertEqual(snapshot.read_text(), 'user modified snapshot')
            self.assertEqual(key.read_bytes(), b'private user data')
            self.assertEqual(identity, store.read_bytes())

    def test_no_orphaned_snapshot_or_replacement_on_identity_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            store = home / 'user/security/httpskeystore.ks'
            with patch('runtime.subprocess.run') as keytool:
                keytool.return_value.returncode = 1
                with self.assertRaisesRegex(ValueError, 'keytool'):
                    runtime.initialize(home, runtime.ports())
            self.assertFalse(store.exists())
            store.write_bytes(b'personal identity')
            with self.assertRaisesRegex(ValueError, 'Existing HTTPS keystore'):
                runtime.initialize(home, runtime.ports())
            self.assertEqual(store.read_bytes(), b'personal identity')
            self.assertFalse((home / 'user/snapshots/snapshot_0.xml').exists())

    def test_data_cannot_be_in_clean_output(self):
        with patch.dict(os.environ, {'KURA_DEV_HOME': str(runtime.ROOT / 'target/data')}):
            with self.assertRaisesRegex(ValueError, 'outside target'):
                runtime.data_home('macos')

    def test_concurrent_snapshot_wins_without_leaving_an_unpaired_certificate(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            seed = home / 'user/snapshots/snapshot_0.xml'
            store = home / 'user/security/httpskeystore.ks'
            link = os.link

            def publish(source, destination):
                if destination == seed:
                    seed.write_text('existing snapshot')
                link(source, destination)

            with patch.object(runtime.os, 'link', side_effect=publish):
                with self.assertRaises(FileExistsError):
                    runtime.initialize(home, runtime.ports())
            self.assertEqual('existing snapshot', seed.read_text())
            self.assertFalse(store.exists())

    def test_busy_port_fails_with_exact_port(self):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            port = listener.getsockname()[1]
            with self.assertRaisesRegex(ValueError, str(port)):
                runtime.check_ports({'KURA_HTTP_PORT': port})

    def test_suspended_debugger_is_protected_even_without_http_port(self):
        output = f' 9876 /jdk/bin/java -agentlib:jdwp=suspend=y -jar {runtime.RUNTIME}/launcher.jar\n'
        with patch('runtime.subprocess.run', return_value=subprocess.CompletedProcess([], 0, output)):
            with self.assertRaisesRegex(ValueError, 'JVM 9876'):
                runtime.guard()

    def test_missing_nested_jar_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'broken.jar'
            with zipfile.ZipFile(path, 'w') as jar:
                jar.writestr('META-INF/MANIFEST.MF', 'Manifest-Version: 1.0\nBundle-ClassPath: .,\n lib/missing.jar\n')
            with self.assertRaisesRegex(ValueError, 'missing Bundle-ClassPath lib/missing.jar'):
                runtime.read_manifest(path)


class RuntimeDataTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name) / 'home'
        self.environment = patch.dict(os.environ, {}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        runtime.initialize(self.home, runtime.ports())

    def rest_ports(self):
        path, _ = runtime.snapshot(self.home)
        return [int(v.text) for v in ET.parse(path).findall(
            f".//{{*}}configuration[@pid='{runtime.REST_PID}']/{{*}}properties/"
            "{*}property[@name='allowed.ports']/{*}value")]

    def set_listeners(self, **groups):
        path, doc = runtime.snapshot(self.home)
        properties = runtime.http_properties(doc)
        for key, entries in groups.items():
            prop = properties[runtime.PORT_PROPERTIES[key]]
            if entries is None:
                prop.parentNode.removeChild(prop)
                continue
            for value in list(prop.getElementsByTagName('esf:value')):
                prop.removeChild(value)
            for port in entries:
                value = prop.appendChild(doc.createElementNS(prop.namespaceURI, 'esf:value'))
                value.appendChild(doc.createTextNode(str(port)))
        path.write_bytes(doc.toxml(encoding='utf-8'))
        return path

    def test_http_only_does_not_restore_tls_or_grant_rest(self):
        path = self.set_listeners(KURA_HTTPS_PORT=[], KURA_CLIENT_AUTH_PORT=None)
        before = path.read_bytes()
        with patch.object(runtime, 'check_ports') as check:
            values = runtime.ports(self.home, check=True)
            check.assert_called_once_with({'KURA_HTTP_PORT': 8080})
        self.assertEqual({'KURA_HTTP_PORT': 8080, 'KURA_HTTPS_PORT': None, 'KURA_CLIENT_AUTH_PORT': None}, values)
        runtime.apply_port_overrides(self.home, values, react=True)
        self.assertEqual(path, runtime.snapshot(self.home)[0])
        self.assertEqual(before, path.read_bytes())
        self.assertEqual([8443, 8444], self.rest_ports())

    def test_prepare_cannot_carry_cached_accounts_or_port_grants_to_a_different_home(self):
        directory = self.home.parent / 'runtime'
        cache = directory / 'configuration/org.eclipse.osgi'
        cache.mkdir(parents=True)
        (directory / 'profile.json').write_text('{"ui":"dual"}')
        (directory / 'launch.json').write_text(json.dumps({'dataHome': str(self.home)}))
        other = self.home.parent / 'second'
        with patch.object(runtime, 'RUNTIME', directory), patch.object(runtime, 'guard'), \
                patch.dict(os.environ, {'KURA_DEV_HOME': str(other)}):
            with self.assertRaisesRegex(ValueError, 'Equinox cache'):
                runtime.prepare('macos')
        self.assertFalse(other.exists())
        self.assertTrue(cache.exists())
        self.assertEqual(str(self.home), json.loads((directory / 'launch.json').read_text())['dataHome'])

    def test_empty_http_stays_disabled_until_explicit_override(self):
        original = self.set_listeners(KURA_HTTP_PORT=[])
        before = original.read_bytes()
        self.assertIsNone(runtime.ports(self.home)['KURA_HTTP_PORT'])
        with patch.dict(os.environ, {'KURA_HTTP_PORT': '19880'}):
            runtime.apply_port_overrides(self.home, runtime.ports(self.home), react=True)
        self.assertEqual(before, original.read_bytes())
        self.assertEqual(19880, runtime.ports(self.home)['KURA_HTTP_PORT'])
        self.assertEqual([8443, 8444], self.rest_ports())

    def test_secondary_listeners_are_checked_and_do_not_get_overwritten(self):
        self.set_listeners(KURA_HTTP_PORT=[8111, 8222], KURA_HTTPS_PORT=[8333], KURA_CLIENT_AUTH_PORT=[])
        with patch.object(runtime, 'check_ports') as check, patch.dict(os.environ, {'KURA_HTTP_PORT': '8112'}):
            values = runtime.ports(self.home, check=True)
            self.assertEqual(8112, values['KURA_HTTP_PORT'])
            check.assert_any_call({'KURA_HTTP_PORT': 8222})
            runtime.apply_port_overrides(self.home, values, react=True)
        prop = runtime.http_properties(runtime.snapshot(self.home)[1])['http.ports']
        self.assertEqual(['8112', '8222'], [v.firstChild.nodeValue for v in prop.getElementsByTagName('esf:value')])
        self.set_listeners(KURA_HTTPS_PORT=[8222])
        with self.assertRaisesRegex(ValueError, 'distinct'):
            runtime.ports(self.home)

    def test_react_session_ports_follow_only_the_https_connectors(self):
        self.assertEqual([8443, 8444], self.rest_ports())
        with patch.dict(os.environ, {'KURA_HTTP_PORT': '18080', 'KURA_HTTPS_PORT': '18443',
                                     'KURA_CLIENT_AUTH_PORT': '18444'}):
            runtime.apply_port_overrides(self.home, runtime.ports(self.home), react=True)
            self.assertEqual([18443, 18444], self.rest_ports())
            runtime.apply_port_overrides(self.home, runtime.ports(self.home), react=True)
        self.assertEqual('snapshot_1.xml', runtime.snapshot(self.home)[0].name)

    def test_react_upgrades_missing_or_default_rest_ports_without_editing_prior_snapshots(self):
        for case in ('missing-component', 'missing-property', 'appliance', 'restricted', 'empty'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                home = Path(directory)
                folder = home / 'user/snapshots'
                folder.mkdir(parents=True)
                path = folder / 'snapshot_42.xml'
                _, doc = runtime.snapshot(self.home)
                rest = next(c for c in doc.getElementsByTagName('*') if c.getAttribute('pid') == runtime.REST_PID)
                allowed = next(p for p in rest.getElementsByTagName('*') if p.getAttribute('name') == 'allowed.ports')
                if case == 'missing-component':
                    rest.parentNode.removeChild(rest)
                elif case == 'missing-property':
                    allowed.parentNode.removeChild(allowed)
                else:
                    ports = list(allowed.getElementsByTagName('esf:value'))
                    for i, entry in enumerate(ports):
                        if case == 'empty':
                            allowed.removeChild(entry)
                        else:
                            entry.firstChild.nodeValue = str(([443, 4443] if case == 'appliance' else [9443, 9444])[i])
                original = doc.toxml(encoding='utf-8')
                path.write_bytes(original)
                runtime.apply_port_overrides(home, runtime.ports(home), react=True)
                self.assertEqual(original, path.read_bytes())
                latest, migrated = runtime.snapshot(home)
                if case in ('restricted', 'empty'):
                    self.assertEqual(path, latest)
                else:
                    self.assertEqual('snapshot_43.xml', latest.name)
                    self.assertEqual(0o600, latest.stat().st_mode & 0o777)
                    field = next(p for p in migrated.getElementsByTagName('*') if p.getAttribute('name') == 'allowed.ports')
                    self.assertEqual(['8443', '8444'], [p.firstChild.nodeValue for p in field.getElementsByTagName('esf:value')])

    def test_existing_snapshot_ports_are_used_without_overwriting_data(self):
        seed = self.home / 'user/snapshots/snapshot_0.xml'
        original = seed.read_bytes()
        with patch.dict(os.environ, {'KURA_HTTP_PORT': '18080'}):
            values = runtime.ports(self.home)
            runtime.apply_port_overrides(self.home, values)
        self.assertEqual(18080, runtime.ports(self.home)['KURA_HTTP_PORT'])
        self.assertEqual(original, seed.read_bytes())
        runtime.initialize(self.home, runtime.ports())
        self.assertEqual(original, seed.read_bytes())
        self.assertEqual(2, len(list(seed.parent.glob('snapshot_*.xml'))))

    def test_port_override_preserves_cdata_and_malformed_snapshot(self):
        seed = self.home / 'user/snapshots/snapshot_0.xml'
        text = seed.read_text()
        # Add CDATA to a known value without depending on the root element name.
        text = text.replace('<esf:value>8080</esf:value>', '<esf:value><![CDATA[8080]]></esf:value>')
        seed.write_text(text)
        bad = seed.parent / 'snapshot_1.xml'
        bad.write_text('<malformed')
        with patch.dict(os.environ, {'KURA_HTTPS_PORT': '18443'}):
            runtime.apply_port_overrides(self.home, runtime.ports(self.home))
        self.assertEqual('<malformed', bad.read_text())
        self.assertIn('<![CDATA[8080]]>', (seed.parent / 'snapshot_2.xml').read_text())

    def test_explicit_import_relocates_paths_and_leaves_source_unchanged(self):
        destination = self.home.parent / 'imported'
        secret = self.home / 'user/security/test.ks'
        secret.write_bytes(b'test-keystore')
        (self.home / 'data/example.db').write_bytes(b'test-db')
        before = (self.home / 'user/snapshots/snapshot_0.xml').read_bytes()
        with patch.dict(os.environ, {'KURA_DEV_HOME': str(destination)}), patch.object(runtime, 'guard'):
            runtime.import_data('macos', self.home)
            with self.assertRaisesRegex(ValueError, 'empty KURA_DEV_HOME'):
                runtime.import_data('macos', self.home)
        self.assertEqual(before, (self.home / 'user/snapshots/snapshot_0.xml').read_bytes())
        self.assertEqual(b'test-keystore', (destination / 'user/security/test.ks').read_bytes())
        self.assertEqual(b'test-db', (destination / 'data/example.db').read_bytes())
        self.assertTrue(str(destination.resolve()) in (destination / 'user/snapshots/snapshot_0.xml').read_text())
        self.assertFalse((destination / 'configuration').exists())

    def test_eclipse_layout_imports_snapshots_keystores_and_camel_scripts(self):
        (self.home / 'user/snapshots').rename(self.home / 'snapshots')
        scripts = self.home / 'camel/scripts'
        scripts.mkdir(parents=True)
        script = scripts / 'init.groovy'
        script.write_text(f'new File("{self.home}/camel/routes/example.xml")')
        key = self.home / 'user/security/https.ks'
        key.write_bytes(b'private-key-store')
        source_files = {p.relative_to(self.home): p.read_bytes() for p in self.home.rglob('*') if p.is_file()}
        destination = self.home.parent / 'imported'
        with patch.dict(os.environ, {'KURA_DEV_HOME': str(destination)}), patch.object(runtime, 'guard'):
            runtime.import_data('macos', self.home)
        self.assertEqual(source_files, {p.relative_to(self.home): p.read_bytes()
                                      for p in self.home.rglob('*') if p.is_file()})
        self.assertIsNotNone(runtime.snapshot(destination)[1])
        self.assertIn(str(destination), (destination / 'camel/scripts/init.groovy').read_text())
        self.assertNotIn(str(self.home), (destination / 'camel/scripts/init.groovy').read_text())
        self.assertEqual(b'private-key-store', (destination / 'user/security/https.ks').read_bytes())
        self.assertEqual(0o600, (destination / 'user/security/https.ks').stat().st_mode & 0o777)

    def test_import_rejects_ambiguous_snapshot_layout_and_linked_scripts(self):
        destination = self.home.parent / 'imported'
        (self.home / 'snapshots').mkdir()
        with patch.dict(os.environ, {'KURA_DEV_HOME': str(destination)}), patch.object(runtime, 'guard'):
            with self.assertRaisesRegex(ValueError, 'exactly one snapshot directory'):
                runtime.import_data('macos', self.home)
            (self.home / 'snapshots').rmdir()
            (self.home / 'camel').mkdir()
            (self.home / 'camel/external').symlink_to(self.home / 'user/security', target_is_directory=True)
            with self.assertRaisesRegex(ValueError, 'symlinks'):
                runtime.import_data('macos', self.home)
        self.assertFalse(destination.exists())



if __name__ == '__main__':
    unittest.main()
