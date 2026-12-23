"""robots.txt rules (docs/qa-audit.md §5, RFC 9309). No browser, no network."""

import time
import unittest

from qa_audit.browser.robots import Robots

SITE = "https://shop.example"


def allowed(text: str, path: str) -> bool:
    return Robots(text).allowed(SITE + path)


class Matching(unittest.TestCase):
    def test_wildcards_and_end_anchor(self):
        text = "User-agent: *\nDisallow: /private/*\nDisallow: /*?sid=\nDisallow: /*.php$\n"
        for path, ok in (("/private/a", False), ("/private/", False), ("/shop?sid=1", False), ("/a/b?sid=", False),
                         ("/x.php", False), ("/x.php?a=1", True), ("/shop?id=1", True), ("/public", True)):
            with self.subTest(path=path):
                self.assertEqual(allowed(text, path), ok)

    def test_the_longest_rule_wins_and_allow_wins_a_tie(self):
        text = "User-agent: *\nAllow: /\nDisallow: /admin/\nAllow: /admin/help\nDisallow: /same\nAllow: /same\n"
        for path, ok in (("/", True), ("/admin/users", False), ("/admin/help/1", True), ("/same", True)):
            with self.subTest(path=path):
                self.assertEqual(allowed(text, path), ok)

    def test_empty_disallow_allows_everything(self):
        self.assertTrue(allowed("User-agent: *\nDisallow:\n", "/a"))
        self.assertTrue(allowed("", "/a"))

    def test_percent_encoding_is_compared_not_spelled(self):
        text = "User-agent: *\nDisallow: /caf\u00e9/\nDisallow: /%7Euser\nDisallow: /a b\nDisallow: /x%2fy\n"
        for path, ok in (("/caf%C3%A9/", False), ("/caf%c3%a9/", False), ("/~user", False), ("/a%20b", False),
                         ("/x%2Fy", False), ("/x/y", True)):
            with self.subTest(path=path):
                self.assertEqual(allowed(text, path), ok)


class Groups(unittest.TestCase):
    def test_our_own_group_replaces_the_general_one(self):
        text = "User-agent: *\nDisallow: /\n\nUser-agent: QA-Audit/1.0\nDisallow: /only-this\n"
        self.assertTrue(allowed(text, "/a"))
        self.assertFalse(allowed(text, "/only-this"))
        self.assertFalse(allowed("User-agent: qa\nAllow: /\n\nUser-agent: *\nDisallow: /a\n", "/a"))   # "qa" is not us

    def test_groups_of_the_same_agent_are_merged_and_agents_share_a_group(self):
        text = ("User-agent: other\nUser-agent: *\nCrawl-delay: 5\nDisallow: /a\n\nUser-agent: other\nDisallow: /b\n\n"
                "user-agent : *\ndisallow : /c # comment\n")
        for path, ok in (("/a", False), ("/b", True), ("/c", False)):
            with self.subTest(path=path):
                self.assertEqual(allowed(text, path), ok)

    def test_a_byte_order_mark_does_not_hide_the_first_group(self):
        self.assertFalse(allowed("\ufeffUser-agent: *\r\nDisallow: /a\r\n", "/a"))

    def test_sitemaps(self):
        r = Robots("Sitemap: https://shop.example/s.xml\nUser-agent: *\nDisallow: /a\nSITEMAP: /two.xml#x\n")
        self.assertEqual(r.site_maps(), ["https://shop.example/s.xml", "/two.xml"])
        self.assertEqual(Robots("User-agent: *\n").site_maps(), [])


class Hostile(unittest.TestCase):
    def test_many_wildcards_stay_fast(self):
        text = "User-agent: *\n" + ("Disallow: /" + "*a" * 2000 + "b$\n") * 20
        t = time.perf_counter()
        self.assertTrue(allowed(text, "/" + "a" * 5000))
        self.assertLess(time.perf_counter() - t, 2)

    def test_lines_that_are_not_rules_are_ignored(self):
        self.assertFalse(allowed("<html>\n:::\nDisallow: /x\nUser-agent: *\nDisallow: /a\n\x00\n", "/a"))
        self.assertTrue(allowed("Disallow: /x\n", "/x"))                  # a rule outside any group


if __name__ == "__main__":
    unittest.main()
