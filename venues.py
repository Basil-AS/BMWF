"""Offline OSM venues. Unsupported schedules remain unknown."""
from contextlib import closing
from datetime import datetime, timedelta
import json
import math
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile

from network_data import digest

GROUPS = {
    "bowling": ("Боулинг", "leisure=bowling_alley sport=bowling sport=10pin sport=9pin"),
    "cinema": ("Кино", "amenity=cinema"),
    "food": ("Ресторан", "amenity=restaurant amenity=food_court"),
    "coffee": ("Кафе", "amenity=cafe"),
    "bar": ("Бар", "amenity=bar amenity=pub"),
    "walk": ("Прогулка", "leisure=park leisure=garden tourism=viewpoint tourism=attraction"),
    "culture": ("Культура", "tourism=museum tourism=gallery amenity=theatre amenity=arts_centre amenity=library"),
    "active": ("Активный отдых", "leisure=ice_rink leisure=swimming_pool sport=climbing sport=billiards sport=karting"),
    "fun": ("Развлечения", "leisure=amusement_arcade leisure=escape_game tourism=theme_park amenity=karaoke_box"),
    "mall": ("Торговый центр", "shop=mall"),
}
TAGS = {tag: key for key, (_, tags) in GROUPS.items() for tag in tags.split()}
DAYS = "Mo Tu We Th Fr Sa Su".split()


def normal(text):
    return " ".join(re.findall(r"[a-zа-я0-9]+", text.lower().replace("ё", "е")))


def category(tags):
    if tags.get("access") in ("private", "no") or tags.get("disused") == "yes":
        return None
    if tags.get("shop") and tags["shop"] != "mall":
        return None
    return next((v for k, v in TAGS.items() if tags.get(k.split("=")[0]) == k.split("=")[1]), None)


def hours(raw, start, end):
    """True/False/None for one continuous visit in local wall time."""
    if raw == "24/7":
        return True
    if not raw:
        return None
    spans = []
    for rule in raw.split(";"):
        match = re.fullmatch(r"(?:(\w\w)(?:-(\w\w))? )?(\d\d?:\d\d-\d\d?:\d\d(?:,\s*\d\d?:\d\d-\d\d?:\d\d)*)", rule.strip())
        if not match:
            return None
        first, last, clocks = match.groups()
        if first and (first not in DAYS or (last and last not in DAYS)):
            return None
        for interval in clocks.split(","):
            a, b = (tuple(map(int, t.split(":"))) for t in interval.split("-"))
            if a[0] >= 24 or b[0] > 24 or max(a[1], b[1]) >= 60 or (b[0] == 24 and b[1]):
                return None
            for i in range(-1, (end.date()-start.date()).days + 1):
                day = start.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=i)
                if first and (day.weekday()-DAYS.index(first)) % 7 > (DAYS.index(last or first)-DAYS.index(first)) % 7:
                    continue
                left = day + timedelta(hours=a[0], minutes=a[1])
                right = day + timedelta(hours=b[0], minutes=b[1], days=int(b <= a))
                spans.append((left, right))
    until = start
    for a, b in sorted(spans):
        if a <= until < b:
            until = b
            if until >= end:
                return True
    return False


