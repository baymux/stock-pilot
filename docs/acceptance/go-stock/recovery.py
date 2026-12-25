"""O04 · 仅对两个干净的临时库演练迁移、备份及旧代码恢复。"""
import os
import sys
import json
import shutil
import tempfile
import subprocess
from pathlib import Path
from tools.review_round import ROOT, REPORT, GUARD, digest

BASE="80084ab78a26c35a7130ed4552878d1b480760c5"
setup="""
db.adjust_real_account("set",cash=3000,deposited_capital=3000)
db.add_watchlist("601201","迁移样本",False)
db.save_datasource_config({"bocha_api_key":os.environ["FIXTURE"]})
db.record_review("advice","first",{"score":73.5})
"""
check="""
assert db.get_real_account()["cash"]==3000 and db.get_watchlist_item("601201")
assert db.get_datasource_config()["bocha_api_key"]==os.environ["FIXTURE"]
assert db.reviews("advice")[-1]["payload"]["score"]==73.5
"""
migrate="""
db.record_review("advice","next",{"score":75})
db.backup_to(Path("backup.db").resolve())
db.close()
from backend.operations import verify_backup
assert verify_backup("backup.db")["integrity"]=="ok"
"""


def verify(n):
    folder=ROOT/REPORT/f"round{n}"
    build=json.loads((folder/"build.json").read_text())
    assert digest(ROOT)==build["files"]
    with tempfile.TemporaryDirectory() as name:
        path=Path(name)
        before=path/"base"
        after=path/"candidate"
        for folder_name in (before,after):
            folder_name.mkdir()
            (folder_name/"sitecustomize.py").write_text(GUARD)
        files=subprocess.check_output(["git","ls-tree","-r","--name-only",BASE,"backend"],cwd=ROOT).decode().splitlines()
        for f in files:
            if f.endswith(".py"):
                (before/f).parent.mkdir(parents=True,exist_ok=True)
                (before/f).write_bytes(subprocess.check_output(["git","show",BASE+":"+f],cwd=ROOT))
        shutil.copytree(ROOT/"backend",after/"backend",ignore=shutil.ignore_patterns("__pycache__"))
        secret=os.urandom(24).hex()
        def run(version,db,cmd):
            program=("import os,sys\nfrom pathlib import Path\nfrom backend.db import Database\n"
                     "db=Database(Path(sys.argv[1]))\n"+cmd+"\ndb.close()")
            env=dict(PATH=os.environ["PATH"],HOME=name,PYTHONDONTWRITEBYTECODE="1",
                     PYTHONPATH=str(version),FIXTURE=secret)
            r=subprocess.run([sys.executable,"-c",program,str(path/db)],env=env,cwd=path,
                             timeout=15,capture_output=True)
            assert secret.encode() not in r.stdout+r.stderr
            r.check_returncode()
        run(before,"original.db",setup+check)
        shutil.copyfile(path/"original.db",path/"upgrade.db")
        run(after,"upgrade.db",check+migrate)
        run(after,"backup.db",check+'\nassert db.reviews("advice")[0]["ref"]=="next"')
        run(before,"original.db",check+'\nassert len(db.reviews("advice"))==1')
        for file in folder.glob("*"):
            assert secret.encode() not in file.read_bytes()
        out=dict(build=build["build"],base=BASE,round=n,restored=True,rollback=True,
                 checks=["账户","自选","合成配置","迁移前后建议","完整性","日志未出现合成密钥"])
        (folder/"recovery.json").write_text(json.dumps(out,ensure_ascii=False,indent=2)+"\n")
        print("O04",n,build["build"],"OK")


if __name__=="__main__":
    for n in [1,2]:
        verify(n)
