async page=>{
  const url=new URL(page.url());
  if(url.origin!=="http://127.0.0.1:18958")throw Error("仅限隔离验收服务");
  const round=url.searchParams.get("round");
  const root=["1","2"].includes(round)?"docs/acceptance/go-stock/round"+round:"output/playwright/sp33";
  const log={errors:[],sizes:{},pages:{},ms:[],round};
  const check=(x,why)=>{if(!x)throw Error(why)};
  const err=e=>log.errors.push(e.message);
  const confirm=d=>d.accept();
  page.on("pageerror",err);
  page.on("dialog",confirm);
  const l=x=>page.locator(x).first();
  const click=x=>l(x).click({timeout:3500});
  const shown=x=>l(x).waitFor({state:"visible",timeout:4000});
  const snap=async name=>{await page.evaluate(()=>window.scrollTo(0,0));await page.screenshot({path:root+"/"+name+".png",animations:"disabled"})};
  const desk=s=>click("[data-mtab="+s+"]");
  const studio=async name=>{
    await click("#studioNav [data-studio="+name+"]");
    await shown("#studioBody > *");
  };
  const width=()=>page.evaluate(()=>document.documentElement.scrollWidth);
  const ready=async()=>{
    await shown("#dayBrief .sp-lead");
    await shown(".mv-wrow");
    await page.waitForFunction(()=>document.querySelectorAll("#deskSymbols .watch-row").length===50,null,{timeout:4000});
  };
  try{
    await page.setViewportSize({width:1366,height:900});
    await page.reload();
    await ready();
    await click("#dayBrief .sp-picks article summary");
    await shown("#dayBrief .sp-picks article .sp-opinion");
    log.opinions=await page.locator("#dayBrief .sp-picks article:first-child .sp-opinion").allInnerTexts();
    check(log.opinions.length===3&&log.opinions.some(s=>s.includes("成交均价")),"三策略依据");
    await snap("opinions");
    await click("#dayBrief .sp-picks article summary");
    await click("#dayBrief details:has(#riskBook) summary");
    log.risks=[];
    for(const book of ["paper","real"]){
      await l("#riskBook").selectOption(book);
      const rows=await page.locator("[data-risk-book]:visible").allInnerTexts();
      check(book==="paper"?rows.length===1&&rows[0].includes("模拟样本"):rows.length===0,"账户风险隔离");
      log.risks.push(rows[0]);
    }
    await click("#dayBrief details:has(#riskBook) summary");
    for(const w of [320,390,768,1366,1920]){
      await page.setViewportSize({width:w,height:w<700?844:900});
      await desk("overview");
      await shown(".mv-wrow");
      const size=log.sizes[w]={home:await width()};
      if(w===390||w===1366)await snap("home-"+w);
      await click(".mv-wrow");
      await shown("#mvDetail");
      const bounds=await l("#mvDetail").boundingBox();
      check(bounds.x>=0&&bounds.x+bounds.width<=w+1,"弹窗超宽");
      size.modal=await width();
      await click("#mvClose");
      await desk("watch");
      if(!await l(".remove-watch").isVisible())await click("#watchEdit");
      await shown(".remove-watch");
      size.watch=await width();
      size.collision=await page.locator(".symbol-line").evaluateAll(rows=>rows.filter(row=>{
        const amount=row.querySelector(".watch-row span:nth-child(2)");
        const pct=amount.nextElementSibling;
        const remove=row.querySelector(".remove-watch");
        return !remove||remove.getBoundingClientRect().left<pct.getBoundingClientRect().right-1||
          amount.scrollWidth>amount.clientWidth+1||pct.scrollWidth>pct.clientWidth+1;
      }).length);
      size.remove=(await l(".remove-watch").boundingBox()).height;
      if(w===320||w===1366)await snap("watch-"+w);
      if(w<700){
        const pos=await l(".remove-watch").boundingBox();
        check(pos.y>=0&&pos.y+pos.height<785,"自选移除在首屏外");
        await click(".watch-row");
        check((await l("#watchReturn").boundingBox()).y<350,"未跳至图表");
        await click("#watchReturn");
        check((await l(".remove-watch").boundingBox()).y<740,"未返回列表");
      }
      await click(".tab-btn[data-tab=studio]:visible,#spMobile [data-studio=home]:visible");
      await studio("limits");
      await shown("#limitForm");
      size.budget=await width();
      if(w===390){
        await click("#limitForm button");
        await shown("#confirmLimits");
        const result=await l("#limitResult").innerText();
        check(result.includes("405"),"预算"+result);
        log.budget=result;
        await snap("budget");
      }
      await click(".tab-btn[data-tab=desk]:visible,#spMobile button:first-child:visible");
      for(const [k,v] of Object.entries(size))check(k==="collision"?v===0:k==="remove"?v>=(w<800?44:32):v===w,"布局"+w+JSON.stringify(size));
    }
    await page.setViewportSize({width:390,height:844});
    await desk("overview");
    await click("#mvPrev");
    await shown("#mvRecent");
    check(!await l("#dayBrief").isVisible(),"历史总览混入今日建议");
    log.history=await l("#mvDay").inputValue();
    await click("#mvRecent");
    await shown("#dayBrief");
    await desk("watch");
    if(!await l(".remove-watch").isVisible())await click("#watchEdit");
    await page.evaluate(()=>{window.confirm=s=>s.startsWith("从自选移除 ")});
    await click(".remove-watch");
    await shown("#undoWatch");
    await page.waitForFunction(()=>document.querySelectorAll(".watch-row").length===49);
    await click("#undoWatch");
    await page.waitForFunction(()=>document.querySelectorAll(".watch-row").length===50);
    log.watch="50→49→50";
    log.watchSource=await l("#deskSource").innerText();
    check(log.watchSource.includes("腾讯")&&log.watchSource.includes("12-24"),"缺自选来源或日期 "+log.watchSource);
    await click("#watchEdit");
    await shown("#sortWatch");
    for(const order of [-1,1,0]){
      await click("#sortWatch");
      const rows=await page.locator(".watch-row").evaluateAll(nodes=>nodes.map(n=>[n.querySelector("small").innerText,parseFloat(n.lastElementChild.innerText)]));
      check(rows.every(([s,v],i)=>/沪|深/.test(s)&&(!order||!i||(v-rows[i-1][1])*order>=0)),"排序或交易所");
    }
    for(const [k,sel] of Object.entries({pulse:"#pulsePlot canvas",themes:".rd-tabs",events:".rd-event",flow:"table tbody tr",boards:".rd-board.rd-line"})){
      await desk(k);
      await shown("#radarBody "+sel);
      check(await width()===390,k+" 页面超宽");
      if(k==="pulse"||k==="flow")await snap(k);
      if(k==="events"){
        await click("[data-plot]");
        await shown("#rdMarkers button");
        log.marker=await l("#rdReadout").innerText();
        check(log.marker.includes("10:30")&&log.marker.includes("5 分钟"),"标记时刻 "+log.marker);
        await click("#rdMarkers button");
        await shown(".rd-event.rd-marked");
        check((await l(".rd-event.rd-marked").innerText()).includes("10:30"),"事件反查");
      }
    }
    await click("#radarBody .rd-board .rd-stock");
    await shown("#mvDetail");
    const first=await l("#mvTitle").innerText();
    await click("#mvForward");
    await shown("#mvClose");
    const second=await l("#mvTitle").innerText();
    check(first!==second,"同榜下一只");
    await click("#mvBack");
    await click("#mvClose");
    log.ladder=[first,second];
    await click(".tab-btn[data-tab=studio]:visible,#spMobile [data-studio=home]:visible");
    await shown("#studioBody .sp-grid");
    for(const group of ["M","R"]){
      for(let n=1;n<=(group==="M"?19:16);n++){
        const key=group+String(n).padStart(2,"0");
        await l("#studioSearch").fill(key);
        await click("#studioResults [data-studio="+key+"]");
        await shown("#spItems");
        log.pages[key]=[await l("#studioTitle").textContent(),await page.locator("#spItems article").count(),await width()];
        check(log.pages[key][2]===390,key+" 超宽");
        if(key==="M05"){
          for(const c of ["600011","000300"])await click('[data-index-pick="'+c+'"]');
          const curves=await page.locator("#indexLines polyline").evaluateAll(lines=>lines.map(l=>Array.from(l.points,p=>[p.x,p.y])));
          check(curves.length===2&&curves.every(a=>a.length===2&&a.every(([x,y])=>y>=4&&y<=74)),"指数同刻");
          log.indices=curves;
          await snap("indices");
        }
        if(key==="M08"){
          await l("#spScope").selectOption("watch");
          log.flowCoverage=await l("#spItems .sp-note").innerText();
          check(log.flowCoverage.includes("/ 50")&&log.flowCoverage.includes("缺失"),"自选分母");
        }
        if(key==="M07"){
          check(log.pages[key][1]===2,"行业同名");
          await l("#industrySystem").selectOption("分类乙");
          check(await page.locator("#spItems article").count()===1,"体系筛选");
        }
        if(key==="R04")check((await l("#studioBody").innerText()).includes("未采集"),"未采集");
      }
    }
    await studio("report");
    log.sections=await page.locator("#studioBody > details").count();
    check(log.sections>=9,"缺少日报章节");
    await snap("report");
    await studio("quick");
    for(const preset of ["budget","board","mean","breakout","volume"]){
      if(preset==="volume")await l("#q-volume").fill("1.37");
      await click("[data-quick="+preset+"]");
      await shown("#qr-"+preset+" .sp-note");
    }
    log.quick=await l("#qr-volume .sp-note").innerText();
    await page.reload();
    await ready();
    await click(".tab-btn[data-tab=studio]:visible,#spMobile [data-studio=home]:visible");
    await studio("quick");
    await shown("#q-volume");
    check(await l("#q-volume").inputValue()==="1.37","未持久化");
    await l("#studioSearch").fill("M05");
    await click("#studioResults [data-studio=M05]");
    await shown("#indexLines polyline");
    check(await page.locator("#indexLines polyline").count()===2,"关注指数未保留");
    await l("#studioSearch").fill("R10");
    await click("#studioResults [data-studio=R10]");
    await click('[data-open="recommend/nl_screen"]');
    await l("#nlQueryInput").fill("离线问句");
    await l("#nlQueryInput").press("Enter");
    await shown("#nlScreenMeta button");
    log.retained=await l("#nlScreenMeta").innerText();
    await click("#nlScreenMeta button");
    await shown("#q-volume");
    check(await l("#q-volume").inputValue()==="1.37","失败后丢失预设");
    await studio("minutes");
    await shown("#histGo");
    await l("#spDate").fill("2026-12-24");
    await shown("#histGo");
    await l("#histPeriod").selectOption("30");
    await l("#histCode").fill("600077");
    await click("#histGo");
    await shown("#studioBody [data-open=chart]");
    await l("#studioBody [data-open=chart]").scrollIntoViewIfNeeded();
    const origin=await page.evaluate(()=>[window.scrollY,document.querySelector("#spDate").value,document.querySelector("#histPeriod").value]);
    await click("#studioBody [data-open=chart]");
    for(const q of ["600077","宁静测试"]){
      await l("#analysisQuery").fill(q);
      await click("#analysisSearch button");
      await page.waitForFunction(code=>document.querySelector("#decSymbolTitle").textContent.includes("("+code+")"),q==="600077"?q:"600088",{timeout:4000});
    }
    const analyzed=page.waitForResponse(r=>r.url().includes("/api/analyze/600088?period=30m"));
    await click("[data-period='30m']");
    const technical=(await (await analyzed).json()).data.technical;
    await page.waitForFunction(()=>document.querySelector("#decPctText").textContent.includes("30 分"),null,{timeout:4000});
    await click(".sp-tech summary");
    log.indicators=[];
    for(const i of [0,1,2,4,5,3]){
      await l("#spIndicator").selectOption(String(i));
      const values=technical.items.map(r=>r.values[i]);
      const low=Math.min(...values),span=Math.max(...values)-low;
      const ys=await l("#techFacts polyline").evaluate(el=>Array.from(el.points,p=>p.y));
      const title=await l("#techFacts h3").innerText();
      check(title.includes(technical.labels[i])&&title.endsWith(String(values.at(-1))),"指标末值 "+title);
      check(ys.length===values.length&&ys.every((y,j)=>y>=4&&y<=74&&Math.abs(y-(span?74-70*(values[j]-low)/span:39))<.0001),"曲线 "+title);
      log.indicators.push([title,ys.length,Math.min(...ys),Math.max(...ys)]);
    }
    log.geometry=await page.evaluate(()=>{
      return [[10,10000,500],[.001,.00101,.0011],[2,2,2]].map(values=>{
        window.studioTechnical({technical:{items:values.map(n=>({values:Array(6).fill(n)})),labels:Array(6).fill("曲线"),state:"测试",minimum:1,period:1,version:"隔离"}});
        return Array.from(document.querySelector("#techFacts polyline").points,p=>p.y);
      });
    });
    check(log.geometry.every((ys,i)=>ys.every(y=>y>=4&&y<=74)&&(i===2?ys.every(y=>y===39):Math.max(...ys)-Math.min(...ys)===70)),"极值与恒定曲线");
    await page.evaluate(technical=>window.studioTechnical({technical}),technical);
    await l("#techFacts").scrollIntoViewIfNeeded();
    await page.screenshot({path:root+"/indicators.png",animations:"disabled"});
    log.analysis=[await l("#decSymbolTitle").innerText(),await l("#decPctText").innerText(),await l("#techFacts h3").innerText()];
    await click("#spReturn");
    await shown("#studioSearch");
    log.returnTo=await page.evaluate(()=>[window.scrollY,document.querySelector("#spDate").value,document.querySelector("#histPeriod").value]);
    check(JSON.stringify(origin)===JSON.stringify(log.returnTo),"返回状态 "+origin+" "+log.returnTo);
    await studio("receipt");
    await shown("#receiptForm");
    await l("#orderId").fill("browser-001");
    await l("#receiptId").fill("confirmation-001");
    await l("#receiptQty").fill("200");
    await l("#receiptPrice").fill("10");
    await l("#receiptForm [type=checkbox]").check();
    await click("#receiptForm button");
    await shown("[data-intent]");
    log.receipt=await l("#studioBody .sp-line").innerText();
    await page.setViewportSize({width:1366,height:900});
    if(round){
      for(let i=0;i<30;i++){
        const t=Date.now();
        await page.reload();
        await ready();
        log.ms.push(Date.now()-t);
      }
      log.p95=log.ms.slice().sort((a,b)=>a-b)[28];
    }
    let unexpected=[];
    const observe=req=>{if(req.url().includes("/api/")&&!req.url().includes("/api/health"))unexpected.push(req.url())};
    const old=r=>r.fulfill({json:{ok:true,app:"stock-pilot",version:"3.2.0"}});
    const legacy=r=>r.fulfill({contentType:"text/html",body:'<html data-stock-pilot-version="3.2.0"><title>Stock Pilot</title><body id="localHome">本机运行版</body></html>'});
    const wrong=r=>r.fulfill({contentType:"text/html",body:"<title>Stock Pilot</title>"});
    await page.route("**/api/health",old);
    await page.route("**/local-v320/index.html",legacy);
    // 正常初始化后换成旧服务，写入前再次核验，并断言没有实际写请求。
    let writes=0;
    const countWrite=req=>{if(req.method()!=="GET"&&req.url().includes("/api/"))writes++};
    page.on("request",countWrite);
    await click(".tab-btn[data-tab=studio]");
    await studio("quick");
    await click("[data-quick=volume]");
    await shown("#buildGate");
    check(!writes,"版本不匹配仍然写入");
    page.off("request",countWrite);
    log.blockedWrites=writes;
    await shown("#legacyPage");
    check(new URL(page.url()).pathname==="/","操作中途发生自动跳转");
    page.on("request",observe);
    log.gate=await l("#buildGate").innerText();
    check(log.gate.includes("3.2.0")&&log.gate.includes("3.3.0"),"未明确版本");
    await snap("gate");
    await page.reload();
    await shown("#localHome");
    log.matchedHome=new URL(page.url()).pathname;
    check(log.matchedHome==="/local-v320/index.html","未自动进入匹配版本");
    await page.unroute("**/local-v320/index.html",legacy);
    await page.route("**/local-v320/index.html",wrong);
    await page.goto(url.href);
    await page.waitForFunction(()=>document.querySelector("#buildTitle")?.textContent.includes("不一致"),null,{timeout:4000});
    check(!await l("#legacyPage").isVisible(),"错误版本不应提供入口");
    await page.unroute("**/local-v320/index.html",wrong);
    await page.route("**/local-v320/index.html",r=>r.fulfill({status:404}));
    await page.reload();
    await page.waitForLoadState("networkidle");
    check(await l("#buildGate").isVisible()&&!await l("#legacyPage").isVisible(),"缺失入口");
    page.off("request",observe);
    check(!unexpected.length,"旧后端出现请求 "+unexpected.join());

    check(!log.errors.length,JSON.stringify(log.errors));
    return log;
  }finally{
    page.off("pageerror",err);
    page.off("dialog",confirm);
    await page.unroute("**/api/health");
    await page.unroute("**/local-v320/index.html");
  }
}
