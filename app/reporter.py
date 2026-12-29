"""Publish allowlisted operational statistics to the project's public issue."""
import json
import logging
import os
import re
import time
import httpx

from .store import stamp, utcnow

ISSUE="https://api.github.com/repos/irinamileshk2-hub/my-admin/issues/1"
PILOT_ISSUE=ISSUE.rsplit("/",1)[0]+"/2"
DEPLOY_ISSUE=ISSUE.rsplit("/",1)[0]+"/4"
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
        for tid in list(workers.status):
            status=workers.connection_status(tid) if hasattr(workers,"connection_status") else workers.status[tid]
            match=re.search(r"VK .*?код (\d+)",status)
            vk.append("connected" if status=="Подключён" else f"VK code {match.group(1)}" if match else "not connected")
    return {"vk":vk,"calls":db.rows("SELECT count(*) n FROM metrics")[0]["n"],"recent_ai":recent,
            "inbox_pending":db.rows("SELECT count(*) n FROM inbox WHERE done=0")[0]["n"],
            "inbox_failed":db.rows("SELECT count(*) n FROM inbox WHERE done=2")[0]["n"],
            "vk_gap_unreviewed":db.rows("SELECT count(*) n FROM tenants WHERE poll_gap_at IS NOT NULL")[0]["n"],
            "outbox_retrying":db.rows("SELECT count(*) n FROM outbox WHERE sent=0 AND attempts>0")[0]["n"],
            "outbox_skipped":db.rows("SELECT count(*) n FROM outbox WHERE sent=2")[0]["n"],
            "worker_errors":len(getattr(workers,"lane_errors",{})) if workers else 0,
            "supervisor_error":bool(getattr(workers,"supervisor_error",None)),
            "oldest_pending_inbox":db.rows("SELECT min(received) oldest FROM inbox WHERE done=0")[0]["oldest"],
            "oldest_pending_outbox":db.rows("SELECT min(queued) oldest FROM outbox WHERE sent=0")[0]["oldest"],
            "pilot_leads_new":db.rows("SELECT count(*) n FROM pilot_leads WHERE status='new'")[0]["n"],
            "pilot_feedback_open":db.rows("SELECT count(*) n FROM pilot_feedback WHERE resolved=0")[0]["n"],
            "pilot_accounts_started":db.rows("SELECT count(*) n FROM master_accounts WHERE active=1 AND trial_started IS NOT NULL")[0]["n"],
            "messages_sent":db.rows("SELECT count(*) n FROM outbox WHERE sent=1")[0]["n"],
            "outbox_pending":db.rows("SELECT count(*) n FROM outbox WHERE sent=0")[0]["n"]}

def pilot_snapshot(db):
    """Review only the configured demo owner's own incoming events and linked replies."""
    group=int(os.getenv("DEMO_GROUP_ID","244643963"))
    studios=db.rows("SELECT id,owner_id,timezone,faq,hours FROM tenants WHERE group_id=? AND owner_id>0",(group,))
    if not studios:return {"status":"demo owner not configured"}
    t=studios[0]; tid=t["id"]; peer=t["owner_id"]
    events=[]
    # The inbox retains incoming VK messages, including those not handled by the agent.
    for row in db.rows("SELECT event_key,event,done FROM inbox WHERE tenant_id=? ORDER BY id DESC LIMIT 250",(tid,)):
        try:
            event=json.loads(row["event"])
            msg=event["object"].get("message",event["object"])
            if event.get("type")!="message_new" or msg.get("from_id")!=peer or msg.get("peer_id")!=peer:continue
        except (TypeError,ValueError,KeyError,AttributeError):continue
        entry={"at_unix":msg.get("date"),"incoming":str(msg.get("text") or "")[:4000],
               "button_pressed":bool(msg.get("payload")),"processed":row["done"]==1,"processing_failed":row["done"] in (2,3)}
        key=row["event_key"]
        sent=db.rows("SELECT body,sent,attempts,keyboard FROM outbox WHERE tenant_id=? AND peer=? AND dedup IN (?,?) ORDER BY id",
                     (tid,peer,f"reply:{tid}:{key}",f"owner:{tid}:{key}"))
        entry["outgoing"]=[{"text":r["body"][:4000],"sent":r["sent"]==1,"skipped":r["sent"]==2,"attempts":r["attempts"],"has_button":bool(r["keyboard"])} for r in sent]
        traces=db.rows("SELECT context,decision,error FROM pilot_trace WHERE tenant_id=? AND peer=? AND event_key=?",(tid,peer,key))
        if traces:
            trace=traces[0]
            entry["decision"]=json.loads(trace["decision"]) if trace["decision"] else None
            if entry["decision"] and isinstance(entry["decision"].get("answer"),str):
                entry["decision"]["answer"]=entry["decision"]["answer"][:4000]
            entry["error"]=safe_error(trace["error"])
            entry["context"]=json.loads(trace["context"])
        events.append(entry)
        if len(events)>=30:break
    # Retain full context for the latest actual model invocation, not a copy for each turn.
    latest=None
    for entry in events:
        ctx=entry.pop("context",None)
        if ctx is not None and latest is None:latest=ctx
    model_context=latest
    report={"scope":"demo owner only","services":db.services(tid),"hours":json.loads(t["hours"]),
            "timezone":t["timezone"],"faq":t["faq"],"latest_model_context":model_context,
            "test_bookings":db.rows("""SELECT id,service_name,price,start,"end",active FROM appointments
                WHERE tenant_id=? AND peer=? ORDER BY id DESC LIMIT 30""",(tid,peer)),
            "test_reminders":db.rows("SELECT body,sent,attempts FROM outbox WHERE tenant_id=? AND peer=? AND dedup LIKE ? ORDER BY id DESC LIMIT 20",
                                    (tid,peer,f"remind:{tid}:%")),
            "turns":list(reversed(events))}
    # GitHub issue bodies have a finite size. Drop oldest turns first, not new errors.
    def size():return len(json.dumps(report,ensure_ascii=False,indent=2).encode("utf-8"))
    if size()>45000:report["latest_model_context"]=None;report["context_omitted_due_to_size"]=True
    while size()>45000 and len(report["turns"])>1:
        report["turns"].pop(0);report["older_turns_omitted"]=True
    if size()>45000:
        report={"scope":"demo owner only","status":"report too large","turns":report["turns"][-1:]}
    return report

