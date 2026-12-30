"""Stop-to-stop group search. All boundaries use aware datetimes and seconds."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from math import dist, cos, radians
from statistics import pstdev
import json
import re
import urllib.parse
import urllib.request


class RoutingError(Exception):
    pass


def score(costs, metric):
    worst = max(costs)
    spread = worst - min(costs)
    return {"balance": worst + 2 * pstdev(costs) + spread / 2,
            "minimax": worst, "range": spread}[metric]


def parse_local(value, zone):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo or dt.second or dt.microsecond:
        raise ValueError("Ожидается местное время с точностью до минуты.")
    local = dt.replace(tzinfo=zone)
    if local.utcoffset() != local.replace(fold=1).utcoffset():
        raise ValueError("Время попадает на перевод часов. Выберите другую минуту.")
    return local


def instant(value):
    return int(datetime.fromisoformat(value).timestamp())


def best_trip(options, when, arrive, changes, limit, walk=None):
    feasible = []
    for trip in options:
        start, end = instant(trip["startTime"]), instant(trip["endTime"])
        if start > end or trip["transfers"] > changes or not trip["legs"]:
            continue
        if any(leg.get("cancelled") for leg in trip["legs"]):
            continue
        if (arrive and end > when) or (not arrive and start < when):
            continue
        cost = when - start if arrive else end - when
        if walk and any(l["mode"] == "WALK" and
                        (l["duration"] > walk * 60 or
                         (l["duration"] and not l.get("legGeometry", {}).get("points")))
                        for l in trip["legs"]):
            continue
        if cost > limit * 60:
            continue
        legs = [dict(mode=l["mode"], line=l.get("routeShortName") or l.get("displayName") or "",
                     start=instant(l["startTime"]), end=instant(l["endTime"]),
                     origin=l["from"]["name"], destination=l["to"]["name"],
                     direction=l.get("headsign", ""), distance=l.get("distance"),
                     geometry=l.get("legGeometry") if walk else None,
                     streets=list(dict.fromkeys(step["streetName"] for step in l.get("steps", [])
                                                if step.get("streetName"))))
                for l in trip["legs"]]
        feasible.append(dict(cost=cost, start=start, end=end, changes=trip["transfers"], legs=legs))
    return min(feasible, key=lambda x: (x["cost"], x["changes"]), default=None)


class Planner:
    def __init__(self, base, stops, zone, first, days, streets=False):
        self.streets = streets
        self.base, self.stops, self.zone = base, stops, zone
        self.first, self.last = first, first + timedelta(days=days - 1)
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def query(self, method, version="v6", **params):
        address = self.base + f"/api/{version}/" + method + "?" + urllib.parse.urlencode(params)
        try:
            with self.http.open(address, timeout=8) as response:
                return json.load(response)
        except (OSError, ValueError) as exc:
            raise RoutingError("MOTIS не ответил или отклонил запрос. Проверьте расписание.") from exc

    def geocode(self, body):
        q = body["text"]
        if not self.streets or not isinstance(q, str) or not 2 <= len(q.strip()) <= 180:
            raise ValueError()
        q = re.sub(r"(?i)\b(?:подъезд|под[.]|парадная)\s*№?\s*\d+|\b\d{6}\b", " ", q)
        parts = [p.strip() for p in q.split(",") if p.strip() and
                 p.strip().lower() not in ("москва", "московская область", "дом") and
                 not re.search("(?i)округ|район ", p)]
        q = re.sub(r"(?i)\b(?:ул\.|д\.|дом\b|территория\b)\s*", " ", " ".join(parts)).strip()
        if len(q) < 2:
            return []
        q = re.sub(r"(?i)(\d)\s*(?:корпус|корп\.?|к)\s*(\d+)", r"\1 к\2", q)
        target = re.search(r"(?i)\b(\d+(?:/\d+)?(?:\s*[кс]\s*\d+|[а-я])?)\b(?!.*\d)", q)
        rows = self.query("geocode", version="v1", text=q, language="ru", numResults=50 if target else 12)
        def compact(s):
            return s.lower().replace("ё", "е").replace(" ", "")
        def exact(r):
            return bool(target and compact(target[1]) == compact(r.get("houseNumber", "")) and
                        any(compact(word) in compact(r.get("street", "")) for word in q.split()
                            if len(word) >= 3 and word.lower() not in ("улица", "проспект", "бульвар", "шоссе")))
        if target and not any(map(exact, rows)):
            addresses = self.query("geocode", version="v1", text=q, language="ru",
                                   type="ADDRESS", numResults=80)
            rows = [r for r in addresses if exact(r)] + rows
        rows.sort(key=lambda r: not exact(r))
        results = []
        for r in rows:
            if r["type"] not in ("ADDRESS", "PLACE", "STOP"):
                continue
            areas = [a["name"] for a in r.get("areas", []) if a.get("default")]
            key = r["id"] if r["type"] == "STOP" else f'{r["lat"]:.7f},{r["lon"]:.7f}'
            if r["type"] == "STOP" and key not in self.stops:
                continue
            results.append(dict(id=key, name=r["name"], lat=r["lat"], lon=r["lon"],
                                area=", ".join(areas), kind=r["type"],
                                approximate=bool(target and not exact(r))))
        return results[:10]

    def position(self, key):
        if key in self.stops:
            return self.stops[key]
        if self.streets and re.fullmatch(r"-?\d{1,2}(?:\.\d{1,9})?,-?\d{1,3}(?:\.\d{1,9})?", key):
            lat, lon = map(float, key.split(","))
            if abs(lat) <= 90 and abs(lon) <= 180:
                return dict(lat=lat, lon=lon)
        raise ValueError("Неизвестная точка")

    def search(self, body):
        people = body["people"]
        limit, changes = body["minutes"], body["changes"]
        metric, arrive = body["metric"], body["arrive"]
        fixed = list(dict.fromkeys(body.get("places", [])))
        walk = body.get("walk", 15) if self.streets else None
        if self.streets and (type(walk) is not int or not 3 <= walk <= 30):
            raise ValueError()
        if not (isinstance(people, list) and (2 <= len(people) <= 6 or
                (self.streets and len(people) == 1 and fixed)) and
                type(limit) is int and 10 <= limit <= 120 and type(changes) is int and
                0 <= changes <= 4 and type(arrive) is bool and
                metric in ("minimax", "balance", "range") and len(fixed) <= 12):
            raise ValueError("Проверьте число участников, мест, пересадок и время.")
        origins = [p["origin"] for p in people]
        destinations = [p.get("back") or p["origin"] for p in people]
        for s in origins + destinations + fixed:
            self.position(s)
        when = parse_local(body["time"], self.zone)
        back = parse_local(body["backTime"], self.zone) if body.get("backTime") else None
        if not (self.first <= when.date() <= self.last) or (back and not self.first <= back.date() <= self.last):
            raise ValueError("Дата за пределами импортированного периода.")
        if back and back.timestamp() <= when.timestamp():
            raise ValueError("Возвращение должно быть позже времени встречи или выезда.")
        params = dict(maxTravelTime=limit, maxTransfers=changes)
        if self.streets:
            params.update(maxPreTransitTime=walk*60, maxPostTransitTime=walk*60,
                          maxMatchingDistance=80, useRoutedTransfers="true")
        # One-to-all reports minutes. Exact itineraries below use absolute timestamps.
        def reachable(origin):
            seed = when - timedelta(minutes=limit) if arrive else when
            data = self.query("one-to-all", one=origin, time=seed.isoformat(), **params)
            times = {row["place"]["stopId"]: row["duration"] for row in data["all"]
                     if row["place"]["stopId"] in self.stops}
            if origin in self.stops:
                times[origin] = 0
            return times

        def trip(key):
            a, b, dt, reverse = key
            t = int(dt.timestamp())
            if a == b:
                return dict(cost=0, start=t, end=t, changes=0, legs=[])
            if self.streets:
                # A station id can include multiple platforms. Route to the same pin for everyone.
                def pin(key):
                    p = self.position(key)
                    return f'{p["lat"]:.7f},{p["lon"]:.7f}'
                a, b = pin(a), pin(b)
                if a == b:
                    return dict(cost=0, start=t, end=t, changes=0, legs=[])
            direct = dict(maxDirectTime=walk*60) if self.streets else {}
            data = self.query("plan", **direct, fromPlace=a, toPlace=b, time=dt.isoformat(),
                              arriveBy=str(reverse).lower(), numItineraries=3, **params)
            options = data["itineraries"] + (data.get("direct", []) if self.streets else [])
            if self.streets:
                options = [opt for opt in options if opt["legs"] and
                           opt["legs"][0]["mode"] == opt["legs"][-1]["mode"] == "WALK"]
            return best_trip(options, t, reverse, changes, limit, walk)

        with ThreadPoolExecutor(max_workers=4) as pool:
            candidates = fixed
            if not fixed:
                rows = list(pool.map(reachable, dict.fromkeys(origins)))
                common = set.intersection(*(set(r) for r in rows))
                # Keep a geometric reserve when an early service is missing.
                anchors = [self.position(s) for s in origins]
                mid = [sum(a[k] for a in anchors) / len(anchors) for k in ("lat", "lon")]
                scale = cos(radians(mid[0]))
                def distance(s):
                    p = self.stops[s]
                    return dist((p["lat"], p["lon"] * scale), (mid[0], mid[1] * scale))
                def rough(s):
                    times = [r[s] for r in rows]
                    return score(times, metric), max(times), s
                candidates = sorted(common, key=rough)[:12]
                if len(candidates) < 12:
                    reserve = sorted(self.stops, key=lambda s: (distance(s), s))
                    candidates = list(dict.fromkeys(candidates + reserve[:12]))[:12]
            def keys(place):
                outbound = [(o, place, when, arrive) for o in origins]
                inbound = [(place, d, back, False) for d in destinations] if back else []
                return outbound + inbound
            pairs = dict.fromkeys(k for p in candidates for k in keys(p))
            routes = dict(zip(pairs, pool.map(trip, pairs)))
        results = []
        for place in candidates:
            legs = [routes[k] for k in keys(place)]
            if None in legs:
                continue
            outbound = legs[:len(people)]
            if back and max(r["end"] for r in outbound) >= back.timestamp():
                continue
            returns = legs[len(people):]
            costs = [r["cost"] + (returns[i]["cost"] if back else 0)
                     for i, r in enumerate(outbound)]
            results.append(dict(place=place, out=outbound, back=returns, costs=costs,
                                maximum=max(costs), spread=max(costs)-min(costs),
                                score=score(costs, metric)))
        results.sort(key=lambda r: (r["score"], r["maximum"], sum(r["costs"]), r["place"]))
        return dict(results=results, checked=len(candidates), automatic=not fixed)
