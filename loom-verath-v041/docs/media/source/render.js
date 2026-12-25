// node render.js DATA VIDEO OUTDIR [stills t1,t2,...]   Draws the frames of one video with 3 browser pages.
const {chromium} = require('playwright'), fs = require('fs'), path = require('path');
const [, , dataFile, video, out, mode, list] = process.argv, FPS = 30, PAGES = 3;
(async () => {
  fs.mkdirSync(out, {recursive: true});
  const data = JSON.parse(fs.readFileSync(dataFile, 'utf8')), browser = await chromium.launch();
  const open = async () => {
    const page = await browser.newPage({viewport: {width: 1920, height: 1080}});
    page.on('pageerror', e => { console.error(String(e)); process.exit(1); });
    await page.goto('file://' + path.join(__dirname, 'stage.html'));
    return [page, await page.evaluate(([d, v]) => build(d, v), [data, video])];
  };
  const [page, plan] = await open();
  fs.writeFileSync(path.join(out, 'plan.json'), JSON.stringify(plan));
  if (mode === 'stills') {
    for (const t of list.split(',').map(Number)) { await page.evaluate(t => draw(t), t); await page.screenshot({path: path.join(out, `still-${t.toFixed(1).padStart(6, '0')}.png`)}); }
  } else {
    const count = Math.ceil(plan.total * FPS), keep = [];
    let last = null;
    for (let f = 0; f < count; f++) { const key = await page.evaluate(t => draw(t), f / FPS); if (key !== last) keep.push(f); last = key; }
    console.log(`${count} frames, ${keep.length} different`);
    const pages = [page]; while (pages.length < PAGES) pages.push((await open())[0]);
    let next = 0;
    await Promise.all(pages.map(async p => { while (next < keep.length) { const f = keep[next++]; await p.evaluate(t => draw(t), f / FPS); await p.screenshot({path: path.join(out, `${f}.jpg`), type: 'jpeg', quality: 94}); } }));
    fs.writeFileSync(path.join(out, 'frames.txt'), 'ffconcat version 1.0\n' + keep.map((f, i) => `file ${f}.jpg\nduration ${((keep[i + 1] ?? count) - f) / FPS}`).join('\n') + `\nfile ${keep.at(-1)}.jpg\n`);
  }
  await browser.close();
})();
