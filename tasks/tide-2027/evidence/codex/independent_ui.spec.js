const {test,expect}=require('@playwright/test');
const cases=require('./ui_cases.json');
const PNG=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M/wHwAEAQH/03PqGQAAAABJRU5ErkJggg==','base64');
for(const c of cases)for(const view of ['live','nav'])test(`${view} ${c.code} ${c.now} retired=${c.retired}`,async({page,context},info)=>{
 await context.setGeolocation({latitude:c.lat,longitude:c.lon});
 await page.clock.setFixedTime(new Date(c.now));
 await page.route(u=>u.hostname!=='127.0.0.1',r=>['script','stylesheet'].includes(r.request().resourceType())?r.continue():r.fulfill({status:200,contentType:'image/png',body:PNG}));
 await page.route(u=>u.hostname==='127.0.0.1'&&/^\/(api|osrm|tiles)\//.test(u.pathname)&&!/^\/api\/(live\/)?tide\//.test(u.pathname),r=>r.fulfill({status:200,contentType:'application/json',body:'{"count":0,"items":[],"data":[],"areas":[],"times":[]}'}));
 const base=`http://127.0.0.1:${c.port}`;
 const api=await (await page.request.get(base+`/api/tide/current?lat=${c.lat}&lon=${c.lon}`)).json();
 expect(api.station.id).toBe(c.code);expect(api.current_tide_cm).toBe(Number(c.cm));
 for(const k of ['high','low']){expect(api[`next_${k}_tide`].time).toBe(c[k].time);expect(api[`next_${k}_tide`].tide_cm).toBe(c[k].tide_cm);}
 if(view==='live'){
   await page.goto(base+'/live');await page.locator('#live-map.leaflet-container').waitFor();await page.locator('#toggle-tide').check();
   await page.locator(`.leaflet-marker-icon[title="${c.name}"]`).dispatchEvent('click');
   await expect(page.locator('.live-tide-popup-current')).toContainText(c.cm);
   for(const k of ['high','low']){await expect(page.locator('.live-tide-popup-extremes')).toContainText(c[k].time.slice(11,16));await expect(page.locator('.live-tide-popup-extremes')).toContainText(String(c[k].tide_cm));}
   await expect(page.locator('.live-tide-graph-canvas')).toBeVisible();
 }else{
   await page.goto(base+'/');await expect(page.locator('#lip-tide-card')).toHaveCount(1);
   await page.evaluate(c=>_tideUpdate(c.lat,c.lon),c);await page.getByText('情報',{exact:true}).first().click();await page.locator('#lip-tide-card').scrollIntoViewIfNeeded();
   await expect(page.locator('#lip-tide-card')).toBeVisible();await expect(page.locator('#lip-tide-card-num')).toHaveText(c.cm);
   for(const k of ['high','low']){await expect(page.locator(`#lip-tide-card-${k}-time`)).toContainText(c[k].time.slice(11,16));await expect(page.locator(`#lip-tide-card-${k}-cm`)).toContainText(String(c[k].tide_cm));}
 }
 await page.screenshot({path:info.outputPath('display.png')});
});
