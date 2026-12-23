"""scripts/api_request.py (technique-api.md): variable substitution, redaction of
secrets, session between requests and exit codes. Uses a local HTTP server:
does not depend on the network.

python -m unittest discover -s tests   (from the root of qa-assistant)
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import ClassVar
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "scripts")]

import api_request

API_PASS = "fictional-value-123"
TOKEN = "fictional-tok-abcdef"


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # silence in the tests
        pass

    def _answer(self, status, body, headers=None):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    raw: ClassVar[tuple] = (b"", None)          # what /raw answers: (body, announced length)
    received: ClassVar[list] = []       # (host of the request, headers) of every request, to see what reached each server

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if self.path == "/auth":
            if body.get("password") == API_PASS:
                self._answer(200, {"token": TOKEN}, {"Set-Cookie": f"token={TOKEN}"})
            else:
                self._answer(200, {"reason": "Bad credentials"})
        elif self.path == "/items":
            self._answer(200, {"id": 42, "item": body})
        else:
            self._answer(500, {"error": "internal"})

    def do_GET(self):
        # returns what it received, to see whether the secret reached the server
        self.received.append((self.headers.get("Host"), dict(self.headers), self.path))
        if self.path == "/raw":
            body, length = self.raw
            self.send_response(200)
            self.send_header("Content-Length", str(length or len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path.startswith("/away"):
            self._answer(302, {}, {"Location": f"http://localhost:{self.server.server_port}/landing?ticket=fictional-tkt-1"})
            return
        if self.path.startswith("/cut"):
            self.send_response(200)
            self.send_header("Content-Length", "5000")
            self.end_headers()
            self.wfile.write(b'{"id": 1')
            return
        if self.path == "/session":
            self._answer(200, {"ref": "fictional-ref-998877", "again": "see fictional-ref-998877", "active": True,
                               "pin": None, "two": "a\nb", "hash": "a #b"})
            return
        self._answer(200, {"cookie_received": self.headers.get("Cookie"), "path": self.path})


class ApiRequest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), _Handler)
        cls.base = f"http://127.0.0.1:{cls.srv.server_port}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = self.tmp.name
        with open(os.path.join(self.ws, ".env"), "w", encoding="utf-8") as f:
            f.write(f"# test\nAPI_USER=user\nAPI_PASSWORD={API_PASS}\n")
        with open(os.path.join(self.ws, "project.yaml"), "w", encoding="utf-8") as f:
            f.write(f"api:\n  base_url: {self.base}/\n")

    def tearDown(self):
        self.tmp.cleanup()

    def run_it(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = api_request.main([self.ws, *args])
        return rc, out.getvalue(), err.getvalue()

    def auth(self, *extra):
        return self.run_it("POST", "/auth", "--json", '{"username": "{{API_USER}}", "password": "{{API_PASSWORD}}"}',
                           *extra)

    def test_no_secret_in_the_output(self):
        rc, out, _ = self.auth("--expected", "200")
        self.assertEqual(rc, 0)
        self.assertNotIn(API_PASS, out)
        self.assertNotIn(TOKEN, out)  # in the body and in Set-Cookie
        evid = json.loads(out)
        self.assertEqual(evid["request"]["body"]["password"], api_request.REDACTED)
        self.assertEqual(evid["response"]["body"]["token"], api_request.REDACTED)
        self.assertEqual(evid["response"]["headers"]["Set-Cookie"], api_request.REDACTED)
        self.assertEqual(evid["request"]["body"]["username"], "«API_USER»")

    def test_a_secret_saved_and_used_without_showing(self):
        rc, out, _ = self.auth("--save-secret", "token=TOKEN")
        self.assertEqual(rc, 0)
        self.assertIn("characters", json.loads(out)["saved"]["TOKEN"])
        rc, out, _ = self.run_it("GET", "/echo", "-H", "Cookie: token={{TOKEN}}")
        self.assertEqual(rc, 0)
        self.assertNotIn(TOKEN, out)
        self.assertEqual(json.loads(out)["response"]["body"]["cookie_received"], "token=«TOKEN»")
        with open(os.path.join(self.ws, api_request.SESSION), encoding="utf-8") as f:
            self.assertIn("#secret TOKEN", f.read())

    def test_a_saved_value_that_is_not_secret_is_shown(self):
        rc, out, _ = self.run_it("POST", "/items", "--json", '{"name": "QA-AUTO-x"}', "--save", "id=ITEM_ID")
        self.assertEqual((rc, json.loads(out)["saved"]), (0, {"ITEM_ID": "42"}))
        rc, out, _ = self.run_it("GET", "/items/{{ITEM_ID}}")
        self.assertEqual(json.loads(out)["response"]["body"]["path"], "/items/42")

    def test_a_status_other_than_expected_exits_with_1(self):
        rc, out, _ = self.run_it("POST", "/breaks", "--json", "{}", "--expected", "400")
        self.assertEqual(rc, 1)
        self.assertEqual((json.loads(out)["response"]["status"], json.loads(out)["matches"]), (500, False))

    def test_a_missing_variable_exits_with_2_without_a_request(self):
        rc, out, err = self.run_it("GET", "/x/{{DOES_NOT_EXIST}}")
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("DOES_NOT_EXIST", err)

    def test_no_response_exits_with_3(self):
        rc, out, _ = self.run_it("GET", "http://127.0.0.1:9/nothing", "--timeout", "2")
        self.assertEqual(rc, 3)
        self.assertIn("no response", json.loads(out)["error"])

    def test_a_path_without_a_slash_uses_the_base_url(self):
        rc, out, _ = self.run_it("GET", "items/7")
        self.assertEqual((rc, json.loads(out)["response"]["body"]["path"]), (0, "/items/7"))

    def test_a_path_converted_by_git_bash_is_explained(self):
        rc, _, err = self.run_it("GET", "C:/Program Files/Git/booking")
        self.assertEqual(rc, 2)
        self.assertIn("without the leading slash", err)

    def test_a_relative_output_stays_in_the_workspace(self):
        rc, _, _ = self.auth("--output", "runs/evidence/TC-API-001.json")
        self.assertEqual(rc, 0)
        target = os.path.join(self.ws, "runs", "evidence", "TC-API-001.json")
        with open(target, encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn(API_PASS, text)
        self.assertEqual(json.loads(text)["response"]["status"], 200)

    def test_invalid_json_exits_with_2(self):
        self.assertEqual(self.run_it("POST", "/items", "--json", "{not json")[0], 2)

    # --- audit of 23.12.2026 ------------------------------------------------------------------------------------
    def test_a_redirect_is_the_response_and_no_credential_follows_it(self):
        _Handler.received.clear()
        target = "runs/evidence/TC-API-002.json"
        rc, out, _ = self.run_it("GET", "/away", "-H", "Authorization: Bearer {{API_PASSWORD}}", "--expected", "302",
                                 "--output", target)
        evid = json.loads(out)
        self.assertEqual((rc, evid["response"]["status"]), (0, 302))
        self.assertEqual(len(_Handler.received), 1)
        self.assertEqual(evid["redirect"]["to"], f"http://localhost:{self.srv.server_port}/landing")
        self.assertFalse(evid["redirect"]["followed"])
        self.assertTrue(evid["redirect"]["other_host"])
        self.assertNotIn("fictional-tkt-1", out)

    def test_a_secret_being_saved_is_hidden_in_the_same_evidence(self):
        rc, out, _ = self.run_it("GET", "/session", "--save-secret", "ref=REF")
        self.assertEqual(rc, 0)
        self.assertNotIn("fictional-ref-998877", out)
        self.assertEqual(json.loads(out)["response"]["body"]["again"], "see «REF»")

    def test_a_secret_that_could_not_be_read_is_never_shown(self):
        for body, length in ((b'{"sid": "fictional-sid-1", "x":', None), (b"sid=fictional-sid-1", None), (b'{"SID": "fictional-sid-1"}', None),
                             (b'{"sid": "fictional-sid-1"}', 500)):
            with self.subTest(body=body), mock.patch.object(_Handler, "raw", (body, length)):
                rc, out, _ = self.run_it("GET", "/raw", "--save-secret", "sid=SID")
                self.assertEqual(rc, 3 if length else 1)
                self.assertNotIn("fictional-sid-1", out)
                self.assertIn("SID could not be read", json.loads(out)["response"]["body"])

    def test_an_answer_of_any_shape_keeps_its_evidence(self):
        for body in (b'{"a": "\\ud800"}', b"[" * 200_000):
            with self.subTest(body=body[:12]), mock.patch.object(_Handler, "raw", (body, None)):
                rc, out, _ = self.run_it("GET", "/raw", "--output", "runs/evidence/b.json")
                self.assertEqual((rc, json.loads(out)["response"]["status"]), (0, 200))
                self.assertTrue(os.path.isfile(os.path.join(self.ws, "runs", "evidence", "b.json")))
        self.assertFalse(api_request.location("http://localhost/a", "http://[::1/x")["followed"])

    def test_a_secret_percent_encoded_in_an_address_is_hidden(self):
        value = "p@ss/w&1 <x>"
        red = api_request.Redactor({"API_PASSWORD": value})
        for form in (value, "p%40ss%2Fw%261%20%3Cx%3E", "p%40ss%2fw%261%20%3cx%3e", "p%40ss%2Fw%261+%3Cx%3E"):
            self.assertEqual(red.text(f"/cb/{form}/end"), "/cb/«API_PASSWORD»/end")

    def test_the_old_value_of_a_secret_that_is_replaced_stays_hidden(self):
        api_request.save_session(self.ws, "REF", "fictional-ref-old-1", True)
        _, out, _ = self.run_it("GET", "/session?old={{REF}}", "--save-secret", "path=REF")
        self.assertNotIn("fictional-ref-old-1", out)

    def test_once_the_request_was_sent_the_evidence_is_written(self):
        rc, out, _ = self.run_it("GET", "/session", "--save", "missing=X", "--save", "ref=REF", "--output", "runs/evidence/a.json")
        self.assertEqual(rc, 1)
        evid = json.loads(out)
        self.assertEqual(evid["response"]["status"], 200)
        self.assertIn("missing", evid["not_saved"]["X"])
        self.assertEqual(evid["saved"], {"REF": "fictional-ref-998877"})        # the others are saved
        self.assertTrue(os.path.isfile(os.path.join(self.ws, "runs", "evidence", "a.json")))
        rc, out, _ = self.run_it("GET", "/session", "--save", "two=TWO")        # a line break does not fit the file
        self.assertEqual((rc, list(json.loads(out)["not_saved"])), (1, ["TWO"]))

    def test_a_wrong_save_argument_is_refused_before_the_request(self):
        _Handler.received.clear()
        for flag in ("--save", "--save-secret"):
            for given in ("ref", "ref=1X", "=X"):
                self.assertEqual(self.run_it("GET", "/session", flag, given)[0], 2, given)
        self.assertEqual(_Handler.received, [])

    def test_a_value_of_the_environment_is_hidden_as_one_of_the_env_file(self):
        with mock.patch.dict(os.environ, {"DEMO_ACCOUNT": "fictional-account-55", "DEMO_TOKEN": "fictional-env-tok-1"}):
            rc, out, err = self.run_it("GET", "/echo/{{DEMO_ACCOUNT}}?x=fictional-env-tok-1")
        self.assertEqual(rc, 0, err)
        self.assertNotIn("fictional-account-55", out)
        self.assertNotIn("fictional-env-tok-1", out)
        self.assertIn("«DEMO_ACCOUNT»", out)

    def test_saved_values_keep_the_json_form_and_come_back_equal(self):
        self.assertEqual(self.run_it("GET", "/session", "--save", "active=ACTIVE", "--save", "hash=HASH")[0], 0)
        self.assertEqual(api_request.read_session(self.ws)[0], {"ACTIVE": "true", "HASH": "a #b"})

    @unittest.skipIf(os.name == "nt", "POSIX permissions")
    def test_the_session_file_is_only_for_its_owner(self):
        self.auth("--save-secret", "token=TOKEN")
        self.assertEqual(os.stat(os.path.join(self.ws, api_request.SESSION)).st_mode & 0o777, 0o600)

    def test_a_url_with_accents_and_spaces_is_sent_encoded(self):
        rc, out, err = self.run_it("GET", "/café novo?q=ação&r=a%20b")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["response"]["body"]["path"], "/caf%C3%A9%20novo?q=a%C3%A7%C3%A3o&r=a%20b")

    def test_a_truncated_answer_is_no_complete_response(self):
        rc, out, _ = self.run_it("GET", "/cut", "--output", "runs/evidence/cut.json")
        evid = json.loads(out)
        self.assertEqual((rc, evid["response"]["status"]), (3, 200))
        self.assertIn("incomplete", evid["error"])
        self.assertTrue(os.path.isfile(os.path.join(self.ws, "runs", "evidence", "cut.json")))

    def test_what_cannot_be_sent_is_a_usage_error_without_the_value(self):
        with open(os.path.join(self.ws, ".env"), "a", encoding="utf-8") as f:
            f.write("ODD=\"fictional\u20acvalue\"\n")
        for args in (("GET", "/x", "-H", "X-Demo: {{ODD}}"), ("GET", "/x\x07{{API_PASSWORD}}"),
                     ("POST", "/items", "--json-file", os.path.join(self.ws, "missing.json"))):
            rc, out, err = self.run_it(*args)
            self.assertEqual((rc, out), (2, ""), args)
            self.assertNotIn(API_PASS, err)
            self.assertNotIn("fictional\u20acvalue", err)

    def test_a_project_yaml_that_cannot_be_read_is_exit_2(self):
        for text in ("api: [unclosed", "- a list", "api: text\n"):
            with open(os.path.join(self.ws, "project.yaml"), "w", encoding="utf-8") as f:
                f.write(text)
            rc, out, err = self.run_it("GET", "/x")
            self.assertEqual((rc, out), (2, ""), text)
            self.assertIn("project.yaml", err)


if __name__ == "__main__":
    unittest.main()
