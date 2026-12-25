"""Temporary loopback pgvector database, no host mounts, no existing DB."""
from contextlib import contextmanager
import os
import secrets
import subprocess
import time


def docker(*args, **kwargs):
    return subprocess.check_output(["docker",*args],text=True,timeout=90,**kwargs).strip()


@contextmanager
def isolated():
    password = secrets.token_hex(24)
    cid = docker("run","-d","--rm","-e","POSTGRES_PASSWORD","-p","127.0.0.1::5432",
                 "--shm-size=256m","pgvector/pgvector:pg16",env={**os.environ,"POSTGRES_PASSWORD":password})
    try:
        port = docker("port",cid,"5432/tcp").split(":")[-1]
        for _ in range(60):
            if subprocess.run(["docker","exec",cid,"pg_isready","-h","127.0.0.1","-U","postgres"],
                              stdout=subprocess.DEVNULL,timeout=10).returncode==0:
                break
            time.sleep(.5)
        else:
            raise TimeoutError("pgvector startup")
        yield f"postgresql+asyncpg://postgres:{password}@127.0.0.1:{port}/postgres"
    finally:
        docker("stop","-t","3",cid)
