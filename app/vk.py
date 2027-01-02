"""VK Long Poll workers and persistent delivery queue, one worker per community."""
from . import takeover
import hashlib
import json
import logging
import os
import re
import threading
import time
from datetime import timedelta
import httpx
from .store import stamp, utcnow, parse_dt, local_label
from .agent import master_notice, WorkDeferred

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

def receive(db,t,updates,cursor,gap=False):
    """Durably record the batch and cursor together. Ignore responses from a rotated key."""
    if not isinstance(updates,list) or cursor is None:raise ValueError("Invalid Long Poll response")
    with db.tx(True) as c:
        current=c.execute("SELECT token,enabled FROM tenants WHERE id=?",(t["id"],)).fetchone()
        if not current or not current["enabled"] or current["token"]!=t["token"]:return False
        for event in updates:
            if not isinstance(event,dict) or event.get("type") not in ("message_new","message_reply"):continue
            obj=event.get("object")
            msg=obj.get("message",obj) if isinstance(obj,dict) else None
            peer=msg.get("peer_id") if isinstance(msg,dict) else None
            if not isinstance(peer,int) or peer<=0 or peer>=2000000000:
                # Unsupported chats are ignored; malformed personal events are flagged.
                if peer is None:
                    gap=True
                    log.warning("Malformed VK message event tenant=%s",t["id"])
                continue
            mid=msg.get("conversation_message_id") or msg.get("id")
            raw=json.dumps(event)
            key=event.get("event_id") or (f"{event['type']}:{peer}:{mid}" if mid else hashlib.sha256(raw.encode()).hexdigest())
            inserted=c.execute("INSERT INTO inbox(tenant_id,event_key,event,received) VALUES(?,?,?,?) ON CONFLICT(tenant_id,event_key) DO NOTHING",(t["id"],str(key),raw,stamp(utcnow())))
            if inserted.rowcount:
                if event["type"]=="message_reply":
                    takeover.outgoing(db,c,t["id"],msg)
                    c.execute("UPDATE inbox SET done=1 WHERE tenant_id=? AND event_key=?",(t["id"],str(key)))
                elif msg.get("from_id")==peer and takeover.paused(c,t["id"],peer):
                    takeover.consume(db,c,t["id"],peer,str(key),msg.get("text") or "Сообщение без текста")
        c.execute("UPDATE tenants SET cursor=?,last_poll_at=?,poll_gap_at=CASE WHEN ?=1 THEN ? ELSE poll_gap_at END WHERE id=?",
                  (str(cursor),stamp(utcnow()),int(gap),stamp(utcnow()),t["id"]))
    return True

def inbox_failure(db,t,row,exc,peer):
    # Technical details stay bounded and do not include arbitrary payloads.
    attempts=row["attempts"]+1
    reason=type(exc).__name__
    with db.tx(True) as c:
        c.execute("UPDATE inbox SET attempts=?,retry_at=?,last_error=?,done=? WHERE id=?",
                  (attempts,stamp(utcnow()+timedelta(seconds=2**attempts)),reason,2 if attempts>=3 else 0,row["id"]))
        if attempts>=3:
            if isinstance(peer,int) and 0<peer<2000000000:
                c.execute("""INSERT INTO attention(tenant_id,peer,reason,opened) VALUES(?,?,?,?)
                  ON CONFLICT(tenant_id,peer) DO UPDATE SET reason=excluded.reason,opened=excluded.opened""",
                  (t["id"],peer,"Не удалось обработать входящее сообщение",stamp(utcnow())))
                takeover.pause(db,c,t["id"],peer,0)
                db.enqueue(c,t["id"],t["owner_id"],master_notice(t,peer,"Не удалось обработать сообщение. Проверьте диалог в VK."),
                           dedup=f'inbox-error:{t["id"]}:{row["id"]}')
            log.error("Inbox quarantined tenant=%s id=%s error=%s",t["id"],row["id"],reason)
    return attempts>=3

