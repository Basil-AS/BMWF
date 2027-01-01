from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import io
import json
import sqlite3
import unittest

from planner import Planner
import venues


def event(t):
    return t.isoformat()


class Meetings(unittest.TestCase):
    def setUp(self):
        self.p = Planner("", {}, timezone.utc, date(2026, 1, 1), 9, True)
        self.body = dict(people=[dict(origin="40,10"), dict(origin="40,11")], places=["40,12"],
                         minutes=120, changes=2, metric="balance", time="2026-01-01T18:00",
                         arrive=False, walk=20)
        self.p.query = self.query
        self.walk_needed = 0
        self.door = "40.0000000,12.0000000"

    def query(self, method, **kw):
        if method == "one-to-all":
            return {"all": []}
        if method == "geocode":
            point = dict(type="ADDRESS", name="Учебная 12", street="Учебная улица", houseNumber="12", lat=40)
            return [dict(point, lon=i, areas=[dict(name=city)] if city else [])
                    for i, city in enumerate(("Левый", "", "Правый"))]
        self.assertEqual(method, "plan")
        dest = kw["toPlace"]
        origin = kw["fromPlace"]
        reverse = kw.get("arriveBy") == "true"
        if origin == self.door and dest.endswith(",11.0000000") and kw["maxDirectTime"] < self.walk_needed:
            return dict(itineraries=[])
        mins = (20 if origin.endswith(",10.0000000") else 45) if dest == self.door else (
            20 if dest.endswith(",10.0000000") else 50)
        t = datetime.fromisoformat(kw["time"])
        start = t - timedelta(minutes=mins) if reverse else t
        end = start + timedelta(minutes=mins)
        def leg(a, b, mode):
            return dict(mode=mode, startTime=event(a), endTime=event(b), duration=int((b-a).total_seconds()),
                        legGeometry=dict(points="xx"), to=dict(name="B"), **{"from": dict(name="A")})
        minute = timedelta(minutes=1)
        return dict(itineraries=[dict(startTime=event(start), endTime=event(end), transfers=0,
                                     legs=[leg(start, start+minute, "WALK"),
                                           leg(start+minute, end-minute, "BUS"),
                                           leg(end-minute, end, "WALK")])])

    def test_city_evidence_and_uncertainty(self):
        for q in ("Учебная улица, 12, Правый", "г. Правый, Учебная ул., 12"):
            rows = self.p.geocode(dict(text=q))
            self.assertEqual(rows[0]["area"], "Правый")
            self.assertFalse(rows[0]["approximate"])
            self.assertTrue(rows[1]["cityUnconfirmed"])
            self.assertTrue(rows[2]["approximate"])

    def test_same_pin_different_sources(self):
        self.p.stops = {key: dict(lat=40, lon=12, name="Учебная") for key in ("net_a", "net_b")}
        result = self.p.search(self.body | dict(places=[]))
        self.assertEqual(result["considered"], 1)
        self.assertEqual(result["feasible"], 1)

    def test_flexible_window_and_buffers(self):
        people = [dict(origin="40,10", homeBy="2026-01-01T22:00"),
                  dict(origin="40,11", homeBy="2026-01-01T22:00")]
        request = self.body | dict(people=people, entry=10, exit=5, duration=130)
        result = self.p.search(request)
        row = result["results"][0]
        self.assertEqual(row["together"], 130*60)
        self.assertEqual(row["back"][0]["start"], row["meetingEnd"] + 300)
        self.assertEqual(row["back"][0]["start"], row["back"][1]["start"])
        failed = self.p.search(request | dict(duration=131))
        self.assertEqual(failed["failures"][0]["seconds"], 60)
        with self.assertRaises(ValueError):
            self.p.search(request | dict(entry=11, continueFrom=result["signature"]))

    def test_late_and_early(self):
        self.body["people"][0].update(homeBy="2026-01-01T20:19")
        result = self.p.search(self.body | dict(backTime="2026-01-01T20:00"))
        self.assertEqual(result["failures"][0]["reason"], "deadline")
        self.assertEqual(result["failures"][0]["seconds"], 60)
        self.body["people"][0].update(readyAt="2026-01-01T17:50")
        fail = self.p.search(self.body | dict(arrive=True, backTime="2026-01-01T19:00"))
        self.assertEqual(fail["failures"][0]["reason"], "ready")

    def test_minimum_confirmed_relaxation(self):
        self.walk_needed = 22*60
        req = self.body | dict(backTime="2026-01-01T21:00", diagnose=True)
        result = self.p.search(req)
        self.assertEqual(result["results"], [])
        self.assertEqual(result["suggestion"]["extra"], 2)
        self.assertEqual(result["suggestion"]["person"], 1)
        self.assertEqual(req["walk"], 20)
        self.assertEqual(self.p.search(req | dict(walk=22))["feasible"], 1)

    def test_calendar(self):
        t = datetime(2026, 1, 1, 19)
        self.assertTrue(venues.hours("Th-Fr 17:00-02:00", t, t + timedelta(hours=7)))
        self.assertFalse(venues.hours("10:00-20:00,21:00-23:00", t, t + timedelta(hours=3)))
        self.assertIsNone(venues.hours("PH off", t, t))
        self.assertFalse(venues.hours("10:00-19:00", t, t))

    def test_catalogue_to_routes(self):
        def geo(tags, geom="Point", coords=(12, 40)):
            return json.dumps(dict(properties=tags, geometry=dict(type=geom, coordinates=coords)))
        rows = [geo(dict(shop="sports", sport="bowling")),
                geo(dict(leisure="bowling_alley", name="Лига", opening_hours="10:00-21:00"),
                    "Polygon", [[[12,40],[12.1,40],[12,40.1],[12,40]]]),
                geo(dict(entrance="main")), geo(dict(entrance="yes", opening_hours="09:00-15:00"), coords=(12.1,40)),
                geo(dict(amenity="cinema", name="Лига", **{"addr:city":"Учебный"}))]
        with TemporaryDirectory() as folder:
            self.p.catalogue = Path(folder)/"test.sqlite"
            db = sqlite3.connect(self.p.catalogue)
            venues.ingest(db, io.BytesIO(("\n".join(rows)).encode()))
            db.commit()
            db.close()
            request = self.body | dict(places=[], category="bowling", venueText="лиг", openOnly=True,
                                       duration=90)
            r = self.p.search(request)
            self.assertEqual(r["considered"], 2)
            self.assertEqual(r["feasible"], 1)
            self.assertEqual(r["results"][0]["venue"]["pin"], "entrance")
            self.assertEqual(r["failures"][0]["reason"], "closed")
            self.assertFalse(self.p.search(request | dict(category="cinema"))["results"])
            self.assertTrue(self.p.search(request | dict(category="cinema", openOnly=False))["results"])
