# SPDX-License-Identifier: EPL-2.0
"""A clean pure runtime must not resolve GWT, even with a populated developer cache."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from xml.etree import ElementTree as ET

import generate_pom
from network_profiles import profile_spec


class RuntimeUiTest(unittest.TestCase):
    def _idea_macos_goals(self, name):
        config = ET.parse(generate_pom.ROOT.parent / '.run' / f'{name}.run.xml').find('configuration')
        self.assertEqual(config.get('name'), name)
        self.assertEqual(config.get('type'), 'JarApplication')
        opts = {option.get('name'): option.get('value') for option in config.findall('option')}
        directory = '$PROJECT_DIR$/kura-dev-runtime/target/runtime'
        self.assertEqual(opts['WORKING_DIRECTORY'], directory)
        self.assertEqual(opts['JAR_PATH'], directory + '/launcher.jar')
        self.assertEqual(opts['VM_PARAMETERS'], f'@"{directory}/jvm.args"')
        self.assertIn(f'-configuration "{directory}/configuration"', opts['PROGRAM_PARAMETERS'])
        self.assertEqual(opts['ALTERNATIVE_JRE_PATH'], '21')
        self.assertEqual(opts['ALTERNATIVE_JRE_PATH_ENABLED'], 'true')
        task = config.find('method/option[@name="Maven.BeforeRunTask"]')
        self.assertEqual(task.get('enabled'), 'true')
        self.assertEqual(task.get('file'), '$PROJECT_DIR$/pom.xml')
        args = task.get('goal').split()
        self.assertEqual({':kura-workspace', ':kura-dev-runtime'}, set(args[args.index('-pl') + 1].split(',')))
        self.assertIn('-am', args)
        self.assertIn('install', args)
        self.assertIn('-Dkura.dev.profile=macos', args)
        return args

    def test_idea_macos_builds_the_react_runtime_it_launches(self):
        args = self._idea_macos_goals('Kura macOS')
        self.assertIn('-Pworkspace', args)
        self.assertIn('-Dkura.dev.ui=react', args)
        self.assertIn('-Dkura.ui.reactOnly=true', args)
        self.assertNotIn('web2', ' '.join(args))

    def test_idea_macos_dual_opts_into_web2_alongside_react(self):
        args = self._idea_macos_goals('Kura macOS Dual')
        self.assertIn('-Pworkspace,web2-compat', args)
        self.assertEqual(['-Dkura.dev.ui=dual'], [arg for arg in args if arg.startswith('-Dkura.dev.ui=')])
        self.assertFalse(any(arg.startswith('-Dkura.ui.reactOnly=') for arg in args))

    def test_launcher_requests_the_same_ui_during_assembly_and_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'tools').mkdir()
            shutil.copy2(generate_pom.ROOT / 'run.sh', root)
            (root / 'tools/runtime.py').write_text(
                'import json, os, sys\nprint(json.dumps([os.environ["KURA_UI_MODE"], sys.argv[1:]]))\n')
            mvn = root / 'mvn'
            mvn.write_text('#!/bin/sh\nprintf "%s\\n" "$@" >maven-args\n')
            mvn.chmod(0o755)
            for mode, option in (('react', None), ('dual', '-Pweb2-compat'),
                                 ('web2', '-Dkura.ui.reactOnly=false')):
                with self.subTest(mode=mode):
                    env = dict(os.environ, MVN=str(mvn))
                    env.pop('KURA_UI_MODE', None)
                    args = []
                    if mode == 'dual':
                        env['KURA_UI_MODE'] = 'web2'
                        args = ['--ui', mode]  # CLI wins over the environment.
                    elif mode == 'web2':
                        env['KURA_UI_MODE'] = mode
                    record = root / 'maven-args'
                    for prefix in ([], ['--no-build']):
                        result = subprocess.check_output(['bash', 'run.sh', *prefix, *args],
                                                         cwd=root, env=env, text=True)
                        selected, launcher = json.loads(result)
                        self.assertEqual(mode, selected)
                        self.assertNotIn('--no-build', launcher)
                        if prefix:
                            self.assertFalse(record.exists())
                            continue
                        flags = record.read_text().splitlines()
                        record.unlink()
                        self.assertIn('-Dkura.dev.ui=' + mode, flags)
                        self.assertEqual([option] if option else [],
                                         [s for s in flags if s in ('-Pweb2-compat', '-Dkura.ui.reactOnly=false')])

    def test_modes_filter_exactly_the_optional_entrypoints(self):
        spec, _ = profile_spec('none')
        for mode, wanted in (('web2', {'org.eclipse.kura.web2', 'org.apache.commons.commons-csv'}),
                             ('react', {'org.eclipse.kura.web.react'}),
                             ('dual', {'org.eclipse.kura.web2', 'org.eclipse.kura.web.react',
                                       'org.apache.commons.commons-csv'})):
            selected = generate_pom.selected_bundles(spec['bundles'], mode)
            self.assertEqual(wanted, {b['symbolicName'] for b in selected if b.get('ui')})
            self.assertIn('org.eclipse.kura.management.local', [b['symbolicName'] for b in selected])
        with self.assertRaises(ValueError):
            generate_pom.selected_bundles(spec['bundles'], 'typo')

    def test_maven_collector_and_runtime_agree(self):
        project = ET.fromstring(generate_pom.pom())
        ns = {'m': 'http://maven.apache.org/POM/4.0.0'}
        spec, _ = profile_spec('none')
        common = {item.text for item in project.findall('./m:build//m:artifactItem/m:artifactId', ns)}
        self.assertIn('org.eclipse.kura.management.local', common)
        self.assertNotIn('org.eclipse.kura.web2', common)
        self.assertNotIn('commons-csv', common)
        self.assertNotIn('org.eclipse.kura.web.react', common)
        self.assertEqual('react', project.findtext('./m:properties/m:kura.dev.ui', namespaces=ns))
        for mode in generate_pom.UI_MODES:
            profile = project.find(f'./m:profiles/m:profile[m:id="dev-ui-{mode}"]', ns)
            self.assertEqual(mode == 'react', profile.findtext('./m:activation/m:activeByDefault', namespaces=ns) == 'true')
            selected = [b for b in generate_pom.selected_bundles(spec['bundles'], mode) if 'ui' in b]
            self.assertEqual({b['coordinates'].split(':')[1] for b in selected},
                             {item.text for item in profile.findall('.//m:artifactItem/m:artifactId', ns)})
            self.assertEqual({b['symbolicName'] for b in selected if 'module' in b},
                             {item.text for item in profile.findall('./m:dependencies/m:dependency/m:artifactId', ns)})