def drain_inbox(db,agent,t,limit=50):
    # One consumer per studio. Do not overtake an earlier event while it is retrying.
    for row in db.rows("SELECT * FROM inbox WHERE tenant_id=? AND done=0 ORDER BY id LIMIT ?",(t["id"],limit)):
        if row["retry_at"]>stamp(utcnow()):break
        current=db.tenant(t["id"])
        if not current["enabled"]:break
        peer=None
        try:
            event=json.loads(row["event"])
            msg=event["object"].get("message",event["object"]);peer=msg["peer_id"]
            if event["type"]=="message_reply":
                with db.tx(True) as c:
                    takeover.outgoing(db,c,t["id"],msg)
                    c.execute("UPDATE inbox SET done=1,last_error=NULL WHERE id=?",(row["id"],))
                continue
            elif msg.get("from_id")==peer:
                agent.process(t["id"],peer,msg.get("text") or "Сообщение без текста",row["event_key"],msg.get("payload"),True)
            with db.tx(True) as c:
                c.execute("UPDATE inbox SET done=1,last_error=NULL WHERE id=?",(row["id"],))
        except WorkDeferred:
            break
        except Exception as exc:
            # A crash after the atomic booking/response transaction can precede
            # marking the inbox row complete. The dedup marker proves completion.
            if db.rows("SELECT 1 FROM outbox WHERE dedup=?",(f'reply:{t["id"]}:{row["event_key"]}',)):
                with db.tx(True) as c:c.execute("UPDATE inbox SET done=1,last_error=NULL WHERE id=?",(row["id"],))
                continue
            if not inbox_failure(db,current,row,exc,peer):break

def skip_delivery(db,row):
    with db.tx(True) as c:c.execute("UPDATE outbox SET sent=2,last_error=NULL WHERE id=?",(row["id"],))

