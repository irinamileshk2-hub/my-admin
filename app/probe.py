"""Live smoke check with synthetic data; never prints keys or real messages."""
import os
import httpx
from .agent import Model
from .store import Store
from .vk import api

def main():
    db=Store(os.environ["DB_PATH"])
    rows=db.rows("SELECT * FROM tenants WHERE group_id=?",(int(os.getenv("DEMO_GROUP_ID","244643963")),))
    if not rows:
        print("DEMO_MISSING");return 1
    t=rows[0];ok=True
    try:
        reply=Model(db)(t["id"],{"studio":"Тест","services":[{"id":1,"name":"Маникюр","price":1800,"minutes":90}],
                                "message":"Сколько стоит маникюр?","history":[],"verified_owner":False})
        print("LLM_PROBE_OK",reply.kind,reply.answer[:200])
    except Exception as exc:
        print("LLM_PROBE_FAILED",type(exc).__name__,getattr(getattr(exc,"response",None),"status_code",""))
        ok=False
    if t["token"]:
        try:
            with httpx.Client() as client: api(client,t,"groups.getLongPollServer",group_id=t["group_id"])
            print("VK_LONG_POLL_PROBE_OK")
        except Exception as exc:
            print("VK_PROBE_FAILED",type(exc).__name__,str(exc) if isinstance(exc,RuntimeError) else "")
            ok=False
    else:
        print("VK_KEY_NOT_CONFIGURED");ok=False
    print("MY_ADMIN_EXTERNAL_PROBES_OK" if ok else "MY_ADMIN_EXTERNAL_PROBES_INCOMPLETE")
    return 0 if ok else 1

if __name__=="__main__":raise SystemExit(main())
