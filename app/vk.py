"""VK Long Poll workers and persistent delivery queue, one worker per community."""
import json
import logging
import threading
import time
from datetime import timedelta
import httpx
from .store import stamp, utcnow, parse_dt, local_label

log=logging.getLogger("my-admin")
VERSION="5.199"

def api(client,t,method,**params):
    r=client.post("https://api.vk.com/method/"+method,data={**params,"v":VERSION,"access_token":t["token"]},timeout=15)
    r.raise_for_status()
    data=r.json()
    if "error" in data:
        raise RuntimeError(f"VK {method}: error {data['error'].get('error_code')}")
    return data["response"]

def receive(db,t,updates,cursor):
    with db.tx(True) as c:
        for event in updates:
            if event.get("type") not in ("message_new","message_reply"): continue
            msg=event.get("object",{}).get("message",event.get("object",{}))
            peer=msg.get("peer_id")
            if not isinstance(peer,int) or peer<=0 or peer>=2000000000:continue
            # An outgoing copy of our reply has nonzero random_id. Manual operator reply pauses automation.
            if event["type"]=="message_reply" and msg.get("random_id",0):continue
            key=event.get("event_id") or f"{event['type']}:{peer}:{msg.get('conversation_message_id',msg.get('id'))}"
            c.execute("INSERT OR IGNORE INTO inbox(tenant_id,event_key,event) VALUES(?,?,?)",(t["id"],key,json.dumps(event)))
        c.execute("UPDATE tenants SET cursor=? WHERE id=?",(str(cursor),t["id"]))

def drain_inbox(db,agent,t):
    for row in db.rows("SELECT * FROM inbox WHERE tenant_id=? AND done=0 ORDER BY id LIMIT 50",(t["id"],)):
        event=json.loads(row["event"])
        msg=event["object"].get("message",event["object"]); peer=msg["peer_id"]
        if event["type"]=="message_reply":
            with db.tx(True) as c:
                if not c.execute("SELECT 1 FROM outbox WHERE tenant_id=? AND peer=? AND body=? ORDER BY id DESC LIMIT 1",(t["id"],peer,msg.get("text",""))).fetchone():
                    c.execute("INSERT OR IGNORE INTO handoff VALUES(?,?)",(t["id"],peer))
        elif msg.get("from_id")==peer:
            agent.process(t["id"],peer,msg.get("text") or "Сообщение без текста",row["event_key"],msg.get("payload"),True)
        with db.tx(True) as c:
            c.execute("UPDATE inbox SET done=1 WHERE id=?",(row["id"],))

def drain_outbox(db,client,t):
    for row in db.rows("SELECT * FROM outbox WHERE tenant_id=? AND sent=0 AND retry_at<=? ORDER BY id LIMIT 30",
                        (t["id"],stamp(utcnow()))):
        if row["dedup"] and row["dedup"].startswith("remind:"):
            booking_id=int(row["dedup"].rsplit(":",1)[-1])
            if not db.rows("SELECT 1 FROM appointments WHERE tenant_id=? AND id=? AND active=1 AND start>?",(t["id"],booking_id,stamp(utcnow()))):
                with db.tx(True) as c:c.execute("UPDATE outbox SET sent=1 WHERE id=?",(row["id"],))
                continue
        params={"peer_id":row["peer"],"message":row["body"],"random_id":row["random_id"]}
        if row["keyboard"]:params["keyboard"]=row["keyboard"]
        try:api(client,t,"messages.send",**params)
        except Exception as exc:
            log.warning("Delivery tenant=%s id=%s failed: %s",t["id"],row["id"],type(exc).__name__)
            with db.tx(True) as c:
                c.execute("UPDATE outbox SET attempts=attempts+1,retry_at=? WHERE id=?",
                    (stamp(utcnow()+timedelta(seconds=min(300,5*2**min(row["attempts"],6)))),row["id"]))
        else:
            with db.tx(True) as c:c.execute("UPDATE outbox SET sent=1 WHERE id=?",(row["id"],))

def reminders(db,t):
    from zoneinfo import ZoneInfo
    now=utcnow(); local=now.astimezone(ZoneInfo(t["timezone"]))
    with db.tx(True) as c:
        rows=c.execute("SELECT * FROM appointments WHERE tenant_id=? AND active=1 AND start>? ORDER BY start",(t["id"],stamp(now))).fetchall()
        for r in rows:
            if now+timedelta(minutes=10)<parse_dt(r["start"])<=now+timedelta(hours=24):
                db.enqueue(c,t["id"],r["peer"],f'Напоминаем о записи: {r["service_name"]}, {local_label(t,parse_dt(r["start"]))}.',
                           dedup=f'remind:{t["id"]}:{r["id"]}')
        if local.hour>=8 and t["owner_id"]:
            today=[r for r in rows if parse_dt(r["start"]).astimezone(local.tzinfo).date()==local.date()]
            summary="\n".join(f'{local_label(t,parse_dt(r["start"]))} — {r["service_name"]}' for r in today)
            db.enqueue(c,t["id"],t["owner_id"],"Расписание на сегодня:\n"+(summary or "Предстоящих записей нет."),
                       dedup=f'morning:{t["id"]}:{local.date()}')

class Workers:
    def __init__(self,db,agent):
        self.db,self.agent=db,agent
        self.stop=threading.Event();self.threads={};self.status={}

    def supervise(self):
        while not self.stop.is_set():
            for t in self.db.rows("SELECT id FROM tenants WHERE enabled=1 AND token!=''"):
                tid=t["id"]
                if tid not in self.threads or not self.threads[tid].is_alive():
                    th=threading.Thread(target=self.worker,args=(tid,),daemon=True)
                    self.threads[tid]=th;th.start()
            self.stop.wait(3)

    def worker(self,tid):
        with httpx.Client(timeout=30) as client:
            server=None
            while not self.stop.is_set():
                t=self.db.tenant(tid)
                if not t["enabled"] or not t["token"]:return
                try:
                    drain_inbox(self.db,self.agent,t)
                    reminders(self.db,t)
                    drain_outbox(self.db,client,t)
                    if server is None:
                        server=api(client,t,"groups.getLongPollServer",group_id=t["group_id"])
                        # Resume from persisted cursor where VK permits it.
                        server["ts"]=t["cursor"] or server["ts"]
                    response=client.get(server["server"],params={"act":"a_check","key":server["key"],"ts":server["ts"],"wait":5},timeout=12)
                    response.raise_for_status();data=response.json()
                    if data.get("failed")==1:
                        log.warning("VK cursor expired for tenant %s; some events may be missing",tid)
                        receive(self.db,t,[],data["ts"]);server["ts"]=data["ts"]
                    elif data.get("failed"):
                        # VK failed=3 loses cursor; reconnect with fresh cursor.
                        if data["failed"]==3:
                            with self.db.tx(True) as c:c.execute("UPDATE tenants SET cursor=NULL WHERE id=?",(tid,))
                        server=None
                    else:
                        receive(self.db,t,data.get("updates",[]),data["ts"]);server["ts"]=data["ts"]
                        self.status[tid]="Подключён"
                except Exception as exc:
                    self.status[tid]=f"Ошибка подключения: {type(exc).__name__}"
                    log.warning("Tenant %s worker: %s",tid,str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__)
                    server=None;self.stop.wait(5)
