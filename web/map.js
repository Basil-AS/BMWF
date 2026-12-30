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

async function makeMap(local) {
  const css = el('link');
  css.rel = 'stylesheet';
  css.href = '/leaflet.css';
  const js = el('script');
  js.src = '/leaflet.js';
  await Promise.all([css,js].map(asset => new Promise((ok,fail) => {
    asset.onload = ok; asset.onerror = fail; document.head.append(asset);
  })));
  $('geo').hidden = false;
  const map = L.map('canvas',{preferCanvas:true,minZoom:6,maxZoom:19}).setView([55.75,37.62],11);
  map.attributionControl.setPrefix(false);
  map.attributionControl.addAttribution('<a href="https://www.openstreetmap.org/copyright">© OpenStreetMap contributors</a>');
  const background = L.layerGroup().addTo(map);
  const routes = L.featureGroup().addTo(map);
  const pins = L.featureGroup().addTo(map);
  let picked, timer, seq = 0;
  const colors = {river:'#83bad7',canal:'#83bad7',rail:'#b9b2b4',subway:'#a5aca9',
    motorway:'#d8ae6f',trunk:'#d8ae6f',primary:'#dec69b',secondary:'#dfceb4'};
  const canvas = L.canvas({padding:0.25});
  map.createPane('base').style.zIndex = '240';
  canvas.options.pane = 'base';
  async function loadBase(id) {
    const zoom = map.getZoom(), b = map.getBounds();
    try {
      const rows = await post('/viewport',{zoom,bounds:[b.getWest(),b.getSouth(),b.getEast(),b.getNorth()]});
      if (id !== seq) return;
      background.clearLayers();
      const names = new Set(), occupied = [];
      const grouped = new Map();
      for (const [kind,name,line] of rows) {
        const path = line.map(([x,y])=>[y,x]);
        if (!grouped.has(kind)) grouped.set(kind,[]);
        grouped.get(kind).push(path);
        if (!name || names.has(name) || names.size >= 24 || zoom < 10) continue;
        const center = path[Math.floor(path.length/2)];
        const p = map.latLngToContainerPoint(center);
        if (occupied.some(q=>Math.abs(p.x-q.x)<150 && Math.abs(p.y-q.y)<28)) continue;
        if (!b.contains(center)) continue;
        occupied.push(p); names.add(name);
        L.marker(center,{icon:L.divIcon({className:'road',html:el('span',name),iconSize:[148,18]}),
          interactive:false,keyboard:false,zIndexOffset:-1500}).addTo(background);
      }
      for (const [kind,lines] of grouped) {
        L.polyline(lines,{color:colors[kind] || '#cdd5ca',renderer:canvas,
          weight:kind==='river'? 6 : colors[kind]? 2.4 : 1.2,interactive:false}).addTo(background);
      }
    } catch { if (id===seq) $('tileNotice').textContent='Не удалось загрузить локальные улицы.'; }
  }
  function refresh() {
    clearTimeout(timer);
    const id = ++seq;
    timer = setTimeout(()=>loadBase(id),140);
  }
  if (local) { map.on("zoomstart",()=>{ ++seq; background.clearLayers(); }); map.on('moveend',refresh); refresh(); }
  else {
    $('tiles').hidden = false;
    $('tileNotice').textContent = 'Для локальных улиц установите osmium-tool. Сетевая подложка передаёт область просмотра OpenStreetMap.';
    $('tiles').onclick = () => {
      L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',{maxZoom:19}).addTo(map);
      $('tiles').hidden = true;
      $('tileNotice').textContent='Включена сетевая подложка OpenStreetMap.';
    };
  }
  new ResizeObserver(()=>map.invalidateSize()).observe($('canvas'));
  const fit = () => {
    const bounds = pins.getBounds().extend(routes.getBounds());
    if (bounds.isValid()) map.fitBounds(bounds,{padding:[34,34],maxZoom:16});
  };
  $('fit').onclick = fit;
  map.on('click',e=>{
    if (!picked || !picked.isConnected || picked.disabled || $('inputs').disabled) return;
    picked.value = e.latlng.lat.toFixed(6)+', '+e.latlng.lng.toFixed(6);
    picked.dispatchEvent(new Event('input',{bubbles:true}));
    picked.dispatchEvent(new Event('change'));
  });
  function pin(s,tag,color) {
    if (!s) return;
    const node=el('span',tag,'pin');
    node.style.backgroundColor=color;
    L.marker([s.lat,s.lon],{icon:L.divIcon({html:node,className:'point',iconSize:[28,28]})})
      .bindTooltip(el('span',s.name)).addTo(pins);
  }
  function clear() {
    routes.clearLayers(); pins.clearLayers();
    $('reverse').hidden = true;
  }
  function show(row,group,back=false) {
    clear();
    $('reverse').hidden = !row.back.length;
    $('reverse').textContent = back ? 'Туда':'Обратно';
    $('reverse').onclick = () => show(row,group,!back);
    group.forEach((p,i)=>{
      const tone = getComputedStyle(p.row.querySelector('.mark')).backgroundColor;
      pin(stops.get(back && p.back || p.origin),letter(p.index),tone);
      for (const leg of (back ? row.back : row.out)[i].legs) {
        const line = decodeLine(leg.geometry);
        if (!line.length) continue;
        const walk = leg.mode==='WALK';
        L.polyline(line,{color:tone,weight:walk?4:5,dashArray:walk?'4 6':null,opacity:.83})
          .bindTooltip(el('span',ride(leg))).addTo(routes);
      }
    });
    pin(stops.get(row.place),'★','#184e40');
    fit();
  }
  return {show,clear,select(input,title) {
    picked = input;
    $('mapHelp').textContent = 'Щелчок по карте заполнит поле «'+title+'».';
  }, preview(s) {
    clear(); pin(s,'●','#184e40'); map.setView([s.lat,s.lon],16);
  }};
}
