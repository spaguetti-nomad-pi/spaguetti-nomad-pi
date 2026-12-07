"""The setup portal, served on a loopback port: pages, the JSON API and what it refuses."""

import http.client
import json
import socket
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

import wifi_fallback as wf

JSON = {"Content-Type": "application/json"}
FORM = {"Content-Type": "application/x-www-form-urlencoded"}


class Reply:
    def __init__(self, response: http.client.HTTPResponse) -> None:
        self.status = response.status
        self.headers = response.headers
        self.body = response.read()

    def json(self) -> Any:
        return json.loads(self.body)


class PortalCase(unittest.TestCase):
    def setUp(self) -> None:
        self.state = wf.State()
        for patcher in (
            mock.patch.object(wf, "STATE", self.state),
            mock.patch.multiple(wf.Config, ssid="raspberrypi-setup", address="10.42.0.1"),
            mock.patch.object(socket, "gethostname", return_value="raspberrypi.local"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), wf.PortalHandler)
        self.port = self.server.server_address[1]
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method: str, path: str, body: str | None = None, headers: dict[str, str] | None = None) -> Reply:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(connection.close)
        connection.request(method, path, body=body, headers=headers or {})
        return Reply(connection.getresponse())

    def get(self, path: str) -> Reply:
        return self.request("GET", path)

    def connect(self, body: Any, headers: dict[str, str] = JSON) -> Reply:
        text = body if isinstance(body, str) else json.dumps(body)
        return self.request("POST", "/api/connect", text, headers)


class Pages(PortalCase):
    def test_the_page_carries_the_name_of_the_pi(self) -> None:
        reply = self.get("/")
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.headers["Content-Type"], "text/html; charset=utf-8")
        self.assertIn(b"raspberrypi", reply.body)
        self.assertNotIn(b"__HOSTNAME__", reply.body)
        self.assertNotIn(b".local", reply.body)

    def test_captive_portal_probes_get_the_page(self) -> None:
        # What phones and laptops ask for to decide whether to pop up the sign-in window.
        for path in ("/generate_204", "/hotspot-detect.html", "/connecttest.txt", "/ncsi.txt"):
            with self.subTest(path=path):
                reply = self.get(path)
                self.assertEqual(reply.status, 200)
                self.assertIn(b"<html", reply.body.lower())

    def test_the_script_and_the_styles_are_served_with_their_types(self) -> None:
        self.assertEqual(self.get("/app.js").headers["Content-Type"], "application/javascript; charset=utf-8")
        self.assertEqual(self.get("/style.css").headers["Content-Type"], "text/css; charset=utf-8")

    def test_what_the_page_links_to_exists(self) -> None:
        for path in ("/app.js", "/style.css"):
            self.assertIn(path.encode(), self.get("/").body)
            self.assertEqual(self.get(path).status, 200)

    def test_anything_else_is_sent_back_to_the_portal(self) -> None:
        # A phone on the AP opening any site must land on the setup page.
        reply = self.get("/some/page?x=1")
        self.assertEqual(reply.status, 302)
        self.assertEqual(reply.headers["Location"], "http://10.42.0.1/")

    def test_nothing_is_cached(self) -> None:
        for path in ("/", "/app.js", "/api/status", "/nowhere"):
            with self.subTest(path=path):
                self.assertEqual(self.get(path).headers["Cache-Control"], "no-store")

    def test_a_request_marks_the_portal_as_in_use(self) -> None:
        self.assertEqual(self.state.portal_seen, 0.0)
        self.get("/api/status")
        self.assertGreater(self.state.portal_seen, 0.0)


