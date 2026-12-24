# SPDX-License-Identifier: EPL-2.0
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("reports", TOOLS / "collect-reports.py")
reports = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reports)


class ReportCollectionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workspace = Path(self.tmp.name)
        self.repo = self.workspace / "kura"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=CI fixture",
                        "-c", "user.email=ci@localhost", "commit", "-q", "--allow-empty", "-m", "fixture"], check=True)

    def report(self, module, name, kind, stamp, tests=1, errors=0, source=True):
        module = self.repo / module
        if source:
            path = module / "src/test/java" / Path(*name.split("$", 1)[0].split(".")).with_suffix(".java")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        path = module / "target" / kind / ("TEST-" + name + ".xml")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'<testsuite name="{name}" tests="{tests}" failures="0" errors="{errors}" skipped="0"/>')
        os.utime(path, (stamp, stamp))
        return path

    def test_fresh_current_sources_and_nested_classes_are_counted_once_per_module(self):
        self.report("a", "org.Example$Nested", "surefire-reports", 101, tests=2)
        self.report("a", "org.Example$Nested", "failsafe-reports", 102, tests=3)
        self.report("b", "org.Example$Nested", "surefire-reports", 103, tests=4)
        self.report("a", "org.Stale", "surefire-reports", 99, tests=100)
        self.report("a", "org.Removed", "surefire-reports", 104, tests=200, source=False)
        result = reports.collect(self.workspace, ["kura"], 100)
        self.assertEqual(7, result["totals"]["tests"])
        self.assertEqual(2, len(result["reports"]))
        self.assertEqual(1, len(result["excluded"]))

    def test_legacy_test_tree_requires_an_explicit_module_test_source_directory(self):
        for module, directory in (("camel", "test"), ("other", "../test"), ("undeclared", None)):
            self.report(module, "org.Example$Nested", "surefire-reports", 101, tests=8, source=False)
            source = self.repo / module / "test/org/Example.java"
            source.parent.mkdir(parents=True)
            source.touch()
            if directory:
                (self.repo / module / "pom.xml").write_text(
                    '<project xmlns="http://maven.apache.org/POM/4.0.0"><build>'
                    f'<testSourceDirectory>{directory}</testSourceDirectory></build></project>')
        result = reports.collect(self.workspace, ["kura"], 100)
        self.assertEqual(8, result["totals"]["tests"])
        self.assertEqual(["kura/camel/test/org/Example.java"], [r["source"] for r in result["reports"]])
        self.assertEqual(2, len(result["excluded"]))

    def test_pmd_runs_one_aggregate_report_and_requires_complete_current_xml(self):
        script = self.repo / "tools/ci/pmd.sh"
        script.parent.mkdir(parents=True)
        shutil.copy2(TOOLS / "pmd.sh", script)
        report = self.repo / "kura/target/pmd.xml"
        report.parent.mkdir(parents=True)
        maven = self.repo / "probe"
        maven.write_text('#!/bin/bash\nset -eu\n[[ "${!#}" == "pmd:aggregate-pmd" ]] || exit 22\n'
                          'if [[ -n "$REPORT" ]]; then printf "%s" "$REPORT" > target/pmd.xml; fi\n')
        maven.chmod(0o755)
        for xml, ok in (('<pmd><file><violation/></file></pmd>', True), ('<pmd/>', True),
                        ('<pmd xmlns="urn:pmd"><error/></pmd>', False), ('<pmd><configerror/></pmd>', False),
                        ('<unexpected/>', False), ('', False)):
            with self.subTest(xml=xml):
                report.write_text('<pmd/>')
                run = subprocess.run(["bash", script], env={**os.environ, "MVN": str(maven), "REPORT": xml},
                                     capture_output=True)
                self.assertEqual(ok, run.returncode == 0, run.stderr)

    def test_cli_preserves_failed_reports_and_rejects_empty_current_run(self):
        self.report("a", "org.Failed", "failsafe-reports", 101, errors=1)
        output = self.workspace / "result"
        command = ["python3", str(TOOLS / "collect-reports.py"), "--workspace", str(self.workspace),
                   "--repositories", "kura", "--output", str(output), "--since"]
        failed = subprocess.run(command + ["100"], capture_output=True, text=True)
        self.assertEqual(1, failed.returncode)
        self.assertEqual(1, len(list((output / "test-reports").rglob("TEST-*.xml"))))
        empty = subprocess.run(command + ["200"], capture_output=True, text=True)
        self.assertEqual(1, empty.returncode)
        self.assertFalse(list((output / "test-reports").rglob("TEST-*.xml")))
        self.assertEqual(0, json.loads((output / "summary.json").read_text())["totals"]["tests"])


class WorkspaceEntryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workspace = Path(self.tmp.name)
        self.root = self.workspace / "kura"
        (self.root / "tools/ci").mkdir(parents=True)
        self.entry = self.root / "tools/ci/verify-workspace.sh"
        shutil.copy2(TOOLS / "verify-workspace.sh", self.entry)
        # Collector contract is independently tested above; isolate build exit handling here.
        (self.root / "tools/ci/collect-reports.py").write_text('raise SystemExit(0)\n')
        self.marker = self.workspace / "build-called"
        build = self.root / "build-all.sh"
        build.write_text('#!/bin/sh\nprintf "%s %s %s" "$RUN_TESTS" "$RUN_IT" "$BUILD_DOCKER" > "$CI_MARKER"\nexit 7\n')
        build.chmod(0o755)
        self.mvn = self.workspace / "mvn"
        self.version("3.10.0", "21.0.12")
        self.env = {**os.environ, "MVN": str(self.mvn), "CI_MARKER": str(self.marker)}
        self.env.pop("KURA_UI_MODE", None)
        self.env.pop("KURA_BUILD_SCOPE", None)
        for repo in ("kura-position", "kura-opcua", "kura-deployment", "kura-networking", "kura-wires",
                     "kura-cloud", "kura-camel", "kura-artemis", "kura-container", "kura-triton",
                     "kura-management-ui", "kura-yofc-runtime", "yofc-iot"):
            (self.workspace / repo).mkdir()
            (self.workspace / repo / "pom.xml").touch()
        self.frontend = self.workspace / "kura-management-ui/bundles/org.eclipse.kura.web.react/frontend.sh"
        self.frontend.parent.mkdir(parents=True)
        self.frontend.write_text('test "$1" = --check\n')

    def version(self, maven, java):
        self.mvn.write_text(f"#!/bin/sh\nprintf 'Apache Maven {maven}\\nJava version: {java}, vendor: fixture\\n'\n")
        self.mvn.chmod(0o755)

    def run_entry(self, *args):
        return subprocess.run(["bash", str(self.entry), *args], env=self.env, capture_output=True, text=True)

    def test_read_only_preflight_and_missing_sibling(self):
        self.assertEqual(0, self.run_entry("--check").returncode)
        self.assertFalse(self.marker.exists())
        (self.workspace / "kura-networking/pom.xml").unlink()
        self.assertEqual(2, self.run_entry().returncode)
        self.assertFalse(self.marker.exists())

    def test_base_preflight_and_build_do_not_require_customer_checkouts(self):
        for repo in ("kura-yofc-runtime", "yofc-iot"):
            shutil.rmtree(self.workspace / repo)
        self.assertEqual(2, self.run_entry("--check").returncode)
        self.env["KURA_BUILD_SCOPE"] = "base"
        result = self.run_entry("--check")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotIn("PLC4X", result.stdout)
        self.assertFalse(self.marker.exists())
        (self.workspace / "kura-wires/pom.xml").unlink()
        self.assertEqual(2, self.run_entry("--check").returncode)
        self.env["KURA_BUILD_SCOPE"] = "other"
        self.assertIn("KURA_BUILD_SCOPE", self.run_entry("--check").stderr)

    def test_release_plan_separates_the_base_and_complete_idea_workspace(self):
        build = TOOLS.parents[1] / "build-all.sh"
        local = self.root / build.name
        shutil.copy2(build, local)
        (self.workspace / "kura-docker").mkdir()
        (self.workspace / "kura-docker/pom.xml").touch()
        # Record Maven calls and the two image tags without contacting a Docker daemon.
        docker = self.workspace / "docker"
        docker.write_text('#!/bin/sh\ntest "$1" = tag\n')
        docker.chmod(0o755)
        self.mvn.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$CI_MARKER"\n')
        (self.frontend.parent / "build.sh").write_text(
            'printf "UI %s %s\\n" "$WITH_REACT_DEB" "$KURA_UI_MODE" >> "$CI_MARKER"\n')
        self.env.update(BUILD_DOCKER="1", RUN_IT="0", PATH=str(self.workspace) + os.pathsep + self.env["PATH"])

        def invoke():
            self.marker.unlink(missing_ok=True)
            return subprocess.run(["bash", str(local)], env=self.env, capture_output=True, text=True)

        self.assertEqual(0, invoke().returncode)
        full = self.marker.read_text()
        for repo in ("kura-yofc-runtime", "yofc-iot", "kura-dev-runtime"):
            self.assertIn("/" + repo + "/pom.xml", full)
        self.assertNotIn("-Ddist.dp.skip=true", full)
        self.env["KURA_BUILD_SCOPE"] = "base"
        for repo in ("kura-yofc-runtime", "yofc-iot"):
            shutil.rmtree(self.workspace / repo)
        self.assertEqual(0, invoke().returncode)
        base = self.marker.read_text()
        self.assertIn("UI 1 react", base)
        self.assertIn("/kura/distrib/pom.xml", base)
        self.assertIn("/kura-deployment/pom.xml", base)
        for repo in ("kura-yofc-runtime", "yofc-iot", "kura-dev-runtime"):
            self.assertNotIn("/" + repo + "/pom.xml", base)
        images = [line for line in base.splitlines() if "/kura-docker/pom.xml" in line]
        self.assertEqual(2, len(images))
        self.assertTrue(all("-Ddist.dp.skip=true" in line for line in images))
        for scope in ("workspace", "misspelled"):
            self.env["KURA_BUILD_SCOPE"] = scope
            self.assertEqual(2, invoke().returncode)
            self.assertFalse(self.marker.exists())

    def test_wrong_toolchain_fails_before_build(self):
        self.version("3.9.6", "21.0.12")
        self.assertEqual(2, self.run_entry().returncode)
        self.version("3.10.0", "17.0.1")
        self.assertEqual(2, self.run_entry().returncode)
        self.assertFalse(self.marker.exists())

    def test_missing_console_inputs_stop_default_and_dual_only(self):
        self.frontend.write_text("exit 8\n")
        self.assertEqual(8, self.run_entry("--check").returncode)
        self.env["KURA_UI_MODE"] = "dual"
        self.assertEqual(8, self.run_entry().returncode)
        self.env["KURA_UI_MODE"] = "web2"
        self.assertEqual(0, self.run_entry("--check").returncode)
        self.env["KURA_UI_MODE"] = "unknown"
        self.assertEqual(2, self.run_entry("--check").returncode)
        self.assertFalse(self.marker.exists())

    def test_jdk21_and_newer_including_early_access_pass_read_only_preflight(self):
        for java in ("21", "21.0.13", "22.0.2", "25.0.1", "27-ea", "27.0.1.0.2"):
            with self.subTest(java=java):
                self.version("3.10.0", java)
                self.assertEqual(0, self.run_entry("--check").returncode)
                self.assertFalse(self.marker.exists())

    def test_older_or_unparseable_java_is_rejected_before_any_build(self):
        for java in ("1.8.0_442", "11.0.33", "17.0.21", "20.0.2", "unavailable", "x21.0.13"):
            with self.subTest(java=java):
                self.version("3.10.0", java)
                result = self.run_entry("--check")
                self.assertEqual(2, result.returncode)
                self.assertIn("JDK 21 or newer", result.stderr)
                self.assertFalse(self.marker.exists())

    def test_allure_is_opt_in_and_only_uses_fresh_output(self):
        output = self.root / "target/ci"
        results = output / "allure-results"
        results.mkdir(parents=True)
        stale = results / "old-result.json"
        stale.write_text("{}")
        self.env["KURA_ALLURE"] = "0"
        self.assertEqual(7, self.run_entry().returncode)
        self.assertTrue(stale.exists())
        self.env["KURA_ALLURE"] = "1"
        self.assertEqual(0, self.run_entry("--check").returncode)
        self.assertTrue(stale.exists())
        (self.root / "build-all.sh").write_text(
            '#!/bin/sh\nprintf "%s" "$KURA_ALLURE_RESULTS_DIR" > "$CI_MARKER"\nexit 7\n')
        self.assertEqual(7, self.run_entry().returncode)
        self.assertEqual(results.resolve(), Path(self.marker.read_text()).resolve())
        self.assertFalse(stale.exists())

    def test_build_failure_preserved_and_old_reports_cleared(self):
        output = self.root / "target/ci"
        (output / "test-reports").mkdir(parents=True)
        (output / "test-reports/old.xml").touch()
        (output / "summary.json").write_text('{}')
        self.assertEqual(7, self.run_entry().returncode)
        self.assertEqual("1 1 0", self.marker.read_text())
        self.assertFalse((output / "test-reports/old.xml").exists())
        self.assertFalse((output / "summary.json").exists())


if __name__ == "__main__":
    unittest.main()
