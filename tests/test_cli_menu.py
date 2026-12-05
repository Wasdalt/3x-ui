"""Tests for the Russian interactive CLI menu and fork-cli-helper.py presets."""

from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("fork_cli_helper", ROOT / "fork-cli-helper.py")
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)

import sys
sys.path.insert(0, str(ROOT / "decoy"))
import reality_routes
import selfsteal_domains
import sni_routes


def create_sample_db(path: Path, with_inbounds=True, with_hosts_table=True):
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE settings (id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT, value TEXT)")
        conn.execute("CREATE TABLE clients (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT)")
        conn.execute(
            """CREATE TABLE inbounds (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER, up INTEGER, down INTEGER, total INTEGER,
                remark TEXT, enable numeric, expiry_time INTEGER,
                listen TEXT, port INTEGER, protocol TEXT,
                settings TEXT, stream_settings TEXT, tag TEXT, sniffing TEXT
            )"""
        )
        if with_hosts_table:
            conn.execute(
                """CREATE TABLE hosts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    group_id TEXT, inbound_id INTEGER NOT NULL, sort_order INTEGER DEFAULT 0,
                    remark TEXT, server_description TEXT, is_disabled numeric DEFAULT 0,
                    is_hidden numeric DEFAULT 0, tags TEXT, address TEXT, port INTEGER DEFAULT 0,
                    security TEXT DEFAULT 'same', sni TEXT, host_header TEXT, path TEXT,
                    alpn TEXT, fingerprint TEXT, created_at INTEGER, updated_at INTEGER
                )"""
            )
        conn.execute("INSERT INTO settings (key, value) VALUES ('webDomain', 'workspace.f2.netstability.ru')")
        conn.execute("INSERT INTO settings (key, value) VALUES ('subDomain', 'workspace.f2.netstability.ru')")
        conn.execute("INSERT INTO settings (key, value) VALUES ('webPort', '12031')")
        conn.execute("INSERT INTO settings (key, value) VALUES ('subPort', '34186')")
        conn.execute("INSERT INTO settings (key, value) VALUES ('subEnable', 'true')")
        conn.execute(
            "INSERT INTO settings (key, value) VALUES ('webCertFile', '/etc/letsencrypt/live/workspace.f2.netstability.ru/fullchain.pem')"
        )
        conn.execute(
            "INSERT INTO settings (key, value) VALUES ('webKeyFile', '/etc/letsencrypt/live/workspace.f2.netstability.ru/privkey.pem')"
        )
        tpl = {
            "outbounds": [{"tag": "direct", "protocol": "freedom"}, {"tag": "blocked", "protocol": "blackhole"}],
            "routing": {
                "domainStrategy": "AsIs",
                "rules": [
                    {"type": "field", "inboundTag": ["api"], "outboundTag": "api"},
                    {"type": "field", "enabled": True, "inboundTag": ["in-443-udp", "in-10443-tcp", "in-8448-tcp", "in-443-tcp"], "outboundTag": "direct"},
                ],
            },
        }
        conn.execute("INSERT INTO settings (key, value) VALUES ('xrayTemplateConfig', ?)", (json.dumps(tpl),))

        if with_inbounds:
            priv, pub = helper.generate_reality_keypair()
            rows = [
                (10, "Hysteria", 1, "", 443, "hysteria", '{"clients":[]}', json.dumps({
                    "network": "hysteria", "security": "tls",
                    "tlsSettings": {"serverName": "studio.f2.netstability.ru", "certificates": [{"certificateFile": "/etc/letsencrypt/live/studio.f2.netstability.ru/fullchain.pem", "keyFile": "/etc/letsencrypt/live/studio.f2.netstability.ru/privkey.pem"}]},
                }), "in-443-udp"),
                (11, "XHTTP-TLS", 1, "", 10443, "vless", '{"clients":[]}', json.dumps({
                    "network": "xhttp", "security": "tls",
                    "xhttpSettings": {"path": "/api/v1/update", "host": "studio.f2.netstability.ru", "mode": "auto"},
                    "tlsSettings": {"serverName": "studio.f2.netstability.ru"},
                    "finalmask": {"quicParams": {}},
                }), "in-10443-tcp"),
                (12, "TCP-Vision", 1, "", 8448, "vless", '{"clients":[]}', json.dumps({
                    "network": "tcp", "security": "tls",
                    "tcpSettings": {"acceptProxyProtocol": False, "header": {"type": "none"}},
                    "tlsSettings": {"serverName": "studio.f2.netstability.ru"},
                    "finalmask": {"tcp": [{"type": "fragment"}]},
                }), "in-8448-tcp"),
                (13, "XHTTP-REALITY", 1, "", 443, "vless", '{"clients":[]}', json.dumps({
                    "network": "xhttp", "security": "reality",
                    "xhttpSettings": {"path": "/api/v1/update", "host": "studio.f2.netstability.ru", "mode": "auto"},
                    "realitySettings": {
                        "show": False, "xver": 1,
                        "target": "/run/x-ui-selfsteal/https.sock",
                        "dest": "/run/x-ui-selfsteal/https.sock",
                        "serverNames": ["studio.f2.netstability.ru"],
                        "privateKey": priv, "shortIds": ["", "0123456789abcdef"],
                        "settings": {"publicKey": pub, "fingerprint": "firefox", "serverName": "studio.f2.netstability.ru", "spiderX": "/"},
                    },
                }), "in-443-tcp"),
            ]
            for iid, rem, en, lst, prt, proto, s_raw, ss_raw, tag in rows:
                conn.execute(
                    "INSERT INTO inbounds (id, remark, enable, listen, port, protocol, settings, stream_settings, tag) VALUES (?,?,?,?,?,?,?,?,?)",
                    (iid, rem, en, lst, prt, proto, s_raw, ss_raw, tag),
                )
            if with_hosts_table:
                for hid, iid, port, sec, path in [(1, 11, 10443, "tls", "/api/v1/update"), (2, 12, 8448, "tls", ""), (3, 10, 443, "tls", ""), (4, 13, 443, "reality", "/api/v1/update")]:
                    conn.execute(
                        "INSERT INTO hosts (id, inbound_id, address, port, security, sni, path, is_disabled) VALUES (?,?,?,?,?,?,?,0)",
                        (hid, iid, "studio.f2.netstability.ru", port, sec, "studio.f2.netstability.ru", path),
                    )
        conn.commit()


