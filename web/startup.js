// 非阻塞启动脚本：立即放行页面初始化，后台静默探测 /api/health，不劫持 window.fetch。
(() => {
  document.addEventListener("DOMContentLoaded", () => {
    document.dispatchEvent(new Event("pilot-ready"));
    if (typeof window.restoreSavedRoute === "function") window.restoreSavedRoute();
    fetch("/api/health", { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error("HTTP " + r.status))))
      .then((d) => {
        if (!d || !d.ok || d.app !== "stock-pilot") {
          throw new Error("invalid health response");
        }
      })
      .catch(() => {
        if (typeof showToast === "function") {
          showToast("无法连接本机服务，请确认 run.py 仍在运行", "error");
        }
      });
  }, { once: true });
})();
