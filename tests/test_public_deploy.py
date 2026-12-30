"""Exercise the publication decision tree without opening ports or changing a host."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT=Path(__file__).resolve().parents[1]/"scripts"/"publish-public.sh"

class PublicDeploy(unittest.TestCase):
    def simulate(self,scenario,npm_only=False):
        with tempfile.TemporaryDirectory() as path:
            p=Path(path);bin=p/"bin";bin.mkdir()
            source=SCRIPT.read_text().replace("cd /opt/my-admin",f'cd "{p}"').replace("/opt/my-admin-publish.lock",str(p/"publish.lock"))
            (p/"publish.sh").write_text(source)
            (p/".env").write_text("PUBLIC_BASE_URL=https://example.test\n")
            mocks={
                "flock":"exit 0",
                "sleep":"exit 0",
                "ss":'''if [ "$SCENARIO" = occupied ]; then echo "LISTEN 0 100 0.0.0.0:443"; fi''',
                "python3":'''if [ "$1" = "-" ]; then cat >/dev/null; [ "$SCENARIO" != pending ]; exit; fi
if [ "$SCENARIO" = ready ] || [ -f "$MOCK_ROOT/started" ]; then echo MY_ADMIN_PUBLIC_HTTPS_OK; exit 0; fi
exit 1''',
                "docker":'''echo "$*" >> "$MOCK_ROOT/docker.log"
case "$*" in
  "compose ps --status running --services") echo public;;
  "network inspect my-admin-public-web") :;;
  "ps -a --format {{.Names}} {{.Image}} {{.State}}")
    case "$SCENARIO" in
      npm) echo "npm jc21/nginx-proxy-manager:latest running";;
      stopped) echo "npm jc21/nginx-proxy-manager:latest exited";;
      multiple) echo "npm jc21/nginx-proxy-manager running"; echo "other jc21/nginx-proxy-manager running";;
    esac;;
  inspect*) echo unrelated_network;;
  "network connect my-admin-public-web npm") :;;
  *"ps -aq caddy") :;;
  "ps --format {{.Ports}}") :;;
  *"up -d caddy") touch "$MOCK_ROOT/started";;
  *) echo "unexpected mock docker invocation" >&2; exit 1;;
esac'''
            }
            for name,body in mocks.items():
                f=bin/name;f.write_text("#!/bin/bash\n"+body+"\n");f.chmod(0o755)
            result=subprocess.run(["bash",str(p/"publish.sh"),"example.test","192.0.2.1"]+(["npm-only"] if npm_only else []),
                env={**os.environ,"PATH":str(bin)+":"+os.environ["PATH"],"SCENARIO":scenario,"MOCK_ROOT":path},
                text=True,capture_output=True,timeout=10)
            self.assertEqual(result.returncode,int(npm_only and scenario=="free"),result.stdout+result.stderr)
            return result.stdout,(p/"docker.log").read_text()

    def test_pending_dns_does_not_start_proxy(self):
        out,calls=self.simulate("pending")
        self.assertIn("MY_ADMIN_HTTPS_WAITING_FOR_DNS",out)
        self.assertNotIn("up -d caddy",calls)

    def test_existing_npm_only_adds_public_network(self):
        out,calls=self.simulate("npm")
        self.assertIn("MY_ADMIN_NPM_READY",out)
        self.assertIn("http://my-admin-master-web:8080",out)
        self.assertIn("network connect my-admin-public-web npm",calls)
        self.assertNotIn("up -d caddy",calls)

    def test_occupied_port_does_not_start_proxy(self):
        out,calls=self.simulate("occupied")
        self.assertIn("MY_ADMIN_EXISTING_PROXY_NEEDS_HOST",out)
        self.assertNotIn("up -d caddy",calls)

    def test_free_ports_start_only_our_proxy(self):
        out,calls=self.simulate("free")
        self.assertIn("MY_ADMIN_PUBLIC_HTTPS_OK",out)
        self.assertIn("up -d caddy",calls)

    def test_ready_site_does_not_change_proxy(self):
        out,calls=self.simulate("ready")
        self.assertIn("MY_ADMIN_PUBLIC_HTTPS_OK",out)
        self.assertNotIn("up -d caddy",calls)
        self.assertNotIn("network connect",calls)

    def test_existing_inactive_or_ambiguous_proxies_are_not_replaced(self):
        for scenario,marker in [("stopped","NPM_NOT_RUNNING"),("multiple","MULTIPLE_PROXIES")]:
            out,calls=self.simulate(scenario)
            self.assertIn(marker,out)
            self.assertNotIn("network connect",calls)
            self.assertNotIn("up -d caddy",calls)

    def test_npm_only_never_claims_free_ports(self):
        out,calls=self.simulate("free",True)
        self.assertIn("MY_ADMIN_NPM_REQUIRED",out)
        self.assertNotIn("up -d caddy",calls)
        out,calls=self.simulate("npm",True)
        self.assertIn("MY_ADMIN_NPM_READY",out)
        self.assertNotIn("up -d caddy",calls)