class CliMenuTests(unittest.TestCase):
    def test_shell_syntax_and_help_and_summary(self):
        for script in ("x-ui-fork.sh", "fork-menu.sh", "native-install.sh", "native-apply.sh", "native-uninstall.sh"):
            res = subprocess.run(["bash", "-n", str(ROOT / script)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"{script}: {res.stderr}")

        help_res = subprocess.run(["bash", str(ROOT / "x-ui-fork.sh"), "help"], capture_output=True, text=True)
        self.assertEqual(help_res.returncode, 0)
        self.assertIn("preset", help_res.stdout)
        self.assertIn("domain", help_res.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "panel.db"
            env_f = Path(tmp) / ".env"
            create_sample_db(db)
            helper.apply_env_preset(env_f, ROOT / ".env.example", "all443", "p1.netstability.ru")
            env = {k: v for k, v in os.environ.items() if not k.startswith("XUI_")}
            env.update({"XUI_DB_PATH": str(db), "XUI_ENV_FILE": str(env_f), "XUI_FORK_PROJECT_DIR": str(ROOT)})
            sum_res = subprocess.run(["bash", str(ROOT / "x-ui-fork.sh"), "summary"], env=env, capture_output=True, text=True)
            self.assertEqual(sum_res.returncode, 0, sum_res.stderr)
            self.assertIn("XHTTP-REALITY", sum_res.stdout)
            self.assertIn("SNI-router=true", sum_res.stdout)

    def test_apply_env_preserves_secrets_and_rejects_bad_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_f = Path(tmp) / ".env"
            env_f.write_text("XUI_ADMIN_USER=keepme\nXUI_ADMIN_PASS=supersecret\nXUI_SNI_ROUTER_ENABLE=false\n", encoding="utf-8")
            helper.apply_env_preset(env_f, ROOT / ".env.example", "all443", "p1.netstability.ru", template="shopflow", clear_domain_overrides=True)
            text = env_f.read_text(encoding="utf-8")
            self.assertIn("XUI_ADMIN_PASS=supersecret", text)
            self.assertIn("XUI_DOMAIN=workspace.p1.netstability.ru", text)
            self.assertIn("XUI_SNI_ROUTER_ENABLE=true", text)
            self.assertIn("XUI_SELFSTEAL_TEMPLATE=shopflow", text)
            with self.assertRaises(helper.CliHelperError):
                helper.apply_env_preset(env_f, ROOT / ".env.example", "all443", "bad domain;rm -rf")

    def test_apply_preset_all443_integrates_with_selfsteal_and_sni_router(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "node.db"
            create_sample_db(db, with_inbounds=True, with_hosts_table=True)
            res = helper.apply_preset(db, "all443", domain="p1.netstability.ru")
            self.assertEqual(res["studio"], "studio.p1.netstability.ru")
            self.assertEqual(res["media"], "media.p1.netstability.ru")

            domains = selfsteal_domains.discover(db)
            self.assertEqual(domains, ["media.p1.netstability.ru", "studio.p1.netstability.ru"])

            locations = reality_routes.render_routes(reality_routes.load_routes(db, [], 10444, auto=True))
            self.assertIn("location ^~ /api/v1/sync", locations)
            self.assertIn("127.0.0.1:10443", locations)

            routes = sni_routes.load_routes(db, [], 10444)
            cfg = sni_routes.render_config(routes, 10444)
            self.assertIn("media.p1.netstability.ru", cfg)
            self.assertIn("127.0.0.1:8448 send-proxy", cfg)
            self.assertIn("studio.p1.netstability.ru", cfg)
            self.assertIn("127.0.0.1:8443 send-proxy", cfg)

            tcp, udp, panel_port = helper.compute_ufw_ports(db, Path(tmp) / "missing.env")
            self.assertIn(80, tcp)
            self.assertIn(34186, tcp)
            self.assertIn(443, udp)
            self.assertEqual(panel_port, 12031)
            self.assertNotIn(8443, tcp)
            self.assertNotIn(10443, tcp)

    def test_apply_preset_no443_and_empty_db_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "old.db"
            create_sample_db(db, with_inbounds=True, with_hosts_table=True)
            helper.apply_preset(db, "no443", domain="f2.netstability.ru")
            with closing(sqlite3.connect(db)) as conn:
                ports = dict(conn.execute("SELECT id, port FROM inbounds ORDER BY id").fetchall())
            self.assertEqual(ports, {10: 24443, 11: 10443, 12: 8448, 13: 20443})

            empty_db = Path(tmp) / "fresh.db"
            create_sample_db(empty_db, with_inbounds=False, with_hosts_table=False)
            res = helper.apply_preset(empty_db, "all443", domain="p2.netstability.ru")
            self.assertEqual(res["mode"], "created")
            self.assertEqual(selfsteal_domains.discover(empty_db), ["studio.p2.netstability.ru", "media.p2.netstability.ru"])

    def test_regen_keys_and_bridge_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "bridge.db"
            create_sample_db(db, with_inbounds=True, with_hosts_table=True)
            with closing(sqlite3.connect(db)) as conn:
                before = json.loads(conn.execute("SELECT stream_settings FROM inbounds WHERE id=13").fetchone()[0])["realitySettings"]["privateKey"]
            ids = helper.regenerate_reality_keys(db, inbound_id=13)
            self.assertEqual(ids, [13])
            with closing(sqlite3.connect(db)) as conn:
                after_ss = json.loads(conn.execute("SELECT stream_settings FROM inbounds WHERE id=13").fetchone()[0])
            self.assertNotEqual(before, after_ss["realitySettings"]["privateKey"])
            self.assertEqual(len(after_ss["realitySettings"]["settings"]["publicKey"]), 43)

            res = helper.set_bridge_exit(
                db, "p1-out", "media.p1.netstability.ru", 443,
                "11111111-1111-1111-1111-111111111111",
                after_ss["realitySettings"]["settings"]["publicKey"],
                "abcd1234", "media.p1.netstability.ru", proto="tcp",
            )
            self.assertEqual(res["tag"], "p1-out")
            with closing(sqlite3.connect(db)) as conn:
                tpl = json.loads(conn.execute("SELECT value FROM settings WHERE key='xrayTemplateConfig'").fetchone()[0])
            tags = [o["tag"] for o in tpl["outbounds"]]
            self.assertIn("p1-out", tags)
            self.assertTrue(any(r.get("outboundTag") == "p1-out" for r in tpl["routing"]["rules"]))

    def test_arbitrary_multi_domains_and_add_sni_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "multi.db"
            env_f = Path(tmp) / ".env"
            create_sample_db(db, with_inbounds=True, with_hosts_table=True)

            helper.apply_env_preset(
                env_f, ROOT / ".env.example", "all443",
                panel_domain="adm.one.ru", sub_domain="sub.one.ru",
                selfsteal_domains="cdn.two.org,edge.three.net,node4.four.io",
                clear_domain_overrides=True,
            )
            env_text = env_f.read_text(encoding="utf-8")
            self.assertIn("XUI_DOMAIN=adm.one.ru", env_text)
            self.assertIn("XUI_SUB_DOMAIN=sub.one.ru", env_text)

            with self.assertRaises(helper.CliHelperError):
                helper.apply_preset(db, "all443", panel_domain="adm.one.ru", sni_domains="onlyone.example.com")

            res = helper.apply_preset(
                db, "all443", panel_domain="adm.one.ru", sub_domain="sub.one.ru",
                sni_domains="cdn.two.org,edge.three.net,node4.four.io",
            )
            self.assertEqual(res["workspace"], "adm.one.ru")
            self.assertEqual(res["sub"], "sub.one.ru")
            self.assertEqual(sorted(selfsteal_domains.discover(db)), ["cdn.two.org", "edge.three.net", "node4.four.io"])
            cfg = sni_routes.render_config(sni_routes.load_routes(db, [], 10444), 10444)
            for d in ("cdn.two.org", "edge.three.net", "node4.four.io"):
                self.assertIn(d, cfg)

            added = helper.add_sni_profile(db, "extra5.five.dev", network="xhttp", path="/api/v5/stream")
            self.assertEqual(added["port"], 8450)
            self.assertIn("extra5.five.dev", selfsteal_domains.discover(db))
            with self.assertRaises(helper.CliHelperError):
                helper.add_sni_profile(db, "extra5.five.dev")

            helper.set_domains(db, panel_domain="pnew.six.ru", sub_domain="snew.six.ru", sni_domains="d1.a.ru,d2.b.ru,d3.c.ru,d4.d.ru")
            self.assertEqual(sorted(selfsteal_domains.discover(db)), ["d1.a.ru", "d2.b.ru", "d3.c.ru", "d4.d.ru"])


if __name__ == "__main__":
    unittest.main()
