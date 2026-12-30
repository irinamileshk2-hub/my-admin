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
