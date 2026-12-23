#!/usr/bin/env bash
# SPDX-License-Identifier: EPL-2.0
# Run after the workspace build, with the same JDK and local repository.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../../kura"
args=(-B -ntp -Pen50716)
if [[ -n "${KURA_MAVEN_REPO:-}" ]]; then
    args+=("-Dmaven.repo.local=$KURA_MAVEN_REPO")
fi
if [[ -n "${KURA_PMD_RULESET:-}" ]]; then
    args+=("-Den50716.ruleset=$KURA_PMD_RULESET")
fi
rm -f target/pmd.xml
"${MVN:-mvn}" "${args[@]}" pmd:aggregate-pmd-check@en50716
test -s target/pmd.xml
