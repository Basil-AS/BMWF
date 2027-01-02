'use strict';

function decodeLine(geometry) {
  const values = [], points = geometry?.points || '';
  const factor = 10 ** (geometry?.precision ?? 6);
  let i = 0, lat = 0, lon = 0;
  function delta() {
    let n = 0, shift = 0, b;
    do {
      b = points.charCodeAt(i++) - 63;
      n |= (b & 31) << shift;
      shift += 5;
    } while (b >= 32);
    return n & 1 ? ~(n >>> 1) : n >>> 1;
  }
  while (i < points.length) {
    lat += delta(); lon += delta();
    values.push([lat/factor, lon/factor]);
  }
  return values;
}

async function makeMap(local, initialLayer='city') {
  const css = el('link');
  css.rel = 'stylesheet';
  css.href = '/leaflet.css';
  const js = el('script');
  js.src = '/leaflet.js';
  await Promise.all([css,js].map(asset => new Promise((ok,fail) => {
    asset.onload = ok; asset.onerror = fail; document.head.append(asset);
  })));
  $('geo').hidden = false;
  const map = L.map('canvas',{preferCanvas:true,minZoom:6,maxZoom:19,zoomSnap:1}).setView([55.752,37.620],11);
  map.attributionControl.setPrefix(false);
  map.attributionControl.addAttribution('<a href="https://www.openstreetmap.org/copyright">© OpenStreetMap contributors</a>');
  L.control.scale({imperial:false,maxWidth:110}).addTo(map);

  const background = L.layerGroup().addTo(map);
  const casings = L.featureGroup().addTo(map);
  const routes = L.featureGroup().addTo(map);
  const stopsLayer = L.featureGroup().addTo(map);
  const pins = L.featureGroup().addTo(map);
  let picked, timer, returning = false, seq = 0, activeMode = null, tileLayer = null;

  const colors = {river:'#78b7d8',canal:'#92c5df',rail:'#afa7ab',subway:'#8b9da8',
    motorway:'#e6b36e',trunk:'#e6b36e',primary:'#edd09d',secondary:'#efe0be',tertiary:'#e5eadf'};
  const weights = {river:4.4,canal:2,motorway:3.2,trunk:3,primary:2.5,secondary:2,subway:2.2,rail:1.8};
  const canvas = L.canvas({padding:0.3});
  map.createPane('base').style.zIndex = '240';
  canvas.options.pane = 'base';

  const offlineBtn = document.querySelector('#mapModes [data-layer="offline"]');
  if (offlineBtn) offlineBtn.hidden = !local;

  async function loadBase(id) {
    if (activeMode !== 'offline' || !local) return;
    const zoom = map.getZoom(), b = map.getBounds();
    try {
      const rows = await post('/viewport',{zoom,bounds:[b.getWest(),b.getSouth(),b.getEast(),b.getNorth()]});
      if (id !== seq || activeMode !== 'offline') return;
      background.clearLayers();
      $('tileNotice').textContent = '';
      const names = new Set(), occupied = [];
      const grouped = new Map();
      for (const [kind,name,line] of rows) {
        const path = line.map(([x,y])=>[y,x]);
        if (!grouped.has(kind)) grouped.set(kind,[]);
        grouped.get(kind).push(path);
        if (!name || names.has(name) || names.size >= 28 || zoom < 10) continue;
        const center = path[Math.floor(path.length/2)];
        const p = map.latLngToContainerPoint(center);
        if (occupied.some(q=>Math.abs(p.x-q.x)<145 && Math.abs(p.y-q.y)<26)) continue;
        if (!b.contains(center)) continue;
        occupied.push(p); names.add(name);
        L.marker(center,{icon:L.divIcon({className:'road',html:el('span',name),iconSize:[156,18]}),
          interactive:false,keyboard:false,zIndexOffset:-1500}).addTo(background);
      }
      for (const [kind,lines] of grouped) {
        L.polyline(lines,{color:colors[kind] || '#d3dbd0',renderer:canvas,
          weight:weights[kind] || 1.2,dashArray:kind==='subway'?'5 4':null,interactive:false}).addTo(background);
      }
    } catch {
      if (id===seq && activeMode==='offline') $('tileNotice').textContent='Не удалось загрузить локальные улицы.';
    }
  }

  function refreshOffline() {
    if (activeMode !== 'offline' || !local) return;
    clearTimeout(timer);
    const id = ++seq;
    timer = setTimeout(()=>loadBase(id),110);
  }

  function setLayer(mode) {
    if (mode === 'offline' && !local) mode = 'city';
    if (activeMode === mode) return;
    activeMode = mode;
    ++seq;
    clearTimeout(timer);
    for (const btn of document.querySelectorAll('#mapModes button')) {
      btn.setAttribute('aria-pressed', String(btn.dataset.layer === mode));
    }
    if (tileLayer) {
      map.removeLayer(tileLayer);
      tileLayer = null;
    }
    background.clearLayers();
    $('tileNotice').textContent = '';

    if (mode === 'offline') {
      refreshOffline();
      return;
    }

    let loaded = 0, failed = 0;
    const layer = L.tileLayer('/tiles/' + mode + '/{z}/{x}/{y}.png', {
      minZoom: 6,
      maxZoom: 19,
      keepBuffer: 4,
      updateWhenIdle: false,
      updateWhenZooming: false
    });
    layer.on('tileload', () => {
      loaded++;
      if (tileLayer === layer && $('tileNotice').textContent) $('tileNotice').textContent = '';
    });
    layer.on('tileerror', () => {
      if (tileLayer !== layer) return;
      failed++;
      if (loaded === 0 && failed >= 4) {
        if (local) {
          setLayer('offline');
          $('tileNotice').textContent = 'Сетевые тайлы недоступны — включена локальная карта.';
        } else {
          $('tileNotice').textContent = 'Не удалось загрузить карту города. Проверьте подключение.';
        }
      }
    });
    tileLayer = layer;
    layer.addTo(map);
  }

  for (const btn of document.querySelectorAll('#mapModes button')) {
    btn.onclick = () => {
      setLayer(btn.dataset.layer);
      if (network.source !== 'demo') {
        try { localStorage.setItem('bmwf.layer',btn.dataset.layer); } catch { /* Optional preference */ }
      }
    };
  }
  map.on('moveend', refreshOffline);
  setLayer(['city','soft','offline'].includes(initialLayer) ? initialLayer : 'city');

  new ResizeObserver(()=>map.invalidateSize()).observe($('canvas'));
  const fit = () => {
    const bounds = pins.getBounds().extend(routes.getBounds());
    if (bounds.isValid()) map.fitBounds(bounds,{padding:[36,36],maxZoom:16});
  };
  $('fit').onclick = fit;

  const expandBtn = $('expandMap');
  if (expandBtn) {
    expandBtn.onclick = () => {
      const expanded = $('geo').classList.toggle('expanded');
      expandBtn.setAttribute('aria-pressed', String(expanded));
      expandBtn.textContent = expanded ? 'Обычно' : 'Крупнее';
      setTimeout(() => { map.invalidateSize(); fit(); }, 60);
    };
  }

  map.on('click',e=>{
    if (!picked || !picked.isConnected || picked.disabled || $('inputs').disabled) return;
    picked.value = e.latlng.lat.toFixed(6)+', '+e.latlng.lng.toFixed(6);
    picked.dispatchEvent(new Event('input',{bubbles:true}));
    picked.dispatchEvent(new Event('change'));
  });

  function pin(s,tag,color,subtitle='') {
    if (!s) return;
    const node = el('span',tag,'pin');
    node.style.backgroundColor = color;
    const tip = el('span', subtitle ? s.name + ' · ' + subtitle : s.name);
    L.marker([s.lat,s.lon],{icon:L.divIcon({html:node,className:'point',iconSize:[30,30],iconAnchor:[15,15]})})
      .bindTooltip(tip,{direction:'top',offset:[0,-12]}).addTo(pins);
  }

  function clear() {
    casings.clearLayers(); routes.clearLayers(); stopsLayer.clearLayers(); pins.clearLayers();
    $('reverse').hidden = true;
  }

  function show(row,group,back=returning && !!row.back.length) {
    clear();
    returning = back;
    picked = null;
    $('mapHelp').textContent = back ? 'Со встречи к точкам возврата' : 'От участников к месту встречи';
    const isDark = document.documentElement.classList.contains('dark');
    const haloColor = isDark ? '#101916' : '#ffffff';
    $('reverse').hidden = !row.back.length;
    $('reverse').textContent = back ? 'Туда':'Обратно';
    $('reverse').onclick = () => show(row,group,!back);
    const seenStops = new Set();
    group.forEach((p,i)=>{
      const tone = getComputedStyle(p.row.querySelector('.mark')).backgroundColor;
      const endpoint = stops.get(back && p.back || p.origin);
      pin(endpoint, letter(p.index), tone, p.name || 'Участник ' + letter(p.index));
      const trip = (back ? row.back : row.out)[i];
      if (!trip) return;
      for (const leg of trip.legs) {
        const line = decodeLine(leg.geometry);
        if (!line.length) continue;
        const walk = leg.mode === 'WALK';
        L.polyline(line,{
          color: haloColor,
          weight: walk ? 6.5 : 8,
          opacity: walk ? 0.8 : 0.92,
          lineCap: 'round',
          lineJoin: 'round',
          interactive: false
        }).addTo(casings);
        L.polyline(line,{
          color: tone,
          weight: walk ? 3.5 : 4.6,
          dashArray: walk ? '3 7' : null,
          opacity: 0.95,
          lineCap: 'round',
          lineJoin: 'round'
        }).bindTooltip(el('span', ride(leg) + (leg.origin && leg.destination && !walk ? ' · ' + leg.origin + ' → ' + leg.destination : '')))
          .addTo(routes);
        if (!walk && line.length >= 2) {
          for (const [pt, stName] of [[line[0], leg.origin], [line[line.length - 1], leg.destination]]) {
            const key = pt[0].toFixed(4) + ',' + pt[1].toFixed(4) + ':' + i;
            if (seenStops.has(key)) continue;
            seenStops.add(key);
            L.circleMarker(pt, {
              radius: 4.5,
              color: tone,
              weight: 2.2,
              fillColor: haloColor,
              fillOpacity: 1
            }).bindTooltip(el('span', (stName || '') + ' · ' + ride(leg))).addTo(stopsLayer);
          }
        }
      }
    });
    pin(stops.get(row.place),'★','#184e40','Место встречи');
    fit();
  }

  return {show,unselect() {
    picked = null;
    $('mapHelp').textContent = 'Выберите поле и укажите точку на карте.';
  },clear() {
    clear();
    returning = false;
    if (!picked || !picked.isConnected || picked.disabled) $('mapHelp').textContent = 'Выберите поле и укажите точку на карте.';
  },select(input,title) {
    picked = input;
    $('mapHelp').textContent = 'Щелчок по карте заполнит поле «'+title+'».';
  }, preview(s) {
    clear(); pin(s,'●','#184e40'); map.setView([s.lat,s.lon],16);
  }};
}
