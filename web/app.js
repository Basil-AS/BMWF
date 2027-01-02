'use strict';
const $ = id => document.getElementById(id);
const el = (tag, text, cls) => {
  const x = document.createElement(tag);
  if (text !== undefined) x.textContent = text;
  if (cls) x.className = cls;
  return x;
};
const types = {0:'Трамвай', 1:'Метро', 2:'Поезд', 3:'Автобус', 4:'Паром', 5:'Канатный трамвай',
  6:'Канатная дорога', 7:'Фуникулёр', 11:'Троллейбус', 12:'Монорельс'};
const modes = {BUS:'Автобус', TRAM:'Трамвай', SUBWAY:'Метро', RAIL:'Поезд', FERRY:'Паром',
  REGIONAL_RAIL:'Электричка', WALK:'Пешком', TRANSFER:'Переход', TROLLEYBUS:'Троллейбус'};
function ride(leg) {
  const name = leg.line;
  if (network.source==='bustime') {
    if (leg.mode==='SUBWAY' && name==='14') return 'МЦК';
    if (leg.mode==='REGIONAL_RAIL' || leg.mode==='RAIL') {
      const pairs = [['Одинцово','Лобня'],['Подольск','Нахабино'],
        ['Ипподром','Крюково'],['Апрелевка','Железнодорожная']];
      const i = pairs.findIndex(pair=>pair.every(s=>name.includes(s)));
      if (i>=0) return 'МЦД-'+(i+1)+' · '+name;
      if (/^[ДD][1-4]$/.test(name)) return 'МЦД-'+name[1];
    }
  }
  return ((modes[leg.mode] || leg.mode)+' '+name).trim();
}
const minutes = sec => Math.ceil(sec / 60) + ' мин';
const signedMinutes = sec => {
  const m = Math.round(sec / 60);
  return (m >= 0 ? '+' : '−') + Math.abs(m) + ' мин';
};
const letter = i => 'АБВГДЕ'[i];
const mark = i => el('span', letter(i), 'mark c' + i);
const stops = new Map(), labels = new Map();
let network, dtParts, counter = 0, calcVersion = 0, activeAbort = null, showingAll = false;
const personName = p => p.name || letter(p.index);
const pinned = new Set();
let atlas, showNearby = false, onlyPinned = false;

function euroDate(iso) {
  const m = String(iso || '').match(/^(\d{4})-(\d{2})-(\d{2})/);
  return m ? m[3] + '.' + m[2] + '.' + m[1] : String(iso || '');
}
function isoToEuroDateTime(iso) {
  const m = String(iso || '').match(/^(\d{4})-(\d{2})-(\d{2})[T\s](\d{2}):(\d{2})/);
  return m ? m[3] + '.' + m[2] + '.' + m[1] + ' ' + m[4] + ':' + m[5] : String(iso || '');
}
function parseDateTimeValue(raw) {
  const s = String(raw || '').trim();
  if (!s) return null;
  let day, month, year, hour, minute;
  let m = s.match(/^(\d{1,2})\.(\d{1,2})\.(\d{4})(?:,\s*|\s+|T)(\d{1,2}):(\d{2})$/);
  if (m) {
    [, day, month, year, hour, minute] = m.map(Number);
  } else {
    m = s.match(/^(\d{4})-(\d{2})-(\d{2})[T\s](\d{2}):(\d{2})$/);
    if (!m) return null;
    [, year, month, day, hour, minute] = m.map(Number);
  }
  if (month < 1 || month > 12 || day < 1 || day > 31 || hour < 0 || hour > 23 || minute < 0 || minute > 59) return null;
  const check = new Date(Date.UTC(year, month - 1, day));
  if (check.getUTCFullYear() !== year || check.getUTCMonth() !== month - 1 || check.getUTCDate() !== day) return null;
  const pad = n => String(n).padStart(2, '0');
  return year + '-' + pad(month) + '-' + pad(day) + 'T' + pad(hour) + ':' + pad(minute);
}
function partsAt(sec) {
  const map = {};
  for (const p of dtParts.formatToParts(sec * 1000)) map[p.type] = p.value;
  return map;
}
const format = sec => { const p = partsAt(sec); return p.hour + ':' + p.minute; };
const formatShortDate = sec => { const p = partsAt(sec); return p.day + '.' + p.month; };
const formatFullDate = sec => { const p = partsAt(sec); return p.day + '.' + p.month + '.' + p.year; };

