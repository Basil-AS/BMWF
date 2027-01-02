import { chromium } from 'playwright-core';
import assert from 'node:assert/strict';
import { spawn, execFileSync } from 'node:child_process';
import { once } from 'node:events';
import { mkdtempSync, writeFileSync, rmSync, cpSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const cwd=mkdtempSync(join(tmpdir(),'bmwf-test-'));
let browser, server;
try {
  for (const f of ['web','app.py','planner.py','venues.py','network_data.py','region.py','streets.py'])
    cpSync(f,join(cwd,f),{recursive:true});
  const nodes = Array.from({length:85},(_,i)=>
    '<node id="'+(i+1)+'" lat="40.0300" lon="'+(9.998+i/1000).toFixed(4)+'" version="1">'+
    (i===0?'<tag k="addr:street" v="Учебная улица"/><tag k="addr:housenumber" v="42"/>':i===84?'<tag k="amenity" v="cafe"/><tag k="name" v="Учебное кафе"/><tag k="opening_hours" v="24/7"/>':'')+'</node>');
  const xml='<osm version="0.6">'+nodes.join('')+
    nodes.slice(1).map((_,i)=>'<way id="'+(i+1)+'" version="1"><nd ref="'+(i+1)+'"/><nd ref="'+(i+2)+'"/>'+
      '<tag k="highway" v="residential"/><tag k="name" v="Учебная улица"/></way>').join('')+'</osm>';
  writeFileSync(join(cwd,'test.osm'),xml);
  execFileSync('osmium',['cat','test.osm','-o','test.osm.pbf'],{cwd});
  server=spawn('python3',['app.py','--port','0','--osm','test.osm.pbf','--motis',
    join(process.cwd(),'.bmwf','motis')],{cwd,stdio:['ignore','pipe','inherit']});
  const url=await new Promise((ok,fail)=>{
    const timer=setTimeout(()=>fail(Error('MOTIS startup timeout')),90000);
    server.stdout.on('data',chunk=>{
      const match=String(chunk).match(/http:\/\/localhost:\d+/);
      if (match) {clearTimeout(timer);ok(match[0]);}
    });
    server.on('exit',code=>{clearTimeout(timer);fail(Error('Local server exited '+code));});
  });
  browser=await chromium.launch({executablePath:process.env.CHROME || '/usr/bin/google-chrome'});
  const page=await browser.newPage({viewport:{width:390,height:844}});
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.on('console',e=>{if(e.type()==='error') errors.push(e.text());});
  page.on('request',r=>{if(!r.url().startsWith(url+'/')&&!r.url().startsWith('data:')) errors.push('external');});
  await page.goto(url);
  await page.waitForSelector('#inputs:not(:disabled)');
  assert.match(await page.inputValue('#time'), /^\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}$/);
  assert.equal(await page.locator('#mapModes [data-layer="offline"]').getAttribute('aria-pressed'), 'true');
  await page.click('#expandMap');
  assert.equal(await page.locator('#expandMap').getAttribute('aria-pressed'), 'true');
  await page.click('#expandMap');
  await page.click('[aria-label="Удалить участника"]');
  const start=page.locator('#people label input:visible').first();
  await start.fill('Учебная улица 42');
  await page.locator('.suggest button').first().click();
  const person=page.locator('#people .person').first();
  await person.locator('.openBook').click();
  await page.fill('#contactName','Участник карты');
  await page.fill('#contact-study','40.0300, 10.001');
  await page.selectOption('#fromSlot','study');
  await page.selectOption('#toSlot','home');
  await page.click('#saveContact');
  await page.waitForSelector('#contacts',{state:'hidden'});
  assert.equal(await start.inputValue(),'40.0300, 10.001');
  await person.locator('.origin + .presets [data-slot=home]').click();
  assert.ok(await start.getAttribute('data-key'));
  await page.click('#manual summary');
  await page.fill('#places input','40.0300, 10.082');
  await page.check('#return');
  assert.match(await page.inputValue('#backTime'), /^\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}$/);
  const payload=page.waitForResponse(r=>r.url().endsWith('/search'));
  await page.click('#submit');
  const result=(await (await payload).json()).results[0];
  assert.ok(result);
  for (const trip of [result.out[0],result.back[0]]) {
    assert.deepEqual(trip.legs.map(l=>l.mode),['WALK','SUBWAY','WALK']);
    assert.ok(trip.legs.every(l=>l.geometry?.points));
  }
  await page.click('#reverse');
  await page.click('#pin');
  assert.equal(await page.innerText('#reverse'),'Туда');
  assert.match(await page.innerText('#routes'),/Участник карты/);
  await page.waitForSelector('#canvas canvas');
  await page.click('#manual summary');
  await page.selectOption('#category','coffee');
  await page.check('#openOnly');
  await page.check('#personal');
  await page.fill('#duration','30');
  const venues=page.waitForResponse(r=>r.url().endsWith('/search'));
  await page.click('#submit');
  const pick=(await (await venues).json()).results[0];
  assert.equal(pick.venue.name,'Учебное кафе');
  assert.equal(pick.opening,'open');
  await page.waitForSelector('#answer:not([hidden])');
  assert.match(await page.innerText('#winner'), /Учебное кафе/);
  assert.match(await page.innerText('#windowInfo'), /\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}/);
  const overflow=await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth ? [] :
    [...document.querySelectorAll('main,form,fieldset,section,article,button,label,input,select,p,h2,small')]
      .filter(e=>e.getBoundingClientRect().right>innerWidth)
      .map(e=>[e.id || e.tagName,Math.ceil(e.getBoundingClientRect().right)]));
  assert.deepEqual(overflow,[]);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth));
  await page.setViewportSize({width:1920,height:1080});
  assert.ok((await page.locator('#canvas').boundingBox()).width > 1400);
  assert.ok((await page.locator('#form').boundingBox()).width < 360);
  assert.ok(await page.evaluate(()=>document.querySelector('#options').getBoundingClientRect().top <
    document.querySelector('#routes').getBoundingClientRect().top));
  await page.setViewportSize({width:390,height:844});
  await start.focus();
  await page.locator('#canvas').click({position:{x:130,y:125}});
  assert.match(await start.inputValue(),/^\d+\.\d+, /);
  assert.equal(await page.isVisible('#answer'),false);
  assert.deepEqual(errors,[]);
  console.log('OK — address, street access, return, map controls, DD.MM.YYYY, no external browser requests');
} finally {
  await browser?.close();
  if (server && server.exitCode===null) {
    const ended=once(server,'exit');
    server.kill('SIGINT');
    await ended;
  }
  rmSync(cwd,{recursive:true,force:true});
}
