# CI entry migration — 2026-10-10

The Jenkins pipeline now invokes the same ordinary Maven workspace entry used by
the validated local build: `RUN_TESTS=1 RUN_IT=1 BUILD_DOCKER=0 ./build-all.sh`.
It runs ordinary JUnit 5, real Equinox and HTTP/MQTT tests, then builds the existing
packages and development runtime. It does not launch the development application,
run device/D-Bus checks, or build Docker images.

The pipeline obtains Maven/JDK from the agent environment and checks Maven 3.10.x
and JDK 21 before any build. It does not assume that Eclipse's Jenkins tool names,
Kubernetes pod templates, GitLab configuration or Sonar credentials exist in this
fork. The former upstream Sonar/quality-gate stages are not carried over: a fork
Sonar service must be configured explicitly before adding such a gate. Test
failures are never ignored or automatically rerun by this entry.

## Agent/workspace contract

Use a dedicated agent/job workspace with `kura/` and the 13 sibling checkouts
required by `build-all.sh` immediately beside it. The pipeline checks out its SCM
revision into `kura/`; provision matching, pinned sibling revisions independently.
It neither guesses remote URLs/credentials nor silently switches sibling branches.
Missing siblings fail preflight before cleaning/building. The selected revision
and dirty state of each repository are included in the report summary.

The default gateway UI is React. The read-only preflight checks `ar` and the
inputs for the selected variant. For `react` and `dual`, provision a matching
`kura-management-console/frontend/react` checkout with Node.js 24.15.0 and npm,
or supply an absolute `KURA_EMBEDDED_ZIP` and its trusted `KURA_EMBEDDED_SHA256`.
The latter is checked in memory. Set `KURA_UI_MODE=dual` for the Web2 compatibility
job. The optional `web2` job needs no React inputs. The workspace build checks
the generated UI deb against the selected mode before continuing.

Set `JAVA_HOME`, put Maven 3.10 on PATH or set `MVN` to its executable, and provide
Python 3.8 or newer and Git. Optionally set `KURA_CI_AGENT_LABEL` to an actual
configured Jenkins label; no new agent/tool installation name is presumed. Use a
separate workspace for each job because the existing build cleans module targets.
Never point the build at the user's active IDEA/runtime checkout. Set
`KURA_DEV_HOME` to a dedicated job profile outside generated targets; runtime
assembly otherwise prepares the default personal profile even without launching
the application. Keep the same profile environment for assembly and launch.

For a base gateway job, export `KURA_BUILD_SCOPE=base` for both preflight and
build. This excludes `kura-yofc-runtime`, `yofc-iot`, the complete development
runtime and the PLC4X prerequisite. Preflight and test reporting use the same
repository set. The default `workspace` job keeps the full set of modules.

For the full workspace, PLC4X is an independently built prerequisite. Install the matching
source-built PLC4X artifacts in the selected Maven repository first. Preflight
checks the toolchain/layout only; it does not claim to verify that cache content.
Set `KURA_MAVEN_REPO=/absolute/cache` consistently for that prerequisite and this
workspace build. This entry does not expand PLC4X or YOFC tests.

```sh
bash tools/ci/verify-workspace.sh --check  # read-only toolchain/layout check
bash tools/ci/verify-workspace.sh         # full build in the dedicated checkout
KURA_BUILD_SCOPE=base bash tools/ci/verify-workspace.sh --check  # base job
```

## Test evidence

The collector only copies Surefire/Failsafe XML files newer than this build's start
and backed by a corresponding current Java source. The separate validation
evidence also hashes that source and compares it with the original audited
checkout. It handles nested classes and retains
the latest report per repository/module/class, avoiding repeated reactor counts.
Reports from deleted sources are listed as excluded. The pipeline publishes this
filtered set, rather than globbing every old target directory in the workspace.

A failed build remains failed even if report collection succeeds. Current failed
test reports are retained, while zero current tests is an error. Prior CI reports
are removed before starting a build so an interrupted run cannot publish a prior
success. Distribution artifacts are archived only after a successful build.

The JDK 11/Maven 3.6.2 Travis definition targeted removed examples/PDE tests and
performed destructive cache resets. It and its Java 6/7/8 toolchain file had no
remaining repository consumers and are removed. Their history remains in Git.
No live CI job, account, credential or server setting was modified.

## Local verification and limits

On macOS, the actual Maven 3.10.0/JDK 21 preflight passed. Five Python regression
checks cover stale/deleted reports, nested/deduplicated classes, failed and empty
runs, required workspace/toolchain checks, preserved build failure and old-report
cleanup. Jenkinsfile parses with the locally available Groovy 4.0.31 compiler;
this is syntax validation, not Jenkins plugin/server execution.

The earlier collector replay against endpoint reports returned 184 passing
invocations. A later actual full wrapper run in 14 dedicated, pinned macOS
checkouts completed with exit code 0: **5515 invocations, zero failures/errors,
nine skips; 407 reports and zero exclusions**. Report digests and associated
source digests matched the archive and original audited checkouts. See the
[current workspace regression](../testing/current-workspace-ci-validation-20261010.md).
All 14 validation worktrees remained clean, and hashes of the 33 protected
personal profile files were unchanged, with no new or removed files.

No Jenkins server run or additional Linux validation was performed. Deployment
to a live CI service remains an environment integration step, not a claimed
passing result. The complete Mac application business probe has its own evidence;
the wrapper itself does not launch the application.

## Optional EN 50716 PMD report

After the workspace build, run `bash tools/ci/pmd.sh` in the Core repository.
On a prepared Jenkins agent, set `KURA_PMD=1` to archive the aggregate report
from `kura/target/pmd.xml` relative to this repository. The script honors
`MVN` and `KURA_MAVEN_REPO`. It invokes `pmd:aggregate-pmd` once with the
`en50716` profile. Using the check goal here would also launch per-module
reports with default rules on generated Equinox and Aries sources.

Rule violations are informational. A missing or malformed report or a
reported processing or rule configuration error fails the stage. The script
deletes the previous report before each run to avoid archiving stale results.

The Maven profile pins the Eclipse Kura Basic Integrity rules to one upstream
revision. For an offline build, cache the Maven artifacts and point
`KURA_PMD_RULESET` to an absolute path to the same rules file. No Jenkins tool
installation, Sonar instance or quality gate is required for this report.

## Optional test traceability

Provision the Allure 3 CLI on the build agent (`ALLURE_BIN` can select the
executable). Set `KURA_ALLURE=1` for Jenkins or run the following locally.

```bash
KURA_ALLURE=1 bash tools/ci/verify-workspace.sh
python3 -B tools/ci/allure-report.py
```

The entry creates a fresh `target/ci/allure-results` directory and exports
its absolute path as `KURA_ALLURE_RESULTS_DIR`. The shared Maven parent then
adds the Allure JUnit Platform listener and Eclipse Kura test annotations at
test scope. Existing JUnit 5 dependency management remains active. No listener
or annotation bundle is installed in the gateway. The first opt-in build needs
the test annotations from the Eclipse Kura releases repository.

Jenkins archives `target/ci/allure-report/index.html` after a successful run.
The static page includes the Core commit and optional build number. Inspect it
before sharing, as assertion details can include values from test fixtures.
JUnit XML and the existing CI summary remain the authoritative counts.
Tests outside the shared parent and tests reported as a group by a launcher
can have different totals in Allure.