class OutsideTheFolder(PortalCase):
    """Only files of the portal folder are served, whatever the path says."""

    def setUp(self) -> None:
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        (root / "portal").mkdir()
        (root / "portal" / "index.html").write_text("<html>portal</html>", encoding="utf-8")
        (root / "wifi-fallback.env").write_text("AP_PASSWORD=made-up-secret", encoding="utf-8")
        (root / "portal" / "link.txt").symlink_to(root / "wifi-fallback.env")
        (root / "portal" / "linked").symlink_to(root, target_is_directory=True)
        patcher = mock.patch.object(wf, "PORTAL_DIR", root / "portal")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_folder_itself_is_served(self) -> None:
        self.assertEqual(self.get("/index.html").body, b"<html>portal</html>")

    def test_paths_that_climb_out_are_refused(self) -> None:
        for path in ("/../wifi-fallback.env", "/a/../../wifi-fallback.env", "/..", "//../wifi-fallback.env"):
            with self.subTest(path=path):
                reply = self.get(path)
                self.assertEqual(reply.status, 404)
                self.assertNotIn(b"made-up-secret", reply.body)

    def test_encoded_dots_are_not_decoded_into_a_way_out(self) -> None:
        for path in ("/%2e%2e/wifi-fallback.env", "/..%2fwifi-fallback.env", "/%2e%2e%2fwifi-fallback.env"):
            with self.subTest(path=path):
                reply = self.get(path)
                self.assertIn(reply.status, (302, 404))
                self.assertNotIn(b"made-up-secret", reply.body)

    def test_an_absolute_path_stays_inside(self) -> None:
        reply = self.get("//etc/hostname")
        self.assertEqual(reply.status, 302)

    def test_a_link_that_leaves_the_folder_is_refused(self) -> None:
        for path in ("/link.txt", "/linked/wifi-fallback.env"):
            with self.subTest(path=path):
                reply = self.get(path)
                self.assertEqual(reply.status, 403)
                self.assertNotIn(b"made-up-secret", reply.body)


class Api(PortalCase):
    def test_status_says_what_the_page_needs(self) -> None:
        self.state.mode = "ap"
        self.state.networks = [{"ssid": "Venue", "signal": 70, "security": "WPA2", "open": False}]
        reply = self.get("/api/status")
        self.assertEqual(reply.headers["Content-Type"], "application/json; charset=utf-8")
        self.assertEqual(
            reply.json(),
            {
                "state": "ap",
                "error": "",
                "ssid": "raspberrypi-setup",
                "ip": "10.42.0.1",
                "networks": [{"ssid": "Venue", "signal": 70, "security": "WPA2", "open": False}],
            },
        )

    def test_status_never_shows_the_ap_password(self) -> None:
        with mock.patch.object(wf.Config, "password", "made-up-secret"):
            self.assertNotIn(b"made-up-secret", self.get("/api/status").body)

    def test_networks_lists_the_last_scan_without_asking_for_another(self) -> None:
        self.state.networks = [{"ssid": "Venue"}]
        self.assertEqual(self.get("/api/networks").json(), {"networks": [{"ssid": "Venue"}]})
        self.assertFalse(self.state.rescan_req)

    def test_a_rescan_is_queued_for_the_loop(self) -> None:
        self.get("/api/networks?rescan=1")
        self.assertTrue(self.state.rescan_req)

    def test_unknown_api_paths_are_not_found(self) -> None:
        self.assertEqual(self.get("/api/secret").status, 404)
        self.assertEqual(self.request("POST", "/api/status", "{}", JSON).status, 404)
        self.assertEqual(self.request("POST", "/", "ssid=Venue", FORM).status, 404)


