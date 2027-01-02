import { chromium } from 'playwright-core';
import { spawn } from 'node:child_process';
import assert from 'node:assert/strict';
import { once } from 'node:events';

const server = spawn('python3', ['app.py', '--port', '0'], {stdio:['ignore','pipe','inherit']});
let browser;
try {
  const url = await new Promise((resolve,reject) => {
    const timer = setTimeout(()=>reject(Error('MOTIS startup timeout')),150000);
    server.stdout.setEncoding('utf8');
    server.stdout.on('data', chunk => {
      const match = chunk.match(/http:\/\/localhost:\d+/);
      if (match) { clearTimeout(timer); resolve(match[0]); }
    });
    server.on('exit',code=>{ clearTimeout(timer); reject(Error('Local server exited '+code)); });
  });
  browser = await chromium.launch({executablePath:process.env.CHROME || '/usr/bin/google-chrome'});
  for (const width of [390,1280]) {
    const page = await browser.newPage({viewport:{width,height:850}});
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('console', e => { if (e.type()==='error') errors.push(e.text()); });
    await page.goto(url);
    const search = async () => {
      const response = page.waitForResponse(r=>r.url().endsWith('/search'));
      await page.click('#submit');
      const payload = await (await response).json();
      await page.waitForSelector('#inputs:not(:disabled)');
      return payload;
    };
    await page.waitForSelector('#answer:not([hidden])');
    assert.match(await page.innerText('#winner'), /Центр/);
    assert.match(await page.innerText('#count'), /Все варианты проверены/);
    assert.equal(await page.isVisible('#deltaBox'), true);
    assert.equal(await page.locator('.trip').count(), 3);
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth));
    if (await page.isVisible('#toggleAll')) {
      let extraCalls = 0;
      const counterFn = r => { if (r.url().endsWith('/search')) extraCalls++; };
      page.on('request', counterFn);
      const beforeCount = await page.locator('.choice').count();
      await page.click('#toggleAll');
      assert.ok(await page.locator('.choice').count() > beforeCount);
      assert.ok(await page.locator('.choice.dominated').count() >= 1);
      assert.equal(extraCalls, 0);
      await page.click('#toggleAll');
      page.off('request', counterFn);
    }
    await page.selectOption('#metric', 'range');
    assert.equal(await page.isVisible('#deltaBox'), false);
    const rangeData = await search();
    assert.equal(rangeData.metric, 'range');
    assert.ok(rangeData.results.some(r => Array.isArray(r.equalityExtra)));
    assert.match(await page.innerText('#options'), /Доплата за равенство/);
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth));
    await page.selectOption('#metric', 'balance');
    assert.equal(await page.isVisible('#deltaBox'), true);
    await search();
    await page.locator('.choice').nth(1).click();
    assert.match(await page.innerText('#rank'), /2/);
    await page.click('#theme');
    await page.click('label:has([value="arrive"])');
    await page.check('#return');
    await page.click('summary');
    await page.fill('#places input', 'Центр · 2');
    await page.fill('#people .person:first-child label:nth-child(2) input', 'Сад · 8');
    const exact = await search();
    assert.equal(exact.checked,1);
    assert.equal(exact.results[0].back[0].legs.at(-1).destination,'Сад');
    const timeVal = await page.inputValue('#time');
    assert.match(timeVal, /^\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}$/);
    assert.match(await page.innerText('#windowInfo'), /\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}/);
    const [euroDay, euroClock] = timeVal.split(' ');
    const [dd, mm, yyyy] = euroDay.split('.');
    const deadline = Date.parse(`${yyyy}-${mm}-${dd}T${euroClock}:00+03:00`)/1000;
    assert.ok(exact.results[0].out.every(r=>r.end <= deadline));
    await page.uncheck('#people .person:last-child input[type=checkbox]');
    assert.equal(await page.isVisible('#answer'), false);
    assert.equal((await search()).results[0].costs.length,2);
    await page.uncheck('#return');
    await page.click('label:has([value="depart"])');
    await page.fill('#time',`${euroDay} 02:00`);
    assert.equal((await search()).results.length,0);
    assert.match(await page.innerText('#status'),/нет подходящей/);
    assert.deepEqual(errors,[]);
    await page.close();
    console.log('OK — MOTIS, прибытие, возврат, формат дат ДД.ММ.ГГГГ, исключение участника, ширина '+width);
  }
} finally {
  await browser?.close();
  if (server.exitCode === null) {
    const ended = once(server,'exit');
    server.kill('SIGINT');
    await ended;
  }
}