function enhanceDateTime(input) {
  if (input.parentElement?.classList.contains('dt-wrap')) return;
  const wrap = el('div', undefined, 'dt-wrap');
  input.before(wrap);
  const native = el('input', undefined, 'dt-native');
  native.type = 'datetime-local';
  native.tabIndex = -1;
  native.setAttribute('aria-hidden', 'true');
  if (network) {
    native.min = network.first + 'T00:00';
    native.max = network.last + 'T23:59';
  }
  const btn = el('button', undefined, 'dt-btn');
  btn.type = 'button';
  btn.title = 'Выбрать дату в календаре';
  btn.setAttribute('aria-label', 'Выбрать дату в календаре');
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 20 20');
  svg.setAttribute('width', '16');
  svg.setAttribute('height', '16');
  svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  path.setAttribute('fill', 'currentColor');
  path.setAttribute('d', 'M6 2a1 1 0 0 1 1 1v1h6V3a1 1 0 1 1 2 0v1h1.5A2.5 2.5 0 0 1 19 6.5v10a2.5 2.5 0 0 1-2.5 2.5h-13A2.5 2.5 0 0 1 1 16.5v-10A2.5 2.5 0 0 1 3.5 4H5V3a1 1 0 0 1 1-1Zm10.5 6h-13v8.5c0 .28.22.5.5.5h12c.28 0 .5-.22.5-.5V8Zm-13-2v.5h13V6.5a.5.5 0 0 0-.5-.5h-12a.5.5 0 0 0-.5.5Z');
  svg.append(path);
  btn.append(svg);
  wrap.append(input, native, btn);

  input.addEventListener('input', () => input.setCustomValidity(''));
  input.addEventListener('change', () => {
    const iso = parseDateTimeValue(input.value);
    if (iso) {
      input.value = isoToEuroDateTime(iso);
      native.value = iso;
    }
  });
  btn.onclick = () => {
    if (input.disabled) return;
    const iso = parseDateTimeValue(input.value) || (network ? network.date + 'T10:00' : '');
    if (iso) native.value = iso;
    if (typeof native.showPicker === 'function') {
      try { native.showPicker(); return; } catch {}
    }
    input.focus();
  };
  native.addEventListener('change', () => {
    if (!native.value) return;
    input.value = isoToEuroDateTime(native.value);
    input.setCustomValidity('');
    input.dispatchEvent(new Event('input', {bubbles: true}));
  });
}

function readDateTime(input, required) {
  const raw = input.value.trim();
  if (!raw && !required) return '';
  const iso = parseDateTimeValue(raw);
  if (!iso) {
    input.setCustomValidity('Введите дату в формате ДД.ММ.ГГГГ ЧЧ:ММ');
    input.reportValidity();
    throw Error('Введите дату и время в формате ДД.ММ.ГГГГ ЧЧ:ММ.');
  }
  const minIso = network.first + 'T00:00', maxIso = network.last + 'T23:59';
  if (iso < minIso || iso > maxIso) {
    const msg = 'Доступны даты с ' + euroDate(network.first) + ' по ' + euroDate(network.last);
    input.setCustomValidity(msg);
    input.reportValidity();
    throw Error(msg + '.');
  }
  input.value = isoToEuroDateTime(iso);
  return iso;
}

const names = row => stops.get(row.place).name;
const normalize = s => s.toLowerCase().replaceAll('ё','е').replace(/[«»"]/g,'');
const active = () => [...$('people').children].filter(x => x.querySelector('input').checked);
async function post(path, body, signal) {
  const signals = [AbortSignal.timeout(60000)];
  if (signal) signals.push(signal);
  const r = await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify(body),signal:AbortSignal.any ? AbortSignal.any(signals) : signals[0]});
  const data = await r.json();
  if (!r.ok) {
    const prefix = data.statusText && (!data.error || !data.error.startsWith(data.statusText))
      ? data.statusText + '. ' : '';
    throw Error(prefix + (data.error || 'Расчёт недоступен.'));
  }
  return data;
}
function coordinates(text) {
  const m = text.trim().match(/^(-?\d{1,2}(?:\.\d{1,9})?)[,;\s]\s*(-?\d{1,3}(?:\.\d{1,9})?)$/);
  if (!m || Math.abs(+m[1])>90 || Math.abs(+m[2])>180) return;
  const id=m[1]+','+m[2];
  return {id,name:text.trim(),lat:+m[1],lon:+m[2]};
}
function address(label,input,title) {
  const suggestions=el('div',undefined,'suggest');
  label.append(input);
  const wrap=el('div');
  wrap.append(label,suggestions);
  input.placeholder='Улица и дом, место или координаты';
  let timer, version=0;
  input.cancelHints = () => { version++; clearTimeout(timer); suggestions.replaceChildren(); };
  input.onfocus=()=>{
    if (input.closest('dialog')) return;
    input.select();
    const row=input.closest('.person');
    atlas?.select(input,(row?.querySelector('.mark')?.textContent || '')+' '+title);
  };
  input.onchange=()=>{
    const point=coordinates(input.value);
    if (point && !input.closest('dialog')) atlas?.preview(point);
  };
  input.oninput=()=>{
    const q=input.value.trim(), id=++version;
    clearTimeout(timer);
    input.setCustomValidity('');
    delete input.dataset.key;
    suggestions.replaceChildren();
    if (q.length<2 || coordinates(q)) return;
    timer=setTimeout(async()=>{
      try {
        const items=await post('/geocode',{text:q});
        if (id!==version) return;
        suggestions.replaceChildren();
        if (!items.length || items.every(x=>x.approximate)) {
          suggestions.append(el('small','Нет точного совпадения. Проверьте дом или укажите координаты.'));
        }
        for (const p of items) {
          const btn=el('button',p.name);
          btn.type='button';
          const kind={ADDRESS:'Адрес',PLACE:'Место',STOP:'Остановка'}[p.kind];
          btn.append(el('small',[p.approximate?'Похожее':kind,p.area,
            p.lat.toFixed(5)+', '+p.lon.toFixed(5)].filter(Boolean).join(' · ')));
          btn.onclick=()=>{
            input.value=p.name;
            input.dataset.key=p.id;
            input.setCustomValidity('');
            if (!stops.has(p.id)) stops.set(p.id,p);
            suggestions.replaceChildren();
            input.dispatchEvent(new Event('picked'));
            if (!input.closest('dialog')) { invalidate(); atlas?.preview(p); }
          };
          suggestions.append(btn);
        }
      } catch(error) {
        if(id===version) suggestions.textContent=error.message;
      }
    },260);
  };
  input.onkeydown=e=>{
    if (e.key==='Escape') {version++; suggestions.replaceChildren();}
    if (e.key==='ArrowDown' || (e.key==='Enter' && suggestions.querySelector('button'))) {
      e.preventDefault(); suggestions.querySelector('button')?.focus();
    }
  };
  return wrap;
}

