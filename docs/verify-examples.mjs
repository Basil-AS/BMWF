// Проверяет примеры из документации на коде доверенной локальной копии BMWF.
// Вместо запуска интерфейса открываем доступ к функциям внутри замыкания.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

const read = file => readFileSync(new URL('../' + file, import.meta.url), 'utf8');
const script = read('FairMeetingPoint_Yandex.html').match(/<script>([\s\S]*?)<\/script>/)?.[1];
assert.ok(script?.includes('App.init();'), 'Проверьте точку входа приложения');
const scope = { window: {}, document: { getElementById: () => null } };
runInNewContext(script.replace('App.init();',
  'Object.assign(window, { Algorithm, API, Math2, State, Cache, Utils });'), scope);
const { Algorithm, API, Math2, State, Cache, Utils } = scope.window;
const points = [{ coords: [0, 0] }, { coords: [1, 1] }];
State.points = points;
assert.equal(Math2.estimateRequests(points, 6, State.settings), 266);
const grid = Math2.generateGrid(points, 6, 20, 20);
assert.equal(grid.length, 37);
const base = [...grid, Math2.weightedCentroid(points), Math2.geometricMedian(points), [0.5, 0.5]];
assert.equal(Math2.dedupeCandidates(base, new Set()).length, 37);
assert.equal(Math2.bbox(points, 0, 0).minLat, -0.01);
assert.equal(Math2.bbox(points, 20, 20).maxLon, 1.2);

const outbound = (durationSec, segments = [], estimated = false) =>
  ({ ok: true, durationSec, segments, estimated });
async function evaluate(...legs) {
  const calls = [];
  State.returnTrip = legs.length === 4;
  API.calcRoute = async (from, to, mode) => {
    calls.push({ from, to, mode });
    return legs.shift();
  };
  const result = await Algorithm.evaluateCandidate([0.5, 0.5], points.map(p => p.coords),
    ['masstransit', 'auto'], 25000, State.runId, new Date(0), { count: 0, total: legs.length }, '');
  assert.equal(legs.length, 0);
  return { result, calls };
}
const { result: a } = await evaluate(outbound(2880), outbound(2820));
const { result: b } = await evaluate(outbound(1500), outbound(1380));
assert.ok(a.scores.range < b.scores.range);
assert.ok(a.scores.minimax > b.scores.minimax);
assert.equal(a.scores.composite, 2970);
assert.equal(b.scores.composite, 1680);
assert.equal(b.scores.maxdev, 60);
assert.equal(b.scores.variance, 3600);

const walk = duration => ({ type: 'walk', duration });
const metro = { type: 'metro', duration: 600 };
const { result: c } = await evaluate(
  outbound(1500, [walk(60), metro, walk(120)]), outbound(1380, [walk(300)]));
assert.equal(c.totalWalk, 120);
assert.equal(c.scores.nearmetro - c.scores.composite, 300);

points[0].returnCoords = [2, 2];
const { result: d, calls } = await evaluate(outbound(1200), outbound(1800),
  outbound(2400, [], true), outbound(600));
assert.deepEqual(calls[2].to, points[0].returnCoords);
assert.deepEqual(calls[3].to, points[1].coords);
assert.deepEqual([...d.durations], [3600, 2400]);
assert.equal(d.scores.minimax, 3900);
assert.equal(d.routes[0].estimated, false);
assert.equal(d.estimatedCount, 1);

const peak = new Date(2024, 0, 8, 8);
assert.equal(Utils.getCacheTtlMs(peak), 300000);
State.routeCache.set('estimate', { t: 0, estimated: true });
assert.ok(Cache.get('estimate', 120000, 300000));
assert.equal(Cache.get('estimate', 120001, 300000), null);

const locations = JSON.parse(read('sub/yandex-locations.json'));
assert.equal(new Set(locations.map(x => x.location_code)).size, 735);
assert.equal(new Set(locations.map(x => x.location_name)).size, 727);
const categories = [1, 2].flatMap(i => JSON.parse(read('sub/yandex_categories_part' + i + '.json')));
const groups = categories.flatMap(c => c.subcategories);
const rubrics = groups.flatMap(s => s.rubrics ?? []);
const direct = groups.filter(s => !s.rubrics);
assert.deepEqual([categories.length, groups.length, rubrics.length, direct.length], [15, 205, 491, 141]);
assert.equal(new Set([...rubrics, ...direct].map(x => x.id)).size, 632);
console.log('OK — сетка, метрики, пеший участок, возврат, кэш и справочники');
