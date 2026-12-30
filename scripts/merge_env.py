"""Atomically replace only known configuration keys; do not source or print secrets."""
import os
import sys
import tempfile
from pathlib import Path

allowed={"DEMO_AI_DAILY","LLM_BASE_URL","LLM_MODEL","LLM_PROJECT","LLM_API_KEY","GITHUB_REPORTER_TOKEN","PUBLIC_BASE_URL"}
def merge(destination, patch):
    dst=Path(destination); values={}
    for line in Path(patch).read_text().splitlines():
        name,sep,value=line.partition("=")
        if not sep or name not in allowed:raise ValueError("Unexpected setting")
        values[name]=line
    original=dst.read_text().splitlines()
    lines=[line for line in original if line.partition("=")[0] not in values]
    lines.extend(values.values())
    fd,tmp=tempfile.mkstemp(dir=dst.parent,prefix=".env.")
    try:
        with os.fdopen(fd,"w") as f:f.write("\n".join(lines)+"\n")
        os.replace(tmp,dst)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
    print("CONFIGURATION_UPDATED",", ".join(sorted(values)))

if __name__=="__main__":merge(sys.argv[1],sys.argv[2])
