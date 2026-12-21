# SPDX-License-Identifier: EPL-2.0
"""Tests for the optional read-only Equinox parent and AppCDS image."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

source = Path(__file__).resolve().parents[1] / 'main/resources/unfiltered/pkg/bin/kura_startup_cache.py'
spec = importlib.util.spec_from_file_location('cache', source)
cache = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cache)


class StartupCacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.dir = self.home / 'cache'
        self.root = self.dir / 'org.eclipse.osgi'
        self.bundle = self.home / 'plugins/1/b.jar'
        for path in (self.root / '.manager/.fileTable.1', self.root / 'framework.info.1',
                     self.root / '10/0/.cp/engine.jar', self.bundle, self.home / 'bin/start_kura_background.sh',
                     self.home / 'bin/java', self.home / 'lib/modules', self.home / 'lib/server/libjvm.so',
                     self.home / 'lib/server/classes.jsa'):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'content')
        self.config = b'osgi.configuration.cascaded=false\nosgi.clean=true\n'
        self.packages = {'kura-core': ('installed', '1'), 'kura-optional': ('not-installed', ''),
                         'kura-removed': ('config-files', '1')}
        self.args = (self.home, self.packages, self.config, [self.bundle])
        for mock in [patch.object(cache, 'CACHE', self.dir),
                     patch.object(cache.shutil, 'which', return_value=str(self.home / 'bin/java'))]:
            mock.start()
            self.addCleanup(mock.stop)
        self.seal()

    def seal(self):
        info = dict(generation=cache.generation(*self.args), files=cache.payload(self.dir, False))
        (self.dir / 'index.json').write_text(json.dumps(info))

    def test_inputs_include_location_version_order_and_replacement_at_same_path(self):
        first = cache.generation(*self.args)
        self.assertNotEqual(first, cache.generation(self.home, self.packages, self.config + b'#v2', [self.bundle]))
        self.bundle.write_bytes(b'changed')
        self.assertNotEqual(first, cache.generation(*self.args))
        self.packages['kura-core'] = ('unpacked', '2')
        with self.assertRaises(ValueError):
            cache.generation(*self.args)

    def test_explicit_clean_required(self):
        for cfg in [b'', self.config.replace(b'true', b'false'), self.config.replace(b'false', b'true')]:
            with self.assertRaises(ValueError):
                cache.generation(self.home, self.packages, cfg, [self.bundle])

    def test_never_publish_bundle_data_or_properties_or_symlinks(self):
        for rel in ('org.eclipse.osgi/14/data/state.cfg', 'config.ini', 'org.eclipse.osgi/10/0/.cp/lib.so'):
            path = self.dir / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'payload')
            with self.assertRaises(ValueError):
                cache.payload(self.dir, False)
            path.unlink()
        (self.dir / 'kura.jsa').symlink_to(self.bundle)
        with self.assertRaises(ValueError):
            cache.payload(self.dir, False)

    def test_an_incomplete_or_non_root_cache_never_enables_reuse(self):
        if os.geteuid() != 0:
            self.assertFalse(cache.select(*self.args))
        (self.root / 'framework.info.1').unlink()
        self.assertFalse(cache.select(*self.args))

    @unittest.skipUnless(os.geteuid() == 0, 'Root-owned cache')
    def test_selection_and_corrupt_cache_fallback(self):
        self.assertEqual(cache.select(*self.args), 'equinox')
        archive = self.dir / 'kura.jsa'
        archive.write_bytes(b'cds')
        self.assertFalse(cache.select(*self.args))
        self.seal()
        self.assertEqual(cache.select(*self.args), 'combined')
        archive.chmod(0o666)
        self.assertFalse(cache.select(*self.args))
        archive.chmod(0o600)
        archive.write_bytes(b'bad')
        self.assertFalse(cache.select(*self.args))
        archive.write_bytes(b'cds')
        self.bundle.write_bytes(b'changed')
        self.assertFalse(cache.select(*self.args))
        (self.dir / 'index.json').write_bytes(b'invalid')
        self.assertFalse(cache.select(*self.args))


if __name__ == '__main__':
    unittest.main()
