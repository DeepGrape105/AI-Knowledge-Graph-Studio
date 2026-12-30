"""Use the local runtime image and local pure-Python pytest packages. No network or host DB."""
from pathlib import Path
from tempfile import TemporaryFile
import json
import os
import sys
import subprocess
import tarfile
import time
import secrets

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / "module2/python-backend"
REPORT = ROOT / "evaluation/private/task11-02"
PACKAGES = PY / ".venv/Lib/site-packages"

# Never copy environment files, compiled modules or provider credentials into the test container.
def bundle(out):
    with tarfile.open(fileobj=out,mode="w") as tar:
        def add(path, target):
            if path.is_symlink():
                raise ValueError(path)
            if path.is_dir():
                for child in path.iterdir():
                    if child.name != "__pycache__":
                        add(child,target + "/" + child.name)
            elif path.suffix in (".py",".txt",".sql",".json",".toml"):
                tar.add(path,arcname=target,recursive=False)
        for name in ["studio","devtools","tests","pyproject.toml"]:
            add(PY/name, "module2/python-backend/"+name)
        for name in ["_pytest","pytest","pluggy","pygments","iniconfig","py.py","packaging"]:
            add(PACKAGES/name,"packages/"+name)
        for stamp in ("133329","170940"):
            name = "evaluation/private/topic-live-20261229-"+stamp+"/conversation.json"
            if (ROOT/name).exists():
                add(ROOT/name,name)
        name = "evaluation/private/replay-relations/calls.json"
        if (ROOT/name).exists():
            add(ROOT/name, name)
        name = "evaluation/private/replay-planner/planner.json"
        if (ROOT/name).exists():
            add(ROOT/name, name)
        name = "evaluation/private/replay-expansion/planner.json"
        if (ROOT/name).exists():
            add(ROOT/name, name)
        name = "evaluation/private/answer-rate-limit.json"
        if (ROOT/name).exists():
            add(ROOT/name, name)
    out.seek(0)


RUN = """
import sys,os,tarfile,json
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory() as root:
    with tarfile.open(fileobj=sys.stdin.buffer,mode='r|') as archive:
        for member in archive:
            file=Path(root)/member.name
            if not member.isfile() or not file.resolve().is_relative_to(Path(root)):
                raise ValueError(file)
            file.parent.mkdir(parents=True,exist_ok=True)
            file.write_bytes(archive.extractfile(member).read())
    os.chdir(root+'/module2/python-backend')
    sys.path[:0]=[os.getcwd(), root+'/packages']
    os.environ.update(STUDIO_TEST_DATABASE_URL='postgresql+asyncpg://postgres:'+os.environ.pop('POSTGRES_PASSWORD')+'@127.0.0.1:5432/postgres', STUDIO_CONVERSATION_REPORT=root+'/results')
    import pytest
    result=pytest.main(sys.argv[1:])
    for path in Path(root+'/results').glob('*.json'):
        print('REPORT '+json.dumps([path.name,json.loads(path.read_text())]))
    sys.exit(result)
"""


def run(args):
    env = dict(os.environ,POSTGRES_PASSWORD=secrets.token_hex(24))
    db = subprocess.check_output(["docker","run","--pull=never","-d","--rm","--network","none",
                                  "-e","POSTGRES_PASSWORD","--shm-size=256m","--tmpfs","/var/lib/postgresql/data:rw",
                                  "pgvector/pgvector:pg16"],env=env,text=True).strip()
    try:
        with TemporaryFile() as out:
            bundle(out)
            for _ in range(40):
                if not subprocess.run(["docker","exec",db,"pg_isready","-U","postgres","-h","127.0.0.1"],
                                      stdout=subprocess.DEVNULL,timeout=10).returncode:
                    break
                time.sleep(.35)
            else:
                raise RuntimeError("Database unavailable")
            p=subprocess.Popen(["docker","run","--rm","--pull=never","--network","container:"+db,
                               "-e","POSTGRES_PASSWORD","-i","studio-demo-python:latest","python","-u","-c",RUN,
                               *args],stdin=out,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,env=env)
            REPORT.mkdir(exist_ok=True,parents=True)
            with (REPORT/"last-pytest.txt").open("w",encoding="utf8") as logfile:
                for raw in p.stdout:
                    line=raw.decode("utf8",errors="replace").replace(env["POSTGRES_PASSWORD"],"[redacted]")
                    if line.startswith("REPORT "):
                        name, report=json.loads(line[7:])
                        (REPORT/Path(name).name).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf8")
                    else:
                        print(line,end="",flush=True)
                        logfile.write(line)
            return p.wait()
    finally:
        subprocess.run(["docker","stop","-t","3",db],check=True,stdout=subprocess.DEVNULL)


if __name__=="__main__":
    sys.exit(run(sys.argv[1:] or ["tests","-q","--tb=short","-rs"]))