class Connect(PortalCase):
    """`POST /api/connect` only queues the request; the loop does the joining."""

    def test_the_page_sends_json(self) -> None:
        reply = self.connect({"ssid": "Venue", "password": "made-up-password"})
        self.assertEqual(reply.status, 202)
        self.assertEqual(reply.json(), {"ok": True, "state": "connecting"})
        self.assertEqual(self.state.connect_req, {"ssid": "Venue", "password": "made-up-password"})
        self.assertEqual(self.state.mode, "connecting")

    def test_a_plain_form_works_too(self) -> None:
        reply = self.connect("ssid=Caf%C3%A9+Net&password=a%26b+c", FORM)
        self.assertEqual(reply.status, 202)
        self.assertEqual(self.state.connect_req, {"ssid": "Café Net", "password": "a&b c"})

    def test_the_name_is_trimmed_and_the_password_is_not(self) -> None:
        self.connect({"ssid": "  Venue ", "password": "  spaces matter "})
        self.assertEqual(self.state.connect_req, {"ssid": "Venue", "password": "  spaces matter "})

    def test_an_open_network_needs_no_password(self) -> None:
        self.assertEqual(self.connect({"ssid": "Cafe"}).status, 202)
        self.assertEqual(self.state.connect_req, {"ssid": "Cafe", "password": ""})

    def test_a_new_request_clears_the_last_error(self) -> None:
        self.state.error = "wrong password"
        self.connect({"ssid": "Venue", "password": "made-up-password"})
        self.assertEqual(self.state.error, "")

    def test_without_a_network_name_nothing_is_queued(self) -> None:
        for body in ({}, {"ssid": ""}, {"ssid": "   "}, {"password": "made-up-password"}):
            with self.subTest(body=body):
                self.assertEqual(self.connect(body).status, 400)
        self.assertEqual(self.connect("password=x", FORM).status, 400)
        self.assertEqual(self.connect("", FORM).status, 400)
        self.assertIsNone(self.state.connect_req)
        self.assertEqual(self.state.mode, "offline")

    def test_broken_json_is_refused(self) -> None:
        self.assertEqual(self.connect('{"ssid": "Venue"', JSON).status, 400)
        self.assertIsNone(self.state.connect_req)

    def test_a_second_request_waits_for_the_first(self) -> None:
        self.assertEqual(self.connect({"ssid": "Venue"}).status, 202)
        self.assertEqual(self.connect({"ssid": "Other"}).status, 409)
        self.assertEqual(self.state.connect_req, {"ssid": "Venue", "password": ""})

    def test_a_huge_body_is_not_read_whole(self) -> None:
        reply = self.connect("ssid=Venue&password=" + "x" * 100_000, FORM)
        self.assertEqual(reply.status, 202)
        assert self.state.connect_req is not None
        self.assertLess(len(self.state.connect_req["password"]), 8192)


class BadRequests(PortalCase):
    """Whoever joins the AP can send anything. A bad request gets an answer and queues nothing."""

    def raw(self, request: bytes) -> bytes:
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(request)
            sock.settimeout(3)
            chunks = []
            try:
                while chunk := sock.recv(4096):
                    chunks.append(chunk)
            except TimeoutError:
                pass
        return b"".join(chunks)

    def post_json(self, body: bytes) -> bytes:
        head = b"POST /api/connect HTTP/1.1\r\nContent-Type: application/json\r\n"
        return self.raw(head + b"Content-Length: %d\r\n\r\n" % len(body) + body)

    def assert_refused(self, answer: bytes) -> None:
        self.assertTrue(answer.startswith(b"HTTP/1.0 400"), f"got {answer[:60]!r}")
        self.assertIsNone(self.state.connect_req)
        self.assertEqual(self.state.mode, "offline")

    def test_json_that_is_not_an_object(self) -> None:
        for body in (b"[]", b'"Venue"', b"42", b"null"):
            with self.subTest(body=body):
                self.assert_refused(self.post_json(body))

    def test_json_built_to_break_the_parser(self) -> None:
        for name, body in (("deep nesting", b"[" * 8000), ("endless number", b"1" * 8000)):
            with self.subTest(name):
                self.assert_refused(self.post_json(body))

    def test_a_null_name_is_not_a_network_called_none(self) -> None:
        self.assert_refused(self.post_json(b'{"ssid": null, "password": null}'))

    def test_a_null_password_is_an_empty_one(self) -> None:
        self.assertTrue(self.post_json(b'{"ssid": "Cafe", "password": null}').startswith(b"HTTP/1.0 202"))
        self.assertEqual(self.state.connect_req, {"ssid": "Cafe", "password": ""})

    def test_a_length_that_is_not_a_number(self) -> None:
        self.assert_refused(self.raw(b"POST /api/connect HTTP/1.1\r\nContent-Length: lots\r\n\r\nssid=Venue"))

    def test_a_negative_length(self) -> None:
        self.assert_refused(self.raw(b"POST /api/connect HTTP/1.1\r\nContent-Length: -5\r\n\r\nssid=Venue"))


if __name__ == "__main__":
    unittest.main()
