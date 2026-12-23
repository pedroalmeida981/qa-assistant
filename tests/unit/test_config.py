"""Configuration: precedence, validation and the no-credentials rule (docs/qa-audit.md §4)."""

import os
import tempfile
import unittest

from qa_audit.core import config
from qa_audit.core.config import ConfigError


def write(tmp, text):
    path = os.path.join(tmp, "qa-audit.yaml")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


class Precedence(unittest.TestCase):
    def test_defaults_module_file_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write(tmp, "crawl: {max_pages: 7}\nmodules: {accessibility: {max_nodes_per_rule: 2}}\n")
            cfg = config.build(path, {"crawl": {"max_depth": 1}},
                               module_defaults={"accessibility": {"max_nodes_per_rule": 5, "tags": ["wcag2a"]}})
        self.assertEqual(cfg["crawl"]["max_pages"], 7)          # file over default
        self.assertEqual(cfg["crawl"]["max_depth"], 1)          # command line
        self.assertEqual(cfg["crawl"]["delay_ms"], 500)         # default kept
        self.assertEqual(cfg["modules"]["accessibility"], {"max_nodes_per_rule": 2, "tags": ["wcag2a"]})

    def test_defaults_are_not_mutated(self):
        config.build(None, {"crawl": {"exclude": ["x"]}})
        self.assertEqual(config.DEFAULTS["crawl"]["exclude"], [])

    def test_privacy_defaults(self):
        cfg = config.build()
        self.assertEqual(cfg["evidence"]["trace"], "off")
        self.assertFalse(cfg["evidence"]["video"])
        self.assertTrue(cfg["crawl"]["respect_robots"])
        self.assertGreater(cfg["crawl"]["delay_ms"], 0)
        self.assertFalse(cfg["crawl"]["audit_error_pages"])     # error pages are not content unless asked (§5)


class NoCredentials(unittest.TestCase):
    def test_literal_secrets_are_refused(self):
        for text in ("login: {password: hunter2}\n", "api_key: abc\n", "headers: {Authorization: Bearer x}\n",
                     "modules: {x: {token: t}}\n", "auth:\n  - {cookie: s=1}\n"):
            with (self.subTest(text=text), tempfile.TemporaryDirectory() as tmp,
                  self.assertRaisesRegex(ConfigError, "credentials are not allowed")):
                config.load_file(write(tmp, text))

    def test_environment_variable_names_are_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = config.load_file(write(tmp, "login: {password_env: SHOP_PASSWORD, bypass: true}\n"))
        self.assertEqual(data["login"]["password_env"], "SHOP_PASSWORD")

    def test_found_paths(self):
        self.assertEqual(config.find_literal_secrets({"a": {"secret": "s", "secret_env": "S"}}), ["a.secret"])


class Validation(unittest.TestCase):
    def test_urls(self):
        self.assertEqual(config.validate_url(" https://shop.example/a#top "), "https://shop.example/a")
        for bad in ("shop.example", "ftp://shop.example", "file:///etc/passwd", "javascript:alert(1)", "https://"):
            with self.subTest(url=bad), self.assertRaises(ConfigError):
                config.validate_url(bad)

    def test_viewport(self):
        self.assertEqual(config.parse_viewport("390x844"), {"width": 390, "height": 844})
        with self.assertRaises(ConfigError):
            config.parse_viewport("big")

    def test_invalid_values(self):
        for over in ({"browser": {"engine": "ie"}}, {"crawl": {"max_pages": 0}}, {"crawl": {"exclude": ["("]}},
                     {"evidence": {"trace": "always"}}, {"output": {"formats": ["pdf"]}}, {"fail_on": "blocker"},
                     {"crawl": {"audit_error_pages": "yes"}}):
            with self.subTest(over=over), self.assertRaises(ConfigError):
                config.build(None, over)

    def test_missing_or_bad_file(self):
        with self.assertRaises(ConfigError):
            config.build("does-not-exist.yaml")
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ConfigError):
            config.load_file(write(tmp, "- a list\n"))


class BadFilesAndValues(unittest.TestCase):
    """Every configuration mistake is a ConfigError (exit 2) before the browser starts, never a traceback."""

    def build(self, text, encoding="utf-8"):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "qa-audit.yaml")
            with open(path, "w", encoding=encoding) as f:
                f.write(text)
            return config.build(path, module_defaults={"accessibility": {"keyboard": {"enabled": True}}})

    def test_a_section_with_everything_commented_out_keeps_its_defaults(self):
        for section in ("browser", "crawl", "network", "evidence", "output", "safety", "modules"):
            with self.subTest(section=section):
                cfg = self.build(f"{section}:\n  # nothing here yet\n")
                self.assertEqual({**cfg, "modules": {}}, config.build())
        self.assertEqual(self.build("modules: {accessibility: {keyboard: }}")["modules"]["accessibility"],
                         {"keyboard": {"enabled": True}})
        self.assertIsNone(self.build("auth:\n")["auth"])

    def test_wrong_types_are_configuration_errors(self):
        for text in ("crawl: 5", "modules: [a]", "modules: {accessibility: yes}", "output: {formats: }",
                     "output: {directory: }", "crawl: {exclude: [404]}", "crawl: {exclude: }",
                     "browser: {viewport: 1440x900}", "browser: {timeout_ms: 30s}", "browser: {timeout_ms: -1}",
                     "browser: {device: [a]}", "evidence: {max_element_screenshots: many}",
                     "crawl: {pages: ['http://shop.example:{{port}}/']}", "when: 2026-13-45"):
            with self.subTest(text=text), self.assertRaises(ConfigError):
                self.build(text)

    def test_numbers_written_as_text_still_work(self):
        cfg = self.build("browser: {timeout_ms: '8000'}\nevidence: {max_element_screenshots: '2'}\n")
        self.assertEqual((cfg["browser"]["timeout_ms"], cfg["evidence"]["max_element_screenshots"]), (8000, 2))

    def test_a_file_that_is_not_utf8_is_named(self):
        with self.assertRaisesRegex(ConfigError, "qa-audit.yaml.*UTF-8"):
            self.build("# configuração\ncrawl: {max_pages: 3}\n", encoding="latin-1")

    def test_invalid_yaml_says_where_and_never_repeats_the_line(self):
        with self.assertRaises(ConfigError) as cm:
            self.build("crawl: {max_pages: 3}\npassword: hunter2: x\n")
        self.assertIn("line 2", str(cm.exception))
        self.assertNotIn("hunter2", str(cm.exception))


class TargetUrl(unittest.TestCase):
    def test_a_bad_port_or_ipv6_address_is_a_configuration_error(self):
        for bad in ("http://shop.example:abc/", "http://[::1/", "http://shop.example:99999/"):
            with self.subTest(url=bad), self.assertRaises(ConfigError):
                config.validate_url(bad)
        self.assertEqual(config.validate_url("http://[::1]:8080/a"), "http://[::1]:8080/a")

    def test_credentials_in_the_url_are_refused_and_never_repeated(self):
        login = "https://someone:" + "not-a-real-one" + "@"
        for bad in (login + "shop.example/", login + "shop.example:x/", login + "[::1/"):
            with self.subTest(url=bad), self.assertRaises(ConfigError) as cm:
                config.validate_url(bad)
            self.assertNotIn("not-a-real-one", str(cm.exception))
        self.assertEqual(config.validate_url("https://shop.example/@someone"), "https://shop.example/@someone")


if __name__ == "__main__":
    unittest.main()