function invalidate() {
  calcVersion++;
  activeAbort?.abort();
  activeAbort = null;
  showingAll = showNearby = onlyPinned = false;
  pinned.clear();
  $('diagnostics').hidden = $('cancel').hidden = true;
  atlas?.clear();
  $('answer').hidden = true;
  $('status').textContent = 'Параметры изменились. Запустите поиск ещё раз.';
}
function field(title, id) {
  const label = el('label', title);
  const input = el('input');
  const list = el('datalist');
  list.id = 'list-' + counter++;
  if (!network.streets) input.setAttribute('list', list.id);
  input.autocomplete = 'off';
  input.placeholder = 'Название остановки';
  input.required = true;
  input.value = stops.get(id)?.label || '';
  if (network.streets) return address(label,input,title);
  function suggest() {
    input.setCustomValidity('');
    const q = normalize(input.value);
    const matches = [];
    for (const [label, stop] of labels) {
      if (!q || stop.search.includes(q)) {
        const option = el('option');
        option.value = label;
        matches.push(option);
        if (matches.length === 30) break;
      }
    }
    list.replaceChildren(...matches);
  }
  input.addEventListener('focus', () => { input.select(); suggest(); });
  input.addEventListener('input', () => { delete input.dataset.key; suggest(); });
  label.append(input, list);
  return label;
}
function read(label) {
  const input = label.querySelector('input');
  if (network.streets) {
    const p = coordinates(input.value);
    if (p) { stops.set(p.id,p); return p.id; }
    if (stops.has(input.dataset.key)) return input.dataset.key;
    input.setCustomValidity('Выберите подсказку или введите широту и долготу');
    input.reportValidity();
    throw Error('Уточните место на карте или в списке.');
  }
  const stop = labels.get(input.value);
  if (!stop) {
    input.setCustomValidity('Выберите остановку из списка с её кодом');
    input.reportValidity();
    throw Error('Уточните остановку в списке подсказок.');
  }
  return stop.id;
}
function controls() {
  [...$('people').children].forEach((row,i) => {
    row.querySelector('.mark').replaceWith(mark(i));
    const on = row.querySelector('input').checked;
    row.querySelector('input').ariaLabel = 'Участник ' + letter(i);
    const origin = row.querySelector('.origin'), back = row.querySelector('.back');
    origin.querySelector('input').disabled = !on;
    back.hidden = !($('return').checked || $('personal').checked) || !on;
    const limits = row.querySelector('.limits');
    limits.hidden = !$('personal').checked || !on;
    for (const ctrl of limits.querySelectorAll('input,button')) ctrl.disabled = limits.hidden;
    back.querySelector('input').disabled = back.hidden;
    origin.nextElementSibling.hidden = !on;
    back.nextElementSibling.hidden = back.hidden;
    row.querySelector('.nickname').disabled = row.querySelector('.openBook').disabled = !on;
    for (const box of [origin,back]) {
      if (box.querySelector('input').disabled) box.querySelector('input').cancelHints?.();
    }
    row.lastChild.disabled = $('people').childElementCount <= (network.streets ? 1 : 2);
  });
  $('add').disabled = $('people').childElementCount >= 6;
  $('addPlace').disabled = $('places').childElementCount >= 64;
  $('buffers').hidden = !$('personal').checked;
  for (const input of $('buffers').querySelectorAll('input')) input.disabled = $('buffers').hidden;
  $('catalogue').hidden = !Object.keys(network.categories || {}).length || $('manual').open;
  $('venueFilters').hidden = !$('category').value;
  const wantReturn = $('return').checked;
  $('backTime').required = wantReturn;
  $('returnBox').hidden = !wantReturn;
  for (const ctrl of $('returnBox').querySelectorAll('input,button')) ctrl.disabled = !wantReturn;
  const isBalance = $('metric').value === 'balance';
  $('deltaBox').hidden = !isBalance;
  $('delta').disabled = !isBalance;
  for (const input of $('places').querySelectorAll('input')) input.disabled = !$('manual').open;
}
function addRow(person, id) {
  const row = el('div', undefined, 'person');
  const fields = el('div');
  fields.append(field(person ? 'Откуда' : 'Место встречи', id));
  if (person) {
    const on = el('input');
    on.type = 'checkbox';
    on.checked = true;
    on.addEventListener('change', controls);
    row.append(on, mark(0));
    fields.firstChild.classList.add('origin');
    const back = field('Куда обратно', null);
    back.classList.add('back');
    back.querySelector('input').placeholder = 'По умолчанию к старту';
    back.querySelector('input').required = false;
    fields.append(back);
    contactHeader(row, fields);
    const limits = el('div', undefined, 'limits');
    for (const [key, title] of [['readyAt','Свободен с'],['homeBy','Дома не позже']]) {
      const label = el('label',title);
      const input = el('input');
      input.className = key + ' dt-input';
      input.type = 'text';
      input.inputMode = 'numeric';
      input.autocomplete = 'off';
      input.placeholder = 'ДД.ММ.ГГГГ ЧЧ:ММ';
      label.append(input);
      enhanceDateTime(input);
      limits.append(label);
    }
    fields.append(limits);
  }
  const remove = el('button', '✕');
  remove.type = 'button';
  remove.ariaLabel = person ? 'Удалить участника' : 'Удалить место';
  remove.onclick = () => { row.remove(); controls(); invalidate(); };
  row.append(fields, remove);
  $(person ? 'people' : 'places').append(row);
  controls();
  invalidate();
}

