// Run against the isolated editor_acceptance.py fixture, using a loopback tunnel.
const {chromium, expect} = require("@playwright/test");
const assert = require("node:assert/strict");
const [home, project, stack, tile] = process.argv.slice(2);
assert.equal(new URL(home).hostname, "127.0.0.1");
(async () => {
  const browser = await chromium.launch({headless:true, executablePath:process.env.BROWSER_EXECUTABLE || undefined});
  try {
    const page = await browser.newPage();
    const auth = await page.request.post(home+"/api/auth/login", {data:{
      username:"editor-qa",password:"temporary-editor-test"
    }});
    assert(auth.ok());
    await page.addInitScript(token=>localStorage.setItem("annotator_token",token),(await auth.json()).access_token);
    await page.goto(home+"/stacks/"+stack+"/boxes?tileId="+tile);
    await page.locator("canvas[data-ready=true]").waitFor();
    await page.getByRole("button",{name:"Ruler",exact:true}).click();
    await expect(page.getByTestId("box-legend")).toBeVisible();
    await page.goto(home+"/stacks/"+stack+"/boxes");
    await expect(page.getByRole("heading",{name:"Model results"})).toBeVisible();
    await expect(page.locator(".tile-cell-pending")).toHaveCount(0);
    const models=page.getByRole("combobox",{name:"Detector",exact:true});
    for(const text of ["YOLOv5","YOLO11","RT-DETR","RF-DETR"])
      await expect(models.locator("option").filter({hasText:text}).first()).toBeAttached();
    const seed=models.locator("option").filter({hasText:"YOLO11"}).first();
    await models.selectOption(await seed.getAttribute("value"));
    await expect(page.getByRole("button",{name:"Delete detector",exact:true})).toBeEnabled();
    const submitted=page.waitForResponse(r=>r.request().method()==="POST" && r.url().endsWith("/detector-runs"));
    await page.getByRole("button",{name:"Run on whole plane",exact:true}).click();
    const response=await submitted;
    assert(response.ok()); const job=await response.json();assert(!job.error);
    await page.getByRole("combobox",{name:"Saved run"}).selectOption(job.id);
    await expect(page.getByRole("button",{name:"Delete run",exact:true})).toBeVisible();
    await page.goto(home+"/projects/"+project+"/train");
    const parent=page.getByRole("combobox",{name:"Starting model",exact:true});
    for(const text of ["YOLOv5","YOLO11","RT-DETR","RF-DETR"])
      await expect(parent.locator("option").filter({hasText:text}).first()).toBeAttached();
    await parent.selectOption(await parent.locator("option").filter({hasText:"RF-DETR"}).first().getAttribute("value"));
    await expect(page.getByLabel("Learning rate")).toBeVisible();
    console.log("PASS ruler, box legend, detector selectors, plane submission",job.id,"and training controls");
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
