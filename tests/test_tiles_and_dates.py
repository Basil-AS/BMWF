import tempfile
import threading
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

import planner
import streets

PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class TileCacheAndDateTests(unittest.TestCase):
    def test_parse_local_accepts_european_and_iso_dates(self):
        msk = ZoneInfo("Europe/Moscow")
        dt_iso = planner.parse_local("2027-01-03T19:30", msk)
        dt_euro_space = planner.parse_local("03.01.2027 19:30", msk)
        dt_euro_comma = planner.parse_local("03.01.2027, 19:30", msk)
        self.assertEqual(dt_iso, dt_euro_space)
        self.assertEqual(dt_iso, dt_euro_comma)
        self.assertEqual((dt_euro_space.year, dt_euro_space.month, dt_euro_space.day), (2027, 1, 3))

        for bad in ("31.02.2027 10:00", "01/03/2027 10:00", "03.01.2027 10:00:05", "2027-01-03T10:00Z"):
            with self.assertRaises(ValueError, msg=bad):
                planner.parse_local(bad, msk)

    def test_tile_cache_validates_caches_and_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []

            def fake_fetch(host, path):
                calls.append((host, path))
                if host == "primary.invalid":
                    raise OSError("primary timeout")
                if host == "html.invalid":
                    return 200, b"<html>rate limited</html>"
                return 200, PNG_1X1

            sources = {
                "city": [("primary.invalid", "/{z}/{x}/{y}.png"), ("mirror.valid", "/osm/{z}/{x}/{y}.png")],
                "soft": [("html.invalid", "/{z}/{x}/{y}.png"), ("mirror.valid", "/hot/{z}/{x}/{y}.png")],
            }
            cache = streets.TileCache(Path(tmp), fetcher=fake_fetch, sources=sources)

            for bad_args in [("unknown", 10, 1, 1), ("city", -1, 0, 0), ("city", 20, 0, 0), ("city", 2, 4, 0)]:
                with self.assertRaises(ValueError):
                    cache.get(*bad_args)

            data1 = cache.get("city", 11, 1238, 640)
            self.assertEqual(data1, PNG_1X1)
            self.assertEqual(len(calls), 2)

            # Second request must come from SQLite without hitting upstream
            data2 = cache.get("city", 11, 1238, 640)
            self.assertEqual(data2, PNG_1X1)
            self.assertEqual(len(calls), 2)

            # Non-PNG HTML body from first mirror is rejected and falls back to valid PNG mirror
            soft_data = cache.get("soft", 11, 1238, 640)
            self.assertEqual(soft_data, PNG_1X1)

    def test_tile_cache_deduplicates_concurrent_inflight_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            gate = threading.Event()
            entered = threading.Event()
            upstream_hits = 0
            lock = threading.Lock()

            def slow_fetch(host, path):
                nonlocal upstream_hits
                with lock:
                    upstream_hits += 1
                entered.set()
                gate.wait(timeout=3)
                return 200, PNG_1X1

            cache = streets.TileCache(
                Path(tmp),
                fetcher=slow_fetch,
                sources={"city": [("mirror.valid", "/{z}/{x}/{y}.png")]},
            )
            results = []
            threads = [
                threading.Thread(target=lambda: results.append(cache.get("city", 12, 2476, 1280)))
                for _ in range(5)
            ]
            for t in threads:
                t.start()
            entered.wait(timeout=2)
            gate.set()
            for t in threads:
                t.join(timeout=3)
            self.assertEqual(len(results), 5)
            self.assertTrue(all(r == PNG_1X1 for r in results))
            self.assertEqual(upstream_hits, 1)

    def test_http_tiles_endpoint_serves_png_with_browser_cache(self):
        import urllib.error
        import urllib.request
        from http.server import ThreadingHTTPServer
        import app

        with tempfile.TemporaryDirectory() as tmp:
            cache = streets.TileCache(
                Path(tmp),
                fetcher=lambda host, path: (200, PNG_1X1),
                sources={"city": [("mirror.valid", "/{z}/{x}/{y}.png")]},
            )
            server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
            server.daemon_threads = True
            server.network = {"streets": True}
            server.tile_cache = cache
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://localhost:{server.server_port}"
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(base + "/tiles/city/11/1238/640.png", timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.headers.get("Content-Type"), "image/png")
                    self.assertIn("max-age=604800", resp.headers.get("Cache-Control", ""))
                    self.assertEqual(resp.read(), PNG_1X1)
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    opener.open(base + "/tiles/unknown/11/1238/640.png", timeout=3)
                self.assertEqual(ctx.exception.code, 404)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
