const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const base='http://127.0.0.1:8002';
const root=path.resolve(__dirname,'..');
for (const folder of ['output','reports']) fs.mkdirSync(path.join(root,folder),{recursive:true});

(async()=>{
  const browser=await chromium.launch({channel:'chrome',headless:true,args:['--enable-unsafe-swiftshader']});
  const page=await browser.newPage({viewport:{width:1440,height:900}});
  const errors=[];
  page.setDefaultTimeout(13000);
  page.on('pageerror',err=>{errors.push(err.message);console.error(err.message)});
  page.on('console',e=>{if(e.type()==='error'){errors.push(e.text()); console.error(e.text().slice(0,1100))}});
  const click=sel=>page.locator(sel).click();
  const tool=name=>click('[data-tool='+name+']');
  const text=sel=>page.locator(sel).innerText();
  const shot=async name=>{
    await page.waitForTimeout(200);
    await page.screenshot({path:path.join(root,'output','lab-'+name+'.png'),fullPage:true});
    console.log(name);
  };
  const report={};
  try{
    const list=await (await page.request.get(base+'/api/sessions')).json();
    const session=list.find(s=>s.title.startsWith('中心通孔板 ·'));
    const bucket=list.find(s=>s.title.startsWith('圆台收纳桶 ·'));
    assert(session && bucket,'Run python demo_graphics.py first');
    await page.addInitScript(s=>localStorage.setItem('cad-session',s),session.id);
    await page.goto(base,{waitUntil:'networkidle'});
    await page.waitForSelector('#stats dd');
    if(!(await text('#version-badge')).includes('v0002')){
      await click('#tab-history');
      await page.locator('.history-item').filter({hasText:'v0002'}).click();
    }
    await page.waitForFunction(()=>document.querySelector('#version-badge').textContent.includes('v0002'));
    await tool('mesh');
    await shot('mesh');
    report.defaultMesh=await text('#stats');
    assert.match(report.defaultMesh,/520/);
    assert.match(report.defaultMesh,/1.30187/);
    for(const [level,count] of [[0,'80'],[1,'144'],[2,'268'],[4,'1,024'],[5,'2,028'],[3,'520']]){
      await page.locator('#quality').evaluate((node,n)=>{node.value=n;node.dispatchEvent(new Event('input'));},level);
      await page.waitForFunction(c=>document.querySelector('#stats dd').textContent===c,count,{timeout:90000});
      if(level===0) {
        const download=page.waitForEvent('download');
        await click('#mesh-link');
        assert.equal(fs.statSync(await (await download).path()).size,4084);
      }
    }
    await tool('light');
    for (const shader of ['lambert','blinn','normals']){
      await page.selectOption('#shader',shader);
      if(shader==='normals') await click('#vectors');
      await shot(shader);
    }
    await click('#vectors');
    await page.selectOption('#shader','blinn');
    await tool('cut');
    await click('[data-axis=y]');
    await shot('longitudinal');
    report.longitudinal=await text('#slice-info');
    assert.match(report.longitudinal,/1,000/);
    await click('[data-axis=z]');
    await shot('section');
    report.horizontal=await text('#slice-info');
    assert.match(report.horizontal,/9,285\.97/);
    await click('#flip'); await click('#cut-enable');
    await tool('view');
    await click('[data-proj=orthographic]');
    await click('#multi');
    await shot('quad');
    await click('[data-view=top]');
    await tool('measure');
    const box=await page.locator('#canvas-host').boundingBox();
    const scale=Math.min(box.width,box.height)/(2*1.14*Math.hypot(60,40,5));
    for(const x of [0.8,-0.8])await page.mouse.click(box.x+box.width/2+x*60*scale,box.y+box.height/2);
    report.measure=await text('#length');
    assert(Math.abs(parseFloat(report.measure)-96)<1,report.measure);
    await shot('measure');
    await click('#clear-measure');
    await click('#reset-view');
    await tool('compare');
    await click('#diff');
    await page.waitForSelector('#volumes dd',{timeout:90000});
    report.diff=await text('#volumes');
    assert.match(report.diff,/2,010\.619/);
    await shot('diff');
    await click('#only-changes');
    await shot('ring');
    await click('#diff');
    await page.selectOption('#sessions',bucket.id);
    await page.waitForFunction(()=>document.querySelector('#model-title').textContent.startsWith('圆台收纳桶'));
    await tool('light');await page.selectOption('#shader','pbr');
    await tool('cut');await click('[data-axis=y]');
    report.bucket=await text('#slice-info');
    assert.match(report.bucket,/mm²/);
    await shot('bucket');
    await tool('compare');await click('#diff');
    await page.waitForSelector('#volumes dd',{timeout:90000});
    report.bucketDiff=await text('#volumes');
    assert.match(report.bucketDiff,/412,412\.576/);
    await shot('bucket-diff');
    await click('#diff');
    await page.setViewportSize({width:390,height:844});
    await tool('cut');
    await click('[data-axis=x]');
    await shot('mobile');
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    assert.deepEqual(errors,[]);
    fs.writeFileSync(path.join(root,'reports','graphics.json'),JSON.stringify(report,null,2));
    console.log('PASS',report);
  } catch(e) {
    await shot('failure');throw e;
  } finally {await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
