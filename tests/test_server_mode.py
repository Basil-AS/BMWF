import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import app as bmwf_app
import region


class ServerModeTests(unittest.TestCase):
    def test_valid_host_local_and_trusted(self):
        trusted = frozenset({"maps.example.test"})
        self.assertTrue(bmwf_app.is_valid_host("localhost:8765", 8765, trusted))
        self.assertTrue(bmwf_app.is_valid_host("127.0.0.1:8765", 8765, trusted))
        self.assertTrue(bmwf_app.is_valid_host("maps.example.test", 8765, trusted))
        self.assertTrue(bmwf_app.is_valid_host("MAPS.EXAMPLE.TEST:443", 8765, trusted))
        self.assertFalse(bmwf_app.is_valid_host("evil.example.test", 8765, trusted))
        self.assertFalse(bmwf_app.is_valid_host("192.0.2.10:8765", 8765, trusted))

    def test_expected_origin_respects_trusted_proxies_only(self):
        proxies = frozenset({"127.0.0.1", "10.0.0.2"})
        self.assertEqual(
            bmwf_app.expected_origin("maps.example.test", "10.0.0.2", "https", proxies),
            "https://maps.example.test",
        )
        # Untrusted client cannot spoof X-Forwarded-Proto
        self.assertEqual(
            bmwf_app.expected_origin("maps.example.test", "203.0.113.5", "https", proxies),
            "http://maps.example.test",
        )

    def test_manifest_matches_skips_redundant_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "data").mkdir()
            bmwf_app.write_manifest(work, "feed123", "osm456", "2027-01-01")
            self.assertTrue(bmwf_app.manifest_matches(work, "feed123", "osm456", "2027-01-01"))
            self.assertFalse(bmwf_app.manifest_matches(work, "feed999", "osm456", "2027-01-01"))
            self.assertFalse(bmwf_app.manifest_matches(work, "feed123", "osm456", "2027-01-02"))

    def test_remote_unchanged_handles_304_and_etag(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "sample.pbf"
            target.write_bytes(b"data")
            region._write_meta(target, "https://example.test/map.pbf", {"ETag": '"v1"', "Last-Modified": "Mon, 01 Jan 2027 00:00:00 GMT"})
            fake_resp = MagicMock()
            fake_resp.status = 200
            fake_resp.headers = {"ETag": '"v1"'}
            fake_resp.__enter__.return_value = fake_resp
            with patch("region.urllib.request.urlopen", return_value=fake_resp):
                self.assertTrue(region.remote_unchanged("https://example.test/map.pbf", target))
            fake_resp.headers = {"ETag": '"v2"'}
            with patch("region.urllib.request.urlopen", return_value=fake_resp):
                self.assertFalse(region.remote_unchanged("https://example.test/map.pbf", target))


if __name__ == "__main__":
    unittest.main()
