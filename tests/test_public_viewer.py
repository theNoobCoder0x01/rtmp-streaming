"""Exercise public HTTP/WebSocket access without starting streaming services."""

import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import server
from public_viewer import COOKIE_NAME


ROOT = Path(__file__).resolve().parents[1]


class PublicViewerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="public-viewer-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for page in ROOT.glob("*.html"):
            (self.root / page.name).write_text(page.read_text())
        (self.root / "public").mkdir()
        (self.root / "public" / "video-js.css").write_text("body {}")
        root_patch = patch.object(server.public_viewer, "html_root", self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)
        # Avoid a lifespan context: the actual stream monitor must not run.
        self.client = TestClient(server.app)
        self.addCleanup(self.client.close)

    def test_all_pages_are_accessible_from_a_fresh_browser(self):
        for page in [""] + [path.name for path in ROOT.glob("*.html")]:
            with self.subTest(page=page):
                self.client.cookies.clear()
                response = self.client.get("/" + page)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.text, (self.root / (page or "index.html")).read_text())
                self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertNotIn("www-authenticate", response.headers)

    def test_refresh_and_navigation_keep_anonymous_id_without_login(self):
        first = self.client.get("/player.html")
        cookie = self.client.cookies.get(COOKIE_NAME)
        self.assertIsNotNone(cookie)
        self.assertIn("HttpOnly", first.headers["set-cookie"])
        for path in ("/player.html", "/m.html", "/", "/api/streams"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.client.cookies.get(COOKIE_NAME), cookie)
            self.assertNotIn("set-cookie", response.headers)

    def test_cookie_is_optional_for_api_media_and_static_resources(self):
        resources = {"/public/video-js.css": "/_stream_files/public/video-js.css",
                     "/stat": "/_stream_stats"}
        for folder in ("hls", "hls1", "hls2", "hls3", "hls4", "hls5"):
            for name in ("test.m3u8", "test-1.ts"):
                path = folder + "/" + name
                resources["/" + path] = "/_stream_hls/" + path
        for path, redirect in resources.items():
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["x-accel-redirect"], redirect)
                self.assertFalse(self.client.cookies)
        self.assertEqual(self.client.get("/api/streams").status_code, 200)

    def test_old_credentials_and_invalid_tracking_cookie_do_not_gate_access(self):
        headers = {"cookie": "viewer_session=expired; " + COOKIE_NAME + "=invalid",
                   "authorization": "Basic invalid"}
        self.assertEqual(self.client.get("/api/streams", headers=headers).status_code, 200)
        response = self.client.get("/player.html", headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(self.client.cookies.get(COOKIE_NAME), "invalid")
        self.assertEqual(self.client.get("/login.html").status_code, 404)
        self.assertEqual(self.client.post("/auth/login").status_code, 405)

    def test_file_traversal_and_unknown_hls_files_are_blocked(self):
        for path in ("/hls/%2e%2e/secret.ts", "/public/%2e%2e/%2e%2e/secret",
                     "/hls/private.txt", "/hls/foo%5c..%5csecret.ts"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 404)
                self.assertNotIn("x-accel-redirect", response.headers)

    def test_websocket_without_cookies_survives_page_refresh(self):
        with self.client.websocket_connect("/ws") as websocket:
            websocket.send_json({"type": "request_status"})
            self.assertEqual(websocket.receive_json(), server.stream_manager.update_data())
            self.client.get("/player.html")
            self.client.get("/player.html")
            websocket.send_json({"type": "request_status"})
            self.assertEqual(websocket.receive_json(), server.stream_manager.update_data())

    def test_websocket_rejects_cross_origin_handshakes(self):
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/ws", headers={"origin": "https://other.example"}):
                pass

    def test_broadcast_does_not_require_credentials(self):
        class Client:
            sent = None

            async def send_json(self, data):
                self.sent = data

        client = Client()
        server.stream_manager.connected_clients.append(client)
        self.addCleanup(server.stream_manager.connected_clients.clear)
        asyncio.run(server.stream_manager.broadcast_updates())
        self.assertEqual(client.sent, server.stream_manager.update_data())
        self.assertIn(client, server.stream_manager.connected_clients)


if __name__ == "__main__":
    unittest.main()
