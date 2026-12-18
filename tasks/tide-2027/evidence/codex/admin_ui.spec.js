const {test,expect}=require('@playwright/test');
test('管理画面からの直接反映を拒否 (auto_deploy=true, replace_dir)',async({page},info)=>{
 const base='http://127.0.0.1:8879';
 const {token}=await (await page.request.get(base+'/admin/codex-login')).json();
 await page.goto(base+'/admin/login.html');await page.locator('#token').fill(token);await page.locator('#submit-btn').click();
 await page.waitForURL(base+'/admin/');await page.goto(base+'/admin/datasets.html');
 await expect.poll(()=>page.evaluate(()=>typeof _allDatasets==='undefined'?0:_allDatasets.length)).toBe(2);
 for(const year of [2026,2027]){
   await page.evaluate(y=>openDeployModal(`TIDE-JMA-JAPAN-${y}-001`),year);
   const response=page.waitForResponse(r=>r.url().endsWith(`/TIDE-JMA-JAPAN-${year}-001/deploy`));
   await page.locator('#dm-btn-deploy').click();
   expect((await (await response).json()).error_code).toBe('TIDE_GENERATION_MANAGED');
   await expect(page.locator('body')).toContainText('単年度の反映・戻しはここからできません');
 }
 expect((await (await page.request.get(base+'/admin/codex-status')).json()).unchanged).toBe(true);
 await page.screenshot({path:info.outputPath('admin-refused.png')});
});
