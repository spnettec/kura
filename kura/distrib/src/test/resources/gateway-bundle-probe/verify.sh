#!/bin/sh
# SPDX-License-Identifier: EPL-2.0
set -eu
if [ "$#" -ne 1 ] || [ ! -d "$1" ]; then
    echo "Usage: $0 /absolute/path/to/extracted/plugins" >&2
    exit 2
fi
here=$(CDPATH='' cd -P -- "$(dirname -- "$0")" && pwd)
plugins=$(CDPATH='' cd -P -- "$1" && pwd)
set -- "$plugins"/org.eclipse.osgi-*.jar
if [ "$#" -ne 1 ] || [ ! -f "$1" ]; then
    echo "Expected one Equinox framework at the top of $plugins" >&2
    exit 2
fi
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
trap 'exit 1' HUP INT TERM
javac --release 21 -encoding UTF-8 -d "$work" -cp "$1" "$here/VerifyGatewayBundles.java"
java -Djava.io.tmpdir="$work" -cp "$1:$work" VerifyGatewayBundles "$plugins"