def ingest(db, stream):
    db.executescript("""
        CREATE TABLE venue(id INTEGER PRIMARY KEY, name, kind, lat, lon, address, hours, pin, doorhours);
        CREATE VIRTUAL TABLE spatial USING rtree(id,west,east,south,north);
        CREATE VIRTUAL TABLE words USING fts5(terms);
        CREATE TEMP TABLE doors(x,y,opening,PRIMARY KEY(x,y)) WITHOUT ROWID;
        CREATE TEMP TABLE areas(tags,outline);
    """)

    def insert(t, x, y, pin, door=""):
        kind = category(t)
        name = t.get("name:ru") or t.get("name") or GROUPS[kind][0]
        addr = ", ".join(t[k] for k in ("addr:city", "addr:street", "addr:housenumber") if t.get(k))
        row = db.execute("INSERT INTO venue VALUES(NULL,?,?,?,?,?,?,?,?)",
                         (name, kind, y, x, addr, t.get("opening_hours", ""), pin, door)).lastrowid
        db.execute("INSERT INTO spatial VALUES(?,?,?,?,?)", (row, x, x, y, y))
        terms = normal(" ".join([name, addr, kind, GROUPS[kind][0], t.get("brand", ""), t.get("cuisine", "")]))
        db.execute("INSERT INTO words(rowid,terms) VALUES(?,?)", (row, terms))

    for line in stream:
        item = json.loads(line.lstrip(b"\x1e"))
        tags, geom = item["properties"], item["geometry"]
        coords = geom["coordinates"]
        if geom["type"] == "Point":
            if tags.get("entrance") in ("yes", "main", "public") and tags.get("access") not in ("no", "private"):
                db.execute("INSERT OR REPLACE INTO doors VALUES(?,?,?)", (*coords, tags.get("opening_hours", "")))
            if category(tags):
                insert(tags, *coords, "point")
        elif category(tags) and geom["type"] in ("MultiPolygon", "Polygon"):
            polygons = coords if geom["type"] == "MultiPolygon" else [coords]
            db.execute("INSERT INTO areas VALUES(?,?)", (json.dumps(tags), json.dumps([p[0] for p in polygons])))

    for tags, outline in db.execute("SELECT tags,outline FROM areas"):
        t, rings = json.loads(tags), json.loads(outline)
        found = set()
        for ring in rings:
            for x, y in ring[:-1]:
                door = db.execute("SELECT opening FROM doors WHERE x=? AND y=?", (x, y)).fetchone()
                if door and (x, y) not in found:
                    found.add((x, y))
                    insert(t, x, y, "entrance", door[0])
        if not found:
            ring = max(rings, key=len)[:-1]
            if ring:
                insert(t, *(sum(axis)/len(axis) for axis in zip(*ring)), "area")
    db.execute("CREATE INDEX by_kind ON venue(kind)")


def build(work, source):
    target, stamp = work / "venues.sqlite", "1:" + digest(source)
    if target.exists():
        with closing(sqlite3.connect(target)) as db:
            if db.execute("SELECT value FROM version").fetchone() == (stamp,):
                return target
    with tempfile.TemporaryDirectory(dir=work) as folder:
        data, path = Path(folder)/"places.osm.pbf", Path(folder)/target.name
        filters = ["nwr/" + k for k in TAGS] + ["n/entrance=main,yes,public"]
        subprocess.run(["osmium", "tags-filter", source, *filters, "-o", data], check=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE version(value TEXT)")
            db.execute("INSERT INTO version VALUES(?)", (stamp,))
            with subprocess.Popen(["osmium", "export", data, "-f", "geojsonseq",
                                   "--geometry-types=point,polygon"], stdout=subprocess.PIPE) as proc:
                ingest(db, proc.stdout)
            if proc.returncode:
                raise ValueError("Ошибка экспорта заведений")
        path.replace(target)
    return target


def lookup(path, kind, text, anchors):
    if not path or kind not in (*GROUPS, "all") or not isinstance(text, str) or len(text) > 100:
        raise ValueError("Проверьте категорию или название")
    sql, args = "SELECT * FROM venue WHERE 1", []
    if kind != "all":
        sql += " AND kind=?"
        args.append(kind)
    if text.strip():
        words = normal(text).split()
        if not words:
            return {}
        sql += " AND id IN (SELECT rowid FROM words WHERE words MATCH ?)"
        args.append(" AND ".join(w + "*" for w in words))
    # Nearby indexed hits only set priority. All matching branches remain available.
    priority = {}
    with closing(sqlite3.connect(path)) as db:
        for i, p in enumerate(anchors[:48]):
            x, y = p["lon"], p["lat"]
            for row, in db.execute("SELECT id FROM spatial WHERE west<=? AND east>=? AND south<=? AND north>=?",
                                   (x+.012, x-.012, y+.007, y-.007)):
                priority.setdefault(row, i)
        result = {}
        for row, name, group, lat, lon, addr, raw, pin, door in db.execute(sql + " ORDER BY id", args):
            point = f"{lat:.7f},{lon:.7f}"
            key = f"venue:{row}"
            result[key] = dict(id=key, point=point, name=name, category=group, lat=lat, lon=lon,
                               address=addr, hours=raw, pin=pin, doorHours=door, priority=priority.get(row, 49))
    if not anchors:
        return result
    center = anchors[0]
    def cost(k):
        p = result[k]
        dx = (p["lon"]-center["lon"]) * math.cos(math.radians(center["lat"]))
        return p["priority"], math.hypot(p["lat"]-center["lat"], dx), k
    return {k: result[k] for k in sorted(result, key=cost)}


def availability(venue, start, end, zone):
    a, b = (datetime.fromtimestamp(t, zone) for t in (start, end))
    checks = [hours(venue["hours"], a, b)]
    if venue["doorHours"]:
        checks.append(hours(venue["doorHours"], a, b))
    return "closed" if False in checks else "unknown" if None in checks else "open"
