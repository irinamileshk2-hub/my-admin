"""One client at a time. All transitions run in the caller's write transaction."""
import json
from datetime import timedelta
from .store import stamp, utcnow

def paused(c,tid,peer):
    return bool(c.execute("""SELECT 1 FROM handoff WHERE tenant_id=? AND peer=?
                        AND (until_at IS NULL OR until_at>?)""",(tid,peer,stamp(utcnow()))).fetchone())

def consume(db,c,tid,peer,key,text):
    row=c.execute("SELECT done FROM inbox WHERE tenant_id=? AND event_key=?",(tid,key)).fetchone()
    if row and row["done"]:return True
    if not paused(c,tid,peer):return False
    if not c.execute("SELECT 1 FROM outbox WHERE dedup=?",(f"reply:{tid}:{key}",)).fetchone():
        db.record(c,tid,peer,"user",text)
    c.execute("UPDATE inbox SET done=1,last_error=NULL WHERE tenant_id=? AND event_key=?",(tid,key))
    return True

def pause(db,c,tid,peer,minutes=30,automatic=False):
    until=stamp(utcnow()+timedelta(minutes=minutes)) if minutes else None
    if automatic:
        prior=c.execute("SELECT until_at FROM handoff WHERE tenant_id=? AND peer=?",(tid,peer)).fetchone()
        if prior and (prior["until_at"] is None or prior["until_at"]>until):until=prior["until_at"]
    c.execute("""INSERT INTO handoff(tenant_id,peer,until_at) VALUES(?,?,?)
        ON CONFLICT(tenant_id,peer) DO UPDATE SET until_at=excluded.until_at""",(tid,peer,until))
    c.execute("DELETE FROM pending WHERE tenant_id=? AND peer=?",(tid,peer))
    c.execute("""UPDATE history SET role='suppressed' WHERE tenant_id=? AND peer=? AND role='assistant'
                 AND reply_key IN (SELECT dedup FROM outbox WHERE tenant_id=? AND peer=? AND sent=0)""",(tid,peer,tid,peer))
    c.execute("UPDATE outbox SET sent=2,last_error=NULL WHERE tenant_id=? AND peer=? AND sent=0 AND dedup LIKE ?",(tid,peer,"reply:%"))
    # Mark in-flight requests too, so an immediate resume cannot revive an old response.
    for r in c.execute("SELECT event,event_key FROM inbox WHERE tenant_id=? AND done=0 ORDER BY id",(tid,)).fetchall():
        try:
            event=json.loads(r["event"])
            msg=event["object"].get("message",event["object"])
            if event["type"]=="message_new" and msg.get("peer_id")==peer==msg.get("from_id"):
                consume(db,c,tid,peer,r["event_key"],msg.get("text") or "Сообщение без текста")
        except (ValueError,KeyError,TypeError,AttributeError):continue

def outgoing(db,c,tid,msg):
    peer=msg["peer_id"]
    rid=msg.get("random_id")
    mid=msg.get("id")
    own=bool(rid and c.execute("SELECT 1 FROM outbox WHERE tenant_id=? AND peer=? AND random_id=?",(tid,peer,rid)).fetchone())
    if not own and mid:
        own=c.execute("SELECT 1 FROM outbox WHERE tenant_id=? AND peer=? AND vk_id=?",(tid,peer,mid)).fetchone()
    if not own and not rid:
        # Older API payloads can omit both identifiers. Only match recent send attempts.
        own=c.execute("""SELECT 1 FROM outbox WHERE tenant_id=? AND peer=? AND body=?
                 AND attempted_at>=? AND (vk_id IS NULL OR ?=0)""",
                 (tid,peer,msg.get("text",""),stamp(utcnow()-timedelta(seconds=60)),mid or 0)).fetchone()
    if not own:
        pause(db,c,tid,peer,automatic=True)
        db.record(c,tid,peer,"manual",str(msg.get("text") or "Сообщение без текста"))