function diagram(row, group) {
  const map = $('map');
  map.replaceChildren();
  const positions = [...group.map(p => stops.get(p.origin)),stops.get(row.place)];
  const xs = positions.map(s => s.lon), ys = positions.map(s => s.lat);
  const scale = (v, list) => Math.max(...list) === Math.min(...list) ? .5 :
    (v - Math.min(...list)) / (Math.max(...list) - Math.min(...list));
  const coords = positions.map(p => [45+530*scale(p.lon,xs), 187-150*scale(p.lat,ys)]);
  const [x,y] = coords.pop();
  function add(tag, attrs, text) {
    const obj = document.createElementNS(map.namespaceURI,tag);
    for (const [key,value] of Object.entries(attrs)) obj.setAttribute(key,value);
    if (text) obj.textContent = text;
    map.append(obj);
  }
  const used = [[x,y]];
  coords.forEach(([a,b],i) => {
    for (let j = 0; j < 12 && used.some(([u,v]) => Math.hypot(u-a,v-b)<45); j++) {
      a = 40 + ((a + 11) % 540);
      b = 32 + ((b + 17) % 160);
    }
    coords[i] = [a,b];
    used.push([a,b]);
    const tone = getComputedStyle(group[i].row.querySelector('.mark')).backgroundColor;
    add('path',{d:'M'+a+' '+b+' H'+(a+x)/2+' V'+y+' H'+x,fill:'none',stroke:tone,'stroke-width':5,'stroke-linejoin':'round'});
  });
  coords.forEach(([a,b],i) => {
    const tone = getComputedStyle(group[i].row.querySelector('.mark')).backgroundColor;
    add('circle',{cx:a,cy:b,r:20,fill:tone});
    add('text',{x:a,y:b+6},letter(group[i].index));
  });
  add('circle',{cx:x,cy:y,r:23,fill:'#184e40',stroke:'#c7f88e','stroke-width':5});
  add('text',{x,y:y+6},'★');
}

function formatTradeoff(row, group, metric) {
  if (row.equalityExtra) {
    return 'Доплата за равенство: ' +
      row.equalityExtra.map((s, k) => personName(group[k]) + ' ' + signedMinutes(s)).join(' · ');
  }
  if (metric === 'range' && row.equalityTradeoff) {
    return 'Цена выравнивания: ' +
      row.equalityTradeoff.map((s, k) => personName(group[k]) + ' ' + signedMinutes(s)).join(' · ');
  }
  return '';
}

