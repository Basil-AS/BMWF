'use strict';

// Place IDs are meaningful only in their own network. Check stop labels on reuse.
const slots = {home:'Дом', work:'Работа', study:'Учёба'};
const bookKey = () => 'bmwf.contacts.v1.' + network.source + (network.streets ? '.map' : '.stops');
function loadBook() {
  const list = JSON.parse(localStorage.getItem(bookKey()) || '[]');
  if (!Array.isArray(list) || list.some(c => !c || typeof c.name !== 'string' || !c.points ||
    !Object.values(c.points).every(p => p && typeof p.id === 'string' && typeof p.name === 'string'))) {
    throw Error('Некорректный формат контактов.');
  }
  return list;
}
function pointFor(input) {
  if (!input.value.trim()) return null;
  const id = read(input.parentElement);
  return {id, name:stops.get(id).name};
}
function fillPoint(input, point) {
  input.cancelHints?.();
  input.setCustomValidity('');
  delete input.dataset.key;
  input.value = '';
  if (!point) return;
  const coord = network.streets && coordinates(point.id);
  if (coord) stops.set(point.id, {...coord, name:point.name});
  const stop = stops.get(point.id);
  if (!stop || (!coord && point.name !== stop.name)) {
    input.value = point.name;
    input.setCustomValidity('Остановка изменилась. Выберите её заново.');
    return;
  }
  input.value = network.streets ? point.name : stop.label;
  input.dataset.key = point.id;
}

function contactHeader(row, fields) {
  const name = el('input',undefined,'nickname');
  name.placeholder = 'Имя';
  name.autocomplete = 'off';
  name.maxLength = 40;
  name.ariaLabel = 'Имя участника';
  const open = el('button','Контакты','openBook');
  open.type = 'button';
  open.onclick = () => editContact(row);
  row.append(name, open);
  for (const key of ['origin','back']) {
    const box = fields.querySelector('.'+key);
    const input = box.querySelector('input');
    const choices = el('div',undefined,'presets');
    box.after(choices);
    input.addEventListener('input', () => markSlot(choices, ''));
    input.addEventListener('picked', () => markSlot(choices, ''));
  }
}
function markSlot(choices, key) {
  for (const btn of choices.children) btn.setAttribute('aria-pressed',String(btn.dataset.slot === key));
}
function applyProfile(row, profile) {
  atlas?.unselect();
  row.profile = profile;
  row.querySelector('.nickname').value = profile.name;
  for (const key of ['origin','back']) {
    const box = row.querySelector('.'+key);
    const choices = box.nextElementSibling;
    const input = box.querySelector('input');
    choices.replaceChildren();
    function pick(slot) {
      fillPoint(input,profile.points[slot]);
      markSlot(choices,slot);
      const point = profile.points[slot];
      atlas?.select(input,(row.querySelector('.nickname').value.trim() || row.querySelector('.mark').textContent)+(key==='back' ? ' · Куда обратно' : ' · Откуда'));
      invalidate();
      if (point && input.validity.valid) atlas?.preview(stops.get(point.id));
    }
    const items = Object.entries(slots).filter(([id])=>profile.points[id]);
    if (key==='back') items.push(['same','К старту']);
    for (const [id,label] of items) {
      const btn = el('button',label);
      btn.type = 'button';
      btn.dataset.slot = id;
      btn.onclick = () => pick(id);
      choices.append(btn);
    }
    const selected = profile[key];
    fillPoint(input,profile.points[selected]);
    markSlot(choices,selected);
  }
  controls();
  invalidate();
}

