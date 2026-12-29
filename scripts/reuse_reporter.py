"""Use an existing explicitly configured reporter token if it may write my-admin issue #1."""
import os
import json
import sys
import urllib.request
import urllib.error
from pathlib import Path
from merge_env import merge
import tempfile

ISSUE="https://api.github.com/repos/irinamileshk2-hub/my-admin/issues/1"

def existing_token(env):
    for line in env.read_text().splitlines():
        if line.startswith("GITHUB_REPORTER_TOKEN="):
            return line.partition("=")[2].strip().strip("'").strip('"')
    return ""

def check(token):
    headers={"Authorization":"Bearer "+token,"Accept":"application/vnd.github+json","X-GitHub-Api-Version":"2022-11-28"}
    try:
        with urllib.request.urlopen(urllib.request.Request(ISSUE,headers=headers),timeout=10) as r:
            title=json.load(r)["title"]
        # Validate write permission without replacing the current report body.
        with urllib.request.urlopen(urllib.request.Request(ISSUE,headers={**headers,"Content-Type":"application/json"},
                 data=json.dumps({"title":title}).encode(),method="PATCH"),timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as exc:return exc.code
    except (OSError,KeyError,ValueError):return 0

def main(env,legacy):
    env=Path(env);legacy=Path(legacy)
    configured=existing_token(env)
    if configured:
        code=check(configured)
        print("GITHUB_REPORTER_EXISTING_OK" if code==200 else f"GITHUB_REPORTER_EXISTING_HTTP_{code}")
        return
    if not legacy.is_file():
        print("GITHUB_REPORTER_NOT_CONFIGURED");return
    token=legacy.read_text().strip()
    if not token or any(ch.isspace() or ch in "'\\" for ch in token):
        print("GITHUB_REPORTER_NOT_CONFIGURED");return
    code=check(token)
    if code!=200:
        print(f"GITHUB_REPORTER_PREVIOUS_TOKEN_HTTP_{code}; update its repository access or supply a new token")
        return
    fd,name=tempfile.mkstemp(dir=env.parent)
    try:
        with os.fdopen(fd,"w") as f:f.write("GITHUB_REPORTER_TOKEN='"+token+"'\n")
        merge(env,name)
    finally:os.unlink(name)
    print("GITHUB_REPORTER_REUSED")

if __name__=="__main__":main(sys.argv[1],sys.argv[2])
