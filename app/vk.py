"""VK Long Poll workers and persistent delivery queue, one worker per community."""
import json
import logging
import os
import re
import threading
import time
from datetime import timedelta
import httpx
from .store import stamp, utcnow, parse_dt, local_label
from .agent import master_notice

log=logging.getLogger("my-admin")
VERSION="5.199"

class VKError(RuntimeError):
    def __init__(self, method, code, message, token=""):
        self.code=code
        clean=str(message or "").replace(token,"[скрыто]") if token else str(message or "")
        clean=re.sub(r"(?i)(?:vk1\.a\.|access_token[=:]\s*)[a-z0-9._-]+","[скрыто]",clean)
        self.detail=f"VK {method}: код {code} — {clean[:240]}"
        super().__init__(self.detail)

def vk_hint(exc):
    if isinstance(exc,VKError):
        hints={
            5:"Ключ отклонён. Создайте ключ именно этого сообщества и сохраните его в кабинете.",
            15:"Нет доступа. Проверьте права ключа на сообщения/управление и включение Long Poll API в группе.",
            27:"Метод недоступен с данным типом ключа. Проверьте ключ сообщества.",
            100:"Проверьте ID сообщества, включение Long Poll API и версию API."
        }
        return f"{exc.detail}. {hints.get(exc.code,'')}".strip()
    if isinstance(exc,httpx.HTTPStatusError):return f"VK HTTP {exc.response.status_code}"
    if isinstance(exc,httpx.TimeoutException):return "VK не ответил вовремя"
    return f"Ошибка подключения: {type(exc).__name__}"

def api(client,t,method,**params):
    r=client.post("https://api.vk.com/method/"+method,data={**params,"v":VERSION,"access_token":t["token"]},timeout=15)
    r.raise_for_status()
    data=r.json()
    if "error" in data:
        raise VKError(method,data["error"].get("error_code"),data["error"].get("error_msg"),t["token"])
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
            c.execute("INSERT INTO inbox(tenant_id,event_key,event) VALUES(?,?,?) ON CONFLICT(tenant_id,event_key) DO NOTHING",(t["id"],key,json.dumps(event)))
        c.execute("UPDATE tenants SET cursor=? WHERE id=?",(str(cursor),t["id"]))

def drain_inbox(db,agent,t):
    for row in db.rows("SELECT * FROM inbox WHERE tenant_id=? AND done=0 ORDER BY id LIMIT 50",(t["id"],)):
        event=json.loads(row["event"])
        msg=event["object"].get("message",event["object"]); peer=msg["peer_id"]
        if event["type"]=="message_reply":
            with db.tx(True) as c:
                if not c.execute("SELECT 1 FROM outbox WHERE tenant_id=? AND peer=? AND body=? ORDER BY id DESC LIMIT 1",(t["id"],peer,msg.get("text",""))).fetchone():
                    c.execute("INSERT INTO handoff VALUES(?,?) ON CONFLICT(tenant_id,peer) DO NOTHING",(t["id"],peer))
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
            log.warning("Delivery tenant=%s id=%s failed: %s",t["id"],row["id"],vk_hint(exc))
            with db.tx(True) as c:
                c.execute("UPDATE outbox SET attempts=attempts+1,retry_at=? WHERE id=?",
                    (stamp(utcnow()+timedelta(seconds=min(300,5*2**min(row["attempts"],6)))),row["id"]))
        else:
            with db.tx(True) as c:c.execute("UPDATE outbox SET sent=1 WHERE id=?",(row["id"],))

def reminders(db,t,now=None):
    from zoneinfo import ZoneInfo
    now=now or utcnow(); local=now.astimezone(ZoneInfo(t["timezone"]))
    with db.tx(True) as c:
        rows=c.execute("SELECT * FROM appointments WHERE tenant_id=? AND active=1 AND start>? ORDER BY start",(t["id"],stamp(now))).fetchall()
        for r in rows:
            start=parse_dt(r["start"])
            created=parse_dt(r["created"]) if r["created"] else None
            # One reminder: 24h in advance for early bookings, otherwise 2h.
            # Late bookings need no immediate duplicate of the confirmation.
            lead=timedelta(hours=24) if created is None or created<=start-timedelta(hours=24) else timedelta(hours=2)
            if (created is None or created<=start-lead) and now+timedelta(minutes=10)<start<=now+lead:
                label="💬 КЛИЕНТ · " if t["group_id"]==int(os.getenv("DEMO_GROUP_ID","244643963")) and r["peer"]==t["owner_id"] else ""
                db.enqueue(c,t["id"],r["peer"],label+f'Напоминаем о записи: {r["service_name"]}, {local_label(t,start)}.',
                           dedup=f'remind:{t["id"]}:{r["id"]}')
        if local.hour>=8 and t["owner_id"]:
            today=[r for r in rows if parse_dt(r["start"]).astimezone(local.tzinfo).date()==local.date()]
            summary="\n".join(f'{local_label(t,parse_dt(r["start"]))} — {r["service_name"]}' for r in today)
            db.enqueue(c,t["id"],t["owner_id"],"🔔 МАСТЕРУ · Расписание на сегодня:\n"+(summary or "Предстоящих записей нет."),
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
            server=None; previous_token=None
            while not self.stop.is_set():
                t=self.db.tenant(tid)
                if not t["enabled"] or not t["token"]:return
                if previous_token!=t["token"]:
                    server=None; previous_token=t["token"]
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
                    self.status[tid]=vk_hint(exc)
                    log.warning("Tenant %s worker: %s",tid,self.status[tid])
                    server=None;self.stop.wait(5)

def diagnose(t, configure=False):
    if not t["token"]:return ["Ключ VK ещё не введён"]
    result=[]
    with httpx.Client() as client:
        try:
            perms=api(client,t,"groups.getTokenPermissions")
            result.append("Ключ принят VK; разрешения: "+", ".join(str(p.get("name","")) for p in perms.get("permissions",[])))
        except Exception as exc:result.append(vk_hint(exc))
        if configure:
            try:
                settings=api(client,t,"groups.getLongPollSettings",group_id=t["group_id"])
                events={k:int(v) for k,v in settings.get("events",{}).items() if isinstance(v,(bool,int))}
                events.update(message_new=1,message_reply=1)
                api(client,t,"groups.setLongPollSettings",group_id=t["group_id"],enabled=1,api_version=VERSION,**events)
                result.append("Long Poll включён, события сообщений настроены")
            except Exception as exc:result.append(vk_hint(exc))
        try:
            api(client,t,"groups.getLongPollServer",group_id=t["group_id"])
            result.append("Long Poll доступен (проверка успешна)")
        except Exception as exc:result.append(vk_hint(exc))
    return result
