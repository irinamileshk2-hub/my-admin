"""Remove only known legacy service installations on this Ubuntu VPS."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

PACKAGES = re.compile(r'(?:openvpn|openvpn-systemd-resolved|openvpn-as|xray|xray-core|x-ui|3x-ui|zabbix(?:-[a-z0-9.+-]+)?)')
UNIT = re.compile(r'(?:openvpn(?:-server|-client|-iptables|-as)?|xray|x-ui|3x-ui|zabbix-(?:agent2?|server|proxy|java-gateway|web-service))(@[\w.:-]*)?\.(?:service|timer|socket)')
TARGETS = """
/etc/openvpn /var/log/openvpn /var/lib/openvpn /usr/local/openvpn_as /etc/openvpn-as
/usr/local/etc/xray /usr/local/share/xray /usr/local/bin/xray /var/log/xray /etc/xray /var/lib/xray
/etc/x-ui /usr/local/x-ui /usr/bin/x-ui /usr/local/bin/x-ui /var/log/x-ui /var/lib/x-ui
/etc/zabbix /var/log/zabbix /var/lib/zabbix /usr/share/zabbix /etc/apt/sources.list.d/zabbix.list
/etc/apt/sources.list.d/zabbix.sources /etc/logrotate.d/x-ui /etc/logrotate.d/xray
/etc/logrotate.d/openvpn /etc/cron.d/x-ui /etc/cron.d/zabbix
""".split()
ENV = dict(os.environ,LC_ALL="C",DEBIAN_FRONTEND="noninteractive",NEEDRESTART_MODE="l")


def run(*cmd, check=True):
    return subprocess.run(cmd, env=ENV, check=check, text=True, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE).stdout


def inventory():
    result=set()
    for args in [('list-unit-files',),('list-units','--all')]:
        for row in run('systemctl',*args,'--no-legend','--plain','--no-pager').splitlines():
            if row.strip() and UNIT.fullmatch(row.split()[0]):
                result.add(row.split()[0])
    return sorted(result)


def package_list():
    rows=run('dpkg-query','-W','-f=${Package} ${db:Status-Status}\\n')
    return sorted({row.split()[0] for row in rows.splitlines() if row.strip()
                   and PACKAGES.fullmatch(row.split()[0]) and not row.endswith(' not-installed')})


def check_plan(plan, packages):
    for line in plan.splitlines():
        if line.startswith(('Remv ','Purg ','Inst ')):
            if line.startswith('Inst ') or line.split()[1].split(':')[0] not in packages:
                raise SystemExit("UNEXPECTED_PACKAGE_CHANGE "+line.split()[1])


def paths():
    entries=list(map(Path,TARGETS))
    for root in ('/etc/systemd/system','/usr/local/lib/systemd/system','/usr/lib/systemd/system'):
        for entry in Path(root).glob('*'):
            if UNIT.fullmatch(re.sub(r'\.d$', '', entry.name)):
                entries.append(entry)
    return [p for p in entries if p.exists() or p.is_symlink()]


def check_path(p, mounts):
    if p.parent.resolve()!=p.parent or any(p==m or p in m.parents for m in mounts):
        raise SystemExit("SKIP_MOUNT_OR_INDIRECT_PATH "+str(p))


def check_ssh():
    conn=os.getenv("SSH_CONNECTION","").split()
    if len(conn)!=4 or conn[2]!="95.140.152.161":
        raise SystemExit("DIRECT_SSH_REQUIRED")
    route=run('ip','route','get',conn[0]).split()
    if 'dev' not in route or route[route.index('dev')+1].startswith(('tun','tap','wg','xray','vpn','lo')):
        raise SystemExit("CHECK_SSH_ROUTE")


def main(apply):
    if apply:
        check_ssh()
    packages=package_list()
    units=inventory()
    entries=paths()
    print('PACKAGES',*packages)
    print('UNITS',*units)
    print('PATHS',*entries,flush=True)
    if not apply:
        return
    mounts=[Path(line.split()[4]) for line in Path('/proc/self/mountinfo').read_text().splitlines()]
    for p in entries:
        check_path(p,mounts)
    if packages:
        check_plan(run('apt-get','-s','purge',*packages),packages)
    for name in units:
        if '@.' not in name:
            run('systemctl','stop',name,check=False)
        run('systemctl','disable',name,check=False)
    if packages:
        subprocess.run(['apt-get','-y','purge',*packages],env=ENV,check=True,stdin=subprocess.DEVNULL)
    for name in units:
        if '@.' not in name and run('systemctl','is-active',name,check=False).strip() in ('active','activating','deactivating'):
            raise SystemExit("SERVICE_STILL_ACTIVE "+name)
    for p in entries:
        if not p.exists() and not p.is_symlink():
            continue
        check_path(p,mounts)
        if p.is_symlink() or p.is_file():
            p.unlink()
        elif p.is_dir():
            shutil.rmtree(p)
    run('systemctl','daemon-reload')
    remaining=[n for n in run('ps','-eo','comm=').splitlines()
               if re.match(r'^(openvpn|xray|x-ui|3x-ui|zabbix)',n)]
    if remaining or package_list() or paths():
        raise SystemExit('CHECK_RESIDUALS '+' '.join(remaining+package_list()+list(map(str,paths()))))
    print('LEGACY_KNOWN_PATHS_REMOVED')


if __name__=='__main__':
    main(sys.argv[1:]==['--apply'])
