"""Read-only host inventory. Run over SSH with python3 -; never dump env, logs or nginx files."""
import datetime
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

DOMAIN = "productionai.ru"
NETWORK = "my-admin-public-web"


def run(*args, timeout=8):
    try:
        proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=timeout, text=True, errors="replace")
        return proc.stdout.strip() if proc.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def routes(text):
    # Only extract plain DNS names and NPM's fixed upstream variables.
    result = []
    for part in text.split("===HOST==="):
        names = re.findall(r"(?m)^\s*server_name\s+([a-zA-Z0-9.* _-]+);", part)
        if not names:
            continue
        fields = dict(re.findall(r'(?m)^\s*set\s+\$(forward_scheme|server|port)\s+["\x27]?([\w.:-]+)["\x27]?\s*;',part))
        result.append({"domains":sorted(set(" ".join(names).split())), "target":fields,
                       "ssl_configured":bool(re.search(r"(?m)^\s*ssl_certificate\s",part))})
    return result


def containers():
    fmt = '{{.Name}}|{{.Config.Image}}|{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}|{{.RestartCount}}|{{json .NetworkSettings.Ports}}|{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}'
    ids = run("docker","ps","-aq")
    if ids is None:
        return None
    if not ids:
        return []
    raw = run("docker","inspect","--format",fmt,*ids.split(),timeout=20)
    if raw is None:
        return None
    result = []
    for line in raw.splitlines():
        name,image,status,health,restarts,ports,nets = line.split("|")
        name = name.lstrip("/")
        mappings = [(binding["HostIp"],binding["HostPort"],inner)
                    for inner,bindings in (json.loads(ports) or {}).items() for binding in bindings or []]
        item = dict(name=name,image=image,status=status,health=health,restarts=int(restarts),
                    ports=mappings,networks=nets.split())
        if re.search("nginx-proxy-manager|npmplus",image.lower()) and status=="running":
            item["admin_bindings"] = [dict(address=a,port=p) for a,p,target in mappings if target=="81/tcp"]
            item["public_network"] = NETWORK in nets.split()
            config = run("docker","exec",name,"sh","-c",
                         'for f in /data/nginx/proxy_host/*.conf; do [ -f "$f" ] || continue; echo ===HOST===; grep -E "^[[:space:]]*(server_name|set|ssl_certificate)[[:space:]]" "$f" || :; done')
            item["proxy_hosts"] = routes(config) if config is not None else None
        result.append(item)
    return result


def health(port):
    conn=http.client.HTTPConnection("127.0.0.1",port,timeout=4)
    try:
        conn.request("GET","/health")
        reply=conn.getresponse()
        data=json.loads(reply.read(4096))
        service=data.get("service")
        if service not in ("my-admin-public","my-admin-operator"):
            return "unexpected service"
        return dict(service=service,http=reply.status,db=data.get("db") is True)
    except Exception as exc:
        return type(exc).__name__
    finally:
        conn.close()


def report():
    root=Path("/opt/my-admin")
    files=[p for p in Path("/opt/my-admin-backups").glob("*/database.dump") if not p.parent.name.startswith(".")]
    disk=shutil.disk_usage("/")
    listeners=run("ss","-H","-lntup")
    ports=[]
    for row in (listeners or "").splitlines():
        parts=row.split()
        if len(parts)>=5:
            ports.append([parts[0],parts[4],sorted(set(re.findall(r'\("([^"]+)"',row)))])
    failed=run("systemctl","list-units","--failed","--plain","--no-legend","--no-pager")
    dns=run("getent","ahosts",DOMAIN)
    return dict(version=1,utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        os=run("uname","-sr"),uptime=run("uptime","-p"),cpu=os.cpu_count(),
        memory=run("free","-m"),disk_free_gb=round(disk.free/1e9,2),disk_total_gb=round(disk.total/1e9,2),
        failed_units=[x.split()[0] for x in failed.splitlines() if x.strip()] if failed is not None else None,
        listeners=ports if listeners is not None else None,
        dns_vps=sorted(set(l.split()[0] for l in (dns or "").splitlines() if l.strip())),
        docker=run("docker","version","--format","{{.Server.Version}}"),compose=run("docker","compose","version"),
        projects=run("docker","compose","ls","--all","--quiet"),containers=containers(),
        public_url_configured=run("grep","-Fxc","PUBLIC_BASE_URL=https://"+DOMAIN,str(root/".env"))=="1",
        demo_installed=(root/"app/demo.html").is_file(),public=health(8791),operator=health(8790),
        watch_timer=run("systemctl","is-active","my-admin-watch.timer"),
        watch_result=run("systemctl","show","my-admin-watch.service","--property=Result","--value"),
        verified_backup=bool(run("find","/opt/my-admin-backups/.verified","-mmin","-1800","-print")),
        backup_timer=run("systemctl","is-active","my-admin-backup.timer"),
        newest_dump_utc=datetime.datetime.fromtimestamp(max(p.stat().st_mtime for p in files),datetime.timezone.utc).isoformat() if files else None)


if __name__=="__main__":
    print(json.dumps(report(),ensure_ascii=True))
