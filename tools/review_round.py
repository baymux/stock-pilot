"""两轮隔离验收。仅复制代码及公开对照表。要求已安装 playwright-cli、node 和 Chromium。"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
REPORT=Path("docs/acceptance/go-stock")
PORT=18958
GUARD="""
import socket
_connect=socket.socket.connect
def local_only(sock,addr):
    if not isinstance(addr,tuple) or addr[0] not in ('127.0.0.1','::1','localhost'):
        raise OSError('offline verification')
    return _connect(sock,addr)
socket.socket.connect=local_only
"""


def inputs():
    files=[Path("run.py"),Path("README.md"),REPORT/"ladder-comparison.csv"]
    for folder in ("backend","web","tests","tools","web/vendor","tools/acceptance"):
        for src in (ROOT/folder).iterdir():
            if src.is_file() and not src.is_symlink() and src.suffix in {".py",".js",".svg",".html",".css",".md",".txt"}:
                files.append(src.relative_to(ROOT))
    return sorted(files)


def digest(root):
    return {str(f):hashlib.sha256((root/f).read_bytes()).hexdigest() for f in inputs()}


def verify(n):
    dest=ROOT/REPORT/("round"+str(n))
    dest.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="review-") as temp:
        tmp=Path(temp)
        for f in inputs():
            (tmp/f).parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(ROOT/f,tmp/f)
        manifest=digest(tmp)
        build=hashlib.sha256(json.dumps(manifest,sort_keys=True).encode()).hexdigest()[:16]
        print("Round",n,build,flush=True)
        (tmp/"data").mkdir()
        (tmp/"prompt").mkdir()
        (tmp/"sitecustomize.py").write_text(GUARD)
        env=dict(PATH=os.environ["PATH"],PYTHONPATH=str(tmp),PYTHONDONTWRITEBYTECODE="1",HOME=str(tmp),LANG="en_US.UTF-8")
        for js in (tmp/"web").glob("*.js"):
            subprocess.run(["node","--check",str(js)],check=True,env=env,cwd=tmp)
        run=subprocess.run([sys.executable,"-m","unittest","discover","-s","tests","-v"],env=env,cwd=tmp,
                           capture_output=True,text=True,timeout=120)
        log=run.stderr+"\n"+"\n".join(s for s in run.stdout.splitlines() if s.startswith("D09 synthetic"))
        log=log.replace(str(tmp),"<temp>")
        (dest/"unittest.log").write_text(log)
        run.check_returncode()
        count=int(re.search(r"Ran (\d+) tests",log)[1])
        assert re.search(r"^OK$",log,re.M)
        print(count,"tests OK",flush=True)
        cli=os.environ.get("PLAYWRIGHT_CLI","playwright-cli")
        session="sp33round"+str(os.getpid())
        def browser(*args):
            r=subprocess.run([cli,"-s="+session,*args],cwd=tmp,text=True,stdout=subprocess.PIPE,timeout=120,check=True)
            if "### Error" in r.stdout:
                raise RuntimeError(r.stdout[:1000])
            return r.stdout
        evidence=tmp/REPORT/dest.name
        evidence.mkdir()
        srv=subprocess.Popen([sys.executable,"tools/review_ui.py",str(PORT)],cwd=tmp,env=env,text=True,stdout=subprocess.PIPE)
        try:
            if srv.stdout.readline().strip()!=f"isolated ready {PORT}":
                raise RuntimeError("隔离服务未启动")
            browser("open",f"http://127.0.0.1:{PORT}/?round={n}")
            result=browser("run-code","--filename=tools/review_browser.js")
            data=json.loads(result.split("### Result\n")[1].splitlines()[0])
            if len(data["ms"])!=30 or data["errors"] or len(data["pages"])!=35 or data["round"]!=str(n):
                raise RuntimeError("浏览器记录不完整")
            print("browser p95",data["p95"],flush=True)
        finally:
            try:
                browser("close")
            finally:
                if srv.poll() is None:
                    srv.send_signal(signal.SIGINT)
                srv.wait(timeout=10)
        if digest(ROOT)!=manifest:
            raise RuntimeError("源文件变化，请重新验收")
        for f in evidence.glob("*.png"):
            shutil.copyfile(f,dest/f.name)
        (dest/"browser.json").write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n")
        (dest/"build.json").write_text(json.dumps(dict(build=build,tests=count,files=manifest),indent=2)+"\n")
        return build


if __name__=="__main__":
    if verify(1)!=verify(2):
        raise RuntimeError("两轮构建不一致")
