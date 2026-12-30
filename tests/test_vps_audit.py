import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location("audit",Path(__file__).resolve().parents[1]/"scripts/vps-audit.py")
audit=importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


class HostInventory(unittest.TestCase):
    def test_redaction_and_nonstandard_binding(self):
        config="""===HOST===
server_name productionai.ru;
set $forward_scheme http;
set $server "my-admin-master-web";
set $port 8080;
set $password DO_NOT_PRINT;
ssl_certificate /private/DO_NOT_PRINT;
===HOST===
server_name n8n.example.org;
set $server "n8n";
"""
        ports={"81/tcp":[dict(HostIp="127.0.0.1",HostPort="8188")],"443/tcp":None}
        line="/proxy|jc21/nginx-proxy-manager|running|healthy|0|"+json.dumps(ports)+"|net my-admin-public-web"
        with patch.object(audit,"run",side_effect=["abc",line,config]):
            item=audit.containers()[0]
        self.assertTrue(item["public_network"])
        self.assertEqual(item["admin_bindings"],[dict(address="127.0.0.1",port="8188")])
        self.assertEqual(item["proxy_hosts"][0]["target"]["server"],"my-admin-master-web")
        self.assertEqual(item["proxy_hosts"][1]["domains"],["n8n.example.org"])
        self.assertNotIn("DO_NOT_PRINT",json.dumps(item))

    def test_unavailable_is_distinct_from_empty(self):
        with patch.object(audit,"run",side_effect=[None,""]):
            self.assertIsNone(audit.containers())
            self.assertEqual(audit.containers(),[])