function render(data, group, index, keep) {
  const ordered = showingAll && data.dominated?.length
    ? [...data.results, ...data.dominated]
    : data.results;
  const all = [...data.results,...(data.dominated || [])];
  const visible = onlyPinned ? all.filter(r=>pinned.has(r.place))
    : showNearby ? ordered : ordered.filter(r=>!r.near);
  const nearCount = ordered.filter(r=>r.near).length;
  $('nearby').hidden = onlyPinned || !nearCount;
  $('nearby').textContent = showNearby ? 'Скрыть соседние' : 'Соседние места (+'+nearCount+')';
  $('nearby').onclick = () => { showNearby = !showNearby; render(data,group,0,row); };
  const safeIndex = keep && visible.includes(keep) ? visible.indexOf(keep) : Math.min(index,visible.length-1);
  const row = visible[safeIndex];
  $('position').textContent = (safeIndex+1)+' из '+visible.length;
  $('prev').disabled = !safeIndex;
  $('next').disabled = safeIndex === visible.length-1;
  $('prev').onclick = () => render(data,group,safeIndex-1);
  $('next').onclick = () => render(data,group,safeIndex+1);
  $('shortlist').hidden = !pinned.size;
  $('shortlist').textContent = onlyPinned ? 'Все варианты' : 'Избранное · '+pinned.size;
  $('shortlist').setAttribute('aria-pressed',String(onlyPinned));
  $('shortlist').onclick = () => { onlyPinned = !onlyPinned; render(data,group,0,row); };
  $('pin').textContent = pinned.has(row.place) ? '★ Убрать из избранного' : '☆ В избранное';
  $('pin').onclick = () => {
    if (pinned.has(row.place)) pinned.delete(row.place);
    else pinned.add(row.place);
    if (!pinned.size) onlyPinned = false;
    render(data,group,safeIndex,row);
  };
  $('answer').hidden = false;
  $('rank').textContent = row.dominated
    ? 'ВАРИАНТ ' + (safeIndex + 1) + ' · УСТУПАЕТ ПО ВРЕМЕНИ'
    : (row === data.results[0] ? 'ЛУЧШИЙ ИЗ ПРОВЕРЕННЫХ' : 'ВАРИАНТ ' + (safeIndex + 1));
  $('winner').textContent = names(row) + (network.streets ? '' : ' · '+row.place.slice(4));
  const destination=stops.get(row.place);
  $('meetingPin').textContent=network.streets ?
    (network.source==='bustime'?'Оценка · ':'')+'Точка встречи '+destination.lat.toFixed(6)+', '+destination.lon.toFixed(6) : '';
  const v = row.venue;
  if (v) {
    const kind = {point:'Метка OSM',entrance:'Вход на контуре',area:'Примерный центр, проверьте вход'}[v.pin];
    $('meetingPin').textContent = [network.categories[v.category], v.address, kind,
      row.opening==='open' ? 'Открыто по OSM' : 'Часы требуют уточнения', v.hours,
      v.doorHours && 'Вход '+v.doorHours, $('meetingPin').textContent].filter(Boolean).join(' · ');
  }
  const windowTime = t => (formatFullDate(t) === formatFullDate(row.meetingStart) ? '' : formatShortDate(t)+' ') + format(t);
  const startDay = formatFullDate(row.meetingStart), endDay = formatFullDate(row.meetingEnd);
  const endPart = row.meetingEnd > row.meetingStart
    ? ' — ' + (endDay === startDay ? format(row.meetingEnd) : endDay + ' ' + format(row.meetingEnd))
    : '';
  $('windowInfo').textContent = (network.source==='bustime'?'По оценке · ':'')+
    'Начало ' + startDay + ' ' + format(row.meetingStart) + endPart;
  $('summary').replaceChildren();
  const total = row.total ?? row.costs.reduce((a,b) => a+b,0);
  const mean = total / group.length;
  const cards = [['Максимум',row.maximum],['Разница',row.spread],['Сумма',total],['В среднем',mean]];
  if (group.length > 1 && Number.isFinite(row.waitGap)) cards.push(['Ждать остальных',row.waitGap]);
  if (row.together !== null && row.together !== undefined) cards.push(['Вместе',row.together]);
  for (const [name,n] of cards) {
    const box = el('div');
    box.append(el('small',name),el('b',minutes(n)));
    $('summary').append(box);
  }
  const tradeoffText = formatTradeoff(row, group, data.metric);
  $('tradeoff').hidden = !tradeoffText;
  $('tradeoff').textContent = tradeoffText;

  if (atlas) atlas.show(row,group);
  else diagram(row,group);
  $('routes').replaceChildren();
  for (const [i,p] of group.entries()) {
    const block = el('div',undefined,'trip'), lines = el('div');
    const start = stops.get(p.origin).name;
    const finish = row.back.length ? stops.get(p.back || p.origin).name : '';
    lines.append(el('strong',p.name || start));
    if (p.name || finish) lines.append(el('p',[p.name && 'Из точки «'+start+'»',
      finish && 'Обратно в «'+finish+'»'].filter(Boolean).join(' · ')));
    const wait = row.gather - row.out[i].end;
    lines.append(el('p','Выход '+windowTime(row.out[i].start)+' · прибытие '+windowTime(row.out[i].end)+
      (wait > 0 ? ' · ждать остальных '+minutes(wait) : ''),'departure'));
    for (const [j,trip] of [row.out[i],row.back[i]].entries()) {
      if (!trip) continue;
      const prefix = j ? 'Обратно' : 'Туда';
      lines.append(el('p',prefix + ' · ' + minutes(trip.cost) + ' · пересадок ' + trip.changes));
      if (!trip.legs.length) lines.append(el('p','Уже на месте'));
      const refIso = parseDateTimeValue((j && $('return').checked ? $('backTime') : $('time')).value);
      const refDay = refIso ? euroDate(refIso.slice(0,10)) : '';
      const stamp = t => (formatFullDate(t) === refDay ? '' : formatShortDate(t) + ' ') + format(t);
      const gap = trip.cost - (trip.end - trip.start);
      if (gap > 0) lines.append(el('p',(!j && $('form').elements.timeMode.value === 'arrive' ? 'Запас до встречи ' : 'До отправления ') + minutes(gap)));
      const source = j ? names(row) : stops.get(p.origin).name;
      const target = j ? stops.get(p.back || p.origin).name : names(row);
      for (const leg of trip.legs) lines.append(el('p',stamp(leg.start)+'–'+stamp(leg.end)+' · '+
        ride(leg)+(leg.distance ? ' '+Math.round(leg.distance)+' м' : '')+
        ' · '+(leg.origin==='START' ? source : leg.origin)+' → '+(leg.destination==='END' ? target : leg.destination)+
        (leg.streets?.length ? ' · '+leg.streets.join(', ') : '')));
    }
    block.append(mark(p.index),lines,el('b',minutes(row.costs[i])));
    $('routes').append(block);
  }
  const statusPrefix = data.statusText ? data.statusText + ' · ' : '';
  const totalFeasible = data.feasible ?? data.results.length;
  $('count').textContent = statusPrefix + 'подходит ' + totalFeasible +
    (data.rejected ? ' · отброшено ' + data.rejected : '');
  const rail = $('options');
  const focusChoice = rail.contains(document.activeElement);
  const offset = rail.scrollLeft;
  rail.replaceChildren();
  visible.forEach((v,i) => {
    const btn = el('button',undefined,'choice' + (v.dominated ? ' dominated' : ''));
    btn.type = 'button';
    btn.setAttribute('aria-pressed',String(i===safeIndex));
    const label = el('span');
    const title = names(v)+(network.streets ? '' : ' · '+v.place.slice(4));
    label.append(el('span',(pinned.has(v.place)?'★ ':'')+(i+1)+' · '+title,'choiceTitle'));
    label.append(el('small',v.costs.map((t,k)=>personName(group[k])+' '+minutes(t)).join('  ·  ')));
    if (v.venue) label.append(el('small',[network.categories[v.category],v.venue.address,
      v.opening==='open'?'Открыто по OSM':'Часы неизвестны'].filter(Boolean).join(' · ')));
    if (v.near) label.append(el('small','Рядом с '+stops.get(v.near).name));
    const note = formatTradeoff(v, group, data.metric);
    if (note) label.append(el('small',note,'tradeoff-note'));
    label.append(el('small','Макс. '+minutes(v.maximum)+' · разница '+minutes(v.spread),'figures'));
    btn.append(label);
    btn.onclick = () => render(data,group,i);
    btn.onkeydown = e => {
      const jump = {ArrowLeft:i-1, ArrowRight:i+1,Home:0,End:visible.length-1}[e.key];
      if (jump === undefined) return;
      e.preventDefault();
      if (visible[jump]) render(data,group,jump);
    };
    $('options').append(btn);
  });

  const selected = rail.children[safeIndex];
  rail.scrollLeft = offset;
  if (selected.offsetLeft < rail.scrollLeft || selected.offsetLeft + selected.offsetWidth > rail.scrollLeft + rail.clientWidth)
    rail.scrollLeft = selected.offsetLeft - (rail.clientWidth-selected.offsetWidth)/2;
  if (focusChoice) selected.focus({preventScroll:true});
  const moreBtn = $('more');
  moreBtn.hidden = !data.hasMore;
  if (data.hasMore) {
    moreBtn.textContent = 'Проверить ещё (' + data.checked + ' из ' + data.considered + ')';
    moreBtn.onclick = () => search(null, data.signature);
  }
  const toggleBtn = $('toggleAll');
  const domCount = data.dominated?.length || 0;
  toggleBtn.hidden = onlyPinned || !domCount;
  if (domCount) {
    toggleBtn.textContent = (showingAll ? 'Скрыть проигрывающие (' : 'Показать все (+') + domCount + ')';
    toggleBtn.onclick = () => {
      showingAll = !showingAll;
      render(data,group,0,row);
    };
  }
}

