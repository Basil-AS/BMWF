from datetime import date
import io
import unittest
from unittest.mock import Mock
from zoneinfo import ZoneInfo
from planner import Planner
from streets import features


class StreetTests(unittest.TestCase):
    def setUp(self):
        self.p = Planner("", {}, ZoneInfo("UTC"), date(2026, 1, 1), 10, streets=True)
        self.p.query = Mock()

    def test_house_and_entrance(self):
        item = dict(type="ADDRESS", name="Учебная улица", lat=40, lon=10, street="Учебная улица")
        self.p.query.return_value = [dict(item, houseNumber="7 к1"), dict(item, houseNumber="7 к2")]
        results = self.p.geocode({"text": "Учебная улица, 7к2, подъезд 3"})
        self.assertEqual(self.p.query.call_args.kwargs["text"], "Учебная улица 7 к2")
        self.assertEqual([r["approximate"] for r in results], [False, True])

    def test_boundaries(self):
        for bad in ["91,10", "0,190", "0,0&time=", "40.0,NaN", "1,2,3"]:
            with self.assertRaises(ValueError):
                self.p.position(bad)
        self.assertEqual(self.p.position("40.1,10.2"), {"lat": 40.1, "lon": 10.2})

    def test_no_street_fallback(self):
        self.p.query.return_value = dict(itineraries=[], direct=[])
        body = dict(people=[dict(origin="40,10")], places=["40,11"], minutes=120, changes=3,
                    time="2026-01-03T10:00", arrive=False, metric="balance")
        self.assertEqual(self.p.search(body)["results"], [])
        self.assertEqual(self.p.query.call_args.kwargs["useRoutedTransfers"], "true")
        for diff in [dict(walk=31), dict(places=[]), dict(walk=True)]:
            with self.assertRaises(ValueError):
                self.p.search(body | diff)

    def test_line_bounds(self):
        record = b'\x1e{"geometry":{"coordinates":[[10,40],[12,39]]},"properties":{"highway":"footway"}}'
        self.assertEqual(next(features(io.BytesIO(record)))[:5], (10,12,39,40,16))
