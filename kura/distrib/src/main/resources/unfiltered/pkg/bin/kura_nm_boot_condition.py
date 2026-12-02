#!/usr/bin/env python3
# SPDX-License-Identifier: EPL-2.0
"""Condition for starting Core in a gateway with native NM ownership."""
import os
from pathlib import Path
import stat
import subprocess
import sys


def present(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def condition(root):
    writer = root / 'var/lib/kura-management-nm-writer'
    profile = root / 'etc/kura-startup/nm-native-ownership-profile.json'
    markers = (root / 'etc/kura/network-owner-agent', root / 'etc/kura/firewall-owner-agent')
    original = writer / 'firewall/imported-confirmed.json'
    journal = writer / 'nm-ownership/transaction.json'
    if not (present(profile) or present(original) or present(journal) and any(map(present, markers))):
        return

    actor = root / 'usr/bin/yofc-management-agent'
    info = actor.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o7022:
        raise ValueError('Unpaired installed native NM boot actor')
    # Only a commissioned gateway needs the group installed by Agent. The
    # actual evidence reader runs with that fixed GID and an empty capability set.
    subprocess.run(['/usr/bin/setpriv', '--regid=kura-management', '--clear-groups',
                    '--bounding-set=-all', '--inh-caps=-all', '--ambient-caps=-all',
                    '--no-new-privs', actor, 'native-nm-firewall-boot', 'check-core'],
                   check=True, timeout=30, env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C'},
                   stdin=subprocess.DEVNULL)


if __name__ == '__main__':
    try:
        if os.geteuid() != 0 or len(sys.argv) != 1:
            raise ValueError('Fixed Root native NM boot condition required')
        condition(Path('/'))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f'Core native NM startup refused: {error}', file=sys.stderr)
        sys.exit(1)