function explain(data, group) {
  const area = $('diagnostics');
  area.replaceChildren();
  area.hidden = true;
  if (!data.failures?.length && !data.suggestion) return;
  const reasons = {out:'нет пути туда с заданными ограничениями',return:'нет подходящего возврата',
    ready:'нужно выйти раньше',deadline:'возвращение позже срока',short:'не хватает времени вместе',
    closed:'закрыто в нужное время',unknown:'часы работы неизвестны'};
  area.hidden = false;
  if (data.suggestion) {
    const s = data.suggestion;
    const btn = el('button','Проверить с лимитом '+s.walk+' мин');
    btn.type = 'button';
    btn.onclick = () => { $('walk').value=s.walk; invalidate(); $('form').requestSubmit(); };
    area.append(el('p',(s.name || 'Место')+' · при увеличении лимита ходьбы на '+s.extra+
      ' мин нашлись поездки для всей группы.'),btn);
  }
  const details = el('details');
  details.append(el('summary','Почему некоторые места не подошли'));
  for (const f of data.failures || []) {
    const who = Number.isInteger(f.person) ? group[f.person].name || 'Участник '+letter(group[f.person].index) : '';
    details.append(el('p',[f.name || stops.get(f.place)?.name || f.place,who,reasons[f.reason],
      f.seconds ? minutes(f.seconds) : ''].filter(Boolean).join(' · ')));
  }
  if (data.failures?.length) area.append(details);
}

