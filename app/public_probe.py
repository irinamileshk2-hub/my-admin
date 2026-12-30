"""Check the actual HTTPS site without credentials or disabling TLS verification."""
import json
import sys
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import urlopen

def check(host,open_url=urlopen):
    base="https://"+host
    def get(path,origin=base):
        with open_url(origin+path,timeout=7) as response:
            final=urlsplit(response.geturl())
            if final.scheme!="https" or final.netloc!=host:
                raise ValueError("unexpected HTTPS destination")
            return json.loads(response.read(4096)) if path=="/health" else response.read(100000).decode()
    status=get("/health")
    if status.get("service")!="my-admin-public" or status.get("status")!="ok" or status.get("db") is not True:
        raise ValueError("wrong service or DB not ready")
    home=get("/")
    if "Мой администратор" not in home or 'id="quick"' not in home:
        raise ValueError("wrong homepage or demo missing")
    login=get("/master/login")
    if 'type="password"' not in login or 'action="/master/login"' not in login:
        raise ValueError("master login missing")
    for path in ("/master-admin/invites","/onboarding/new","/studio"):
        try:get(path)
        except HTTPError as exc:
            if exc.code==404:continue
            raise
        raise ValueError("operator route exposed")
    get("/",origin="http://"+host)
    return True

if __name__=="__main__":
    try:
        check(sys.argv[1])
    except Exception as exc:
        print("MY_ADMIN_PUBLIC_HTTPS_PENDING",type(exc).__name__)
        sys.exit(1)
    print("MY_ADMIN_PUBLIC_HTTPS_OK")
