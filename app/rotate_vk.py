"""Rotate the existing demo community key; accepts secret only through stdin."""
import os
import sys
from .store import Store

def rotate(db, group_id, key):
    key=key.strip()
    if not key or any(ch.isspace() for ch in key):
        raise ValueError("VK key must be non-empty and contain no spaces")
    with db.tx(True) as c:
        result=c.execute("""UPDATE tenants SET
            cursor=CASE WHEN token<>? THEN NULL ELSE cursor END,
            token=? WHERE group_id=?""",(key,key,group_id))
        if result.rowcount!=1:
            raise ValueError("Demo community not found")
    print("VK_KEY_UPDATED",group_id)

if __name__=="__main__":
    rotate(Store.runtime(),int(os.getenv("DEMO_GROUP_ID","244643963")),sys.stdin.read())
