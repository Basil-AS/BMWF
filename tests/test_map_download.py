"""Loopback HTTP tests for interrupted map downloads and safe publication."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from region import fetch_map, MapError, MIB, oblast_map

MAP = b"\x00\x00\x00\x0dOSMHeader" + b"x"*128
TAG = '"map-v1"'


@contextmanager
def serve(responses):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.headers.get("Range"), self.headers.get("If-Range")))
            status, body, headers = responses.pop(0)
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, str(value))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("localhost", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs=dict(poll_interval=.01))
        thread.start()
        try:
            yield f"http://localhost:{server.server_port}/map", seen
        finally:
            server.shutdown()
            thread.join()


def full(data=MAP, tag=TAG):
    return 200, data, {"Content-Length":len(MAP), **({"ETag":tag} if tag else {})}


def tail(offset, tag=TAG):
    return 206, MAP[offset:], {"Content-Length":len(MAP)-offset, "ETag":tag,
                                "Content-Range":f"bytes {offset}-{len(MAP)-1}/{len(MAP)}"}


class DownloadTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.target = Path(folder.name)/"map.osm.pbf"
        self.part = self.target.with_name(self.target.name+".part")
        self.enterContext(patch("region.time.sleep"))
        self.enterContext(patch("sys.stdout", new=io.StringIO()))
        self.enterContext(patch.dict("os.environ", {"no_proxy":"localhost"}))

    def test_disconnect_resume(self):
        with serve([full(MAP[:48]), tail(48)]) as (url, requests):
            fetch_map(url, self.target, MIB)
        self.assertEqual(requests, [(None, None), ("bytes=48-", TAG)])
        self.assertEqual(self.target.read_bytes(), MAP)
        self.assertFalse(self.part.exists())
        self.assertFalse(Path(str(self.part)+".json").exists())

    def test_restart_after_timeout(self):
        with serve([full(MAP[:31]), tail(31)]) as (url, requests):
            with patch("region.ATTEMPTS", 1), self.assertRaises(MapError):
                fetch_map(url, self.target, MIB)
            self.assertEqual(self.part.read_bytes(), MAP[:31])
            with patch("region.urllib.request.urlopen", side_effect=TimeoutError), patch("region.ATTEMPTS", 1):
                with self.assertRaisesRegex(MapError, "60 с"):
                    fetch_map(url, self.target, MIB)
            fetch_map(url, self.target, MIB)
            self.assertEqual(requests[-1], ("bytes=31-", TAG))
            self.assertEqual(self.target.read_bytes(), MAP)

    def test_new_representation(self):
        newer = MAP.replace(b"x", b"y")
        with serve([full(MAP[:29]), full(newer, '"new"')]) as (url, _):
            fetch_map(url, self.target, MIB)
        self.assertEqual(self.target.read_bytes(), newer)

    def test_bad_range_restarts(self):
        for response in (tail(31), tail(30, '"new"'), (416, b"", {})):
            with serve([full(MAP[:30]), response, full()]) as (url, requests):
                fetch_map(url, self.target, MIB)
            self.assertEqual(requests[-1], (None, None))
            self.assertEqual(self.target.read_bytes(), MAP)

    def test_no_validator_no_append(self):
        with serve([full(MAP[:45], None), full()]) as (url, requests):
            fetch_map(url, self.target, MIB)
        self.assertEqual(requests[-1], (None, None))

    def test_keep_previously_working_map(self):
        self.target.write_bytes(b"old")
        for bad in [(404, b"", {}), full(b"z"*len(MAP)), (200, MAP, {"Content-Length":MIB+1})]:
            with serve([bad]) as (url, _), self.assertRaises(MapError):
                fetch_map(url, self.target, MIB)
            self.assertEqual(self.target.read_bytes(), b"old")

    def test_local_extract_without_download(self):
        def clip(args, check):
            self.assertTrue(check)
            self.assertEqual(args[4], source)
            Path(args[6]).write_bytes(MAP)
        source = self.target
        source.write_bytes(MAP)
        with patch("shutil.which", return_value="osmium"), patch("subprocess.run", side_effect=clip), \
                patch("region.fetch_map") as transfer:
            result = oblast_map(source.parent, False, source)
            self.assertEqual(result.read_bytes(), MAP)
            self.assertEqual(source.read_bytes(), MAP)
            self.assertEqual(oblast_map(source.parent, False), result)
            transfer.assert_not_called()