async function search(e, continueFrom=null) {
  e?.preventDefault();
  if (!continueFrom) {
    $('answer').hidden = true;
    showingAll = onlyPinned = false;
    pinned.clear();
    atlas?.clear();
  }
  showNearby = false;
  $('diagnostics').hidden = true;
  const myVersion = ++calcVersion;
  activeAbort?.abort();
  const controller = new AbortController();
  activeAbort = controller;
  try {
    const personal = $('personal').checked;
    const category = $('catalogue').hidden ? '' : $('category').value;
    const needsBack = $('return').checked || (personal && active().some(r=>r.querySelector('.homeBy').value.trim()));
    const people = active().map(row => {
      const a = row.querySelector('.origin'), b = row.querySelector('.back');
      return {row, name:row.querySelector('.nickname').value.trim(), index:[...$('people').children].indexOf(row),origin:read(a),
        readyAt:personal ? readDateTime(row.querySelector('.readyAt'),false) : '',
        homeBy:personal ? readDateTime(row.querySelector('.homeBy'),false) : '',
        back:needsBack && b.querySelector('input').value.trim() ? read(b) : null};
    });
    if (people.length < 2 && !(network.streets && people.length===1 && ($('manual').open || category)))
      throw Error('Для одного участника задайте место вручную. Для автоподбора нужны двое.');
    const places = $('manual').open ? [...$('places').querySelectorAll('label')].map(read) : [];
    if ($('manual').open && !places.length) throw Error('Добавьте место или сверните ручной выбор.');
    if (!$('return').checked && people.some(p=>p.homeBy) && !people.every(p=>p.homeBy))
      throw Error('Задайте срок дома для каждого или включите общее время обратной поездки.');
    const whenIso = readDateTime($('time'), true);
    const backIso = $('return').checked ? readDateTime($('backTime'), true) : null;
    const body = {people:people.map(({origin,back,readyAt,homeBy})=>({origin,back,readyAt,homeBy})), places,
      category, openOnly:!!category && $('openOnly').checked, venueText:category ? $('venueText').value : '',
      entry:personal ? +$('entry').value : 0, exit:personal ? +$('exit').value : 0,
      duration:personal ? +$('duration').value : 0, diagnose:network.streets,
      time:whenIso, arrive:$('form').elements.timeMode.value === 'arrive',
      metric:$('metric').value, delta:+$('delta').value,
      minutes:+$('minutes').value, changes:+$('changes').value,
      walk:+$('walk').value, backTime:backIso};
    if (continueFrom) body.continueFrom = continueFrom;
    $('status').textContent = continueFrom ? 'Проверяем следующие варианты…' : 'Сверяем рейсы и пересадки…';
    $('cancel').hidden = false;
    $('inputs').disabled = true;
    const data = await post('/search',body,controller.signal);
    if (myVersion !== calcVersion) return;
    for (const row of [...data.results,...data.dominated]) {
      if (row.venue) stops.set(row.place,row.venue);
    }
    explain(data,people);
    if (!data.results.length) {
      $('answer').hidden = true;
      $('status').replaceChildren();
      if (data.status === 'insufficient_data') {
        $('status').textContent = 'Недостаточно данных: нет подходящей точки для проверки.';
      } else if (data.hasMore) {
        $('status').append(document.createTextNode(
          data.statusText + ': пока нет подходящей для всех точки. '));
        const resume = el('button','Продолжить поиск');
        resume.type = 'button';
        resume.onclick = () => search(null, data.signature);
        $('status').append(resume);
      } else {
        $('status').textContent = (data.statusText || 'Среди проверенных мест') +
          ': нет подходящей для всех. Измените время, лимит или список мест.';
      }
      return;
    }
    $('status').textContent = '';
    const ids = new Set([...data.results,...data.dominated].map(r=>r.place));
    for (const id of pinned) if (!ids.has(id)) pinned.delete(id);
    if (!pinned.size) onlyPinned = false;
    render(data, people, 0);
    if (e && (atlas || innerWidth <= 850)) (atlas ? $('geo') : $('answer')).scrollIntoView({block:'start'});
  } catch (error) {
    if (error.name === 'AbortError' || myVersion !== calcVersion) return;
    $('status').textContent = error.message;
  } finally {
    if (myVersion === calcVersion) {
      $('inputs').disabled = false;
      $('cancel').hidden = true;
    }
  }
}