function editContact(row) {
  const dialog = $('contacts'), list = $('contactList');
  const error = $('bookError');
  error.textContent = '';
  let book, snapshot;
  try {
    book = loadBook();
    snapshot = JSON.stringify(book);
  } catch {
    book = [];
    error.textContent = 'Хранилище недоступно. Можно выбрать точки без сохранения.';
  }
  function persist(updated) {
    try {
      if (!snapshot) return false;
      if (JSON.stringify(loadBook()) !== snapshot) {
        error.textContent = 'Контакты изменились в другой вкладке. Откройте список заново.';
        return false;
      }
      localStorage.setItem(bookKey(),JSON.stringify(updated));
      return true;
    } catch {
      error.textContent = 'Не удалось записать контакты. Можно выбрать без сохранения.';
      return false;
    }
  }
  list.replaceChildren(new Option('＋ Новый контакт',''));
  book.forEach((c,i) => list.add(new Option(c.name,String(i))));
  const match = book.findIndex(c=>c.id === row.profile?.id);
  if (match >= 0) list.value = String(match);
  const fields = {};
  $('savedPoints').replaceChildren();
  let explicitBack = false;
  $('toSlot').onchange = () => { explicitBack = true; };
  function updateSlots() {
    const filled = Object.keys(slots).filter(k=>fields[k].value.trim());
    for (const select of [$('fromSlot'),$('toSlot')]) {
      const previous = select.value;
      select.replaceChildren(...filled.map(k=>new Option(slots[k],k)));
      if (select === $('toSlot')) select.add(new Option('К старту','same'));
      if ([...select.options].some(o=>o.value===previous)) select.value = previous;
      if (select === $('toSlot') && !explicitBack && filled.includes('home')) select.value = 'home';
      select.disabled = !filled.length;
    }
  }
  for (const [slot,title] of Object.entries(slots)) {
    const wrap = field(title);
    const input = wrap.querySelector('input');
    fields[slot] = input;
    input.id = 'contact-'+slot;
    input.required = false;
    input.addEventListener('input',updateSlots);
    input.addEventListener('picked',updateSlots);
    $('savedPoints').append(wrap);
  }
  function display(prefill=false) {
    const record = book[list.value];
    explicitBack = !!record;
    if (snapshot) error.textContent = '';
    $('deleteContact').hidden = !record;
    $('saveContact').disabled = $('deleteContact').disabled = !snapshot;
    $('contactName').value = record?.name ?? (prefill ? row.querySelector('.nickname').value : '');
    const points = {...record?.points};
    if (!record && prefill) {
      for (const key of ['back','origin']) {
        const input = row.querySelector('.'+key+' input');
        if (input.disabled) continue;
        const point = network.streets ? coordinates(input.value) || stops.get(input.dataset.key) : labels.get(input.value);
        if (!point) continue;
        if (!points.home) points.home = point;
        else if (points.home.id !== point.id) points.work = point;
      }
    }
    for (const key of Object.keys(slots)) fillPoint(fields[key],points[key]);
    $('fromSlot').replaceChildren();
    $('toSlot').replaceChildren();
    updateSlots();
    $('fromSlot').value = record?.origin || (points.work ? 'work' : $('fromSlot').value);
    $('toSlot').value = record?.back || (points.home ? 'home' : 'same');
  }
  list.onchange = () => display();
  dialog.onclose = () => {
    if (dialog.open) return;
    for (const input of Object.values(fields)) input.cancelHints?.();
    $('savedPoints').replaceChildren();
    $('contactName').value = '';
    list.replaceChildren();
  };
  $('closeBook').onclick = () => dialog.close();
  $('deleteContact').onclick = () => {
    const record = book[list.value];
    if (!record || !confirm('Удалить контакт «'+record.name+'» из браузера?')) return;
    if (!persist(book.filter(c=>c.id!==record.id))) return;
    for (const item of $('people').children) {
      if (item.profile?.id !== record.id) continue;
      delete item.profile;
      for (const choices of item.querySelectorAll('.presets')) choices.replaceChildren();
    }
    dialog.close();
  };
  function apply(save) {
    const name = $('contactName').value.trim();
    if (!name) { error.textContent = 'Введите имя.'; return; }
    const points = {};
    try {
      for (const key of Object.keys(slots)) {
        const p = pointFor(fields[key]);
        if (p) points[key] = p;
      }
    } catch (e) { error.textContent = e.message; return; }
    if (!points[$('fromSlot').value]) { error.textContent = 'Добавьте место выезда.'; return; }
    const id = book[list.value]?.id || Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-');
    const profile = {id,name,points,origin:$('fromSlot').value,back:$('toSlot').value};
    if (save) {
      const updated = book.slice();
      updated[list.value === '' ? updated.length : Number(list.value)] = profile;
      if (!persist(updated)) return;
    }
    dialog.close();
    applyProfile(row,profile);
  }
  $('contactEditor').onsubmit = e => { e.preventDefault(); apply(true); };
  $('applyContact').onclick = () => apply(false);
  display(true);
  dialog.showModal();
  (book.length ? list : $('contactName')).focus();
}
