"""Stop-to-stop and pin-to-pin group search with staged batching and Pareto ranking."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import hashlib
import json
from math import atan2, cos, dist, pi, radians
import re
from statistics import pstdev
import threading
import time
import urllib.parse
import urllib.request

METRICS = ("balance", "minimax", "sum", "range", "together", "legacy_balance")
BATCHES = (12, 24, 48)
SMALL_POOL_LIMIT = 24
MIN_FEASIBLE = 3
DEFAULT_DELTA = 5
DEFAULT_BUDGET_SEC = 15.0
MAX_MANUAL_PLACES = 64
MAX_SNAPSHOTS = 8


class RoutingError(Exception):
    status = "service_unavailable"
    status_text = "Сервис недоступен"


def score(costs, metric):
    worst = max(costs)
    spread = worst - min(costs)
    if metric in ("balance", "legacy_balance"):
        return worst + 2 * pstdev(costs) + spread / 2
    if metric == "minimax":
        return worst
    if metric == "range":
        return spread
    if metric == "sum":
        return sum(costs)
    if metric == "together":
        return -worst
    raise KeyError(metric)


def dominates(a, b):
    """True if candidate a is at least as good as b everywhere and strictly better somewhere."""
    if a.get("category") != b.get("category"):
        return False
    if a.get("verified", True) < b.get("verified", True):
        return False
    if a.get("preference", 0) < b.get("preference", 0):
        return False
    pa, pb = a.get("price"), b.get("price")
    if (pa is not None or pb is not None) and (pa is None or pb is None or pa > pb):
        return False
    da, db = a.get("activityDuration"), b.get("activityDuration")
    if (da is not None or db is not None) and (da is None or db is None or da < db):
        return False
    ca, cb = a["costs"], b["costs"]
    if len(ca) != len(cb) or any(x > y for x, y in zip(ca, cb)):
        return False
    better_cost = any(x < y for x, y in zip(ca, cb))
    better_meta = (
        a.get("verified", True) > b.get("verified", True)
        or a.get("preference", 0) > b.get("preference", 0)
        or (pa is not None and pb is not None and pa < pb)
        or (da is not None and db is not None and da > db)
    )
    return better_cost or better_meta


def rank_candidates(items, metric, delta=DEFAULT_DELTA, show_all=False):
    """Annotate Pareto dominance, alignment cost, and order feasible candidates."""
    if metric not in METRICS:
        raise ValueError("Неизвестный критерий выбора.")
    if not items:
        return [], []
    pool = []
    for raw in items:
        r = dict(raw)
        costs = r["costs"]
        r["maximum"] = max(costs)
        r["spread"] = r["maximum"] - min(costs)
        r["total"] = sum(costs)
        if "transfers" not in r:
            r["transfers"] = (sum(t["changes"] for t in r.get("out", []))
                              + sum(t["changes"] for t in r.get("back", [])))
        if "gather" not in r:
            r["gather"] = max((t["end"] for t in r.get("out", [])), default=0)
        if "waitGap" not in r:
            r["waitGap"] = r["gather"] - min((t["end"] for t in r.get("out", [])), default=r["gather"])
        r.setdefault("together", None)
        pool.append(r)

    for b in pool:
        doms = [a for a in pool if a is not b and dominates(a, b)]
        if doms:
            best_dom = min(doms, key=lambda a: (a["maximum"], a["spread"], a["total"],
                                                a["transfers"], a["place"]))
            b["dominated"] = True
            b["dominatedBy"] = best_dom["place"]
            b["equalityExtra"] = [cb - ca for cb, ca in zip(b["costs"], best_dom["costs"])]
        else:
            b["dominated"] = False
            b["dominatedBy"] = None
            b["equalityExtra"] = None

    non_dom = [r for r in pool if not r["dominated"]]
    m_min = min(r["maximum"] for r in non_dom)
    threshold = m_min + delta * 60

    def balance_key(r):
        if r["maximum"] <= threshold:
            return (0, r["spread"], r["total"], r["transfers"], r["place"])
        return (1, r["maximum"], r["spread"], r["total"], r["transfers"], r["place"])

    ref = min(non_dom, key=balance_key)
    for b in pool:
        if b["equalityExtra"] is not None:
            b["equalityTradeoff"] = list(b["equalityExtra"])
        elif b["place"] != ref["place"] and b["spread"] < ref["spread"]:
            b["equalityTradeoff"] = [cb - ca for cb, ca in zip(b["costs"], ref["costs"])]
        else:
            b["equalityTradeoff"] = None

    if metric == "balance":
        active = sorted(non_dom, key=balance_key)
        excluded = sorted(
            (r for r in pool if r["dominated"]),
            key=lambda r: (r["maximum"], r["spread"], r["total"], r["transfers"], r["place"]),
        )
        for r in active + excluded:
            r["score"] = (r["spread"] if (not r["dominated"] and r["maximum"] <= threshold)
                          else r["maximum"])
        if show_all:
            return active + excluded, []
        return active, excluded

    if metric == "minimax":
        for r in pool:
            r["score"] = r["maximum"]
        pool.sort(key=lambda r: (r["maximum"], r["spread"], r["total"], r["transfers"], r["place"]))
        return pool, []

    if metric == "sum":
        for r in pool:
            r["score"] = r["total"]
        pool.sort(key=lambda r: (r["total"], r["maximum"], r["spread"], r["transfers"], r["place"]))
        return pool, []

    if metric == "range":
        for r in pool:
            r["score"] = r["spread"]
        pool.sort(key=lambda r: (r["spread"], r["maximum"], r["total"], r["transfers"], r["place"]))
        return pool, []

    if metric == "together":
        has_window = any(r["together"] is not None for r in pool)
        if has_window:
            for r in pool:
                r["score"] = r["together"] if r["together"] is not None else 0
            pool.sort(key=lambda r: (-(r["together"] or 0), r["maximum"], r["total"],
                                     r["spread"], r["transfers"], r["place"]))
        else:
            for r in pool:
                r["score"] = -r["gather"]
            pool.sort(key=lambda r: (r["gather"], r["waitGap"], r["total"],
                                     r["maximum"], r["transfers"], r["place"]))
        return pool, []

    for r in pool:
        r["score"] = score(r["costs"], "legacy_balance")
    pool.sort(key=lambda r: (round(r["score"], 9), r["maximum"], r["total"], r["place"]))
    return pool, []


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


def status_label(status, checked, considered):
    if status == "exhaustive":
        return "Все варианты проверены"
    if status == "partial":
        return f"Проверено {checked} из {considered}"
    if status == "insufficient_data":
        return "Недостаточно данных"
    return "Сервис недоступен"


def calc_signature(people, fixed, time_str, arrive, back_str, limit, changes, walk):
    payload = dict(
        count=len(people),
        people=[(p["origin"], p.get("back") or p["origin"]) for p in people],
        places=fixed,
        time=time_str,
        arrive=arrive,
        backTime=back_str or None,
        minutes=limit,
        changes=changes,
        walk=walk,
    )
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def interleave_rankings(rankings):
    """Round-robin union preserving top representatives of every ranking criterion."""
    merged = []
    seen = set()
    max_len = max((len(seq) for seq in rankings), default=0)
    for idx in range(max_len):
        for seq in rankings:
            if idx < len(seq):
                item = seq[idx]
                if item not in seen:
                    seen.add(item)
                    merged.append(item)
    return merged


class Planner:
    def __init__(self, base, stops, zone, first, days, streets=False):
        self.streets = streets
        self.base, self.stops, self.zone = base, stops, zone
        self.first, self.last = first, first + timedelta(days=days - 1)
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._snapshots = OrderedDict()
        self._lock = threading.Lock()

    def _map(self, fn, items):
        seq = list(items)
        if not seq:
            return []
        if not self.base or len(seq) == 1:
            return [fn(x) for x in seq]
        with ThreadPoolExecutor(max_workers=min(4, len(seq))) as pool:
            return list(pool.map(fn, seq))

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

    def generate_candidates(self, origins, destinations, fixed, when, back, arrive, limit, params, exhaustive):
        """Stage 1: prioritize manual places, then multi-criteria + spatial zone union."""
        if fixed:
            return list(fixed)
        if not self.stops:
            return []

        def reachable_out(origin):
            seed = when - timedelta(minutes=limit) if arrive else when
            data = self.query("one-to-all", one=origin, time=seed.isoformat(), **params)
            times = {row["place"]["stopId"]: row["duration"] for row in data.get("all", [])
                     if row["place"]["stopId"] in self.stops}
            if origin in self.stops:
                times[origin] = 0
            return times

        def reachable_back(dest):
            seed = back + timedelta(minutes=limit)
            data = self.query("one-to-all", one=dest, time=seed.isoformat(),
                              arriveBy="true", **params)
            times = {row["place"]["stopId"]: row["duration"] for row in data.get("all", [])
                     if row["place"]["stopId"] in self.stops}
            if dest in self.stops:
                times[dest] = 0
            return times

        uniq_origins = list(dict.fromkeys(origins))
        out_by_origin = dict(zip(uniq_origins, self._map(reachable_out, uniq_origins)))
        common_out = set.intersection(*(set(out_by_origin[o]) for o in uniq_origins))

        back_by_dest = {}
        common_both = common_out
        if back is not None:
            uniq_dests = list(dict.fromkeys(destinations))
            back_by_dest = dict(zip(uniq_dests, self._map(reachable_back, uniq_dests)))
            common_both = common_out & set.intersection(*(set(back_by_dest[d]) for d in uniq_dests))

        anchors = [self.position(s) for s in origins]
        mid_lat = sum(a["lat"] for a in anchors) / len(anchors) if anchors else 0.0
        mid_lon = sum(a["lon"] for a in anchors) / len(anchors) if anchors else 0.0
        scale = cos(radians(mid_lat))

        def distance(sid):
            p = self.stops[sid]
            return dist((p["lat"], (p.get("lon", 0.0)) * scale), (mid_lat, mid_lon * scale))

        def zone_bucket(sid):
            p = self.stops[sid]
            dy = p.get("lat", 0.0) - mid_lat
            dx = (p.get("lon", 0.0) - mid_lon) * scale
            r = dist((dy, dx), (0.0, 0.0))
            if r < 1e-4:
                return (0, 0)
            sector = int(((atan2(dy, dx) + pi) / (2 * pi)) * 8) % 8
            ring = 1 + int(r / 0.02)
            return (ring, sector)

        ordered_common = []
        if common_out:
            stats = {}
            for s in common_out:
                out_t = [out_by_origin[o][s] for o in origins]
                ret_t = ([back_by_dest[d].get(s, limit + 1) for d in destinations]
                         if back is not None else [0] * len(origins))
                tot_t = [a + b for a, b in zip(out_t, ret_t)]
                miss_ret = 0 if s in common_both else 1
                stats[s] = dict(
                    miss=miss_ret,
                    worst=max(tot_t),
                    total=sum(tot_t),
                    spread=max(tot_t) - min(tot_t),
                    ret_worst=max(ret_t),
                    ret_sum=sum(ret_t),
                    zone=zone_bucket(s),
                )

            by_max = sorted(common_out, key=lambda s: (
                stats[s]["miss"], stats[s]["worst"], stats[s]["total"], stats[s]["spread"], s))
            by_sum = sorted(common_out, key=lambda s: (
                stats[s]["miss"], stats[s]["total"], stats[s]["worst"], stats[s]["spread"], s))
            by_spread = sorted(common_out, key=lambda s: (
                stats[s]["miss"], stats[s]["spread"], stats[s]["worst"], stats[s]["total"], s))
            by_ret = sorted(common_out, key=lambda s: (
                stats[s]["miss"], stats[s]["ret_worst"], stats[s]["ret_sum"], stats[s]["worst"], s))

            zone_reps = []
            seen_zones = set()
            for s in by_max:
                z = stats[s]["zone"]
                if z not in seen_zones:
                    seen_zones.add(z)
                    zone_reps.append(s)

            ordered_common = interleave_rankings((by_max, zone_reps, by_sum, by_ret, by_spread))

        small_mode = exhaustive or len(self.stops) <= SMALL_POOL_LIMIT
        if small_mode:
            used = set(ordered_common)
            tail = sorted((s for s in self.stops if s not in used),
                          key=lambda s: (distance(s), s))
            return ordered_common + tail

        if len(ordered_common) >= BATCHES[0]:
            return ordered_common

        used = set(ordered_common)
        reserve = sorted((s for s in self.stops if s not in used),
                         key=lambda s: (distance(s), s))
        needed = max(0, BATCHES[0] - len(ordered_common))
        return ordered_common + reserve[:needed]

    def verify_batch(self, batch, origins, destinations, when, back, arrive, changes, limit, walk, params):
        """Stage 2 helper: verify exact itineraries for a batch of candidate places."""
        def trip(key):
            a, b, dt, reverse = key
            t = int(dt.timestamp())
            if a == b:
                return dict(cost=0, start=t, end=t, changes=0, legs=[])
            if self.streets:
                def pin(k):
                    p = self.position(k)
                    return f'{p["lat"]:.7f},{p["lon"]:.7f}'
                a, b = pin(a), pin(b)
                if a == b:
                    return dict(cost=0, start=t, end=t, changes=0, legs=[])
            direct = dict(maxDirectTime=walk * 60) if self.streets else {}
            data = self.query("plan", **direct, fromPlace=a, toPlace=b, time=dt.isoformat(),
                              arriveBy=str(reverse).lower(), numItineraries=3, **params)
            options = data["itineraries"] + (data.get("direct", []) if self.streets else [])
            if self.streets:
                options = [opt for opt in options if opt["legs"] and
                           opt["legs"][0]["mode"] == opt["legs"][-1]["mode"] == "WALK"]
            return best_trip(options, t, reverse, changes, limit, walk)

        def keys(place):
            outbound = [(o, place, when, arrive) for o in origins]
            inbound = [(place, d, back, False) for d in destinations] if back else []
            return outbound + inbound

        pairs = list(dict.fromkeys(k for p in batch for k in keys(p)))
        routes = dict(zip(pairs, self._map(trip, pairs)))

        n = len(origins)
        back_ts = int(back.timestamp()) if back else None
        verified = []
        for place in batch:
            legs = [routes[k] for k in keys(place)]
            if None in legs:
                continue
            outbound = legs[:n]
            if back_ts is not None and max(r["end"] for r in outbound) >= back_ts:
                continue
            returns = legs[n:]
            costs = [r["cost"] + (returns[i]["cost"] if back_ts is not None else 0)
                     for i, r in enumerate(outbound)]
            gather = max(r["end"] for r in outbound)
            wait_gap = gather - min(r["end"] for r in outbound)
            transfers = (sum(r["changes"] for r in outbound)
                         + sum(r["changes"] for r in returns))
            together = max(0, back_ts - gather) if back_ts is not None else None
            verified.append(dict(
                place=place,
                out=outbound,
                back=returns,
                costs=costs,
                maximum=max(costs),
                spread=max(costs) - min(costs),
                total=sum(costs),
                transfers=transfers,
                gather=gather,
                waitGap=wait_gap,
                together=together,
            ))
        return verified

    def _next_step_targets(self, total, offset, fixed, exhaustive, max_candidates):
        if max_candidates is not None:
            return [min(total, max_candidates)]
        if exhaustive or fixed or len(self.stops) <= SMALL_POOL_LIMIT:
            return [total]
        if offset > 0:
            ladder = (*BATCHES, 96, 192, total)
            nxt = next((b for b in ladder if b > offset), total)
            return [min(total, nxt)]
        return [min(total, b) for b in BATCHES if b <= total] or [total]

    def search(self, body):
        started = time.monotonic()
        people = body["people"]
        limit, changes = body["minutes"], body["changes"]
        metric, arrive = body["metric"], body["arrive"]
        fixed = list(dict.fromkeys(body.get("places", [])))
        delta = body.get("delta", DEFAULT_DELTA)
        max_candidates = body.get("maxCandidates")
        exhaustive = body.get("exhaustive", False)
        show_all = body.get("showAll", False)
        budget_sec = body.get("budgetSeconds", DEFAULT_BUDGET_SEC)
        continue_from = body.get("continueFrom")

        walk = body.get("walk", 15) if self.streets else None
        if self.streets and (type(walk) is not int or not 3 <= walk <= 30):
            raise ValueError()
        if not (isinstance(people, list) and (2 <= len(people) <= 6 or
                (self.streets and len(people) == 1 and fixed)) and
                type(limit) is int and 10 <= limit <= 120 and type(changes) is int and
                0 <= changes <= 4 and type(arrive) is bool and
                metric in METRICS and len(fixed) <= MAX_MANUAL_PLACES and
                type(delta) is int and 0 <= delta <= 60 and
                type(exhaustive) is bool and type(show_all) is bool and
                (max_candidates is None or (type(max_candidates) is int and 1 <= max_candidates <= 500)) and
                type(budget_sec) in (int, float) and 0 < budget_sec <= 60 and
                (continue_from is None or isinstance(continue_from, str))):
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

        sig = calc_signature(people, fixed, body["time"], arrive, body.get("backTime"), limit, changes, walk)
        if continue_from is not None and continue_from != sig:
            raise ValueError("Фильтры или состав участников изменились. Запустите расчёт заново.")

        params = dict(maxTravelTime=limit, maxTransfers=changes)
        if self.streets:
            params.update(maxPreTransitTime=walk * 60, maxPostTransitTime=walk * 60,
                          maxMatchingDistance=80, useRoutedTransfers="true")

        snap = None
        if continue_from is not None:
            with self._lock:
                snap = self._snapshots.get(sig)

        if snap is not None:
            pool = list(snap["pool"])
            offset = snap["checked"]
            verified = list(snap["verified"])
        else:
            pool = self.generate_candidates(origins, destinations, fixed, when, back,
                                            arrive, limit, params, exhaustive)
            offset = 0
            verified = []

        considered = len(pool)
        if considered == 0:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            return dict(
                results=[],
                dominated=[],
                considered=0,
                checked=0,
                rejected=0,
                feasible=0,
                automatic=not fixed,
                status="insufficient_data",
                statusText=status_label("insufficient_data", 0, 0),
                hasMore=False,
                signature=sig,
                metric=metric,
                delta=delta,
                minMaximum=None,
                elapsedMs=elapsed_ms,
            )

        targets = self._next_step_targets(considered, offset, bool(fixed), exhaustive, max_candidates)
        checked = offset
        for idx, target in enumerate(targets):
            if target <= checked:
                continue
            # Always execute at least the first requested batch before checking the time budget.
            if idx > 0 and (time.monotonic() - started) >= budget_sec:
                break
            batch = pool[checked:target]
            verified.extend(self.verify_batch(batch, origins, destinations, when, back,
                                              arrive, changes, limit, walk, params))
            checked = target
            # Stop expanding adaptive batches once we have enough non-dominated options.
            if len(targets) > 1 and len(verified) >= MIN_FEASIBLE:
                ranked_probe, _ = rank_candidates(verified, "balance", delta=delta, show_all=False)
                if len(ranked_probe) >= MIN_FEASIBLE:
                    break

        with self._lock:
            self._snapshots[sig] = dict(pool=pool, checked=checked, verified=list(verified))
            self._snapshots.move_to_end(sig)
            while len(self._snapshots) > MAX_SNAPSHOTS:
                self._snapshots.popitem(last=False)

        ranked, excluded = rank_candidates(verified, metric, delta=delta, show_all=show_all)
        rejected = checked - len(verified)
        status = "exhaustive" if checked >= considered else "partial"
        min_max = min((r["maximum"] for r in verified if not r.get("dominated")),
                      default=min((r["maximum"] for r in verified), default=None))
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return dict(
            results=ranked,
            dominated=excluded,
            considered=considered,
            checked=checked,
            rejected=rejected,
            feasible=len(verified),
            automatic=not fixed,
            status=status,
            statusText=status_label(status, checked, considered),
            hasMore=(status == "partial"),
            signature=sig,
            metric=metric,
            delta=delta,
            minMaximum=min_max,
            elapsedMs=elapsed_ms,
        )
