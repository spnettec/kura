#!/usr/bin/env python3
# SPDX-License-Identifier: EPL-2.0
"""A stale consumer must fail distribution preparation before an unusable deb."""
import ast
import hashlib
import importlib.util
from pathlib import Path
import stat
import tempfile
import unittest
import zipfile

SPEC = importlib.util.spec_from_file_location('prepare_key_service',
    Path(__file__).resolve().parents[2] / 'kura-core/prepare-key-service.py')
PREPARE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PREPARE)


class CryptoPackageInputsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.assembly = self.root / 'assembly'
        self.modules = self.root / 'modules'
        self.provider = self.bundle('org.eclipse.kura.api', export='2.0.0')
        self.consumer = self.bundle('org.eclipse.kura.http.server.manager', imports='[2.0,3.0)')

    def manifest(self, name, *, export=None, imports=None):
        rows = ['Manifest-Version: 1.0', 'Bundle-SymbolicName: ' + name]
        for header, version in (('Import-Package', imports), ('Export-Package', export)):
            if version is not None:
                rows.append(header + ': javax.net.ssl,org.eclipse.kura.crypto;\r\n version="' + version + '"')
        return ('\r\n'.join(rows) + '\r\n\r\n').encode()

    def bundle(self, name, **versions):
        source = self.modules / name / 'META-INF/MANIFEST.MF'
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(self.manifest(name, **versions))
        target = self.assembly / 'plugins/4s' / (name + '.jar')
        target.parent.mkdir(parents=True, exist_ok=True)
        self.replace_jar(target, name, **versions)
        return target

    def replace_jar(self, target, name, **versions):
        with zipfile.ZipFile(target, 'w') as archive:
            archive.writestr('META-INF/MANIFEST.MF', self.manifest(name, **versions))

    def verify(self):
        return PREPARE.verify_crypto_imports(self.assembly, self.modules)

    def test_current_folded_contracts_are_accepted(self):
        self.assertEqual(2, len(self.verify()))

    def test_retained_repair_and_upgrade_pin_the_same_final_controls(self):
        guard = self.root / 'guard.py'
        guard.write_text('pass\n')
        previous = dict(postinstSha256='1' * 64, manifestSha256='2' * 64, packageVersion='1')
        for predecessor in (None, previous):
            with self.subTest(repair=bool(predecessor)):
                for hook in ('postinst', 'prerm', 'postrm'):
                    (self.root / hook).write_text('#!/bin/bash\n# ' + hook + '\n')
                preinst = self.root / 'preinst'
                preinst.write_text('#!/bin/bash\nraise RuntimeError("Kura upgrade copy was not embedded")\n'
                                   'raise RuntimeError("Kura retained layout repair was not embedded")\n')
                PREPARE.finalize_upgrade_controls(self.root, guard, self.assembly, predecessor)
                fields = {line.split(' = ', 1)[0]: ast.literal_eval(line.split(' = ', 1)[1])
                          for line in preinst.read_text().splitlines()
                          if line.startswith(('_KURA_LAYOUT_REPAIR_POSTINST_SHA256 = ',
                                              '_KURA_LAYOUT_REPAIR_PREDECESSOR = ',
                                              '_KURA_EMBEDDED_UPGRADE_PAYLOAD = '))}
                self.assertEqual(predecessor, fields['_KURA_LAYOUT_REPAIR_PREDECESSOR'])
                pins = fields['_KURA_EMBEDDED_UPGRADE_PAYLOAD']['controls']
                for hook in ('postinst', 'prerm', 'postrm'):
                    actual = (self.root / hook).read_bytes()
                    self.assertIn(b'KURA_FIREWALL_MAINTENANCE', actual)
                    self.assertEqual(hashlib.sha256(actual).hexdigest(), pins[hook])
                self.assertEqual(pins['postinst'], fields['_KURA_LAYOUT_REPAIR_POSTINST_SHA256'])

    def test_old_http_consumer_is_rejected(self):
        self.replace_jar(self.consumer, 'org.eclipse.kura.http.server.manager', imports='[1.2,2.0)')
        with self.assertRaisesRegex(RuntimeError, 'Stale crypto API build input.*http.server.manager'):
            self.verify()

    def test_stale_provider_is_rejected(self):
        self.replace_jar(self.provider, 'org.eclipse.kura.api', export='1.3.0')
        with self.assertRaisesRegex(RuntimeError, 'Stale crypto API build input.*org.eclipse.kura.api'):
            self.verify()

    def test_missing_new_consumer_import_is_rejected(self):
        self.replace_jar(self.consumer, 'org.eclipse.kura.http.server.manager')
        with self.assertRaisesRegex(RuntimeError, 'Stale crypto API build input.*http.server.manager'):
            self.verify()

    def test_missing_current_source_contract_is_rejected(self):
        (self.modules / 'org.eclipse.kura.http.server.manager/META-INF/MANIFEST.MF').unlink()
        with self.assertRaisesRegex(RuntimeError, 'Missing handwritten crypto contract'):
            self.verify()

    def test_duplicate_provider_is_rejected(self):
        self.replace_jar(self.provider.with_name('duplicate.jar'), 'org.eclipse.kura.api', export='2.0.0')
        with self.assertRaisesRegex(RuntimeError, 'Duplicate crypto API build input'):
            self.verify()

    def test_incomplete_assembly_is_rejected(self):
        self.consumer.unlink()
        with self.assertRaisesRegex(RuntimeError, 'Incomplete crypto API build inputs'):
            self.verify()

    def test_private_jar_stage_is_independent_of_build_umask(self):
        def make_jar(path, directory_mode, file_mode, payload):
            with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
                for name, mode, data in (
                    ('org/', stat.S_IFDIR | directory_mode, b''),
                    ('org/Example.class', stat.S_IFREG | file_mode, payload),
                ):
                    entry = zipfile.ZipInfo(name)
                    entry.create_system = 3
                    entry.external_attr = mode << 16
                    archive.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED)

        published = self.root / 'published.jar'
        fresh = self.root / 'fresh.jar'
        staged = self.root / 'staged.jar'
        make_jar(published, 0o755, 0o644, b'original')
        make_jar(fresh, 0o700, 0o600, b'original')
        source_bytes = fresh.read_bytes()
        self.assertNotEqual(source_bytes, published.read_bytes())
        PREPARE.stage_private_jar(fresh, staged)
        self.assertEqual(staged.read_bytes(), published.read_bytes())
        self.assertEqual(fresh.read_bytes(), source_bytes)

        make_jar(fresh, 0o700, 0o600, b'changed')
        PREPARE.stage_private_jar(fresh, staged)
        self.assertNotEqual(staged.read_bytes(), published.read_bytes())
        with zipfile.ZipFile(staged) as archive:
            self.assertEqual(archive.read('org/Example.class'), b'changed')


if __name__ == '__main__':
    unittest.main()
