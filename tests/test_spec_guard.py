"""spec_guard.py (procedures/rules.md §19): what a change to a spec or a flow can hide, compared with the workspace's
git base. Fictional workspaces in a temporary folder; nothing of a real workspace is read.

python -m unittest discover -s tests   (from the root of qa-assistant)
"""

import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "scripts")]

import spec_guard as sg

SPEC = """import { expect, test } from "@playwright/test";

test("TC-SHOP-001 · Add to cart", async ({ page }) => {
  await page.getByRole("button", { name: "Add" }).click();
  await expect(page.getByText("1 item")).toBeVisible();
});

test("TC-SHOP-002 · Remove from cart", async ({ page }) => {
  await page.getByRole("button", { name: "Remove" }).click();
  await expect(page.getByText("Your cart is empty")).toBeVisible();
});
"""

FLOW = """appId: com.example.demoshop
tags: [smoke, android]
---
- launchApp
- tapOn:
    id: "login-button"
- assertVisible: "Products"
"""


def rules(found):
    return sorted(f["rule"] for f in found)


class Findings(unittest.TestCase):
    def test_an_unchanged_spec_has_nothing_to_review(self):
        self.assertEqual(sg.findings(SPEC, SPEC, "playwright"), [])

    def test_a_removed_or_changed_assertion_is_listed_with_its_line(self):
        after = SPEC.replace('await expect(page.getByText("Your cart is empty")).toBeVisible();',
                             'await expect(page.getByText("cart")).toBeVisible();')
        found = sg.findings(SPEC, after, "playwright")
        self.assertEqual(rules(found), ["assertion-removed"])
        self.assertIn("Your cart is empty", found[0]["detail"])

    def test_a_test_without_assertion_is_named(self):
        after = SPEC.replace('  await expect(page.getByText("1 item")).toBeVisible();\n', "")
        found = sg.findings(SPEC, after, "playwright")
        self.assertIn({"rule": "no-assertion", "detail": "TC-SHOP-001 · Add to cart"}, found)

    def test_skip_wait_soft_and_a_longer_timeout_are_listed(self):
        after = (SPEC.replace('test("TC-SHOP-002', 'test.skip("TC-SHOP-002')
                 .replace("  await page.getByRole(\"button\", { name: \"Add\" }).click();",
                          "  await page.waitForTimeout(3000);\n  await page.getByRole(\"button\", { name: \"Add\" })"
                          ".click({ timeout: 60_000 });")
                 .replace('await expect(page.getByText("1 item"))', 'await expect.soft(page.getByText("1 item"))'))
        got = rules(sg.findings(SPEC, after, "playwright"))
        for rule in ("skip-added", "fixed-wait", "soft-assertion", "timeout-raised", "assertion-removed"):
            self.assertIn(rule, got)

    def test_a_config_with_more_retries_or_a_longer_timeout_is_listed(self):
        before = "export default defineConfig({ timeout: 30_000, retries: process.env.CI ? 1 : 0 });"
        after = "export default defineConfig({ timeout: 90_000, retries: process.env.CI ? 3 : 0 });"
        self.assertEqual(rules(sg.findings(before, after, "config")), ["retries-raised", "timeout-raised"])
        self.assertEqual(sg.findings(before, before, "config"), [])

    def test_a_timeout_of_zero_is_no_limit_in_playwright_and_nothing_in_a_flow(self):
        config = "export default defineConfig({ timeout: 30_000 });"
        found = sg.findings(config, config.replace("30_000", "0"), "config")
        self.assertEqual([(f["rule"], f["detail"]) for f in found], [("timeout-raised", "0 (no limit)")])
        self.assertEqual(sg.findings(config.replace("30_000", "0"), config, "config"), [])
        flow = FLOW + '- extendedWaitUntil:\n    visible: "Products"\n    timeout: 5000\n'
        self.assertNotIn("timeout-raised", rules(sg.findings(flow, flow.replace("5000", "0"), "flow")))

    def test_a_flow_that_does_not_end_with_its_assertion_is_listed(self):
        after = FLOW.replace('- assertVisible: "Products"\n', '- assertVisible: "Products"\n- tapOn: "Menu"\n')
        self.assertEqual(rules(sg.findings(FLOW, after, "flow")), ["no-assertion"])

    def test_an_optional_step_or_a_removed_flow_assertion_is_listed(self):
        after = FLOW.replace('    id: "login-button"', '    id: "login-button"\n    optional: true').replace(
            '- assertVisible: "Products"', '- assertVisible: "Product"')
        self.assertEqual(rules(sg.findings(FLOW, after, "flow")), ["assertion-removed", "skip-added"])

    def test_a_helper_flow_needs_no_final_assertion(self):
        helper = "appId: com.example.demoshop\n---\n- launchApp\n- tapOn: \"Login\"\n"
        self.assertEqual(sg.findings("", helper, "flow", helper=True), [])
        self.assertEqual(rules(sg.findings("", helper, "flow")), ["no-assertion"])

    def test_a_change_inside_an_assertion_of_several_lines_is_listed(self):
        spec = SPEC.replace('await expect(page.getByText("1 item")).toBeVisible();',
                            'await expect(\n    page.getByTestId("total"),\n  )\n    .toHaveText("EUR 10.00");')
        self.assertEqual(sg.findings(spec, spec, "playwright"), [])
        for after in (spec.replace("EUR 10.00", "EUR 12.00"), spec.replace('TestId("total")', 'TestId("page")')):
            found = sg.findings(spec, after, "playwright")
            self.assertEqual(rules(found), ["assertion-removed"])
            self.assertIn('.toHaveText("EUR 10.00")', found[0]["detail"])
        flow = FLOW.replace('- assertVisible: "Products"', '- assertVisible:\n    id: "title"\n    text: "Products"')
        self.assertEqual(sg.findings(flow, flow, "flow"), [])
        found = sg.findings(flow, flow.replace('"Products"', '".*"'), "flow")
        self.assertEqual(rules(found), ["assertion-removed"])
        self.assertIn('text: "Products"', found[0]["detail"])

    def test_a_commented_out_assertion_is_no_assertion(self):
        line = 'await expect(page.getByText("1 item")).toBeVisible();'
        for hidden in (f"// {line}", f"/* {line} */"):
            found = sg.findings(SPEC, SPEC.replace(line, hidden), "playwright")
            self.assertEqual(rules(found), ["assertion-removed", "no-assertion"], hidden)

    def test_text_that_only_looks_like_a_comment_is_kept(self):
        spec = SPEC.replace('await page.getByRole("button", { name: "Add" }).click();',
                            'await page.goto("https://shop.example.com/*"); await page.waitForURL(/https?:\\/\\/[/"]x/);')
        self.assertEqual(sg.findings("", spec, "playwright"), [])
        note = SPEC.replace("toBeVisible();", "toBeVisible(); // a note")
        self.assertEqual(sg.findings(SPEC, note, "playwright"), [])

    def test_a_polled_expectation_is_an_assertion(self):
        spec = SPEC.replace('await expect(page.getByText("1 item")).toBeVisible();',
                            'await expect.poll(async () => (await cart()).items).toBe(1);')
        self.assertEqual(sg.findings(spec, spec, "playwright"), [])
        self.assertEqual(rules(sg.findings(spec, spec.replace("toBe(1)", "toBe(2)"), "playwright")), ["assertion-removed"])

    def test_a_timeout_written_as_a_product_is_read_whole(self):
        before = "export default defineConfig({ timeout: 60 * 1000 });"
        self.assertEqual(rules(sg.findings(before, before.replace("60 *", "60 * 5 *"), "config")), ["timeout-raised"])
        self.assertEqual(sg.findings(before, before.replace("60 * 1000", "60_000"), "config"), [])