def drain_outbox(db,client,t):
    # Do not overtake an earlier unsent reply for the same recipient; other peers can proceed.
    for row in db.rows("""SELECT * FROM outbox o WHERE tenant_id=? AND sent=0 AND retry_at<=?
                        AND NOT EXISTS (SELECT 1 FROM outbox p WHERE p.tenant_id=o.tenant_id
                            AND p.peer=o.peer AND p.sent=0 AND p.id<o.id)
                        ORDER BY id LIMIT 30""",(t["id"],stamp(utcnow()))):
        current=db.tenant(t["id"])
        if not current["enabled"] or current["token"]!=t["token"]:return
        if not db.rows("SELECT 1 FROM outbox WHERE id=? AND sent=0",(row["id"],)):continue
        if row["dedup"] and row["dedup"].startswith("remind:"):
            booking_id=int(row["dedup"].rsplit(":",1)[-1])
            if not current["reminders_enabled"] or not db.rows("SELECT 1 FROM appointments WHERE tenant_id=? AND id=? AND active=1 AND start>?",(t["id"],booking_id,stamp(utcnow()+timedelta(minutes=10)))):
                skip_delivery(db,row);continue
        if (row["dedup"] or "").startswith("opening:"):
            wid=int(row["dedup"].split(":")[2])
            if row["peer"]!=current["owner_id"] or row["queued"]<stamp(utcnow()-timedelta(minutes=10)) or not db.rows("SELECT 1 FROM waiting WHERE tenant_id=? AND id=? AND closed=0 AND matched=1",(t["id"],wid)):
                skip_delivery(db,row);continue
        if row["dedup"] and row["dedup"].startswith("morning:"):
            from zoneinfo import ZoneInfo
            if not current["morning_enabled"] or row["peer"]!=current["owner_id"] or row["dedup"].rsplit(":",1)[-1]!=utcnow().astimezone(ZoneInfo(current["timezone"])).date().isoformat():
                skip_delivery(db,row);continue
        params={"peer_id":row["peer"],"message":row["body"],"random_id":row["random_id"]}
        if row["keyboard"]:params["keyboard"]=row["keyboard"]
        with db.tx(True) as c:
            if (row["dedup"] or "").startswith(("reply:","remind:")) and takeover.paused(c,t["id"],row["peer"]):
                c.execute("UPDATE outbox SET retry_at=? WHERE id=? AND sent=0",(stamp(utcnow()+timedelta(seconds=60)),row["id"]))
                continue
            if not c.execute("UPDATE outbox SET attempted_at=? WHERE id=? AND sent=0",(stamp(utcnow()),row["id"])).rowcount:continue
        try:vk_id=api(client,current,"messages.send",**params)
        except Exception as exc:
            error=vk_hint(exc)
            log.warning("Delivery tenant=%s id=%s failed: %s",t["id"],row["id"],error)
            with db.tx(True) as c:
                c.execute("UPDATE outbox SET attempts=attempts+1,retry_at=?,last_error=? WHERE id=?",
                    (stamp(utcnow()+timedelta(seconds=min(300,5*2**min(row["attempts"],6)))),error,row["id"]))
        else:
            with db.tx(True) as c:
                c.execute("UPDATE history SET role='assistant' WHERE reply_key=? AND role='suppressed'",(row["dedup"],))
                c.execute("UPDATE outbox SET sent=1,last_error=NULL,vk_id=? WHERE id=?",(vk_id if type(vk_id) is int else None,row["id"]))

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
            if r["peer"] and t["reminders_enabled"] and (created is None or created<=start-lead) and now+timedelta(minutes=10)<start<=now+lead:
                label="💬 КЛИЕНТ · " if t["group_id"]==int(os.getenv("DEMO_GROUP_ID","244643963")) and r["peer"]==t["owner_id"] else ""
                db.enqueue(c,t["id"],r["peer"],label+f'Напоминаем о записи: {r["service_name"]}, {local_label(t,start)}.',
                           dedup=f'remind:{t["id"]}:{r["id"]}')
        if t["morning_enabled"] and local.hour>=t["morning_hour"] and t["owner_id"]:
            today=[r for r in rows if parse_dt(r["start"]).astimezone(local.tzinfo).date()==local.date()]
            summary="\n".join(f'{local_label(t,parse_dt(r["start"]))} — {r["service_name"]}{(" · "+r["client_name"]) if r["client_name"] else ""}' for r in today)
            db.enqueue(c,t["id"],t["owner_id"],"🔔 МАСТЕРУ · Расписание на сегодня:\n"+(summary or "Предстоящих записей нет."),
                       dedup=f'morning:{t["id"]}:{local.date()}')

