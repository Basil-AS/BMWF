"""Local OSM backdrop and SQLite-cached city raster tiles for the regional planner."""
import http.client
import json
from pathlib import Path
import queue
import sqlite3
import ssl
import subprocess
import tempfile
import threading
import time

from network_data import digest

FILTERS = ["w/highway=motorway,trunk,primary,secondary,tertiary,residential,unclassified,"
           "pedestrian,living_street,footway,steps,path",
           "w/railway=rail,subway,tram", "w/waterway=river,canal"]
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
TILE_TTL_SEC = 30 * 86400
MAX_TILE_BYTES = 524288
TILE_SOURCES = {
    "city": [
        ("tile.openstreetmap.org", "/{z}/{x}/{y}.png"),
        ("a.tile.openstreetmap.fr", "/osmfr/{z}/{x}/{y}.png"),
        ("b.tile.openstreetmap.fr", "/osmfr/{z}/{x}/{y}.png"),
    ],
    "soft": [
        ("a.tile.openstreetmap.fr", "/hot/{z}/{x}/{y}.png"),
        ("b.tile.openstreetmap.fr", "/hot/{z}/{x}/{y}.png"),
        ("c.tile.openstreetmap.fr", "/hot/{z}/{x}/{y}.png"),
        ("tile.openstreetmap.org", "/{z}/{x}/{y}.png"),
    ],
}


def features(stream):
    for line in stream:
        item = json.loads(line.lstrip(b"\x1e"))
        tags = item["properties"]
        kind = tags.get("highway") or tags.get("railway") or tags.get("waterway")
        if not kind:
            continue
        coords = item["geometry"]["coordinates"]
        xs, ys = zip(*coords)
        level = {"river": 7, "canal": 12, "motorway": 7, "trunk": 8, "rail": 9,
                 "primary": 10, "secondary": 11, "tertiary": 12, "tram": 13,
                 "subway": 10, "path": 16, "steps": 16, "footway": 16}.get(kind, 14)
        yield (min(xs), max(xs), min(ys), max(ys), level, kind, tags.get("name", ""),
               json.dumps(coords, separators=(",", ":")))


def build(work, source):
    stamp = digest(source)
    target = work / "streets.sqlite"
    if target.exists():
        with sqlite3.connect(target) as db:
            valid = db.execute("SELECT value FROM version").fetchone() == (stamp,)
        db.close()
        if valid:
            return target
    print("Подготовка локальной карты…", flush=True)
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        ways = Path(tmp) / "ways.osm.pbf"
        subprocess.run(["osmium", "tags-filter", source, *FILTERS, "-o", ways], check=True)
        path = Path(tmp) / target.name
        with sqlite3.connect(path) as db:
            db.executescript("""
                PRAGMA journal_mode=OFF;
                PRAGMA synchronous=OFF;
                CREATE TABLE version(value TEXT);
                CREATE VIRTUAL TABLE streets USING rtree(id,x1,x2,y1,y2,+zoom,+kind,+name,+coords);
            """)
            db.execute("INSERT INTO version VALUES (?)", (stamp,))
            with subprocess.Popen(["osmium", "export", ways, "-f", "geojsonseq",
                                   "--geometry-types=linestring"], stdout=subprocess.PIPE) as proc:
                db.executemany("INSERT INTO streets VALUES(NULL,?,?,?,?,?,?,?,?)", features(proc.stdout))
            if proc.returncode:
                raise ValueError("Ошибка экспорта улиц")
        db.close()
        path.replace(target)
    return target


def viewport(path, body):
    west, south, east, north = body["bounds"]
    zoom = body["zoom"]
    if not (path and -180 <= west < east <= 180 and -90 <= south < north <= 90 and
            type(zoom) is int and 5 <= zoom <= 20):
        raise ValueError()
    with sqlite3.connect(path) as db:
        return [[kind, name, json.loads(coords)] for kind, name, coords in db.execute(
            "SELECT kind,name,coords FROM streets WHERE x1<=? AND x2>=? AND y1<=? "
            "AND y2>=? AND zoom<=? ORDER BY zoom ASC LIMIT 9000", (east, west, north, south, zoom))]


