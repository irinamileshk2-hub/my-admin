import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

scripts = Path(__file__).resolve().parents[1]/"scripts"
spec = importlib.util.spec_from_file_location("cleanup", scripts/"remove-legacy.py")
cleanup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleanup)


class Hosting(unittest.TestCase):
    def test_cleanup_scope(self):
        for unit in ('openvpn-server@server.service','x-ui.service','zabbix-agent.service','xray.service'):
            self.assertTrue(cleanup.UNIT.fullmatch(unit))
        for unit in ('ssh.service','docker.service','my-admin-backup.timer','x-ui-other.service'):
            self.assertFalse(cleanup.UNIT.fullmatch(unit))
        with self.assertRaises(SystemExit):
            cleanup.check_plan('Purg openvpn\nRemv nginx', ['openvpn'])
        with self.assertRaises(SystemExit):
            cleanup.check_path(Path('/etc/openvpn'),[Path('/etc/openvpn/shared')])
        with patch.dict(os.environ,SSH_CONNECTION='1.2.3.4 123 95.140.152.161 22'), patch.object(cleanup,'run',return_value='1.2.3.4 dev tun0'):
            with self.assertRaises(SystemExit):
                cleanup.check_ssh()

    def test_delete_only_discovered_paths_in_fixture(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            legacy=root/'x-ui'
            legacy.mkdir()
            keep=root/'my-admin'
            keep.write_text('keep')
            (legacy/'link').symlink_to(keep)
            with patch("builtins.print"), patch.object(cleanup,'paths',side_effect=[[legacy],[]]), patch.object(cleanup,'check_ssh'), patch.object(cleanup,'package_list',return_value=[]), patch.object(cleanup,'inventory',return_value=[]), patch.object(cleanup,'run',return_value=''):
                cleanup.main(True)
            self.assertFalse(legacy.exists())
            self.assertEqual(keep.read_text(),'keep')

    def test_pause_old_stack(self):
        for clients in ['0','1','error']:
            with tempfile.TemporaryDirectory() as folder:
                p=Path(folder)
                (p/'.env').write_text('test')
                (p/'compose.yaml').touch()
                (p/'mem').write_text('MemAvailable: 600000 kB\n')
                script=(scripts/'prepare-production.sh').read_text().replace('/opt/my-admin',folder).replace('/var/lib/docker',folder).replace('/proc/meminfo',folder+'/mem')
                (p/'docker').write_text("""#!/bin/bash
case "$*" in
 *npm-npm-1) echo "true jc21/nginx-proxy-manager";;
 "compose ps"*) echo db;;
 inspect*n8n-runners-prod) echo "true n8nio/runners:2";;
 inspect*n8n*) echo "true n8nio/n8n:2";;
 inspect*postgres-prod) echo "true postgres:16";;
 exec*) echo "$CLIENTS";;
 stop*) echo "$4" >>stopped;;
esac
""")
                (p/'docker').chmod(0o755)
                (p/'df').write_text('#!/bin/sh\necho "dev 2000000 0 2000000"\n')
                (p/'df').chmod(0o755)
                (p/'free').symlink_to('/bin/true')
                result=subprocess.run(['bash','-s','--','keep','pause-n8n'],input=script,text=True,capture_output=True,
                    env={**os.environ,'PATH':folder+':'+os.environ['PATH'],'CLIENTS':clients})
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertEqual((p/'stopped').read_text().splitlines(),['n8n-n8n-1','n8n-prod','n8n-runners-prod']+(['postgres-prod'] if clients=='0' else []))

class Monitor(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=r=Path(temp.name)
        self.env=dict(os.environ,PATH=str(r)+":"+os.environ["PATH"],MY_ADMIN_DIR=str(r),MY_ADMIN_HEALTH_DIR=str(r/"state"),MY_ADMIN_BACKUP_DIR=str(r),MY_ADMIN_DEPLOY_LOCK=str(r/"deploy.lock"),MY_ADMIN_PREVIOUS_ENV=str(r/".env"))
        (r/".env").write_text("fake")
        (r/"docker").write_text("""#!/bin/bash
case "$*" in
  *"compose ps"*) echo "$4";;
  inspect*) if [[ "$4" == "$FAIL" ]]; then echo unhealthy; else echo healthy; fi;;
  *restart*) echo "$*" >> actions;;
  *pg_dump*) echo dump;;
  *pg_restore*) cat >/dev/null;;
  *psql*) if [[ "$*" == *"my_admin_restore_"* ]]; then echo "$N"; else echo 6; fi;;
esac
""")
        (r/"docker").chmod(0o700)
    def invoke(self,name,*args,**kw):
        return subprocess.run(["bash",str(scripts/name),*args],env=dict(self.env,**kw),capture_output=True,text=True)
    def test_watch(self):
        (self.root/".verified").touch()
        self.assertEqual(self.invoke("watch-health.sh").returncode,0)
        for _ in range(4):self.invoke("watch-health.sh",FAIL="db")
        self.assertFalse((self.root/"actions").exists())
        for _ in range(6):self.invoke("watch-health.sh",FAIL="public")
        self.assertEqual((self.root/"actions").read_text().splitlines(),["compose restart --no-deps public"])
        (self.root/".verified").unlink()
        self.assertIn("BACKUP_OVERDUE",self.invoke("watch-health.sh").stdout)
    def test_backup_verification(self):
        failed=self.invoke("backup.sh","--verify-restore",N="5")
        self.assertIn("MISMATCH",failed.stdout)
        self.assertFalse((self.root/".verified").exists())
        ok=self.invoke("backup.sh","--verify-restore",N="6")
        self.assertEqual(ok.returncode,0,ok.stderr)
        self.assertTrue((self.root/".verified").is_file())