class Workers:
    """A single app instance, three independent loops per active community."""
    def __init__(self,db,agent):
        self.db,self.agent=db,agent
        self.stop=threading.Event();self.threads={};self.status={};self.last_poll={}
        self.lane_errors={};self.supervisor_error=None

    def supervise(self):
        while not self.stop.is_set():
            try:
                self.supervise_once()
                self.supervisor_error=None
            except Exception as exc:
                self.supervisor_error=type(exc).__name__
                log.warning("VK supervisor retry: %s",self.supervisor_error)
            self.stop.wait(3)

    def supervise_once(self):
        active={t["id"] for t in self.db.rows("SELECT id FROM tenants WHERE enabled=1 AND token!=''")}
        for (tid,lane),th in list(self.threads.items()):
            if not th.is_alive():
                del self.threads[tid,lane]
                if tid not in active:self.lane_errors.pop((tid,lane),None)
        for tid in list(self.status):
            if tid not in active:self.status.pop(tid,None);self.last_poll.pop(tid,None)
        for tid in active:
            for lane,fn in (("poll",self.poll),("process",self.process),("deliver",self.deliver)):
                if (tid,lane) not in self.threads:
                    th=threading.Thread(target=fn,args=(tid,),daemon=True,name=f"vk-{tid}-{lane}")
                    self.threads[tid,lane]=th;th.start()

    def active(self,tid):
        t=self.db.tenant(tid)
        return t if t["enabled"] and t["token"] else None

    def connection_status(self,tid):
        status=self.status.get(tid,"Ожидание подключения")
        if status=="Подключён" and time.monotonic()-self.last_poll.get(tid,0)>45:
            return "Нет свежего ответа VK"
        return status

    def poll(self,tid):
        with httpx.Client(timeout=30) as client:
            server=None;previous_token=None
            while not self.stop.is_set():
                try:
                    t=self.active(tid)
                    if not t:return
                    if previous_token!=t["token"]:
                        server=None;previous_token=t["token"]
                    if server is None:
                        server=api(client,t,"groups.getLongPollServer",group_id=t["group_id"])
                        server["ts"]=t["cursor"] or server["ts"]
                    response=client.get(server["server"],params={"act":"a_check","key":server["key"],"ts":server["ts"],"wait":5},timeout=12)
                    response.raise_for_status();data=response.json()
                    if data.get("failed")==1:
                        log.warning("VK cursor expired tenant=%s; review missed conversations",tid)
                        if receive(self.db,t,[],data["ts"],gap=True):server["ts"]=data["ts"]
                        else:server=None
                    elif data.get("failed"):
                        if data["failed"]==3:
                            with self.db.tx(True) as c:
                                c.execute("UPDATE tenants SET cursor=NULL,last_poll_at=NULL,poll_gap_at=? WHERE id=? AND token=? AND enabled=1",(stamp(utcnow()),tid,t["token"]))
                        server=None
                    else:
                        if receive(self.db,t,data.get("updates",[]),data["ts"]):
                            server["ts"]=data["ts"];self.status[tid]="Подключён";self.last_poll[tid]=time.monotonic()
                        else:server=None
                except Exception as exc:
                    self.status[tid]=vk_hint(exc)
                    log.warning("Tenant %s poll: %s",tid,self.status[tid])
                    server=None;self.stop.wait(5)

    def process(self,tid):
        self.loop(tid,"process",lambda t:drain_inbox(self.db,self.agent,t,limit=10),1)

    def deliver(self,tid):
        with httpx.Client(timeout=15) as client:
            last_reminder=last_wait=0
            def work(t):
                nonlocal last_reminder,last_wait
                if time.monotonic()-last_reminder>=30:
                    reminders(self.db,t);last_reminder=time.monotonic()
                drain_outbox(self.db,client,t)
                if time.monotonic()-last_wait>=300:
                    from .readiness import notify_openings
                    last_wait=time.monotonic()
                    notify_openings(self.db,t)
            self.loop(tid,"deliver",work,1)

    def loop(self,tid,lane,fn,interval):
        while not self.stop.is_set():
            try:
                t=self.active(tid)
                if not t:return
                fn(t);self.lane_errors.pop((tid,lane),None)
                self.stop.wait(interval)
            except Exception as exc:
                self.lane_errors[tid,lane]=type(exc).__name__
                log.warning("Tenant %s %s retry: %s",tid,lane,type(exc).__name__)
                self.stop.wait(5)

def diagnose(t, configure=False):
    if not t["token"]:return ["Ключ VK ещё не введён"]
    result=[]
    with httpx.Client() as client:
        try:
            perms=api(client,t,"groups.getTokenPermissions")
            result.append("Ключ принят VK; разрешения: "+", ".join(str(p.get("name","")) for p in perms.get("permissions",[])))
        except Exception as exc:result.append(vk_hint(exc))
        try:
            settings=api(client,t,"groups.getLongPollSettings",group_id=t["group_id"])
            events=settings.get("events",{})
            for key,label in (("message_new","Входящие сообщения"),("message_reply","Ручные ответы мастера")):
                result.append(label+(" включены" if settings.get("is_enabled",settings.get("enabled",True)) and events.get(key) else " отключены. Включите "+key+" в настройках Long Poll"))
        except Exception as exc:result.append("Не удалось проверить события: "+vk_hint(exc))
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