class TileCache:
    """Thread-safe SQLite cache and pooled HTTPS fetcher for raster city map tiles."""

    def __init__(self, cache_dir, fetcher=None, sources=None, ttl_sec=TILE_TTL_SEC):
        self.db_path = Path(cache_dir) / "tiles.sqlite"
        self.sources = sources or TILE_SOURCES
        self.ttl_sec = ttl_sec
        self._fetcher = fetcher or self._https_fetch
        self._ssl_ctx = ssl.create_default_context()
        self._pools = {}
        self._pool_lock = threading.Lock()
        self._db_lock = threading.Lock()
        self._upstream_gate = threading.BoundedSemaphore(4)
        self._inflight = {}
        self._inflight_lock = threading.Lock()
        self._init_db()

    def _init_db(self):
        with self._db_lock, sqlite3.connect(self.db_path, timeout=10) as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                PRAGMA synchronous=NORMAL;
                CREATE TABLE IF NOT EXISTS tiles (
                    style TEXT NOT NULL,
                    z INTEGER NOT NULL,
                    x INTEGER NOT NULL,
                    y INTEGER NOT NULL,
                    data BLOB NOT NULL,
                    fetched_at INTEGER NOT NULL,
                    PRIMARY KEY (style, z, x, y)
                ) WITHOUT ROWID;
            """)

    def _read_cached(self, style, z, x, y):
        with self._db_lock, sqlite3.connect(self.db_path, timeout=10) as db:
            return db.execute(
                "SELECT data, fetched_at FROM tiles WHERE style=? AND z=? AND x=? AND y=?",
                (style, z, x, y),
            ).fetchone()

    def _write_cached(self, style, z, x, y, data):
        now = int(time.time())
        with self._db_lock, sqlite3.connect(self.db_path, timeout=10) as db:
            db.execute(
                "INSERT OR REPLACE INTO tiles(style,z,x,y,data,fetched_at) VALUES(?,?,?,?,?,?)",
                (style, z, x, y, data, now),
            )

    def _pool_for(self, host):
        with self._pool_lock:
            pool = self._pools.get(host)
            if pool is None:
                pool = queue.LifoQueue(maxsize=6)
                self._pools[host] = pool
            return pool

    def _https_fetch(self, host, path):
        pool = self._pool_for(host)
        headers = {
            "User-Agent": "BMWF/4.3 (+https://github.com/Basil-AS/BMWF)",
            "Accept": "image/png,image/*;q=0.9",
            "Connection": "keep-alive",
        }
        for attempt in range(2):
            conn = None
            if attempt == 0:
                try:
                    conn = pool.get_nowait()
                except queue.Empty:
                    conn = None
            if conn is None:
                conn = http.client.HTTPSConnection(host, timeout=6, context=self._ssl_ctx)
            try:
                conn.request("GET", path, headers=headers)
                resp = conn.getresponse()
                data = resp.read(MAX_TILE_BYTES + 1)
                status = resp.status
                if len(data) <= MAX_TILE_BYTES and resp.headers.get("Connection", "").lower() != "close":
                    try:
                        pool.put_nowait(conn)
                        conn = None
                    except queue.Full:
                        pass
                if conn is not None:
                    conn.close()
                return status, data
            except (OSError, http.client.HTTPException):
                try:
                    conn.close()
                except OSError:
                    pass
                if attempt == 1:
                    raise
        raise OSError("Tile upstream unreachable")

    def get(self, style, z, x, y):
        if style not in self.sources or type(z) is not int or type(x) is not int or type(y) is not int:
            raise ValueError("Неверные параметры тайла")
        if not (0 <= z <= 19):
            raise ValueError("Масштаб вне диапазона")
        limit = 1 << z
        if not (0 <= x < limit and 0 <= y < limit):
            raise ValueError("Координаты тайла вне диапазона")

        now = int(time.time())
        cached = self._read_cached(style, z, x, y)
        if cached and now - cached[1] < self.ttl_sec:
            return cached[0]

        key = (style, z, x, y)
        with self._inflight_lock:
            waiter = self._inflight.get(key)
            if waiter is None:
                event = threading.Event()
                self._inflight[key] = event
                owner = True
            else:
                event = waiter
                owner = False

        if not owner:
            event.wait(timeout=10)
            refreshed = self._read_cached(style, z, x, y)
            return refreshed[0] if refreshed else None

        try:
            mirrors = list(self.sources[style])
            if len(mirrors) > 1 and style == "soft":
                # Spread load across a/b/c subdomains for non-primary-pinned styles
                offset = (x + y) % max(1, len(mirrors) - 1)
                mirrors = mirrors[offset:-1] + mirrors[:offset] + mirrors[-1:]

            with self._upstream_gate:
                again = self._read_cached(style, z, x, y)
                if again and int(time.time()) - again[1] < self.ttl_sec:
                    return again[0]
                for host, tpl in mirrors:
                    path = tpl.format(z=z, x=x, y=y)
                    try:
                        status, body = self._fetcher(host, path)
                    except OSError:
                        continue
                    if status == 200 and len(body) <= MAX_TILE_BYTES and body.startswith(PNG_MAGIC):
                        self._write_cached(style, z, x, y, body)
                        return body
            return cached[0] if cached else None
        finally:
            with self._inflight_lock:
                self._inflight.pop(key, None)
                event.set()
