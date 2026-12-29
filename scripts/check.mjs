import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { Script } from 'node:vm';

const read = path => readFileSync(path, 'utf8');
const files = new Set(execFileSync('git', ['ls-files', '-z'], { encoding: 'utf8' }).split('\0').filter(Boolean));
const version = read('VERSION').trim();
assert.match(version, /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/);
assert.equal(read('VERSION'), version + '\n');
const versions = [...read('CHANGELOG.md').matchAll(/^## (\S+)$/gm)].map(m => m[1]);
assert.equal(versions[0], version);
for (let i = 1; i < versions.length; i++) {
  const prev = versions[i].split('.').map(Number);
  const next = versions[i - 1].split('.').map(Number);
  const pos = next.findIndex((v, k) => v !== prev[k]);
  assert.ok(pos >= 0 && next[pos] > prev[pos], 'Проверьте порядок версий');
}

const html = read('FairMeetingPoint_Yandex.html');
const ids = [...html.matchAll(/\sid="([^"]+)"/g)].map(m => m[1]).filter(x => !x.includes('$'));
assert.equal(new Set(ids).size, ids.length, 'Повторяющийся id');
const inline = html.match(/<script>([\s\S]*?)<\/script>/)[1];
new Script(inline);
new Script(read('sub/yandex_scraper_inject.js'));
for (const [, id] of inline.matchAll(/\$\('([^']+)'\)/g)) {
  assert.ok(ids.includes(id), 'Нет элемента #' + id);
}
let count = 0;
for (const file of files) {
  if (file.endsWith('.json')) JSON.parse(read(file));
  if (!file.endsWith('.md')) continue;
  const md = read(file);
  assert.equal((md.match(/^```/gm) || []).length % 2, 0, file);
  for (const [, href] of md.matchAll(/\]\(([^)\s]+)\)/g)) {
    if (/^(https?:|#)/.test(href)) continue;
    const target = join(dirname(file), href.split('#')[0]);
    assert.ok(files.has(target), file + ' → ' + href);
    count++;
  }
}
console.log('OK — версия ' + version + ', HTML, JavaScript, JSON, локальные ссылки: ' + count);
