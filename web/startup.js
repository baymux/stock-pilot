// 静态目录会随工作区变化。核对完成前禁止看板初始化及业务请求。
(() => {
  const expected="3.3.0", gate=document.getElementById("buildGate"), original=window.fetch.bind(window);
  const localHosts=["localhost","127.0.0.1","[::1]"];
  const legacyPath="/local-v320/index.html";
  let locked=true;
  if(!gate.open)gate.showModal();

  async function hasLocalPage(version){
    if(version!=="3.2.0" || !localHosts.includes(location.hostname))return false;
    try{
      const page=await original(legacyPath,{cache:"no-store",redirect:"error",signal:AbortSignal.timeout(2500)});
      if(!page.ok || !page.headers.get("content-type")?.includes("text/html"))return false;
      // 旧服务可能把不存在的路径返回成首页，不能只根据标题跳转。
      const html=await page.text();
      return /<html\b[^>]*\sdata-stock-pilot-version="3\.2\.0"/i.test(html)
          && /<title>[^<]*Stock Pilot/i.test(html);
    }catch{return false;}
  }

  async function verify(initial=false){
    let version;
    try {
      const r=await original("/api/health",{cache:"no-store",redirect:"error",signal:AbortSignal.timeout(5000)});
      const d=await r.json();
      if(r.ok&&d.ok&&d.app==="stock-pilot")version=d.version;
    }catch{}
    if(version===expected)return true;
    locked=true;
    if(!gate.open)gate.showModal();
    document.getElementById("legacyPage")?.remove();
    const available=await hasLocalPage(version);
    // 只在首次进入时切换。操作中版本变化时保留当前页面，绝不重放请求。
    if(initial && available && ["/","/index.html"].includes(location.pathname)){
      location.replace(legacyPath);
      return false;
    }
    document.getElementById("buildTitle").textContent=version?"页面与服务版本不一致":"无法核对服务版本";
    document.getElementById("buildReason").textContent="页面 "+expected+" · 服务 "+(version||"不可用")+"。已暂停本页操作。"+
      (available?"可返回当前运行版继续使用。":"请检查本机服务后重试。")+"原后台任务和券商委托不会因此停止。";
    if(available && !document.getElementById("legacyPage")){
      const link=document.createElement("a");
      link.id="legacyPage";
      link.href=legacyPath;
      link.textContent="返回当前运行版";
      link.style.marginLeft="12px";
      gate.append(link);
    }
    return false;
  }
  window.fetch=async(url,options={})=>{
    if(locked)throw new Error("服务版本待核对");
    if((options.method&&options.method!=="GET"||/[?&]refresh=1/.test(url))&&!await verify())
      throw new Error("服务版本变化，已阻止操作");
    if(locked)throw new Error("服务已暂停");
    return original(url,options);
  };
  document.addEventListener("DOMContentLoaded",async()=>{
    if(!await verify(true))return;
    locked=false;
    gate.close();
    document.dispatchEvent(new Event("pilot-ready"));
    document.addEventListener("visibilitychange",()=>{if(!document.hidden&&!locked)verify();});
  },{once:true});
})();
