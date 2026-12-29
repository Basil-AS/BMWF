from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zoneinfo import ZoneInfo
from network_data import catalog, demo
from planner import Planner, best_trip, instant, parse_local, score


def option(start="10:06", end="10:26", changes=1, cancelled=False):
    a = "2026-01-01T" + start + ":00Z"
    b = "2026-01-01T" + end + ":00Z"
    return dict(startTime=a, endTime=b, transfers=changes, legs=[
        dict(mode="BUS", startTime=a, endTime=b, cancelled=cancelled,
             to=dict(name="B"), **{"from": dict(name="A")})])


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.t = instant("2026-01-01T10:00:00Z")

    def test_metrics(self):
        self.assertEqual(score([1500, 1380], "balance"), 1680)
        self.assertEqual(score([30, 30], "range"), 0)
        self.assertEqual(score([900, 600], "minimax"), 900)

    def test_ready_time_includes_waiting(self):
        trip = best_trip([option(), option("10:03", "10:28")], self.t, False, 2, 60)
        self.assertEqual(trip["cost"], 26 * 60)

    def test_arrival_uses_latest_departure(self):
        trip = best_trip([option(), option("10:09", "10:29"), option("10:12", "10:31")],
                         self.t + 1800, True, 2, 60)
        self.assertEqual(trip["cost"], 21 * 60)

    def test_infeasible(self):
        for opts in ([], [option(cancelled=True)], [option(changes=3)],
                     [option("09:59")], [option(end="11:01")]):
            self.assertIsNone(best_trip(opts, self.t, False, 2, 60))

    def test_clock_change(self):
        for wall in ("2026-03-29T02:30", "2026-10-25T02:30"):
            with self.assertRaises(ValueError):
                parse_local(wall, ZoneInfo("Europe/Berlin"))

    def test_catalog_and_validation(self):
        with TemporaryDirectory() as root:
            stops, zone, modes = catalog(demo(Path(root) / "demo.zip"))
        self.assertEqual(len(stops), 11)
        self.assertEqual(modes, ["0", "1", "3"])
        planner = Planner("", stops, zone, date(2026, 1, 1), 15)
        request = dict(people=[dict(origin="net_0"), dict(origin="net_1")],
                       minutes=60, changes=2, metric="balance", arrive=False,
                       time="2026-01-02T10:00")
        for bad in [dict(people=[]), dict(places=["unknown"]), dict(minutes=600),
                    dict(changes=-1), dict(backTime="2026-01-02T08:00"),
                    dict(time="2026-01-22T10:00")]:
            with self.assertRaises(ValueError):
                planner.search(request | bad)

    def test_no_invented_return(self):
        planner = Planner("", {"a": {}, "b": {}}, ZoneInfo("UTC"), date(2026, 1, 1), 15)
        planner.query = lambda _, **kw: {"itineraries": [option()] if kw["fromPlace"] == "a" else []}
        query = dict(people=[dict(origin="a"), dict(origin="b")], places=["b", "b"],
                     minutes=60, changes=2, metric="balance", arrive=False,
                     time="2026-01-01T10:00")
        self.assertEqual(planner.search(query)["results"][0]["costs"], [1560, 0])
        self.assertEqual(planner.search(query | dict(backTime="2026-01-01T11:00"))["results"], [])
