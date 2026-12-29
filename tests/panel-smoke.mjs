// Проверяем настоящую разметку и обработчики с локальным заменителем API карт.
import assert from 'node:assert/strict';
import { readFileSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { execFileSync } from 'node:child_process';

function fixture() {
  const group = items => ({ each: fn => items.forEach(fn) });
  class Shape {
    constructor(coords) {
      this.geometry = { getCoordinates: () => coords };
      this.events = { add() {} };
      this.properties = { set() {} };
      this.options = { set() {} };
    }
  }
  class MapStub extends Shape {
    geoObjects = { add() {}, remove() {} };
    setBounds() {}
    setCenter() {}
  }
  class Route {
    constructor({ params }) {
      window.modes.push(params.routingMode);
      this.model = { events: {
        add(type, fn) { if (type === 'requestsuccess') queueMicrotask(fn); },
        remove() {}
      } };
    }
    getActiveRoute() {
      return { properties: { get: () => ({ value: 600 }) }, getPaths: () => group([]) };
    }
    destroy() {}
  }
  window.modes = [];
  const append = document.head.appendChild.bind(document.head);
  document.head.appendChild = element => {
    if (element.tagName !== 'SCRIPT') return append(element);
    window.ymaps = {
      ready: fn => fn(), Map: MapStub, Placemark: Shape, Circle: Shape, Polyline: Shape, Rectangle: Shape,
      util: { bounds: { fromPoints: x => x } }, multiRouter: { MultiRoute: Route },
      search: async (_, { skip }) => ({
        properties: { get: () => 4 },
        geoObjects: group([1, 2].map(n => ({
          geometry: { getCoordinates: () => [n + skip, n + skip] },
          properties: { getAll: () => ({ name: 'POI ' + (n + skip) }) }
        })))
      })
    };
    element.onload();
    return element;
  };
}

async function exercise() {
  const el = id => document.getElementById(id);
  const check = (ok, label) => { if (!ok) throw Error(label); };
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  const finished = async () => {
    for (let i = 0; i < 100 && el('btnFind').disabled; i++) await wait(10);
    check(!el('btnFind').disabled, 'Поиск не завершился');
  };
  try {
    check(document.querySelectorAll('.card').length === 7, 'Карточки');
    el('btnHelp').click();
    check(el('modalHelp').classList.contains('show'), 'Справка');
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
    check(!el('modalHelp').classList.contains('show'), 'Escape');
    el('apiKey').value = 'fixture';
    el('btnLoadApi').click();
    await wait(350);
    for (const [coords, mode] of [['0,0', 'masstransit'], ['1,1', 'auto'], ['2,2', 'auto']]) {
      el('inputAddr').value = coords;
      el('inputTransport').value = mode;
      el('btnAddPoint').click();
    }
    document.querySelectorAll('.point-toggle')[2].click();
    check(el('pointsBadge').textContent === '2/3', 'Состав группы');
    el('btnShowGrid').click();
    check(el('btnShowGrid').classList.contains('active'), 'Сетка');
    document.querySelector('[value="ultra"]').click();
    el('chkReturnTrip').click();
    el('cardPOI').querySelector('.card-header').click();
    el('poiQuery').value = 'fixture';
    el('btnSearchPOI').click();
    await wait(10);
    el('btnLoadMorePOI').click();
    await wait(10);
    check(el('poiBadge').textContent === '4', 'Страницы мест');
    el('btnEvalPOI').click();
    await finished();
    check(window.modes.length === 16 && new Set(window.modes).size === 2, 'Пары маршрутов');
    check(document.querySelectorAll('.ultra-table tbody tr').length === 6, 'Сравнение');
    check(el('resultsBadge').textContent === '20 мин', 'Возврат');
    el('chkReturnTrip').click();
    el('gridSize').value = 3;
    el('btnFind').click();
    await finished();
    check(document.querySelectorAll('.top-result-item').length === 5, 'Топ');
    document.querySelector('.load-more-btn').click();
    check(document.querySelectorAll('.top-result-item').length === 10, 'Ещё пять');
    el('btnToggleHeatmap').click();
    check(el('btnToggleHeatmap').classList.contains('active'), 'Тепловая карта');
    document.body.dataset.smoke = 'ok';
  } catch (error) {
    document.body.dataset.smoke = error.message;
  }
}

const tmp = mkdtempSync(join(tmpdir(), 'bmwf-'));
try {
  const file = join(tmp, 'smoke.html');
  const html = readFileSync('FairMeetingPoint_Yandex.html', 'utf8')
    .replace('<head>', '<head><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'">')
    .replace('<script>', () => '<script>(' + fixture + ')()</script><script>')
    .replace('</body>', () => '<script>(' + exercise + ')()</script></body>');
  writeFileSync(file, html);
  for (const width of [390, 1280]) {
    const dom = execFileSync('google-chrome', ['--headless', '--disable-gpu', '--disable-background-networking',
      '--user-data-dir=' + join(tmp, 'profile-' + width), '--window-size=' + width + ',850',
      '--virtual-time-budget=5000', '--dump-dom', pathToFileURL(file).href],
    { timeout: 30000, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] });
    assert.equal(dom.match(/<body[^>]*data-smoke="([^"]+)"/)?.[1], 'ok');
    console.log('OK — панель, ширина окна ' + width);
  }
} finally {
  rmSync(tmp, { recursive: true, force: true });
}