class Workspace(unittest.TestCase):
    def setUp(self):
        if not shutil.which("git"):
            self.skipTest("git is not installed")
        self.ws = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.ws, "e2e", "specs"))
        os.makedirs(os.path.join(self.ws, "e2e", "node_modules", "pkg"))
        os.makedirs(os.path.join(self.ws, "flows"))
        self.write("project.yaml", "project: demo-shop\nmodules: [functional-web, mobile]\nmobile:\n  flows: flows\n")
        self.write("e2e/specs/cart.spec.ts", SPEC)
        self.write("e2e/node_modules/pkg/x.spec.ts", "test('not ours', () => {});\n")
        self.write("flows/TC-MOB-001_login.yaml", FLOW)
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "base")

    def tearDown(self):
        shutil.rmtree(self.ws, ignore_errors=True)

    def write(self, rel, text):
        with open(os.path.join(self.ws, rel), "w", encoding="utf-8") as f:
            f.write(text)

    def git(self, *args):
        subprocess.run(["git", "-C", self.ws, *args], check=True, capture_output=True)

    def run_main(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = sg.main([self.ws, *argv])
        return code, out.getvalue()

    def test_the_committed_state_is_clean_and_node_modules_is_not_read(self):
        self.assertEqual(sg.files(self.ws), ["e2e/specs/cart.spec.ts", "flows/TC-MOB-001_login.yaml"])
        self.assertEqual(self.run_main("check")[0], 0)
        self.assertEqual(self.run_main("changed"), (0, ""))

    def test_a_weakened_spec_exits_1_and_names_the_file(self):
        self.write("e2e/specs/cart.spec.ts", SPEC.replace('test("TC-SHOP-002', 'test.skip("TC-SHOP-002'))
        code, out = self.run_main("check")
        self.assertEqual(code, 1)
        self.assertIn("e2e/specs/cart.spec.ts: skip-added", out)
        self.assertIn("rules.md section 19", out)

    def test_changed_lists_new_and_changed_files_only(self):
        self.write("flows/TC-MOB-002_locked.yaml", FLOW)
        self.write("e2e/specs/cart.spec.ts", SPEC + "\n")
        self.assertEqual(self.run_main("changed")[1].split(),
                         ["e2e/specs/cart.spec.ts", "flows/TC-MOB-002_locked.yaml"])

    def test_a_base_that_does_not_exist_is_wrong_usage_and_never_an_empty_base(self):
        self.write("e2e/specs/cart.spec.ts", SPEC.replace("1 item", "item"))
        for command in ("check", "changed"):
            for base in ("origin/mian", "--all"):
                err = io.StringIO()
                with redirect_stderr(err):
                    code, out = self.run_main(command, f"--base={base}")
                self.assertEqual((code, out), (2, ""))
                self.assertIn(base, err.getvalue())
        self.assertEqual(self.run_main("check", "--base", "HEAD")[0], 1)

    def test_a_project_that_cannot_be_read_is_said_and_its_flows_are_not_skipped_in_silence(self):
        self.write("project.yaml", "mobile: [\n")
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(self.run_main("check")[0], 2)
        self.assertIn("project.yaml", err.getvalue())

    def test_with_no_commit_or_no_repository_every_file_is_new(self):
        both = ["e2e/specs/cart.spec.ts", "flows/TC-MOB-001_login.yaml"]
        shutil.rmtree(os.path.join(self.ws, ".git"))
        self.assertEqual(self.run_main("changed")[1].split(), both)
        self.git("init", "-q")
        self.assertEqual(self.run_main("changed")[1].split(), both)
        self.assertEqual(self.run_main("check")[0], 0)

    def test_a_deleted_or_renamed_spec_is_a_finding_and_is_not_listed_to_run(self):
        os.rename(os.path.join(self.ws, "e2e", "specs", "cart.spec.ts"), os.path.join(self.ws, "e2e", "specs", "caf\u00e9.spec.ts"))
        os.remove(os.path.join(self.ws, "flows", "TC-MOB-001_login.yaml"))
        code, out = self.run_main("check")
        self.assertEqual(code, 1)
        self.assertIn("e2e/specs/cart.spec.ts: file-removed", out)
        self.assertIn("flows/TC-MOB-001_login.yaml: file-removed", out)
        self.assertNotIn("node_modules", out)
        self.assertEqual(self.run_main("changed")[1].split(), ["e2e/specs/caf\u00e9.spec.ts"])

    def test_the_text_of_the_base_is_read_as_utf_8_in_any_locale(self):
        self.write("e2e/specs/cart.spec.ts", SPEC.replace("1 item", "1 artigo \u00e0 venda \u2014"))
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "text")
        env = {**os.environ, "LC_ALL": "C", "LANG": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}
        r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "spec_guard.py"), self.ws, "changed"],
                           capture_output=True, text=True, env=env, check=False)
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)

    def test_a_file_outside_the_workspace_is_wrong_usage(self):
        self.assertEqual(self.run_main("check", "e2e/specs/missing.spec.ts")[0], 2)


if __name__ == "__main__":
    unittest.main()
