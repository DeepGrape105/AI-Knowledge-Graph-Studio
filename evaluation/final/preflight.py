"""Offline heuristic checks. Output only paths/counts, never values."""
from pathlib import Path
import re,subprocess,json
from collections import Counter

def git(*args):
    return subprocess.check_output(["git",*args])

secret=re.compile(rb"sk-[A-Za-z0-9_-]{22,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{20,}\.|-----BEGIN [A-Z ]*PRIVATE KEY-----|AKIA[A-Z0-9]{16}")
personal=re.compile(rb"(?i)[a-z]:[\\/]+users[\\/]+")
literal=re.compile(rb"""(?i)(?:JWT_SECRET|API_KEY|STUDIO_DB_PASSWORD|password)\s*[:=]\s*["']?[a-z0-9_+./-]{10,}""")
paths=[Path(p) for p in git("ls-files","-co","--exclude-standard","-z").decode().split("\0") if p and Path(p).is_file()]
report=Counter()
for f in paths:
    data=f.read_bytes()
    for k,pat in [("key",secret),("personal_path",personal),("review_literal",literal)]:
        if pat.search(data):
            report[k]+=1
            if k!="review_literal": print(k,f)
    if len(data)>10*1024**2: print("large",f)
print("current",len(paths),max(p.stat().st_size for p in paths),report)
process=subprocess.Popen(["git","cat-file","--batch"],stdin=subprocess.PIPE,stdout=subprocess.PIPE)
total=hits=0
for row in git("rev-list","--objects","--all").splitlines():
    sha=row.split()[0]
    process.stdin.write(sha+b"\n")
    process.stdin.flush()
    oid,kind,size=process.stdout.readline().split()
    data=process.stdout.read(int(size))
    assert process.stdout.read(1)==b"\n"
    if kind==b"blob":
        total+=1
        if secret.search(data):
            hits+=1
            print("review blob",oid.decode())
process.stdin.close()
assert process.wait()==0
print("history blobs",total,"hits",hits)
