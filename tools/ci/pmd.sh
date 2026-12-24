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
# The check goal forks one report per module with Maven's default rules,
# including on generated vendor sources. Run the configured aggregate once.
"${MVN:-mvn}" "${args[@]}" pmd:aggregate-pmd
test -s target/pmd.xml
python3 - <<'PY'
import xml.etree.ElementTree as ET

report = ET.parse("target/pmd.xml").getroot()
if report.tag.split("}")[-1] != "pmd" or any(
        item.tag.split("}")[-1] in {"error", "configerror"} for item in report.iter()):
    raise SystemExit("Incomplete PMD report. Check target/pmd.xml for analysis errors.")
PY