async function init() {
  $('theme').onclick = () => document.documentElement.classList.toggle('dark');
  network = await (await fetch('/network')).json();
  if ($('footerNote') && network.version) {
    $('footerNote').textContent = 'BMWF ' + network.version + ' · Локальный расчёт по GTFS · MOTIS 2.11.4';
  }
  const demo = network.source === 'demo', archive = network.source === 'moscow';
  dtParts = new Intl.DateTimeFormat('ru-RU',{
    timeZone:network.zone,year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'
  });
  $('source').textContent = demo ? 'Учебная сеть' : archive ? 'Москва · архив' : 'Локальный GTFS';
  $('notice').textContent = (demo ? 'Учебные остановки и рейсы. ' : archive ?
    'Архив mdb-3226, файлы мая 2025 года. Без метро и электричек. Не используйте для планирования реальной поездки. ' :
    'Актуальность зависит от вашего GTFS. ') + 'От остановки до остановки, без данных о задержках. ' +
    network.modes.map(t=>types[t] || 'GTFS '+t).join(' · ');
  if (network.streets) {
    if (network.source==='bustime') $('source').textContent = 'Москва и область · оценка';
    $('notice').textContent = (network.source==='bustime'
      ? 'Bustime от '+euroDate(network.dates[0])+'. Время между остановками расчётное. Перед поездкой сверьте рейсы с перевозчиком. '
      : archive ? 'Архив 2025 года. ' : 'Локальный GTFS. ')+
      (network.cityOnly ? 'Карта ограничена частью Москвы. Для области запустите --oblast. ' : '')+
      'Для точного входа укажите координаты. Адрес может вести к центру здания. Для поездки одного человека задайте место вручную.';
    $('walkBox').hidden=false;
    $('minutes').value=120;
    $('changes').value=3;
    $('map').setAttribute('hidden','');
    $('map').nextElementSibling.hidden=true;
    let defaultLayer = demo && network.backdrop ? 'offline' : 'city';
    try {
      if (!demo) defaultLayer = localStorage.getItem('bmwf.layer') || defaultLayer;
    } catch { /* Optional preference */ }
    atlas=await makeMap(network.backdrop, defaultLayer);
  }
  $('zone').textContent = network.zone;
  for (const s of network.stops) {
    s.label = s.name+' · '+s.id.slice(4);
    s.search = normalize(s.label);
    stops.set(s.id,s);
    labels.set(s.label,s);
  }
  for (const id of ['time','backTime']) {
    const input = $(id);
    enhanceDateTime(input);
    input.value = isoToEuroDateTime(network.date+(id==='time'?'T10:00':'T18:00'));
  }
  const initial = network.streets ? [null,null] : demo ? ['net_0','net_4','net_5'] : archive ? ['net_1002513','net_3153'] : [null,null];
  for (const [k,name] of Object.entries(network.categories || {})) $('category').add(new Option(name,k));
  $('category').onchange = controls;
  $('personal').onchange = controls;
  $('cancel').onclick = () => {
    invalidate();
    $('inputs').disabled = false;
    $('status').textContent = 'Поиск отменён. Сервер может завершать текущую партию.';
  };
  initial.forEach(id=>addRow(true,id));
  $('form').addEventListener('input',invalidate);
  $('form').onsubmit = search;
  $('return').onchange = controls;
  $('metric').onchange = () => { controls(); invalidate(); };
  $('manual').ontoggle = () => {
    if ($('manual').open && !$('places').childElementCount) addRow(false);
    controls(); invalidate();
  };
  $('add').onclick = () => addRow(true);
  $('addPlace').onclick = () => addRow(false);
  $('inputs').disabled = false;
  if (!network.streets && (demo || archive)) await search();
  else $('status').textContent = 'Выберите точки отправления и запустите поиск.';
}
init().catch(()=>{ $('status').textContent='Нет связи с локальным сервером. Запустите app.py и откройте его страницу.'; });
