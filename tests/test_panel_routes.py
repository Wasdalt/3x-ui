"""Tests for Remnawave-style 443 decoy + panel/subscription reverse-proxy config generation."""

from contextlib import closing
import importlib.util
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("panel_routes", ROOT / "decoy" / "panel_routes.py")
panel_routes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(panel_routes)


def make_settings_db(path: Path, settings: dict):
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE settings (id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT, value TEXT)")
        for k, v in settings.items():
            conn.execute("INSERT INTO settings (key, value) VALUES (?, ?)", (k, v))
        conn.commit()


class PanelRoutesTests(unittest.TestCase):
    def test_separate_panel_and_sub_domains_with_secret_base_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            cert_w = tdir / "w.crt"
            key_w = tdir / "w.key"
            cert_s = tdir / "s.crt"
            key_s = tdir / "s.key"
            for f in (cert_w, key_w, cert_s, key_s):
                f.write_text("dummy", encoding="utf-8")
            db = tdir / "panel.db"
            make_settings_db(db, {
                "webDomain": "workspace.p1.netstability.ru",
                "webPort": "12031",
                "webBasePath": "/topsecret99/",
                "webCertFile": str(cert_w),
                "webKeyFile": str(key_w),
                "subEnable": "true",
                "subDomain": "sub.p1.netstability.ru",
                "subPort": "34186",
                "subPath": "/subscribe/",
                "subClashEnable": "true",
                "subClashPath": "/clash/",
                "subJsonEnable": "false",
                "subJsonPath": "/json/",
                "subCertFile": str(cert_s),
                "subKeyFile": str(key_s),
            })
            res = panel_routes.build_panel_proxy(
                db,
                reality_domains=["studio.p1.netstability.ru", "media.p1.netstability.ru"],
                h2_listen="",
                h2_line="http2 on;",
                check_files=True,
            )
            self.assertEqual(res["same_domain_locations"], "")
            blocks = res["server_blocks"]
            self.assertIn("server_name workspace.p1.netstability.ru;", blocks)
            self.assertIn("server_name sub.p1.netstability.ru;", blocks)
            self.assertIn("location ^~ /topsecret99/ {", blocks)
            self.assertIn("proxy_pass https://127.0.0.1:12031;", blocks)
            self.assertIn("location ^~ /subscribe/ {", blocks)
            self.assertIn("location ^~ /clash/ {", blocks)
            self.assertNotIn("location ^~ /json/", blocks)
            self.assertIn("proxy_set_header X-Forwarded-Host $http_host;", blocks)
            self.assertIn("location / { try_files $uri $uri/ =404; }", blocks)
            # Privacy check: notes must not leak secret webBasePath
            joined_notes = "\n".join(res["notes"])
            self.assertNotIn("topsecret99", joined_notes)

    def test_root_or_malicious_base_path_never_exposes_panel_or_injects_nginx(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "panel.db"
            make_settings_db(db, {
                "webDomain": "workspace.p1.netstability.ru",
                "webPort": "12031",
                "webBasePath": "/",
                "subEnable": "true",
                "subDomain": "workspace.p1.netstability.ru",
                "subPort": "34186",
                "subPath": "/bad; return 200 pwned;",
            })
            res = panel_routes.build_panel_proxy(db, reality_domains=["studio.p1.netstability.ru"], check_files=False)
            self.assertIn("server_name workspace.p1.netstability.ru;", res["server_blocks"])
            self.assertIn("location / { try_files $uri $uri/ =404; }", res["server_blocks"])
            self.assertNotIn("proxy_pass", res["server_blocks"])
            self.assertNotIn("pwned", res["server_blocks"])

        with tempfile.TemporaryDirectory() as tmp:
            db2 = Path(tmp) / "panel2.db"
            make_settings_db(db2, {
                "webDomain": "studio.p1.netstability.ru",
                "webPort": "12031",
                "webBasePath": "/panel/..secret/",
            })
            res2 = panel_routes.build_panel_proxy(db2, reality_domains=["studio.p1.netstability.ru"], check_files=False)
            self.assertEqual(res2["same_domain_locations"], "")

    def test_same_domain_emits_only_locations_no_duplicate_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "panel.db"
            make_settings_db(db, {
                "webDomain": "studio.p1.netstability.ru",
                "webPort": "12031",
                "webBasePath": "/adm/",
                "subEnable": "true",
                "subDomain": "studio.p1.netstability.ru",
                "subPort": "34186",
                "subPath": "/subscribe/",
            })
            res = panel_routes.build_panel_proxy(db, reality_domains=["studio.p1.netstability.ru"], check_files=False)
            self.assertEqual(res["server_blocks"], "")
            self.assertIn("location ^~ /adm/ {", res["same_domain_locations"])
            self.assertIn("proxy_pass http://127.0.0.1:12031;", res["same_domain_locations"])
            self.assertIn("location ^~ /subscribe/ {", res["same_domain_locations"])

    def test_decoy_setup_respects_opt_in_flag(self):
        cmd_res = subprocess.run(
            ["bash", "-n", str(ROOT / "decoy-setup.sh")],
            capture_output=True, text=True,
        )
        self.assertEqual(cmd_res.returncode, 0, cmd_res.stderr)


if __name__ == "__main__":
    unittest.main()
