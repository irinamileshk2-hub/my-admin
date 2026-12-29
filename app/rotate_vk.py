"""Rotate the existing demo community key; accepts secret only through stdin."""
import os
import sys
from .store import Store

def rotate(db, group_id, key):
    key=key.strip()
    if not key or any(ch.isspace() for ch in key):
        raise ValueError("VK key must be non-empty and contain no spaces")
    with db.tx(True) as c:
        c.execute("UPDATE master_accounts SET notification_checked=0 WHERE draft_id IN (SELECT o.id FROM onboarding o JOIN tenants t ON t.id=o.tenant_id WHERE t.group_id=? AND t.token<>?)",(group_id,key))
        result=c.execute("""UPDATE tenants SET
            last_poll_at=NULL,cursor=CASE WHEN token<>? THEN NULL ELSE cursor END,
            token=? WHERE group_id=?""",(key,key,group_id))
        if result.rowcount!=1:
            raise ValueError("Demo community not found")
    print("VK_KEY_UPDATED",group_id)

if __name__=="__main__":
    rotate(Store.runtime(),int(os.getenv("DEMO_GROUP_ID","244643963")),sys.stdin.read())
