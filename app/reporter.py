"""Publish allowlisted operational statistics to the project's public issue."""
import json
import logging
import os
import re
import time
import httpx

from .store import stamp, utcnow

ISSUE="https://api.github.com/repos/irinamileshk2-hub/my-admin/issues/1"
log=logging.getLogger("my-admin")

def safe_error(value):
    if not value:return "OK"
    if re.match(r"^HTTP [1-5][0-9]{2}\b",value):
        reason=re.search(r" \[reason=(response_format|model|project|tokens|messages)\]$",value)
        return value[:8]+(f" ({reason.group(1)})" if reason else "")
    kind=value.split(":",1)[0]
    return kind if kind in {"MissingKey","TimeoutError","ConnectError","ValidationError","InvalidResponse","HTTPStatusError","ModelError"} else "OtherError"

def snapshot(db,workers=None):
    metrics=db.rows("SELECT id,created,model,error,elapsed,input,output FROM metrics ORDER BY id DESC LIMIT 10")
    recent=[]
    for row in metrics:
        model=row["model"] or ""
        if model not in {"deepseek-flash","deepseek-v4-pro","gpt-4o-mini","gpt-4.1-mini"}:
            model=model.rsplit("/",1)[-1] if model.startswith("gpt://") and model.rsplit("/",1)[-1] in {"yandexgpt-5.1","yandexgpt-lite","latest"} else "configured"
        recent.append({"at":row["created"],"model":model,"result":safe_error(row["error"]),
                       "seconds":round(row["elapsed"],2) if row["elapsed"] is not None else None,
                       "input":row["input"],"output":row["output"]})
    vk=[]
    if workers:
        for status in list(workers.status.values()):
            match=re.search(r"VK .*?код (\d+)",status)
            vk.append("connected" if status=="Подключён" else f"VK code {match.group(1)}" if match else "not connected")
    return {"vk":vk,"calls":db.rows("SELECT count(*) n FROM metrics")[0]["n"],"recent_ai":recent,
            "inbox_pending":db.rows("SELECT count(*) n FROM inbox WHERE done=0")[0]["n"],
            "messages_sent":db.rows("SELECT count(*) n FROM outbox WHERE sent=1")[0]["n"],
            "outbox_pending":db.rows("SELECT count(*) n FROM outbox WHERE sent=0")[0]["n"]}

def publish(report,token):
    body="Автоматическая диагностика VPS (UTC "+stamp(utcnow())+").\n\nТолько технические счётчики и коды ошибок.\n\n```json\n"+json.dumps(report,ensure_ascii=False,indent=2)+"\n```"
    with httpx.Client(timeout=15) as client:
        r=client.patch(ISSUE,headers={"Authorization":"Bearer "+token,"Accept":"application/vnd.github+json",
                      "X-GitHub-Api-Version":"2022-11-28"},json={"body":body})
        r.raise_for_status()

def run(db,workers):
    token=os.getenv("GITHUB_REPORTER_TOKEN","")
    if not token:return
    previous=None
    while not workers.stop.is_set():
        try:
            report=snapshot(db,workers)
            if report!=previous:
                publish(report,token);previous=report
                log.info("GITHUB_DIAGNOSTICS_PUBLISHED")
        except httpx.HTTPStatusError as exc:log.warning("GITHUB_DIAGNOSTICS_FAILED HTTP %s",exc.response.status_code)
        except Exception as exc:log.warning("GITHUB_DIAGNOSTICS_FAILED %s",type(exc).__name__)
        workers.stop.wait(30 if previous is not None else 60)
