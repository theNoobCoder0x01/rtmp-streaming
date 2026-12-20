from pathlib import Path
import queue
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import server
from monitoring.store import MonitoringStore
from public_viewer import COOKIE_NAME


ROOT = Path(__file__).resolve().parents[1]


class AddressedApp:
    def __init__(self, address):
        self.address = address

    async def __call__(self, scope, receive, send):
        scope = {**scope, "client": (self.address, 12345)}
        await server.app(scope, receive, send)


class MonitoringAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="monitor-api-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        for page in ROOT.glob("*.html"):
            (self.root / page.name).write_text(page.read_text())
        self.store = MonitoringStore(self.root / "data.sqlite3")
        self.store.initialize()
        monitor_patch = patch.multiple(server.monitoring, store=self.store, enabled=True, hls_root=self.root,
                                       last_success=None, last_error=None, storage_error=None,
                                       streams=[], hls_touches={}, pending_activity=queue.Queue())
        viewer_patch = patch.object(server.public_viewer, "html_root", self.root)
        monitor_patch.start()
        viewer_patch.start()
        self.addCleanup(monitor_patch.stop)
        self.addCleanup(viewer_patch.stop)
        self.lan = TestClient(AddressedApp("192.168.1.88"))
        self.private = TestClient(AddressedApp("127.0.0.1"))
        self.addCleanup(self.lan.close)
        self.addCleanup(self.private.close)

    def notify(self, event="publish", **changes):
        body = {"app": "live", "name": "test", "clientid": "10", "addr": "192.168.1.22"}
        body.update(changes)
        return self.private.post("/internal/rtmp/" + event, data=body, headers={"x-internal-rtmp": "1"})

    def test_monitoring_data_is_public(self):
        for path in ("dashboard", "sessions", "events", "reports", "sessions.csv"):
            self.assertEqual(self.lan.get("/api/monitoring/" + path).status_code, 200)

    def test_private_callback_requires_loopback_and_marker(self):
        path = "/internal/rtmp/publish"
        self.assertEqual(self.lan.post(path, headers={"x-internal-rtmp": "1", "x-forwarded-for": "127.0.0.1"}).status_code, 404)
        self.assertEqual(self.private.post(path).status_code, 404)
        self.assertEqual(self.notify().status_code, 200)
        rows = self.lan.get("/api/monitoring/dashboard").json()
        self.assertEqual(rows["counts"]["publisher"], 1)
        self.assertEqual(rows["connections"][0]["ip_address"], "192.168.1.22")

    def test_callbacks_populate_events_reports_and_csv(self):
        self.notify()
        self.notify()
        self.notify("publish_done")
        self.notify("publish_done")
        self.assertEqual(self.lan.get("/api/monitoring/events").json()["total"], 2)
        report = self.lan.get("/api/monitoring/reports").json()
        self.assertEqual(report["summary"]["sessions"], 1)
        self.assertEqual(report["ips"][0]["label"], "192.168.1.22")
        export = self.lan.get("/api/monitoring/sessions.csv")
        self.assertEqual(export.status_code, 200)
        self.assertIn("started_at_utc", export.text)
        self.assertIn("192.168.1.22", export.text)
        self.assertIn("attachment", export.headers["content-disposition"])

    def test_hls_tracks_anonymous_browser_and_refresh_keeps_identity(self):
        self.lan.get("/player.html")
        browser_id = self.lan.cookies.get(COOKIE_NAME)
        directory = self.root / "hls"
        directory.mkdir()
        (directory / "test.m3u8").write_text("#EXTM3U")
        self.lan.get("/hls/test.m3u8", headers={"x-forwarded-for": "10.0.0.99"})
        live = self.lan.get("/api/monitoring/dashboard").json()
        self.assertEqual(live["counts"]["hls_viewer"], 1)
        self.assertEqual(live["connections"][0]["ip_address"], "192.168.1.88")
        self.assertEqual(live["connections"][0]["username"], "")
        self.lan.get("/player.html")
        self.assertEqual(self.lan.cookies.get(COOKIE_NAME), browser_id)
        self.lan.get("/hls/test.m3u8")
        server.monitoring.maintain()
        self.assertEqual(self.store.live()["counts"]["hls_viewer"], 1)
        self.assertEqual(self.store.events()["total"], 1)

    def test_direct_hls_clients_need_no_cookie_and_are_grouped_by_ip(self):
        directory = self.root / "hls"
        directory.mkdir()
        (directory / "test.m3u8").write_text("#EXTM3U")
        for _ in range(3):
            self.assertEqual(self.lan.get("/hls/test.m3u8").status_code, 200)
        self.assertFalse(self.lan.cookies)
        live = self.lan.get("/api/monitoring/dashboard").json()
        self.assertEqual(live["counts"]["hls_viewer"], 1)
        self.assertEqual(live["connections"][0]["ip_address"], "192.168.1.88")

    def test_separate_browsers_on_same_ip_have_distinct_tracking_ids(self):
        directory = self.root / "hls"
        directory.mkdir()
        (directory / "test.m3u8").write_text("#EXTM3U")
        other = TestClient(AddressedApp("192.168.1.88"))
        self.addCleanup(other.close)
        for client in (self.lan, other):
            client.get("/player.html")
            client.get("/hls/test.m3u8")
        self.assertNotEqual(self.lan.cookies.get(COOKIE_NAME), other.cookies.get(COOKIE_NAME))
        live = self.lan.get("/api/monitoring/dashboard").json()
        self.assertEqual(live["counts"]["hls_viewer"], 2)
        self.assertEqual(live["unique_ips"], 1)

    def test_dashboard_visit_does_not_count_as_video_viewer(self):
        self.lan.get("/m.html")
        self.assertEqual(self.lan.get("/api/monitoring/dashboard").json()["total_connections"], 0)

    def test_bad_filters_and_unbounded_pages_are_rejected(self):
        for query in ("role=admin", "ip=bad", "limit=5000", "offset=-1", "start=2026-01-01T00:00:00", "start=2026-01-02T00:00:00Z&end=2026-01-01T00:00:00Z"):
            self.assertEqual(self.lan.get("/api/monitoring/sessions?" + query).status_code, 422)

    def test_malformed_notifications_are_not_publishing_authorization_errors(self):
        self.assertEqual(self.notify(addr="invalid").status_code, 200)
        self.assertEqual(self.store.live()["total_connections"], 0)

    def test_database_errors_return_a_useful_error_and_callback_still_succeeds(self):
        with patch.object(self.store, "live", side_effect=sqlite3.OperationalError("unavailable")):
            response = self.lan.get("/api/monitoring/dashboard")
            self.assertEqual(response.status_code, 503)
        with patch.object(self.store, "start", side_effect=sqlite3.OperationalError("unavailable")):
            self.assertEqual(self.notify().status_code, 200)


if __name__ == "__main__":
    unittest.main()
