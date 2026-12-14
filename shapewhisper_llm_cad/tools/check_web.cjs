// Browser verification uses a workspace-local playwright-core and installed Chrome.
// Pass --live explicitly to send two real modeling requests through the UI.
const {chromium} = require('playwright-core');
const fs = require('fs');
const path = require('path');
const assert = require('assert');
const root = path.resolve(__dirname, '..');
const live = process.argv.includes('--live');
const base = 'http://127.0.0.1:8002';

for (const folder of ['output','reports']) fs.mkdirSync(path.join(root,folder),{recursive:true});

(async () => {
  const browser = await chromium.launch({
    channel:'chrome', headless:true,
    args:['--no-first-run','--disable-gpu-sandbox','--enable-unsafe-swiftshader'],
  });
  const page = await browser.newPage({viewport:{width:1500,height:950},deviceScaleFactor:1});
  const errors=[]; page.on('pageerror', error => errors.push(error.message));
  const report={status:'running',live,checks:[],jobs:[],checked_at_utc:new Date().toISOString()};
  try {
    await page.goto(base,{waitUntil:'networkidle'});
    await page.waitForSelector('#canvas-host canvas');
    await page.waitForFunction(()=>!document.querySelector('#connection').textContent.includes('连接本机'));
    if(live) {
      const created=await page.request.post(base+'/api/sessions',{data:{title:'网页联调：参数化带孔板'}});
      const session=await created.json(); assert.equal(created.status(),201);
      report.session_id=session.id;
      await page.evaluate(id=>localStorage.setItem('cad-session',id),session.id);
      await page.reload({waitUntil:'networkidle'});
      await page.waitForFunction(id=>document.querySelector('#sessions').value===id,session.id);
      async function submit(prompt) {
        await page.locator('#prompt').fill(prompt);
        const responsePromise=page.waitForResponse(r=>r.url().endsWith('/messages')&&r.request().method()==='POST');
        await page.locator('#send').click();
        const response=await responsePromise; assert.equal(response.status(),202);
        const {job_id}=await response.json();
        console.log('Submitted '+job_id);
        const deadline=Date.now()+180000;
        let previous='';
        while(Date.now()<deadline) {
          const job=await (await page.request.get(base+'/api/jobs/'+job_id)).json();
          if(job.status!==previous){console.log('Job status: '+job.status);previous=job.status;}
          if(['completed','failed'].includes(job.status)) {
            report.jobs.push({id:job.id,status:job.status,version_id:job.version_id,error:job.error,
              calls:job.calls.length,attempts:job.attempts.length,
              total_tokens:job.calls.reduce((n,c)=>n+(c.usage?.total_tokens||0),0)});
            assert.equal(job.status,'completed',JSON.stringify(job.error));
            await page.waitForFunction(vid=>document.querySelector('#version-badge').textContent.includes(vid),job.version_id);
            return job;
          }
          await page.waitForTimeout(1000);
        }
        throw new Error('Modeling job timed out in browser test');
      }
      await submit('生成一块长 120 mm、宽 80 mm、厚 10 mm 的矩形板，中心开一个直径 12 mm 的通孔。参数名使用 length、width、thickness、hole_diameter。');
      const v1=await (await page.request.get(`${base}/api/sessions/${session.id}/versions/v0001`)).json();
      assert.equal(v1.parameters.hole_diameter,12);
      await page.locator('#mode').selectOption('parameters');
      await submit('仅将 hole_diameter 改成 20 mm，其他参数和建模代码保持不变。');
      const v2=await (await page.request.get(`${base}/api/sessions/${session.id}/versions/v0002`)).json();
      assert.equal(v2.parameters.hole_diameter,20); assert.equal(v2.code,v1.code);
      for(const name of ['length','width','thickness'])assert.equal(v2.parameters[name],v1.parameters[name]);
      for(const [detail,diameter] of [[v1,12],[v2,20]]) {
        assert.deepEqual(detail.metadata.geometry.bounds_mm,[120,80,10]);
        const expected=120*80*10-Math.PI*(diameter/2)**2*10;
        assert(Math.abs(detail.metadata.geometry.volume_mm3-expected)<0.01);
      }
      report.checks.push('live_generation','parameter_edit_reuses_code','analytic_plate_dimensions_and_volume');
      await page.locator('#tab-history').click();
      await page.locator('.history-item').filter({hasText:'v0001'}).click();
      await page.waitForSelector('#historical-banner:not([hidden])');
      await page.locator('#restore').click();
      await page.waitForFunction(()=>document.querySelector('#historical-banner').hidden);
      const restored=await (await page.request.get(`${base}/api/sessions/${session.id}`)).json();
      assert.equal(restored.current_version_id,'v0001'); assert.equal(restored.version_ids.length,2);
      report.checks.push('history_preview','restore_preserves_versions');
      await page.locator('#tab-parameters').click();
      const downloadPromise=page.waitForEvent('download');
      await page.locator('#downloads a').filter({hasText:'STEP'}).click();
      const download=await downloadPromise;
      await download.saveAs(path.join(root,'output','web-download.step'));
      assert(fs.statSync(path.join(root,'output','web-download.step')).size>0);
      report.checks.push('download_step');
    }
    await page.locator('#wireframe').click();
    assert.equal(await page.locator('#wireframe').getAttribute('aria-pressed'),'true');
    await page.locator('#wireframe').click();
    const box=await page.locator('#canvas-host').boundingBox();
    await page.mouse.move(box.x+box.width*0.5,box.y+box.height*0.5);
    await page.mouse.down();await page.mouse.move(box.x+box.width*0.65,box.y+box.height*0.6,{steps:8});await page.mouse.up();
    await page.mouse.wheel(0,100);await page.locator('#reset-view').click();
    await page.waitForTimeout(400);
    assert.equal(await page.locator('#viewer-error').isVisible(),false);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollHeight>innerHeight+2),false);
    await page.screenshot({path:path.join(root,'output','web-desktop.png'),fullPage:true});
    report.checks.push('webgl_preview','wireframe','orbit_zoom_reset','desktop_layout');
    await page.setViewportSize({width:390,height:844});
    await page.waitForTimeout(500);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    await page.screenshot({path:path.join(root,'output','web-mobile.png'),fullPage:true});
    report.checks.push('mobile_layout');
    assert.deepEqual(errors,[]);
    report.checks.push('no_uncaught_browser_errors'); report.status='passed';
  } catch(error) {report.status='failed';report.error=error.message;throw error;}
  finally {
    fs.mkdirSync(path.join(root,'reports'),{recursive:true});
    fs.writeFileSync(path.join(root,'reports',live?'web_live_smoke.json':'web_smoke.json'),JSON.stringify(report,null,2));
    console.log(JSON.stringify(report));await browser.close();
  }
})().catch(error=>{console.error(error);process.exit(1)});
