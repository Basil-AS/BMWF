"""Verification of 4.2-A: adaptive batching, Pareto balance, modes, A1/A2, and >=1,000 networks."""
import bisect
from datetime import date, datetime, timezone
import heapq
import random
import unittest
from zoneinfo import ZoneInfo

from planner import METRICS, Planner, RoutingError, dominates, instant, rank_candidates, score


def iso_utc(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_itinerary(start_ts, end_ts, changes=0, line="М1"):
    s, e = iso_utc(start_ts), iso_utc(end_ts)
    return dict(
        startTime=s,
        endTime=e,
        transfers=changes,
        legs=[dict(mode="SUBWAY", routeShortName=line, startTime=s, endTime=e,
                   cancelled=False, to=dict(name="B"), **{"from": dict(name="A")})],
    )


class SyntheticTransitRouter:
    """Deterministic timetable router over synthetic lines for independent brute-force checks."""

    def __init__(self, rng, num_stops, base_ts):
        self.base_ts = base_ts
        self.stops = {}
        for i in range(num_stops):
            sid = f"net_{i}"
            self.stops[sid] = dict(
                id=sid,
                name=f"Узел {i}",
                lat=55.60 + rng.uniform(-0.18, 0.18),
                lon=37.45 + rng.uniform(-0.25, 0.25),
            )
        stop_ids = list(self.stops)
        self.departures = {s: [] for s in stop_ids}
        self._rev = {s: [] for s in stop_ids}
        num_lines = max(3, num_stops // 3)
        for lid in range(num_lines):
            if lid == 0 and rng.random() < 0.75:
                route = rng.sample(stop_ids, min(num_stops, max(5, num_stops * 3 // 4)))
            else:
                length = rng.randint(3, min(8, num_stops))
                route = rng.sample(stop_ids, length)
            headway = rng.choice((12, 15, 20, 30)) * 60
            step_min = rng.randint(3, 8) * 60
            cutoff = base_ts + rng.choice((4 * 3600, 6 * 3600, 7 * 3600))
            first_dep = base_ts - 1800 + rng.randint(0, headway)
            for direction in (route, route[::-1]):
                t0 = first_dep
                while t0 <= cutoff:
                    cur = t0
                    for idx in range(len(direction) - 1):
                        u, v = direction[idx], direction[idx + 1]
                        nxt_t = cur + step_min
                        self.departures[u].append((cur, nxt_t, v, f"L{lid}"))
                        self._rev[v].append((-nxt_t, cur, u, f"L{lid}"))
                        cur = nxt_t
                    t0 += headway
        self._dep_keys = {}
        self._rev_keys = {}
        for s in stop_ids:
            self.departures[s].sort()
            self._dep_keys[s] = [e[0] for e in self.departures[s]]
            self._rev[s].sort()
            self._rev_keys[s] = [e[0] for e in self._rev[s]]
        self._fwd_cache = {}
        self._bwd_cache = {}
        self.plan_calls = 0

    def earliest_arrival(self, src, dst, ready_ts, max_changes, limit_sec):
        """Exact Pareto-label Dijkstra for earliest arrival from ready_ts with <= max_changes."""
        if src == dst:
            return (0, ready_ts, ready_ts, 0)
        ckey = (src, dst, ready_ts, max_changes, limit_sec)
        if ckey in self._fwd_cache:
            return self._fwd_cache[ckey]
        deadline = ready_ts + limit_sec
        pq = [(ready_ts, -1, src, None, None)]
        best = {}
        best_at_dst = None
        while pq:
            arr, ch, u, first_dep, line = heapq.heappop(pq)
            if arr > deadline:
                break
            if best_at_dst is not None and (arr - ready_ts, ch) >= best_at_dst[:2]:
                if arr - ready_ts > best_at_dst[0]:
                    break
            if u == dst and first_dep is not None:
                cand = (arr - ready_ts, ch, first_dep, arr)
                if best_at_dst is None or cand[:2] < best_at_dst[:2]:
                    best_at_dst = cand
                continue
            state_key = (u, ch, line)
            if best.get(state_key, deadline + 1) <= arr:
                continue
            best[state_key] = arr
            edges = self.departures[u]
            pos = bisect.bisect_left(self._dep_keys[u], arr)
            for idx in range(pos, len(edges)):
                dep, nxt_arr, v, lid = edges[idx]
                if dep > deadline:
                    break
                if nxt_arr > deadline:
                    continue
                nxt_ch = 0 if line is None else (ch if lid == line else ch + 1)
                if nxt_ch > max_changes:
                    continue
                fdep = dep if first_dep is None else first_dep
                nkey = (v, nxt_ch, lid)
                if nxt_arr < best.get(nkey, deadline + 1):
                    heapq.heappush(pq, (nxt_arr, nxt_ch, v, fdep, lid))
        res = None if best_at_dst is None else (best_at_dst[0], best_at_dst[2], best_at_dst[3], best_at_dst[1])
        self._fwd_cache[ckey] = res
        return res

    def latest_departure(self, src, dst, deadline_ts, max_changes, limit_sec):
        """Exact reverse search for latest departure arriving <= deadline_ts with <= max_changes."""
        if src == dst:
            return (0, deadline_ts, deadline_ts, 0)
        ckey = (src, dst, deadline_ts, max_changes, limit_sec)
        if ckey in self._bwd_cache:
            return self._bwd_cache[ckey]
        earliest_allowed = deadline_ts - limit_sec
        pq = [(-deadline_ts, -1, dst, None, None)]
        best = {}
        best_at_src = None
        while pq:
            neg_time, ch, u, last_arr, line = heapq.heappop(pq)
            cur_latest = -neg_time
            if cur_latest < earliest_allowed:
                break
            if best_at_src is not None and deadline_ts - cur_latest > best_at_src[0]:
                break
            if u == src and last_arr is not None:
                cand = (deadline_ts - cur_latest, ch, cur_latest, last_arr)
                if best_at_src is None or cand[:2] < best_at_src[:2]:
                    best_at_src = cand
                continue
            skey = (u, ch, line)
            if best.get(skey, earliest_allowed - 1) >= cur_latest:
                continue
            best[skey] = cur_latest
            edges = self._rev[u]
            pos = bisect.bisect_left(self._rev_keys[u], -cur_latest)
            for idx in range(pos, len(edges)):
                neg_edge_arr, edge_dep, prev_u, lid = edges[idx]
                edge_arr = -neg_edge_arr
                if edge_arr < earliest_allowed:
                    break
                if edge_dep < earliest_allowed:
                    continue
                nxt_ch = 0 if line is None else (ch if lid == line else ch + 1)
                if nxt_ch > max_changes:
                    continue
                larr = edge_arr if last_arr is None else last_arr
                nkey = (prev_u, nxt_ch, lid)
                if edge_dep > best.get(nkey, earliest_allowed - 1):
                    heapq.heappush(pq, (-edge_dep, nxt_ch, prev_u, larr, lid))
        res = None if best_at_src is None else (best_at_src[0], best_at_src[2], best_at_src[3], best_at_src[1])
        self._bwd_cache[ckey] = res
        return res

    def query(self, method, version="v6", **params):
        t = instant(params["time"])
        limit_sec = int(params["maxTravelTime"]) * 60
        max_ch = int(params["maxTransfers"])
        arrive_by = str(params.get("arriveBy", "false")).lower() == "true"
        if method == "one-to-all":
            one = params["one"]
            rows = []
            for sid in self.stops:
                res = (self.latest_departure(sid, one, t, max_ch, limit_sec)
                       if arrive_by else self.earliest_arrival(one, sid, t, max_ch, limit_sec))
                if res is not None:
                    rows.append(dict(place=dict(stopId=sid), duration=(res[0] + 59) // 60))
            return dict(all=rows)
        if method == "plan":
            self.plan_calls += 1
            a, b = params["fromPlace"], params["toPlace"]
            res = (self.latest_departure(a, b, t, max_ch, limit_sec)
                   if arrive_by else self.earliest_arrival(a, b, t, max_ch, limit_sec))
            if res is None:
                return dict(itineraries=[])
            _, dep_ts, arr_ts, ch = res
            return dict(itineraries=[make_itinerary(dep_ts, arr_ts, ch)])
        raise AssertionError(f"Unexpected method {method}")


def brute_force_reference(router, body):
    """Independent reference solver over ALL stops with no shared Planner ranking code."""
    from statistics import pstdev

    people = body["people"]
    when_ts = int(datetime.fromisoformat(body["time"]).replace(tzinfo=ZoneInfo("UTC")).timestamp())
    back_ts = (int(datetime.fromisoformat(body["backTime"]).replace(tzinfo=ZoneInfo("UTC")).timestamp())
               if body.get("backTime") else None)
    arrive = body["arrive"]
    changes = body["changes"]
    limit_sec = body["minutes"] * 60
    metric = body["metric"]
    delta_sec = body.get("delta", 5) * 60

    feasible = []
    for place in sorted(router.stops):
        out_trips = []
        ok = True
        for p in people:
            o = p["origin"]
            res = (router.latest_departure(o, place, when_ts, changes, limit_sec)
                   if arrive else router.earliest_arrival(o, place, when_ts, changes, limit_sec))
            if res is None:
                ok = False
                break
            out_trips.append(res)
        if not ok:
            continue
        if back_ts is not None and max(r[2] for r in out_trips) >= back_ts:
            continue
        back_trips = []
        if back_ts is not None:
            for p in people:
                d = p.get("back") or p["origin"]
                res = router.earliest_arrival(place, d, back_ts, changes, limit_sec)
                if res is None:
                    ok = False
                    break
                back_trips.append(res)
            if not ok:
                continue
        costs = [out_trips[i][0] + (back_trips[i][0] if back_ts is not None else 0)
                 for i in range(len(people))]
        transfers = sum(r[3] for r in out_trips) + sum(r[3] for r in back_trips)
        gather = max(r[2] for r in out_trips)
        wait_gap = gather - min(r[2] for r in out_trips)
        together = max(0, back_ts - gather) if back_ts is not None else None
        feasible.append(dict(
            place=place,
            costs=costs,
            maximum=max(costs),
            spread=max(costs) - min(costs),
            total=sum(costs),
            transfers=transfers,
            gather=gather,
            wait_gap=wait_gap,
            together=together,
        ))
    if not feasible:
        return set(), set()

    def is_dom(b, pool):
        return any(
            all(x <= y for x, y in zip(a["costs"], b["costs"])) and
            any(x < y for x, y in zip(a["costs"], b["costs"]))
            for a in pool
        )

    if metric == "balance":
        active = [r for r in feasible if not is_dom(r, feasible)]
        m_min = min(r["maximum"] for r in active)
        def key_fn(r):
            if r["maximum"] <= m_min + delta_sec:
                return (0, r["spread"], r["total"], r["transfers"])
            return (1, r["maximum"], r["spread"], r["total"], r["transfers"])
    elif metric == "minimax":
        active = feasible
        key_fn = lambda r: (r["maximum"], r["spread"], r["total"], r["transfers"])
    elif metric == "sum":
        active = feasible
        key_fn = lambda r: (r["total"], r["maximum"], r["spread"], r["transfers"])
    elif metric == "range":
        active = feasible
        key_fn = lambda r: (r["spread"], r["maximum"], r["total"], r["transfers"])
    elif metric == "together":
        active = feasible
        if back_ts is not None:
            key_fn = lambda r: (-r["together"], r["maximum"], r["total"], r["spread"], r["transfers"])
        else:
            key_fn = lambda r: (r["gather"], r["wait_gap"], r["total"], r["maximum"], r["transfers"])
    elif metric == "legacy_balance":
        active = feasible
        def key_fn(r):
            sc = r["maximum"] + 2 * pstdev(r["costs"]) + r["spread"] / 2
            return (round(sc, 9), r["maximum"], r["total"])
    else:
        raise AssertionError(metric)

    best_key = min(key_fn(r) for r in active)
    winners = {r["place"] for r in active if key_fn(r) == best_key}
    return {r["place"] for r in active}, winners


class Selection42ATests(unittest.TestCase):
    def setUp(self):
        self.zone = ZoneInfo("UTC")
        self.base_ts = instant("2026-01-05T10:00:00Z")

    def test_a1_no_false_rejection_on_13th_stop_and_partial_at_limit_12(self):
        """Проверка A1 из PLAN.md: 2 старта, 13 общих остановок (1..13 мин туда),
        из первых 12 обратно рейсов нет, из 13-й возврат 24 мин -> итог [37, 37] мин."""
        stops = {
            "start_a": dict(id="start_a", name="Старт А", lat=55.70, lon=37.50),
            "start_b": dict(id="start_b", name="Старт Б", lat=55.80, lon=37.70),
        }
        common_ids = []
        for idx in range(1, 14):
            sid = f"meet_{idx:02d}"
            common_ids.append(sid)
            stops[sid] = dict(id=sid, name=f"Встреча {idx}", lat=55.75 + idx * 0.001, lon=37.60)

        back_ts = instant("2026-01-05T22:00:00Z")

        def mock_query(method, version="v6", **params):
            if method == "one-to-all":
                # Outbound heuristic reports 1..13 minutes for all 13 stops.
                # Even if return one-to-all does NOT filter out 1..12 ahead of time,
                # adaptive batching 12 -> 24 MUST still find the 13th stop!
                return dict(all=[
                    dict(place=dict(stopId=f"meet_{i:02d}"), duration=i)
                    for i in range(1, 14)
                ])
            a, b = params["fromPlace"], params["toPlace"]
            t = instant(params["time"])
            if a in ("start_a", "start_b") and b.startswith("meet_"):
                mins = int(b.split("_")[1])
                return dict(itineraries=[make_itinerary(t, t + mins * 60)])
            if a.startswith("meet_") and b in ("start_a", "start_b"):
                idx = int(a.split("_")[1])
                if idx <= 12:
                    return dict(itineraries=[])
                return dict(itineraries=[make_itinerary(back_ts, back_ts + 24 * 60)])
            return dict(itineraries=[])

        planner = Planner("", stops, self.zone, date(2026, 1, 1), 15)
        planner.query = mock_query
        base_req = dict(
            people=[dict(origin="start_a"), dict(origin="start_b")],
            time="2026-01-05T18:00",
            backTime="2026-01-05T22:00",
            arrive=False,
            metric="balance",
            minutes=60,
            changes=2,
        )

        # 1. Автоматический поиск при достаточном бюджете обязан найти 13-ю (37 мин каждому),
        # даже когда отключён авто-режим малого набора (проверка именно батчей 12 -> 24).
        auto_res = planner.search(base_req)
        self.assertEqual(len(auto_res["results"]), 1)
        self.assertEqual(auto_res["results"][0]["place"], "meet_13")
        self.assertEqual(auto_res["results"][0]["costs"], [37 * 60, 37 * 60])
        self.assertEqual(auto_res["status"], "exhaustive")
        self.assertEqual(auto_res["statusText"], "Все варианты проверены")

        # 2. Ручной поиск из 13 мест обязан найти 13-ю с итогом 37 минут.
        manual_res = planner.search(base_req | dict(places=common_ids))
        self.assertEqual(len(manual_res["results"]), 1)
        self.assertEqual(manual_res["results"][0]["place"], "meet_13")
        self.assertEqual(manual_res["results"][0]["costs"], [37 * 60, 37 * 60])
        self.assertEqual(manual_res["checked"], 13)
        self.assertEqual(manual_res["rejected"], 12)
        self.assertEqual(manual_res["status"], "exhaustive")

        # 3. При лимите 12 ожидается статус частичного поиска + возможность продолжить!
        for partial_req in (
            base_req | dict(maxCandidates=12),
            base_req | dict(places=common_ids, maxCandidates=12),
        ):
            part = planner.search(partial_req)
            self.assertEqual(part["results"], [])
            self.assertEqual(part["checked"], 12)
            self.assertGreaterEqual(part["considered"], 13)
            self.assertEqual(part["rejected"], 12)
            self.assertEqual(part["status"], "partial")
            self.assertIn("Проверено 12 из", part["statusText"])
            self.assertTrue(part["hasMore"])

        # 4. Продолжение частичного поиска без повторной проверки первых 12 мест.
        calls_before = []
        orig_query = planner.query

        def counting_query(method, version="v6", **params):
            if method == "plan":
                calls_before.append((params["fromPlace"], params["toPlace"]))
            return orig_query(method, version=version, **params)

        planner.query = counting_query
        first_part = planner.search(base_req | dict(places=common_ids, maxCandidates=12))
        first_call_count = len(calls_before)
        self.assertEqual(first_part["status"], "partial")

        resumed = planner.search(base_req | dict(places=common_ids, continueFrom=first_part["signature"]))
        new_calls = len(calls_before) - first_call_count
        # Только 13-е место (2 туда + 2 обратно = 4 пары), первые 12 не пересчитываются!
        self.assertEqual(new_calls, 4)
        self.assertEqual(resumed["status"], "exhaustive")
        self.assertEqual(resumed["checked"], 13)
        self.assertEqual(resumed["results"][0]["place"], "meet_13")

        # Изменение фильтра или числа участников инвалидирует версию расчёта.
        with self.assertRaises(ValueError):
            planner.search(base_req | dict(places=common_ids, minutes=45, continueFrom=first_part["signature"]))
        with self.assertRaises(ValueError):
            planner.search(base_req | dict(
                people=[dict(origin="start_a"), dict(origin="start_b"), dict(origin="start_a")],
                places=common_ids,
                continueFrom=first_part["signature"],
            ))

    def test_a2_pareto_balance_legacy_comparison_and_equality_cost(self):
        """Проверка A2 из PLAN.md: векторы [20, 30] и [34, 34] минут.
        Старая формула Balance даёт 45 и 34. Новый баланс выбирает [20, 30].
        В режиме равенства рядом со вторым видны дополнительные 14 и 4 минуты."""
        c1 = [20 * 60, 30 * 60]
        c2 = [34 * 60, 34 * 60]
        self.assertEqual(score(c1, "legacy_balance"), 45 * 60)
        self.assertEqual(score(c2, "legacy_balance"), 34 * 60)

        raw = [
            dict(place="fast_asym", out=[], back=[], costs=c1, maximum=max(c1),
                 spread=max(c1) - min(c1), total=sum(c1), transfers=0, gather=0, together=None),
            dict(place="slow_equal", out=[], back=[], costs=c2, maximum=max(c2),
                 spread=max(c2) - min(c2), total=sum(c2), transfers=0, gather=0, together=None),
        ]
        self.assertTrue(dominates(raw[0], raw[1]))
        self.assertFalse(dominates(raw[1], raw[0]))

        # Прежний баланс (4.1) выбирает [34, 34].
        legacy_ranked, _ = rank_candidates(raw, "legacy_balance", delta=5)
        self.assertEqual(legacy_ranked[0]["place"], "slow_equal")

        # Новый баланс отбрасывает [34, 34] и выбирает [20, 30], сохраняя доступ к отброшенному.
        bal_ranked, bal_dom = rank_candidates(raw, "balance", delta=5, show_all=False)
        self.assertEqual([r["place"] for r in bal_ranked], ["fast_asym"])
        self.assertEqual([r["place"] for r in bal_dom], ["slow_equal"])
        self.assertTrue(bal_dom[0]["dominated"])
        self.assertEqual(bal_dom[0]["dominatedBy"], "fast_asym")
        self.assertEqual(bal_dom[0]["equalityExtra"], [14 * 60, 4 * 60])

        bal_all, _ = rank_candidates(raw, "balance", delta=5, show_all=True)
        self.assertEqual([r["place"] for r in bal_all], ["fast_asym", "slow_equal"])

        # В режиме чистого равенства («Поровну») у [34, 34] видны дополнительные 14 и 4 минуты.
        eq_ranked, _ = rank_candidates(raw, "range", delta=5)
        self.assertEqual(eq_ranked[0]["place"], "slow_equal")
        self.assertEqual(eq_ranked[0]["equalityExtra"], [14 * 60, 4 * 60])

    def test_delta_parameter_and_all_six_modes(self):
        """Проверка всех шести режимов и параметра Δ (M + Δ)."""
        for m in ("balance", "minimax", "sum", "range", "together", "legacy_balance"):
            self.assertIn(m, METRICS)

        items = [
            # M = 30 мин, разброс 22 мин, сумма 38 мин
            dict(place="p_minimax", out=[], back=[], costs=[8 * 60, 30 * 60], maximum=30 * 60,
                 spread=22 * 60, total=38 * 60, transfers=2, gather=1800, together=5400),
            # Недоминируемый вариант (28 < 30 у Б): максимум 34 мин (<= M + 5), разброс 6 мин
            dict(place="p_balanced", out=[], back=[], costs=[34 * 60, 28 * 60], maximum=34 * 60,
                 spread=6 * 60, total=62 * 60, transfers=1, gather=2040, together=5160),
            # Недоминируемый вариант (7 < 8 у А), но максимум 37 мин (> M + 5)
            dict(place="p_equal_far", out=[], back=[], costs=[7 * 60, 37 * 60], maximum=37 * 60,
                 spread=30 * 60, total=44 * 60, transfers=0, gather=2220, together=7200),
        ]
        # Δ = 0 совпадает с MiniMax по максимуму -> p_minimax
        self.assertEqual(rank_candidates(items, "balance", delta=0)[0][0]["place"], "p_minimax")
        # Δ = 5 включает p_balanced (34 <= 30 + 5) с меньшим разбросом (6 < 22) -> p_balanced
        self.assertEqual(rank_candidates(items, "balance", delta=5)[0][0]["place"], "p_balanced")
        # «Быстрее для всех» по сумме -> p_minimax (38 мин)
        self.assertEqual(rank_candidates(items, "sum")[0][0]["place"], "p_minimax")
        # «Больше времени вместе» -> p_equal_far (together=7200)
        self.assertEqual(rank_candidates(items, "together")[0][0]["place"], "p_equal_far")

    def test_distinct_statuses_large_partial_insufficient_and_unavailable(self):
        """Различать 'Все варианты проверены', 'Проверено 48 из 130',
        'Недостаточно данных' и 'Сервис недоступен'."""
        # 1. Недостаточно данных (пустой каталог в уличном режиме без ручных точек).
        empty_planner = Planner("", {}, self.zone, date(2026, 1, 1), 10, streets=True)
        insuff = empty_planner.search(dict(
            people=[dict(origin="55.75,37.61"), dict(origin="55.76,37.62")],
            places=[],
            time="2026-01-03T10:00",
            arrive=False,
            metric="balance",
            minutes=60,
            changes=2,
        ))
        self.assertEqual(insuff["status"], "insufficient_data")
        self.assertEqual(insuff["statusText"], "Недостаточно данных")
        self.assertEqual(insuff["checked"], 0)
        self.assertEqual(insuff["considered"], 0)

        # 2. Проверено 48 из 130 (при нехватке допустимых вариантов до исчерпания 3 батчей 12->24->48).
        big_stops = {
            f"net_{i}": dict(id=f"net_{i}", name=f"Остановка {i}",
                             lat=55.5 + (i % 13) * 0.03, lon=37.3 + (i // 13) * 0.04)
            for i in range(130)
        }
        big_planner = Planner("", big_stops, self.zone, date(2026, 1, 1), 10)

        def big_query(method, version="v6", **params):
            if method == "one-to-all":
                return dict(all=[dict(place=dict(stopId=f"net_{i}"), duration=10 + (i % 40))
                                 for i in range(130)])
            # Только один допустимый вариант (< 3), поэтому батчи расширяются 12 -> 24 -> 48 и останавливаются.
            if params["toPlace"] == "net_0" or params["fromPlace"] == "net_0":
                t = instant(params["time"])
                return dict(itineraries=[make_itinerary(t, t + 900)])
            return dict(itineraries=[])

        big_planner.query = big_query
        part48 = big_planner.search(dict(
            people=[dict(origin="net_1"), dict(origin="net_2")],
            time="2026-01-03T10:00",
            arrive=False,
            metric="balance",
            minutes=60,
            changes=2,
        ))
        self.assertEqual(part48["considered"], 130)
        self.assertEqual(part48["checked"], 48)
        self.assertEqual(part48["status"], "partial")
        self.assertEqual(part48["statusText"], "Проверено 48 из 130")

        # 3. Сервис недоступен (RoutingError несёт канонический статус).
        failing = Planner("http://127.0.0.1:1", big_stops, self.zone, date(2026, 1, 1), 10)
        with self.assertRaises(RoutingError) as ctx:
            failing.search(dict(
                people=[dict(origin="net_1"), dict(origin="net_2")],
                places=["net_3"],
                time="2026-01-03T10:00",
                arrive=False,
                metric="balance",
                minutes=60,
                changes=2,
            ))
        self.assertEqual(getattr(ctx.exception, "status", None), "service_unavailable")

    def test_1000_random_small_networks_match_independent_brute_force(self):
        """Минимум 1 000 воспроизводимых случайных сетей: совпадение с независимым
        полным перебором по допустимости и оптимуму (валидны все равные победители)."""
        master = random.Random(20261230)
        metrics = list(METRICS)
        total_runs = 1200
        feasible_runs = 0
        for case_id in range(total_runs):
            rng = random.Random(master.randint(0, 10**9))
            num_stops = rng.randint(5, 14)
            router = SyntheticTransitRouter(rng, num_stops, self.base_ts)
            num_people = rng.randint(2, 6)
            stop_ids = list(router.stops)
            people = [
                dict(
                    origin=rng.choice(stop_ids),
                    back=rng.choice(stop_ids) if rng.random() < 0.35 else None,
                )
                for _ in range(num_people)
            ]
            use_back = rng.random() < 0.5
            arrive = rng.random() < 0.4
            metric = metrics[case_id % len(metrics)]
            delta = rng.choice((0, 3, 5, 10, 15))
            body = dict(
                people=people,
                time="2026-01-05T10:00" if not arrive else "2026-01-05T11:00",
                backTime="2026-01-05T15:00" if use_back else None,
                arrive=arrive,
                metric=metric,
                delta=delta,
                minutes=rng.choice((30, 45, 60, 90)),
                changes=rng.randint(0, 3),
            )
            planner = Planner("", router.stops, self.zone, date(2026, 1, 1), 15)
            planner.query = router.query
            actual = planner.search(body)
            self.assertEqual(actual["status"], "exhaustive", f"case {case_id}")

            expected_active, expected_winners = brute_force_reference(router, body)
            actual_active = {r["place"] for r in actual["results"]}
            self.assertEqual(actual_active, expected_active, f"feasible mismatch on case {case_id}")
            if expected_winners:
                feasible_runs += 1
                self.assertIn(actual["results"][0]["place"], expected_winners,
                              f"optimum mismatch on case {case_id} ({metric})")
        self.assertGreaterEqual(feasible_runs, 800)
        self.assertLess(feasible_runs, total_runs)

    def test_preselection_batches_12_24_48_quality_across_group_sizes(self):
        """Сравнение 12, 24 и 48 кандидатов с полным набором на 30 группах каждого
        размера 2, 3 и 6 (PLAN.md стр. 140: top-5 >= 95%, p95 потери MiniMax <= 5 мин)."""
        for group_size in (2, 3, 6):
            top5_hits_48 = 0
            losses_48 = []
            evaluated = 0
            seed_idx = 0
            while evaluated < 30:
                seed_idx += 1
                sub_rng = random.Random(group_size * 10000 + seed_idx)
                router = SyntheticTransitRouter(sub_rng, 56, self.base_ts)
                stop_ids = list(router.stops)
                people = [dict(origin=sub_rng.choice(stop_ids)) for _ in range(group_size)]
                body = dict(
                    people=people,
                    time="2026-01-05T10:00",
                    arrive=False,
                    metric="minimax",
                    minutes=90,
                    changes=3,
                )
                planner = Planner("", router.stops, self.zone, date(2026, 1, 1), 15)
                planner.query = router.query
                full = planner.search(body | dict(exhaustive=True))
                if not full["results"]:
                    continue
                evaluated += 1
                opt_max = full["results"][0]["maximum"]
                opt_places = {r["place"] for r in full["results"] if r["maximum"] == opt_max}

                b12 = planner.search(body | dict(maxCandidates=12))
                b24 = planner.search(body | dict(maxCandidates=24))
                b48 = planner.search(body | dict(maxCandidates=48))
                self.assertLessEqual(b12["checked"], 12)
                self.assertLessEqual(b24["checked"], 24)
                self.assertLessEqual(b48["checked"], 48)
                # Монотонное невозрастание лучшего максимума при расширении 12 -> 24 -> 48 -> full.
                if b12["results"] and b24["results"]:
                    self.assertGreaterEqual(b12["results"][0]["maximum"], b24["results"][0]["maximum"])
                if b24["results"] and b48["results"]:
                    self.assertGreaterEqual(b24["results"][0]["maximum"], b48["results"][0]["maximum"])

                top5_places = {r["place"] for r in b48["results"][:5]}
                top5_best = b48["results"][0]["maximum"] if b48["results"] else opt_max + 3600
                if (top5_places & opt_places) or top5_best == opt_max:
                    top5_hits_48 += 1
                losses_48.append(top5_best - opt_max)

            losses_48.sort()
            p95_loss = losses_48[int(0.95 * (len(losses_48) - 1))]
            self.assertGreaterEqual(top5_hits_48 / 30, 0.95, f"group_size={group_size}")
            self.assertLessEqual(p95_loss, 5 * 60, f"group_size={group_size} p95={p95_loss}s")


if __name__ == "__main__":
    unittest.main()
