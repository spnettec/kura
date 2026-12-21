#!/usr/bin/env python3
"""Keep the explicit Maven artifact copy list in sync with runtime.json."""
import argparse
from pathlib import Path
from xml.dom import minidom
from network_profiles import collection_spec

ROOT = Path(__file__).resolve().parents[1]


def filename(coordinates):
    return coordinates.replace(':', '-') + '.jar'


UI_MODES = ('web2', 'react', 'dual')
DEFAULT_UI = 'react'


def selected_bundles(bundles, ui):
    if ui not in UI_MODES:
        raise ValueError(f'Unknown UI mode: {ui}')
    return [b for b in bundles if 'ui' not in b or ui == 'dual' or b['ui'] == ui]


def collection(bundles, extra=()):
    # Keep stable runtime paths for the YOFC CM and SPI Fly replacements.
    coordinates = {item['coordinates'] for item in bundles} | set(extra)
    aliases = {item['coordinates']: item['sourceCoordinates'] for item in bundles if 'sourceCoordinates' in item}
    # Explicit POM dependencies impose reactor order without importing transitive
    # runtime artifacts or flattening the OSGi classloader boundary.
    reactor_coordinates = {item['coordinates'] for item in bundles
                           if item.get('module') or item['coordinates'].startswith('p2.osgi.bundle:')} | set(aliases)
    dependencies = []
    for coordinate in sorted(reactor_coordinates):
        group, artifact, version = aliases.get(coordinate, coordinate).split(':')[:3]
        dependencies.append(f'    <dependency><groupId>{group}</groupId><artifactId>{artifact}</artifactId><version>{version}</version><type>pom</type><exclusions><exclusion><groupId>*</groupId><artifactId>*</artifactId></exclusion></exclusions></dependency>')
    items = []
    for coordinate in sorted(coordinates):
        parts = aliases.get(coordinate, coordinate).split(':')
        classifier = f'<classifier>{parts[3]}</classifier>' if len(parts) > 3 else ''
        items.append(f'                <artifactItem><groupId>{parts[0]}</groupId><artifactId>{parts[1]}</artifactId><version>{parts[2]}</version>{classifier}<destFileName>{filename(coordinate)}</destFileName></artifactItem>')
    return '\n'.join(dependencies), '\n'.join(items)


def ui_profile(bundles, mode):
    dependencies, items = collection(selected_bundles(bundles, mode))
    default = '<activeByDefault>true</activeByDefault>' if mode == DEFAULT_UI else ''
    return f"""<profile>
      <id>dev-ui-{mode}</id>
      <activation>{default}<property><name>kura.dev.ui</name><value>{mode}</value></property></activation>
      <dependencies>{dependencies}</dependencies>
      <build><plugins><plugin>
        <groupId>org.apache.maven.plugins</groupId><artifactId>maven-dependency-plugin</artifactId>
        <executions><execution>
          <id>collect-dev-ui-{mode}</id><phase>prepare-package</phase><goals><goal>copy</goal></goals>
          <configuration>
            <outputDirectory>${{project.build.directory}}/bundle-cache</outputDirectory>
            <overWriteSnapshots>true</overWriteSnapshots>
            <artifactItems>{items}</artifactItems>
          </configuration>
        </execution></executions>
      </plugin></plugins></build>
    </profile>"""


def pom():
    spec = collection_spec(ROOT)
    common = [b for b in spec['bundles'] if 'ui' not in b]
    ui = [b for b in spec['bundles'] if 'ui' in b]
    dependencies, items = collection(common, [spec['framework'], spec['launcher']])
    profiles = '\n'.join(ui_profile(ui, mode) for mode in UI_MODES)
    text = '''<?xml version="1.0" encoding="UTF-8"?>
<!-- Artifact list generated from runtime.json by tools/generate_pom.py. -->
<project xmlns="http://maven.apache.org/POM/4.0.0" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:schemaLocation="http://maven.apache.org/POM/4.0.0 https://maven.apache.org/xsd/maven-4.0.0.xsd">
  <modelVersion>4.0.0</modelVersion>
  <parent>
    <groupId>org.eclipse.kura</groupId><artifactId>kura-build-parent</artifactId><version>6.0.0-SNAPSHOT</version>
    <relativePath>../build-support/kura-build-parent/pom.xml</relativePath>
  </parent>
  <artifactId>kura-dev-runtime</artifactId>
  <packaging>pom</packaging>
  <name>Kura standalone development runtime</name>
  <properties><kura.dev.ui>''' + DEFAULT_UI + '''</kura.dev.ui><kura.dev.profile>auto</kura.dev.profile><kura.dev.network-provider>none</kura.dev.network-provider></properties>
  <dependencies>
''' + dependencies + '''
  </dependencies>
  <build>
    <plugins>
      <plugin>
        <groupId>org.apache.maven.plugins</groupId><artifactId>maven-dependency-plugin</artifactId>
        <executions><execution>
          <id>collect-runtime</id><phase>prepare-package</phase><goals><goal>copy</goal></goals>
          <configuration>
            <outputDirectory>${project.build.directory}/bundle-cache</outputDirectory>
            <overWriteSnapshots>true</overWriteSnapshots>
            <overWriteReleases>true</overWriteReleases>
            <artifactItems>
''' + items + '''
            </artifactItems>
          </configuration>
        </execution></executions>
      </plugin>
      <plugin>
        <groupId>org.codehaus.mojo</groupId><artifactId>exec-maven-plugin</artifactId>
        <executions><execution>
          <id>guard-clean-runtime</id><phase>pre-clean</phase><goals><goal>exec</goal></goals>
          <configuration>
            <executable>python3</executable>
            <arguments><argument>${project.basedir}/tools/runtime.py</argument><argument>guard</argument></arguments>
          </configuration>
        </execution><execution>
          <id>assemble-runtime</id><phase>package</phase><goals><goal>exec</goal></goals>
          <configuration>
            <executable>python3</executable>
            <arguments><argument>${project.basedir}/tools/runtime.py</argument><argument>assemble</argument><argument>--ui</argument><argument>${kura.dev.ui}</argument><argument>--profile</argument><argument>${kura.dev.profile}</argument><argument>--network-provider</argument><argument>${kura.dev.network-provider}</argument></arguments>
          </configuration>
        </execution></executions>
      </plugin>
    </plugins>
  </build>
  <profiles>''' + profiles + '''</profiles>
</project>
'''
    # Keep the checked-in Maven/IDEA formatting while making --check reproducible.
    formatted = minidom.parseString(text).toprettyxml(indent='    ', encoding='UTF-8').decode()
    return '\n'.join(line for line in formatted.splitlines() if line.strip()) + '\n'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    text = pom()
    if args.check:
        if (ROOT / 'pom.xml').read_text() != text:
            raise SystemExit('runtime.json changed: run python3 kura-dev-runtime/tools/generate_pom.py')
    else:
        (ROOT / 'pom.xml').write_text(text)