def publish(report,token,issue=ISSUE):
    title=("Тестовый диалог: входящие, фактические ответы и решения." if issue==PILOT_ISSUE else "Только технические счётчики и коды ошибок." if issue==ISSUE else "Результат установки и тестов PostgreSQL." if issue==DEPLOY_ISSUE else "Автоматическая приёмка: синтетические сценарии.")
    # JSON string data may contain Markdown fences; a longer fence keeps them literal.
    data=json.dumps(report,ensure_ascii=False,indent=2)
    fence="`"*max(3,max((len(m.group())+1 for m in re.finditer(r"`+",data)),default=3))
    body="Автоматическая диагностика VPS (UTC "+stamp(utcnow())+").\n\n"+title+"\n\n"+fence+"json\n"+data+"\n"+fence
    with httpx.Client(timeout=15) as client:
        r=client.patch(issue,headers={"Authorization":"Bearer "+token,"Accept":"application/vnd.github+json",
                      "X-GitHub-Api-Version":"2022-11-28"},json={"body":body})
        r.raise_for_status()

def public_readiness():
    """Periodic external HTTPS check; publish only the resulting status."""
    from urllib.parse import urlsplit
    from .access import public_base
    from .public_probe import check
    try:
        base=public_base(os.getenv("PUBLIC_BASE_URL",""))
        if not base:return "not_configured"
        check(urlsplit(base).netloc)
        return "ready"
    except Exception:return "pending_or_wrong_route"

def run(db,workers):
    token=os.getenv("GITHUB_REPORTER_TOKEN","")
    if not token:return
    previous=None; previous_pilot=None; last_report=0.0
    public_status=None; last_public_check=0.0
    while not workers.stop.is_set():
        try:
            if public_status is None or time.monotonic()-last_public_check>=300:
                public_status=public_readiness();last_public_check=time.monotonic()
            report=snapshot(db,workers)
            report["public_https"]=public_status
            if report!=previous or time.monotonic()-last_report>=300:
                publish(report,token);previous=report;last_report=time.monotonic()
                log.info("GITHUB_DIAGNOSTICS_PUBLISHED")
        except httpx.HTTPStatusError as exc:log.warning("GITHUB_DIAGNOSTICS_FAILED HTTP %s",exc.response.status_code)
        except Exception as exc:log.warning("GITHUB_DIAGNOSTICS_FAILED %s",type(exc).__name__)
        try:
            pilot=pilot_snapshot(db)
            if pilot!=previous_pilot:
                publish(pilot,token,PILOT_ISSUE);previous_pilot=pilot
                log.info("GITHUB_PILOT_DIALOGUE_PUBLISHED")
        except httpx.HTTPStatusError as exc:log.warning("GITHUB_PILOT_DIALOGUE_FAILED HTTP %s",exc.response.status_code)
        except Exception as exc:log.warning("GITHUB_PILOT_DIALOGUE_FAILED %s",type(exc).__name__)
        workers.stop.wait(30 if previous is not None else 60)

def deployment_report(exit_code,log_text,environ=None):
    env=os.environ if environ is None else environ
    for key in ("GITHUB_REPORTER_TOKEN","LLM_API_KEY","DEMO_VK_TOKEN","ADMIN_PASSWORD","POSTGRES_PASSWORD","DATABASE_URL"):
        secret=env.get(key,"")
        if secret:log_text=log_text.replace(secret,"[скрыто]")
    return {"stage":"postgres_unittest","release":env.get("MY_ADMIN_RELEASE_SHA","unknown"),
            "exit_code":exit_code,"result":"PASS" if exit_code==0 else "FAIL","log":log_text[-18000:]}

def main():
    import sys
    if len(sys.argv)==3 and sys.argv[1]=="--deployment":
        try:
            token=os.getenv("GITHUB_REPORTER_TOKEN","")
            if not token:
                print("GITHUB_DEPLOY_REPORT_TOKEN_MISSING");return 1
            publish(deployment_report(int(sys.argv[2]),sys.stdin.read()),token,DEPLOY_ISSUE)
            print("GITHUB_DEPLOY_REPORT_PUBLISHED");return 0
        except httpx.HTTPStatusError as exc:print("GITHUB_DEPLOY_REPORT_FAILED HTTP",exc.response.status_code)
        except Exception as exc:print("GITHUB_DEPLOY_REPORT_FAILED",type(exc).__name__)
        return 1
    from .store import Store
    token=os.getenv("GITHUB_REPORTER_TOKEN","")
    if not token:
        print("GITHUB_PILOT_DIALOGUE_TOKEN_MISSING");return 1
    try:
        report=pilot_snapshot(Store.runtime())
        publish(report,token,PILOT_ISSUE)
        print("GITHUB_PILOT_DIALOGUE_PUBLISHED",len(report.get("turns",[])))
        return 0
    except httpx.HTTPStatusError as exc:
        print("GITHUB_PILOT_DIALOGUE_FAILED HTTP",exc.response.status_code)
    except Exception as exc:
        print("GITHUB_PILOT_DIALOGUE_FAILED",type(exc).__name__)
    return 1

if __name__=="__main__":raise SystemExit(main())
