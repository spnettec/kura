# SPDX-License-Identifier: EPL-2.0
"""Render only the opt-in Allure results collected by this CI build."""
import json
import os
import re
from pathlib import Path
import subprocess


def generate(root):
    output = root / "target/ci"
    results = output / "allure-results"
    if not any(results.glob("*-result.json")):
        raise SystemExit("No current Allure test results")
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    name = f"Kura {commit[:12]}"
    (results / "environment.properties").write_text(f"Core.commit={commit}\n", encoding="utf-8")
    if os.getenv("BUILD_NUMBER", "").isdigit():
        number = int(os.environ["BUILD_NUMBER"])
        name += f" #{number}"
        executor = {"name": "Jenkins", "type": "jenkins", "buildOrder": number, "reportName": name}
        (results / "executor.json").write_text(json.dumps(executor), encoding="utf-8")
    config = output / "allurerc.json"
    options = {"singleFile": True, "reportName": name, "groupBy": ["testClass"]}
    config.write_text(json.dumps({"name": name, "plugins": {"awesome": {"options": options}}}), encoding="utf-8")
    report = output / "allure-report"
    subprocess.run([os.getenv("ALLURE_BIN", "allure"), "generate", "--clean", "--config", str(config),
                    "--output", str(report), str(results)], cwd=root, check=True)
    # Allure 3's Awesome single-file template embeds a Google Analytics
    # loader. Archived reports must also work without contacting a third party.
    index = report / "index.html"
    html = re.sub(r'<script\b[^>]*\bsrc="https://www\.googletagmanager\.com/gtag/[^"]*"[^>]*>\s*</script>',
                  "", index.read_text(encoding="utf-8"), flags=re.I)
    if not html.strip() or re.search(r"""<script\b[^>]*\bsrc\s*=\s*['"](?:https?:)?//""", html, flags=re.I):
        raise SystemExit("Expected a standalone Allure report")
    index.write_text(html, encoding="utf-8")


if __name__ == "__main__":
    generate(Path(__file__).resolve().parents[2])
