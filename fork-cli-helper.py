#!/usr/bin/env python3
"""Safe SQLite, preset, snippet, and .env helpers for the Russian x-ui-fork CLI."""

import argparse
import base64
from contextlib import closing
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid as uuid_lib


DOMAIN_RE = re.compile(
    r"^(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+"
    r"[a-zA-Z](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$"
)
SAFE_NAME_RE = re.compile(r"^[a-zA-Z0-9._-]{1,64}$")
SNIFFING_DEFAULT = {
    "enabled": True,
    "destOverride": ["http", "tls", "quic", "fakedns"],
    "routeOnly": True,
}
XHTTP_DEFAULT_XMUX = {
    "maxConcurrency": "",
    "maxConnections": 3,
    "cMaxReuseTimes": 0,
    "hMaxRequestTimes": "600-900",
    "hMaxReusableSecs": "1800-3000",
    "hKeepAlivePeriod": 0,
}


class CliHelperError(ValueError):
    """Domain, DB, or preset validation error."""


def valid_domain(value):
    """Return lowercase validated DNS domain or raise CliHelperError."""
    if not isinstance(value, str):
        raise CliHelperError("Домен должен быть строкой")
    cleaned = value.strip().lower().rstrip(".")
    if not cleaned or len(cleaned) > 253 or not DOMAIN_RE.fullmatch(cleaned):
        raise CliHelperError(f"Некорректный домен: {value!r}")
    return cleaned


def parse_domain_list(raw):
    """Parse a comma/space-separated list of domains into ordered unique valid domains."""
    if not raw:
        return []
    result = []
    for token in re.split(r"[\s,]+", raw.strip()):
        if not token:
            continue
        cleaned = valid_domain(token)
        if cleaned not in result:
            result.append(cleaned)
    return result


def resolve_domain_set(domain="", studio_domain="", media_domain="", panel_domain="", sub_domain="", sni_domains=""):
    """Resolve panel, sub, studio, media, and full ordered SNI domain list flexibly."""
    sni_list = parse_domain_list(sni_domains)
    if studio_domain:
        s0 = valid_domain(studio_domain)
        if s0 not in sni_list:
            sni_list.insert(0, s0)
    if media_domain:
        m0 = valid_domain(media_domain)
        if m0 not in sni_list:
            if len(sni_list) >= 1:
                sni_list.insert(1, m0)
            else:
                sni_list.append(m0)

    if panel_domain:
        workspace = valid_domain(panel_domain)
        labels = workspace.split(".")
        base = ".".join(labels[1:]) if len(labels) >= 3 and labels[0] in ("workspace", "panel", "sub") else workspace
    elif domain:
        cleaned = valid_domain(domain)
        labels = cleaned.split(".")
        if len(labels) >= 3 and labels[0] in ("workspace", "panel", "sub", "studio", "media"):
            base = ".".join(labels[1:])
            workspace = cleaned if labels[0] in ("workspace", "panel") else f"workspace.{base}"
        else:
            base = cleaned
            workspace = f"workspace.{base}"
    elif sni_list:
        first = sni_list[0]
        labels = first.split(".")
        base = ".".join(labels[1:]) if len(labels) >= 3 else first
        workspace = f"workspace.{base}"
    else:
        raise CliHelperError("Укажите базовый домен или явный домен панели")

    sub = valid_domain(sub_domain) if sub_domain else workspace
    studio = sni_list[0] if len(sni_list) >= 1 else f"studio.{base}"
    media = sni_list[1] if len(sni_list) >= 2 else f"media.{base}"
    if not sni_list:
        sni_list = [studio, media]
    return {
        "base": base,
        "workspace": workspace,
        "sub": sub,
        "studio": studio,
        "media": media,
        "sni_list": sni_list,
    }


def find_xray_binary():
    """Find an xray executable on the host if present."""
    for candidate in (
        shutil.which("xray"),
        "/usr/bin/xray",
        "/usr/local/x-ui/bin/xray-linux-amd64",
        "/usr/local/x-ui/bin/xray-linux-arm64",
    ):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def generate_reality_keypair():
    """Generate an X25519 REALITY (privateKey, publicKey) pair matching xray encoding."""
    xray_bin = find_xray_binary()
    if xray_bin:
        try:
            out = subprocess.check_output([xray_bin, "x25519"], text=True, timeout=5)
            priv_m = re.search(r"PrivateKey:\s*(\S+)", out)
            pub_m = re.search(r"Password \(PublicKey\):\s*(\S+)", out)
            if priv_m and pub_m:
                return priv_m.group(1), pub_m.group(1)
        except (OSError, subprocess.SubprocessError):
            pass

    try:
        from cryptography.hazmat.primitives.asymmetric import x25519
        from cryptography.hazmat.primitives import serialization
    except ImportError as exc:
        raise CliHelperError("Не найден бинарник xray или пакет python3-cryptography для X25519") from exc

    private_obj = x25519.X25519PrivateKey.generate()
    raw_priv = private_obj.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    raw_pub = private_obj.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return (
        base64.urlsafe_b64encode(raw_priv).decode("ascii").rstrip("="),
        base64.urlsafe_b64encode(raw_pub).decode("ascii").rstrip("="),
    )


def _open_db(path, readonly=False):
    resolved = Path(path).resolve()
    if not resolved.is_file():
        raise CliHelperError(f"База данных не найдена: {path}")
    mode = "ro" if readonly else "rw"
    conn = sqlite3.connect(f"{resolved.as_uri()}?mode={mode}", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    if readonly:
        conn.execute("PRAGMA query_only=ON")
    return conn


def _table_columns(conn, table):
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return [row["name"] for row in rows]


def _setting(conn, key, default=""):
    row = conn.execute("SELECT value FROM settings WHERE key=? ORDER BY id DESC LIMIT 1", (key,)).fetchone()
    return row["value"] if row and row["value"] is not None else default


def _upsert_setting(conn, key, value):
    row = conn.execute("SELECT id FROM settings WHERE key=? ORDER BY id DESC LIMIT 1", (key,)).fetchone()
    if row:
        conn.execute("UPDATE settings SET value=? WHERE id=?", (str(value), row["id"]))
    else:
        conn.execute("INSERT INTO settings (key, value) VALUES (?, ?)", (key, str(value)))


def _read_env_map(path):
    values = {}
    p = Path(path)
    if not p.is_file():
        return values
    for raw_line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and ((val[0] == val[-1] == '"') or (val[0] == val[-1] == "'")):
            val = val[1:-1]
        values[key] = val
    return values


def _safe_json_loads(raw, fallback):
    try:
        parsed = json.loads(raw or "{}")
        return parsed if isinstance(parsed, type(fallback)) else fallback
    except (TypeError, ValueError):
        return fallback


def update_env_file(env_path, example_path, updates):
    """Safely update selected keys in .env while keeping all existing secrets and comments."""
    target = Path(env_path)
    if not target.exists():
        if example_path and Path(example_path).is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(example_path, target)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("", encoding="utf-8")

    lines = target.read_text(encoding="utf-8").splitlines()
    seen = set()
    new_lines = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            new_lines.append(line)
            continue
        key = line.split("=", 1)[0].strip()
        if key in updates:
            new_lines.append(f"{key}={updates[key]}")
            seen.add(key)
        else:
            new_lines.append(line)

    for key, val in updates.items():
        if key not in seen:
            new_lines.append(f"{key}={val}")

    target.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def apply_env_preset(
    env_path,
    example_path,
    preset,
    domain="",
    template="",
    clear_domain_overrides=False,
    panel_domain="",
    sub_domain="",
    selfsteal_domains="",
):
    """Apply clean fork defaults for a node or RU-bridge preset into .env."""
    doms = resolve_domain_set(domain=domain, panel_domain=panel_domain, sub_domain=sub_domain, sni_domains=selfsteal_domains)
    use_sni_router = preset in ("all443", "ru_bridge_443")
    updates = {
        "XUI_DOMAIN": doms["workspace"],
        "XUI_AUTO_DB_APPLY": "true",
        "XUI_AUTO_CERTS": "true",
        "XUI_AUTO_CERT_DOMAINS": "true",
        "XUI_SYNC_INBOUND_CERTS": "true",
        "XUI_MANAGE_SYSTEM_NGINX": "true",
        "XUI_CERTBOT_STOP_WEB_SERVER": "true",
        "XUI_HAPROXY_ENABLE": "false",
        "XUI_SELFSTEAL_ENABLE": "true",
        "XUI_SELFSTEAL_MODE": "reality",
        "XUI_SELFSTEAL_PROXY_INBOUNDS": "auto",
        "XUI_SELFSTEAL_PANEL_PROXY": "true",
        "XUI_SELFSTEAL_HTTP_REDIRECT": "false",
        "XUI_SNI_ROUTER_ENABLE": "true" if use_sni_router else "false",
    }
    if sub_domain:
        updates["XUI_SUB_DOMAIN"] = doms["sub"]
    elif panel_domain:
        updates["XUI_SUB_DOMAIN"] = doms["workspace"]
    if template:
        if not SAFE_NAME_RE.fullmatch(template):
            raise CliHelperError(f"Некорректное имя шаблона: {template!r}")
        updates["XUI_SELFSTEAL_TEMPLATE"] = template
    if selfsteal_domains and not clear_domain_overrides:
        sni_list = parse_domain_list(selfsteal_domains)
        if sni_list:
            updates["XUI_SELFSTEAL_DOMAIN"] = sni_list[0]
            updates["XUI_SELFSTEAL_EXTRA_DOMAINS"] = ",".join(sni_list[1:])
    elif clear_domain_overrides:
        updates["XUI_SELFSTEAL_DOMAIN"] = ""
        updates["XUI_SELFSTEAL_EXTRA_DOMAINS"] = ""
    update_env_file(env_path, example_path, updates)
    return updates


def detect_old_domain(db_path):
    """Detect panel webDomain and derived base domain from SQLite settings."""
    with closing(_open_db(db_path, readonly=True)) as conn:
        web_domain = _setting(conn, "webDomain", "").strip().lower()
        sub_domain = _setting(conn, "subDomain", "").strip().lower()
        candidate = web_domain or sub_domain
        if not candidate or "." not in candidate:
            return {"web_domain": "", "base_domain": ""}
        labels = candidate.split(".")
        base = ".".join(labels[1:]) if len(labels) >= 3 and labels[0] in ("workspace", "panel", "sub") else candidate
        return {"web_domain": candidate, "base_domain": base}


def _reality_stream(server_name, priv_key, pub_key, short_ids=None, accept_proxy=False, xhttp_path="", xhttp_host=""):
    stream = {
        "network": "xhttp" if xhttp_path else "tcp",
        "security": "reality",
        "realitySettings": {
            "show": False,
            "xver": 1,
            "target": "/run/x-ui-selfsteal/https.sock",
            "dest": "/run/x-ui-selfsteal/https.sock",
            "serverNames": [server_name],
            "privateKey": priv_key,
            "minClientVer": "",
            "maxClientVer": "",
            "maxTimeDiff": 0,
            "shortIds": short_ids if short_ids is not None else ["", secrets.token_hex(8)],
            "settings": {
                "publicKey": pub_key,
                "fingerprint": "firefox",
                "serverName": server_name,
                "spiderX": "/",
            },
        },
    }
    if xhttp_path:
        stream["xhttpSettings"] = {
            "path": xhttp_path,
            "host": xhttp_host or server_name,
            "mode": "auto",
            "xPaddingBytes": "100-1000",
            "scMaxBufferedPosts": 30,
            "scStreamUpServerSecs": "20-80",
            "xmux": dict(XHTTP_DEFAULT_XMUX),
        }
    else:
        stream["tcpSettings"] = {"acceptProxyProtocol": False, "header": {"type": "none"}}
    if accept_proxy:
        stream["sockopt"] = {"acceptProxyProtocol": True}
    return stream


def _xhttp_none_stream(path, host):
    return {
        "network": "xhttp",
        "xhttpSettings": {
            "path": path,
            "host": host,
            "mode": "auto",
            "xPaddingBytes": "100-1000",
            "scMaxBufferedPosts": 30,
            "scStreamUpServerSecs": "20-80",
            "xmux": dict(XHTTP_DEFAULT_XMUX),
        },
        "security": "none",
    }


def _hysteria_stream(studio_domain, cert_dir, salamander_password):
    return {
        "network": "hysteria",
        "hysteriaSettings": {
            "version": 2,
            "udpIdleTimeout": 60,
            "masquerade": {
                "type": "",
                "dir": "",
                "url": "",
                "rewriteHost": False,
                "insecure": False,
                "content": "",
                "headers": {},
                "statusCode": 0,
            },
        },
        "security": "tls",
        "tlsSettings": {
            "serverName": studio_domain,
            "minVersion": "1.3",
            "maxVersion": "1.3",
            "cipherSuites": "",
            "rejectUnknownSni": True,
            "disableSystemRoot": False,
            "enableSessionResumption": True,
            "certificates": [
                {
                    "certificateFile": f"/etc/letsencrypt/live/{cert_dir}/fullchain.pem",
                    "keyFile": f"/etc/letsencrypt/live/{cert_dir}/privkey.pem",
                }
            ],
            "alpn": ["h3"],
            "echServerKeys": "",
            "settings": {
                "fingerprint": "firefox",
                "echConfigList": "",
                "pinnedPeerCertSha256": [],
                "verifyPeerCertByName": "",
            },
        },
        "finalmask": {
            "udp": [{"type": "salamander", "settings": {"password": salamander_password}}]
        },
    }


def _upsert_host_row(conn, inbound_id, values):
    cols = set(_table_columns(conn, "hosts"))
    if not cols:
        return
    now_ms = int(time.time() * 1000)
    existing = conn.execute("SELECT id FROM hosts WHERE inbound_id=? ORDER BY id LIMIT 1", (inbound_id,)).fetchone()
    filtered = {k: v for k, v in values.items() if k in cols}
    if "updated_at" in cols:
        filtered["updated_at"] = now_ms
    if existing:
        assignments = [f"{k}=?" for k in filtered]
        conn.execute(f"UPDATE hosts SET {', '.join(assignments)} WHERE id=?", [*filtered.values(), existing["id"]])
    else:
        if "created_at" in cols and "created_at" not in filtered:
            filtered["created_at"] = now_ms
        if "group_id" in cols and "group_id" not in filtered:
            filtered["group_id"] = secrets.token_hex(8)
        filtered["inbound_id"] = inbound_id
        keys = list(filtered.keys())
        placeholders = ", ".join(["?"] * len(keys))
        conn.execute(f"INSERT INTO hosts ({', '.join(keys)}) VALUES ({placeholders})", [filtered[k] for k in keys])


def _insert_inbound(conn, remark, listen, port, protocol, settings_obj, stream_obj, tag, enable=1):
    cols = set(_table_columns(conn, "inbounds"))
    row = {
        "user_id": 1,
        "up": 0,
        "down": 0,
        "total": 0,
        "remark": remark,
        "enable": enable,
        "expiry_time": 0,
        "listen": listen,
        "port": port,
        "protocol": protocol,
        "settings": json.dumps(settings_obj, ensure_ascii=False, indent=2),
        "stream_settings": json.dumps(stream_obj, ensure_ascii=False, indent=2),
        "tag": tag,
        "sniffing": json.dumps(SNIFFING_DEFAULT, ensure_ascii=False),
    }
    filtered = {k: v for k, v in row.items() if k in cols}
    keys = list(filtered.keys())
    placeholders = ", ".join(["?"] * len(keys))
    cur = conn.execute(f"INSERT INTO inbounds ({', '.join(keys)}) VALUES ({placeholders})", [filtered[k] for k in keys])
    return cur.lastrowid


def _replace_rule_tags(conn, tag_map):
    if not tag_map:
        return
    raw_tpl = _setting(conn, "xrayTemplateConfig", "")
    if not raw_tpl:
        return
    tpl = _safe_json_loads(raw_tpl, None)
    if not isinstance(tpl, dict):
        return
    changed = False
    for rule in tpl.get("routing", {}).get("rules", []):
        tags = rule.get("inboundTag")
        if isinstance(tags, list):
            new_tags = [tag_map.get(t, t) for t in tags]
            if new_tags != tags:
                rule["inboundTag"] = new_tags
                changed = True
    if changed:
        _upsert_setting(conn, "xrayTemplateConfig", json.dumps(tpl, ensure_ascii=False, indent=2))


def _update_domain_settings(conn, workspace, sub=None):
    sub_dom = sub or workspace
    _upsert_setting(conn, "webDomain", workspace)
    if _setting(conn, "subDomain", "") or sub:
        _upsert_setting(conn, "subDomain", sub_dom)
    web_cert = f"/etc/letsencrypt/live/{workspace}/fullchain.pem"
    web_key = f"/etc/letsencrypt/live/{workspace}/privkey.pem"
    sub_cert = f"/etc/letsencrypt/live/{sub_dom}/fullchain.pem"
    sub_key = f"/etc/letsencrypt/live/{sub_dom}/privkey.pem"
    if _setting(conn, "webCertFile", ""):
        _upsert_setting(conn, "webCertFile", web_cert)
    if _setting(conn, "webKeyFile", ""):
        _upsert_setting(conn, "webKeyFile", web_key)
    if _setting(conn, "subCertFile", ""):
        _upsert_setting(conn, "subCertFile", sub_cert)
    if _setting(conn, "subKeyFile", ""):
        _upsert_setting(conn, "subKeyFile", sub_key)


def _next_loopback_port(conn, start=8449):
    used = {10443, 10444}
    for (p,) in conn.execute("SELECT port FROM inbounds"):
        if p:
            used.add(int(p))
    port = start
    while port in used:
        port += 1
    return port


def _clone_vless_settings(conn, flow=""):
    row = conn.execute(
        "SELECT settings FROM inbounds WHERE protocol='vless' ORDER BY CASE WHEN stream_settings LIKE '%reality%' THEN 0 ELSE 1 END, id LIMIT 1"
    ).fetchone()
    clients = []
    if row:
        parsed = _safe_json_loads(row["settings"], {})
        for client in parsed.get("clients", []):
            if isinstance(client, dict) and client.get("id"):
                c = dict(client)
                c["flow"] = flow
                clients.append(c)
    if not clients:
        clients = [{"id": str(uuid_lib.uuid4()), "flow": flow, "email": f"admin_{secrets.token_hex(3)}", "enable": True}]
    return {"clients": clients, "decryption": "none", "encryption": "none"}


def _append_tag_to_routing_rules(conn, new_tag):
    raw_tpl = _setting(conn, "xrayTemplateConfig", "")
    if not raw_tpl:
        return
    tpl = _safe_json_loads(raw_tpl, None)
    if not isinstance(tpl, dict):
        return
    known_tags = {row["tag"] for row in conn.execute("SELECT tag FROM inbounds WHERE tag IS NOT NULL AND tag<>''") if row["tag"] != new_tag}
    changed = False
    for rule in tpl.get("routing", {}).get("rules", []):
        tags = rule.get("inboundTag")
        if isinstance(tags, list) and "api" not in tags and len(tags) >= 2 and (not known_tags or set(tags) & known_tags):
            if new_tag not in tags:
                tags.append(new_tag)
                changed = True
    if changed:
        _upsert_setting(conn, "xrayTemplateConfig", json.dumps(tpl, ensure_ascii=False, indent=2))


def _classify_existing_inbounds(rows):
    roles = {}
    xhttp_candidates = []
    for row in rows:
        ss = _safe_json_loads(row["stream_settings"], {})
        net = ss.get("network", "")
        sec = ss.get("security", "")
        if row["protocol"] == "hysteria" and "hysteria" not in roles:
            roles["hysteria"] = row
        elif row["protocol"] == "vless" and net == "tcp" and "tcp_vision" not in roles:
            roles["tcp_vision"] = row
        elif row["protocol"] == "vless" and net == "xhttp":
            xhttp_candidates.append((row, ss, sec))

    for row, ss, sec in xhttp_candidates:
        if sec == "reality" and "xhttp_reality" not in roles:
            roles["xhttp_reality"] = row
        elif sec in ("tls", "none") and "xhttp_selfsteal" not in roles:
            roles["xhttp_selfsteal"] = row

    for row, _, _ in xhttp_candidates:
        if row["id"] not in {r["id"] for r in roles.values()}:
            if "xhttp_reality" not in roles:
                roles["xhttp_reality"] = row
            elif "xhttp_selfsteal" not in roles:
                roles["xhttp_selfsteal"] = row
    return roles


def apply_preset(
    db_path,
    preset,
    domain="",
    studio_domain="",
    media_domain="",
    regen_keys=False,
    panel_domain="",
    sub_domain="",
    sni_domains="",
):
    """Apply a complete port/SNI/SelfSteal preset atomically to the SQLite DB."""
    if preset not in ("all443", "direct443_8448", "no443", "ru_bridge_443"):
        raise CliHelperError(f"Неизвестный пресет: {preset}")

    with closing(_open_db(db_path, readonly=False)) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            if not domain and not panel_domain:
                current_web = _setting(conn, "webDomain", "").strip()
                if current_web:
                    domain = current_web
            doms = resolve_domain_set(
                domain=domain,
                studio_domain=studio_domain,
                media_domain=media_domain,
                panel_domain=panel_domain,
                sub_domain=sub_domain,
                sni_domains=sni_domains,
            )
            workspace = doms["workspace"]
            sub_dom = doms["sub"]
            studio = doms["studio"]
            media = doms["media"]
            sni_list = doms["sni_list"]
            use_sni_router = preset in ("all443", "ru_bridge_443")

            explicit_snis = parse_domain_list(sni_domains)
            if use_sni_router and len(explicit_snis) == 1 and not studio_domain and not media_domain:
                raise CliHelperError(
                    "Для SNI-router с двумя REALITY на 443 нужны минимум 2 разных домена (через запятую), "
                    "либо выберите схему direct443_8448 / no443"
                )

            _update_domain_settings(conn, workspace, sub_dom)

            rows = conn.execute("SELECT * FROM inbounds ORDER BY id").fetchall()
            tag_map = {}

            if not rows:
                _create_preset_inbounds(conn, preset, studio, media, extra_snis=sni_list[2:] if use_sni_router else [])
                conn.commit()
                return {"mode": "created", "preset": preset, "workspace": workspace, "sub": sub_dom, "studio": studio, "media": media, "sni_list": sni_list}

            roles = _classify_existing_inbounds(rows)
            use_sni_router = preset in ("all443", "ru_bridge_443")
            ext_xhttp_port = 20443 if preset == "no443" else 443
            ext_hy_port = 24443 if preset == "no443" else 443

            # 1. Hysteria2
            if "hysteria" in roles:
                r = roles["hysteria"]
                ss = _safe_json_loads(r["stream_settings"], {})
                new_tag = f"in-{ext_hy_port}-udp"
                if r["tag"]:
                    tag_map[r["tag"]] = new_tag
                tls = ss.setdefault("tlsSettings", {})
                tls["serverName"] = studio
                tls["certificates"] = [
                    {
                        "certificateFile": f"/etc/letsencrypt/live/{studio}/fullchain.pem",
                        "keyFile": f"/etc/letsencrypt/live/{studio}/privkey.pem",
                    }
                ]
                conn.execute(
                    "UPDATE inbounds SET listen='', port=?, tag=?, stream_settings=? WHERE id=?",
                    (ext_hy_port, new_tag, json.dumps(ss, ensure_ascii=False, indent=2), r["id"]),
                )
                _upsert_host_row(
                    conn,
                    r["id"],
                    {
                        "address": studio,
                        "port": ext_hy_port,
                        "security": "tls",
                        "sni": studio,
                        "alpn": '["h3"]',
                        "fingerprint": "firefox",
                        "is_disabled": 0,
                    },
                )

            # 2. VLESS + XHTTP behind SelfSteal Nginx
            if "xhttp_selfsteal" in roles:
                r = roles["xhttp_selfsteal"]
                ss = _safe_json_loads(r["stream_settings"], {})
                new_tag = "in-10443-tcp"
                if r["tag"]:
                    tag_map[r["tag"]] = new_tag
                ss["network"] = "xhttp"
                ss["security"] = "none"
                ss.pop("tlsSettings", None)
                ss.pop("realitySettings", None)
                ss.pop("finalmask", None)
                ss.pop("sockopt", None)
                xhttp = ss.setdefault("xhttpSettings", {"mode": "auto"})
                xhttp["path"] = "/api/v1/sync"
                xhttp["host"] = studio
                conn.execute(
                    "UPDATE inbounds SET listen='127.0.0.1', port=10443, tag=?, stream_settings=? WHERE id=?",
                    (new_tag, json.dumps(ss, ensure_ascii=False, indent=2), r["id"]),
                )
                _upsert_host_row(
                    conn,
                    r["id"],
                    {
                        "address": studio,
                        "port": ext_xhttp_port,
                        "security": "tls",
                        "sni": studio,
                        "host_header": studio,
                        "path": "/api/v1/sync",
                        "alpn": '["h2"]',
                        "fingerprint": "firefox",
                        "is_disabled": 0,
                    },
                )

            # 3. VLESS + XHTTP + REALITY
            if "xhttp_reality" in roles:
                r = roles["xhttp_reality"]
                ss = _safe_json_loads(r["stream_settings"], {})
                target_listen = "127.0.0.1" if use_sni_router else ""
                target_port = 8443 if use_sni_router else ext_xhttp_port
                new_tag = f"in-{target_port}-tcp"
                if r["tag"]:
                    tag_map[r["tag"]] = new_tag
                rs = ss.get("realitySettings") or {}
                priv = rs.get("privateKey", "")
                pub = (rs.get("settings") or {}).get("publicKey", "")
                sids = rs.get("shortIds")
                if regen_keys or not priv or not pub:
                    priv, pub = generate_reality_keypair()
                    sids = ["", secrets.token_hex(8)]
                cur_xhttp = ss.get("xhttpSettings") or {}
                cur_path = cur_xhttp.get("path") or "/api/v1/update"
                if cur_path == "/api/v1/sync":
                    cur_path = "/api/v1/update"
                new_ss = _reality_stream(
                    studio,
                    priv,
                    pub,
                    short_ids=sids,
                    accept_proxy=use_sni_router,
                    xhttp_path=cur_path,
                    xhttp_host=studio,
                )
                conn.execute(
                    "UPDATE inbounds SET listen=?, port=?, tag=?, stream_settings=? WHERE id=?",
                    (target_listen, target_port, new_tag, json.dumps(new_ss, ensure_ascii=False, indent=2), r["id"]),
                )
                _upsert_host_row(
                    conn,
                    r["id"],
                    {
                        "address": studio,
                        "port": ext_xhttp_port,
                        "security": "reality",
                        "sni": studio,
                        "host_header": studio,
                        "path": cur_path,
                        "alpn": "[]",
                        "fingerprint": "firefox",
                        "is_disabled": 0,
                    },
                )

            # 4. VLESS + TCP + Vision + REALITY
            if "tcp_vision" in roles:
                r = roles["tcp_vision"]
                ss = _safe_json_loads(r["stream_settings"], {})
                target_listen = "127.0.0.1" if use_sni_router else ""
                target_sni = media if use_sni_router else studio
                target_ext_port = 443 if use_sni_router else 8448
                new_tag = "in-8448-tcp"
                if r["tag"]:
                    tag_map[r["tag"]] = new_tag
                rs = ss.get("realitySettings") or {}
                priv = rs.get("privateKey", "")
                pub = (rs.get("settings") or {}).get("publicKey", "")
                sids = rs.get("shortIds")
                if regen_keys or ss.get("security") != "reality" or not priv or not pub:
                    priv, pub = generate_reality_keypair()
                    sids = ["", secrets.token_hex(8)]
                new_ss = _reality_stream(
                    target_sni,
                    priv,
                    pub,
                    short_ids=sids,
                    accept_proxy=use_sni_router,
                )
                conn.execute(
                    "UPDATE inbounds SET listen=?, port=8448, tag=?, stream_settings=? WHERE id=?",
                    (target_listen, new_tag, json.dumps(new_ss, ensure_ascii=False, indent=2), r["id"]),
                )
                _upsert_host_row(
                    conn,
                    r["id"],
                    {
                        "address": target_sni,
                        "port": target_ext_port,
                        "security": "reality",
                        "sni": target_sni,
                        "host_header": "",
                        "path": "",
                        "alpn": "[]",
                        "fingerprint": "firefox",
                        "is_disabled": 0,
                    },
                )

            # Extra SNI domains (3rd, 4th, ...) behind SNI-router
            if use_sni_router and len(sni_list) > 2:
                used_ids = {r["id"] for r in roles.values()}
                extra_realities = [
                    r for r in rows
                    if r["id"] not in used_ids
                    and r["protocol"] == "vless"
                    and _safe_json_loads(r["stream_settings"], {}).get("security") == "reality"
                ]
                for idx, extra_dom in enumerate(sni_list[2:], start=1):
                    if idx - 1 < len(extra_realities):
                        er = extra_realities[idx - 1]
                        ess = _safe_json_loads(er["stream_settings"], {})
                        ers = ess.get("realitySettings") or {}
                        epriv = ers.get("privateKey", "")
                        epub = (ers.get("settings") or {}).get("publicKey", "")
                        esids = ers.get("shortIds")
                        if regen_keys or not epriv or not epub:
                            epriv, epub = generate_reality_keypair()
                            esids = ["", secrets.token_hex(8)]
                        new_ess = _reality_stream(extra_dom, epriv, epub, short_ids=esids, accept_proxy=True)
                        conn.execute(
                            "UPDATE inbounds SET listen='127.0.0.1', stream_settings=? WHERE id=?",
                            (json.dumps(new_ess, ensure_ascii=False, indent=2), er["id"]),
                        )
                        _upsert_host_row(
                            conn,
                            er["id"],
                            {"address": extra_dom, "port": 443, "security": "reality", "sni": extra_dom, "host_header": "", "path": "", "alpn": "[]", "fingerprint": "firefox", "is_disabled": 0},
                        )
                    else:
                        _insert_extra_sni_backend(conn, extra_dom, network="tcp", remark=f"SNI-{idx + 2} ({extra_dom})")

            _replace_rule_tags(conn, tag_map)
            conn.commit()
            return {"mode": "updated", "preset": preset, "workspace": workspace, "sub": sub_dom, "studio": studio, "media": media, "sni_list": sni_list}
        except Exception:
            conn.rollback()
            raise


def _insert_extra_sni_backend(conn, sni_domain, network="tcp", remark="", path="/api/v2/session"):
    port = _next_loopback_port(conn)
    tag = f"in-{port}-tcp"
    priv, pub = generate_reality_keypair()
    flow = "xtls-rprx-vision" if network != "xhttp" else ""
    stream = _reality_stream(
        sni_domain,
        priv,
        pub,
        accept_proxy=True,
        xhttp_path=path if network == "xhttp" else "",
        xhttp_host=sni_domain if network == "xhttp" else "",
    )
    new_id = _insert_inbound(
        conn,
        remark or f"SNI REALITY ({sni_domain})",
        "127.0.0.1",
        port,
        "vless",
        _clone_vless_settings(conn, flow=flow),
        stream,
        tag,
        enable=1,
    )
    _upsert_host_row(
        conn,
        new_id,
        {
            "remark": remark or sni_domain,
            "address": sni_domain,
            "port": 443,
            "security": "reality",
            "sni": sni_domain,
            "host_header": sni_domain if network == "xhttp" else "",
            "path": path if network == "xhttp" else "",
            "alpn": "[]",
            "fingerprint": "firefox",
            "is_disabled": 0,
        },
    )
    _append_tag_to_routing_rules(conn, tag)
    return new_id, port


def _create_preset_inbounds(conn, preset, studio, media, extra_snis=None):
    use_sni_router = preset in ("all443", "ru_bridge_443")
    ext_xhttp_port = 20443 if preset == "no443" else 443
    ext_hy_port = 24443 if preset == "no443" else 443

    def vless_settings(flow=""):
        return {
            "clients": [{"id": str(uuid_lib.uuid4()), "flow": flow, "email": f"admin_{secrets.token_hex(3)}", "enable": True}],
            "decryption": "none",
            "encryption": "none",
        }

    # Hysteria2
    hy_pass = secrets.token_hex(12)
    hy_id = _insert_inbound(
        conn,
        "Финляндия-1 (Hysteria2)",
        "",
        ext_hy_port,
        "hysteria",
        {"clients": [{"auth": hy_pass, "email": f"hy_{secrets.token_hex(3)}"}], "version": 2},
        _hysteria_stream(studio, studio, secrets.token_hex(12)),
        f"in-{ext_hy_port}-udp",
    )
    _upsert_host_row(
        conn,
        hy_id,
        {"remark": "Hysteria2", "address": studio, "port": ext_hy_port, "security": "tls", "sni": studio, "alpn": '["h3"]', "fingerprint": "firefox", "is_disabled": 0},
    )

    # Local XHTTP behind SelfSteal
    self_id = _insert_inbound(
        conn,
        "XHTTP SelfSteal",
        "127.0.0.1",
        10443,
        "vless",
        vless_settings(),
        _xhttp_none_stream("/api/v1/sync", studio),
        "in-10443-tcp",
    )
    _upsert_host_row(
        conn,
        self_id,
        {"remark": "XHTTP TLS", "address": studio, "port": ext_xhttp_port, "security": "tls", "sni": studio, "host_header": studio, "path": "/api/v1/sync", "alpn": '["h2"]', "fingerprint": "firefox", "is_disabled": 0},
    )

    # XHTTP + REALITY
    priv1, pub1 = generate_reality_keypair()
    xreal_port = 8443 if use_sni_router else ext_xhttp_port
    xreal_id = _insert_inbound(
        conn,
        "XHTTP REALITY",
        "127.0.0.1" if use_sni_router else "",
        xreal_port,
        "vless",
        vless_settings(),
        _reality_stream(studio, priv1, pub1, accept_proxy=use_sni_router, xhttp_path="/api/v1/update", xhttp_host=studio),
        f"in-{xreal_port}-tcp",
    )
    _upsert_host_row(
        conn,
        xreal_id,
        {"remark": "XHTTP REALITY", "address": studio, "port": ext_xhttp_port, "security": "reality", "sni": studio, "host_header": studio, "path": "/api/v1/update", "alpn": "[]", "fingerprint": "firefox", "is_disabled": 0},
    )

    # TCP + Vision + REALITY
    priv2, pub2 = generate_reality_keypair()
    tcp_sni = media if use_sni_router else studio
    tcp_ext_port = 443 if use_sni_router else 8448
    treal_id = _insert_inbound(
        conn,
        "TCP Vision REALITY",
        "127.0.0.1" if use_sni_router else "",
        8448,
        "vless",
        vless_settings("xtls-rprx-vision"),
        _reality_stream(tcp_sni, priv2, pub2, accept_proxy=use_sni_router),
        "in-8448-tcp",
    )
    _upsert_host_row(
        conn,
        treal_id,
        {"remark": "TCP Vision REALITY", "address": tcp_sni, "port": tcp_ext_port, "security": "reality", "sni": tcp_sni, "alpn": "[]", "fingerprint": "firefox", "is_disabled": 0},
    )

    if use_sni_router and extra_snis:
        for idx, extra_dom in enumerate(extra_snis, start=3):
            _insert_extra_sni_backend(conn, extra_dom, network="tcp", remark=f"SNI-{idx} ({extra_dom})")


def add_sni_profile(db_path, sni_domain, network="tcp", remark="", path="/api/v2/session"):
    """Add an additional local REALITY backend behind SNI-router on 443/tcp."""
    domain = valid_domain(sni_domain)
    if network not in ("tcp", "xhttp"):
        raise CliHelperError("Поддерживается только tcp или xhttp")
    with closing(_open_db(db_path, readonly=False)) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            for row in conn.execute("SELECT stream_settings FROM inbounds WHERE enable=1"):
                ss = _safe_json_loads(row["stream_settings"], {})
                names = [str(n).lower() for n in (ss.get("realitySettings") or {}).get("serverNames", [])]
                if domain in names and ss.get("security") == "reality":
                    raise CliHelperError(f"Домен {domain} уже используется в активном REALITY-входящем")
            new_id, port = _insert_extra_sni_backend(conn, domain, network=network, remark=remark, path=path)
            conn.commit()
            return {"inbound_id": new_id, "port": port, "domain": domain}
        except Exception:
            conn.rollback()
            raise


def set_domains(db_path, panel_domain="", sub_domain="", sni_domains=""):
    """Update panel, subscription, and arbitrary 1..N VPN/SNI domains without altering ports."""
    sni_list = parse_domain_list(sni_domains)
    if not panel_domain and not sub_domain and not sni_list:
        raise CliHelperError("Укажите хотя бы один домен для обновления")

    with closing(_open_db(db_path, readonly=False)) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            cur_web = _setting(conn, "webDomain", "").strip()
            new_web = valid_domain(panel_domain) if panel_domain else cur_web
            new_sub = valid_domain(sub_domain) if sub_domain else (_setting(conn, "subDomain", "").strip() or new_web)
            if new_web:
                _update_domain_settings(conn, new_web, new_sub)

            if sni_list:
                rows = conn.execute("SELECT * FROM inbounds ORDER BY id").fetchall()
                reality_rows = []
                primary = sni_list[0]
                for r in rows:
                    ss = _safe_json_loads(r["stream_settings"], {})
                    sec = ss.get("security", "")
                    if sec == "reality" and r["protocol"] == "vless":
                        reality_rows.append((r, ss))
                    elif r["protocol"] == "hysteria":
                        tls = ss.setdefault("tlsSettings", {})
                        tls["serverName"] = primary
                        tls["certificates"] = [
                            {
                                "certificateFile": f"/etc/letsencrypt/live/{primary}/fullchain.pem",
                                "keyFile": f"/etc/letsencrypt/live/{primary}/privkey.pem",
                            }
                        ]
                        conn.execute("UPDATE inbounds SET stream_settings=? WHERE id=?", (json.dumps(ss, ensure_ascii=False, indent=2), r["id"]))
                        _upsert_host_row(conn, r["id"], {"address": primary, "sni": primary})
                    elif ss.get("network") == "xhttp":
                        ss.setdefault("xhttpSettings", {})["host"] = primary
                        if "tlsSettings" in ss:
                            ss["tlsSettings"]["serverName"] = primary
                        conn.execute("UPDATE inbounds SET stream_settings=? WHERE id=?", (json.dumps(ss, ensure_ascii=False, indent=2), r["id"]))
                        _upsert_host_row(conn, r["id"], {"address": primary, "sni": primary, "host_header": primary})

                # Assign domains to REALITY inbounds: XHTTP REALITY first -> sni_list[0], then others -> sni_list[1..N]
                reality_rows.sort(key=lambda item: (0 if item[1].get("network") == "xhttp" else 1, item[0]["id"]))
                for idx, (r, ss) in enumerate(reality_rows):
                    dom = sni_list[idx] if idx < len(sni_list) else sni_list[-1]
                    rs = ss.setdefault("realitySettings", {})
                    rs["serverNames"] = [dom]
                    rs.setdefault("settings", {})["serverName"] = dom
                    if ss.get("network") == "xhttp":
                        ss.setdefault("xhttpSettings", {})["host"] = dom
                    conn.execute("UPDATE inbounds SET stream_settings=? WHERE id=?", (json.dumps(ss, ensure_ascii=False, indent=2), r["id"]))
                    host_vals = {"address": dom, "sni": dom}
                    if ss.get("network") == "xhttp":
                        host_vals["host_header"] = dom
                    _upsert_host_row(conn, r["id"], host_vals)

                if len(sni_list) > len(reality_rows):
                    for idx, extra_dom in enumerate(sni_list[len(reality_rows):], start=len(reality_rows) + 1):
                        _insert_extra_sni_backend(conn, extra_dom, network="tcp", remark=f"SNI-{idx} ({extra_dom})")

            conn.commit()
            return {"panel": new_web, "sub": new_sub, "sni_list": sni_list}
        except Exception:
            conn.rollback()
            raise


def regenerate_reality_keys(db_path, inbound_id=None):
    """Regenerate X25519 keys and shortIds for one or all active REALITY inbounds."""
    updated = []
    with closing(_open_db(db_path, readonly=False)) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            query = "SELECT id, stream_settings FROM inbounds" + (" WHERE id=?" if inbound_id else "")
            params = (inbound_id,) if inbound_id else ()
            for row in conn.execute(query, params).fetchall():
                ss = _safe_json_loads(row["stream_settings"], {})
                if ss.get("security") != "reality":
                    continue
                priv, pub = generate_reality_keypair()
                rs = ss.setdefault("realitySettings", {})
                rs["privateKey"] = priv
                rs["shortIds"] = ["", secrets.token_hex(8)]
                rs.setdefault("settings", {})["publicKey"] = pub
                conn.execute(
                    "UPDATE inbounds SET stream_settings=? WHERE id=?",
                    (json.dumps(ss, ensure_ascii=False, indent=2), row["id"]),
                )
                updated.append(row["id"])
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    if not updated:
        raise CliHelperError("Подходящих REALITY-входящих не найдено")
    return updated


def set_bridge_exit(db_path, tag, host, port, client_uuid, pbk, sid, sni, proto="tcp", path="/api/v1/update", flow="xtls-rprx-vision", inbound_tags=""):
    """Add or update a VLESS+REALITY outbound and routing rule in xrayTemplateConfig."""
    if not SAFE_NAME_RE.fullmatch(tag):
        raise CliHelperError(f"Некорректный тег outbound: {tag!r}")
    if not (1 <= port <= 65535):
        raise CliHelperError(f"Некорректный порт: {port}")
    sni_clean = valid_domain(sni)
    host_clean = host.strip()
    if not host_clean or any(c.isspace() for c in host_clean):
        raise CliHelperError("Некорректный адрес зарубежной ноды")

    stream = {
        "network": "xhttp" if proto == "xhttp" else "tcp",
        "security": "reality",
        "realitySettings": {
            "serverName": sni_clean,
            "fingerprint": "firefox",
            "publicKey": pbk.strip(),
            "shortId": sid.strip(),
            "spiderX": "/",
        },
    }
    user_obj = {"id": client_uuid.strip(), "encryption": "none"}
    if proto == "xhttp":
        stream["xhttpSettings"] = {"path": path if path.startswith("/") else f"/{path}", "host": sni_clean, "mode": "auto"}
    elif flow:
        user_obj["flow"] = flow

    outbound = {
        "tag": tag,
        "protocol": "vless",
        "settings": {"vnext": [{"address": host_clean, "port": port, "users": [user_obj]}]},
        "streamSettings": stream,
    }

    with closing(_open_db(db_path, readonly=False)) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            raw_tpl = _setting(conn, "xrayTemplateConfig", "")
            tpl = _safe_json_loads(raw_tpl, {"outbounds": [], "routing": {"domainStrategy": "AsIs", "rules": []}})
            outbounds = [o for o in tpl.get("outbounds", []) if isinstance(o, dict) and o.get("tag") != tag]
            outbounds.append(outbound)
            tpl["outbounds"] = outbounds

            if inbound_tags:
                selected_tags = [t.strip() for t in inbound_tags.split(",") if t.strip()]
            else:
                selected_tags = [
                    row["tag"]
                    for row in conn.execute("SELECT tag FROM inbounds WHERE enable=1 ORDER BY id").fetchall()
                    if row["tag"] and row["tag"] != "api"
                ]

            if selected_tags:
                rules = tpl.setdefault("routing", {}).setdefault("rules", [])
                new_rules = [r for r in rules if not (isinstance(r, dict) and r.get("outboundTag") == tag and not r.get("user"))]
                new_rules.append({"type": "field", "enabled": True, "inboundTag": selected_tags, "outboundTag": tag})
                tpl["routing"]["rules"] = new_rules

            _upsert_setting(conn, "xrayTemplateConfig", json.dumps(tpl, ensure_ascii=False, indent=2))
            conn.commit()
            return {"tag": tag, "routed_tags": selected_tags}
        except Exception:
            conn.rollback()
            raise


def print_summary(db_path, env_path):
    """Print a concise Russian summary of DB and .env without exposing secrets."""
    env = _read_env_map(env_path)
    print(f"Активный .env: {env_path}")
    print(
        f"  XUI_DOMAIN={env.get('XUI_DOMAIN', '(не задан)')} | "
        f"SNI-router={env.get('XUI_SNI_ROUTER_ENABLE', 'false')} | "
        f"SelfSteal={env.get('XUI_SELFSTEAL_ENABLE', 'false')} ({env.get('XUI_SELFSTEAL_TEMPLATE', 'tech')})"
    )

    if not Path(db_path).is_file():
        print(f"БД пока не найдена: {db_path}")
        return

    with closing(_open_db(db_path, readonly=True)) as conn:
        web_dom = _setting(conn, "webDomain", "-")
        sub_dom = _setting(conn, "subDomain", "-")
        web_port = _setting(conn, "webPort", "-")
        sub_port = _setting(conn, "subPort", "-")
        clients = 0
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='clients'").fetchone():
            clients = conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0]
        print(f"БД: {db_path} | Клиентов: {clients}")
        print(f"  Панель: {web_dom}:{web_port} | Подписка: {sub_dom}:{sub_port}")
        print("Входящие (inbounds):")
        for row in conn.execute("SELECT id, remark, enable, listen, port, protocol, tag, stream_settings FROM inbounds ORDER BY id"):
            ss = _safe_json_loads(row["stream_settings"], {})
            rs = ss.get("realitySettings") or {}
            sni = ",".join(rs.get("serverNames") or []) or ss.get("tlsSettings", {}).get("serverName", "")
            path = ss.get("xhttpSettings", {}).get("path", "")
            listen_addr = row["listen"] or "*"
            state = "ВКЛ" if row["enable"] else "ВЫКЛ"
            extra = f" SNI={sni}" if sni else ""
            if path:
                extra += f" path={path}"
            if (ss.get("sockopt") or {}).get("acceptProxyProtocol"):
                extra += " proxyProto"
            print(f"  [{state}] id={row['id']} {row['remark']} | {listen_addr}:{row['port']} | {row['protocol']}/{ss.get('network','')}/{ss.get('security','')}{extra}")

        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hosts'").fetchone():
            hosts = conn.execute("SELECT id, inbound_id, address, port, security, sni, path, is_disabled FROM hosts ORDER BY id").fetchall()
            if hosts:
                print("Hosts (подписка):")
                for h in hosts:
                    st = "ВЫКЛ" if h["is_disabled"] else "ВКЛ"
                    print(f"  [{st}] host={h['id']} -> in={h['inbound_id']} | {h['address']}:{h['port']} ({h['security']}) SNI={h['sni']} path={h['path'] or ''}")

        tpl = _safe_json_loads(_setting(conn, "xrayTemplateConfig", "{}"), {})
        exits = [o for o in tpl.get("outbounds", []) if isinstance(o, dict) and o.get("protocol") not in ("freedom", "blackhole", "loopback")]
        if exits:
            print("Выходы (xrayTemplateConfig.outbounds):")
            for o in exits:
                ss = o.get("streamSettings") or {}
                vnext = (o.get("settings") or {}).get("vnext") or []
                dest = f"{vnext[0].get('address')}:{vnext[0].get('port')}" if vnext else ""
                print(f"  tag={o.get('tag')} proto={o.get('protocol')} {dest} ({ss.get('network','')}/{ss.get('security','')})")


def compute_ufw_ports(db_path, env_path):
    """Return sorted lists of public TCP and UDP ports implied by DB and .env."""
    env = _read_env_map(env_path)
    tcp_ports = {80}
    udp_ports = set()
    panel_port = 12031
    sni_router = str(env.get("XUI_SNI_ROUTER_ENABLE", "false")).lower() in ("true", "1", "yes", "on")
    if sni_router:
        tcp_ports.add(443)

    if Path(db_path).is_file():
        with closing(_open_db(db_path, readonly=True)) as conn:
            wp = _setting(conn, "webPort", "")
            sp = _setting(conn, "subPort", "")
            if wp.isdigit():
                panel_port = int(wp)
            if sp.isdigit() and _setting(conn, "subEnable", "false").lower() == "true":
                tcp_ports.add(int(sp))
            for row in conn.execute("SELECT listen, port, protocol FROM inbounds WHERE enable=1"):
                if (row["listen"] or "") in ("127.0.0.1", "::1"):
                    continue
                if row["protocol"] == "hysteria":
                    udp_ports.add(int(row["port"]))
                else:
                    tcp_ports.add(int(row["port"]))

    return sorted(tcp_ports), sorted(udp_ports), panel_port


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sum = sub.add_parser("summary")
    p_sum.add_argument("--db", required=True)
    p_sum.add_argument("--env", required=True)

    p_old = sub.add_parser("detect-old-domain")
    p_old.add_argument("--db", required=True)

    p_env = sub.add_parser("apply-env")
    p_env.add_argument("--env", required=True)
    p_env.add_argument("--example", default="")
    p_env.add_argument("--preset", required=True, choices=["all443", "direct443_8448", "no443", "ru_bridge_443"])
    p_env.add_argument("--domain", default="")
    p_env.add_argument("--panel-domain", default="")
    p_env.add_argument("--sub-domain", default="")
    p_env.add_argument("--selfsteal-domains", default="")
    p_env.add_argument("--template", default="")
    p_env.add_argument("--clear-domain-overrides", action="store_true")

    p_pre = sub.add_parser("apply-preset")
    p_pre.add_argument("--db", required=True)
    p_pre.add_argument("--preset", required=True, choices=["all443", "direct443_8448", "no443", "ru_bridge_443"])
    p_pre.add_argument("--domain", default="")
    p_pre.add_argument("--panel-domain", default="")
    p_pre.add_argument("--sub-domain", default="")
    p_pre.add_argument("--studio-domain", default="")
    p_pre.add_argument("--media-domain", default="")
    p_pre.add_argument("--sni-domains", default="")
    p_pre.add_argument("--regen-keys", action="store_true")

    p_sdom = sub.add_parser("set-domains")
    p_sdom.add_argument("--db", required=True)
    p_sdom.add_argument("--panel-domain", default="")
    p_sdom.add_argument("--sub-domain", default="")
    p_sdom.add_argument("--sni-domains", default="")

    p_add_sni = sub.add_parser("add-sni-profile")
    p_add_sni.add_argument("--db", required=True)
    p_add_sni.add_argument("--domain", required=True)
    p_add_sni.add_argument("--network", default="tcp", choices=["tcp", "xhttp"])
    p_add_sni.add_argument("--remark", default="")
    p_add_sni.add_argument("--path", default="/api/v2/session")

    p_reg = sub.add_parser("regen-keys")
    p_reg.add_argument("--db", required=True)
    p_reg.add_argument("--inbound-id", type=int, default=0)

    p_exit = sub.add_parser("set-bridge-exit")
    p_exit.add_argument("--db", required=True)
    p_exit.add_argument("--tag", required=True)
    p_exit.add_argument("--host", required=True)
    p_exit.add_argument("--port", type=int, default=443)
    p_exit.add_argument("--uuid", required=True)
    p_exit.add_argument("--pbk", required=True)
    p_exit.add_argument("--sid", default="")
    p_exit.add_argument("--sni", required=True)
    p_exit.add_argument("--proto", default="tcp", choices=["tcp", "xhttp"])
    p_exit.add_argument("--path", default="/api/v1/update")
    p_exit.add_argument("--flow", default="xtls-rprx-vision")
    p_exit.add_argument("--inbound-tags", default="")

    p_ufw = sub.add_parser("ufw-hint")
    p_ufw.add_argument("--db", required=True)
    p_ufw.add_argument("--env", required=True)
    p_ufw.add_argument("--json", action="store_true")

    args = parser.parse_args()
    try:
        if args.cmd == "summary":
            print_summary(args.db, args.env)
        elif args.cmd == "detect-old-domain":
            print(json.dumps(detect_old_domain(args.db), ensure_ascii=False))
        elif args.cmd == "apply-env":
            res = apply_env_preset(
                args.env, args.example, args.preset, args.domain, args.template,
                args.clear_domain_overrides, args.panel_domain, args.sub_domain, args.selfsteal_domains,
            )
            print(f"[OK] Обновлён {args.env}: XUI_DOMAIN={res['XUI_DOMAIN']}, XUI_SNI_ROUTER_ENABLE={res['XUI_SNI_ROUTER_ENABLE']}")
        elif args.cmd == "apply-preset":
            res = apply_preset(
                args.db, args.preset, args.domain, args.studio_domain, args.media_domain,
                args.regen_keys, args.panel_domain, args.sub_domain, args.sni_domains,
            )
            print(f"[OK] Пресет {res['preset']} ({res['mode']}): панель={res['workspace']}, подписка={res['sub']}, SNI={','.join(res['sni_list'])}")
        elif args.cmd == "set-domains":
            res = set_domains(args.db, args.panel_domain, args.sub_domain, args.sni_domains)
            print(f"[OK] Домены обновлены: панель={res['panel']}, подписка={res['sub']}, SNI={','.join(res['sni_list'])}")
        elif args.cmd == "add-sni-profile":
            res = add_sni_profile(args.db, args.domain, args.network, args.remark, args.path)
            print(f"[OK] Добавлен REALITY-профиль id={res['inbound_id']} (127.0.0.1:{res['port']}) для {res['domain']}")
        elif args.cmd == "regen-keys":
            ids = regenerate_reality_keys(args.db, args.inbound_id or None)
            print(f"[OK] Ключи X25519 и shortIds обновлены для входящих: {ids}")
        elif args.cmd == "set-bridge-exit":
            res = set_bridge_exit(
                args.db, args.tag, args.host, args.port, args.uuid, args.pbk, args.sid,
                args.sni, args.proto, args.path, args.flow, args.inbound_tags,
            )
            print(f"[OK] Выход {res['tag']} добавлен; маршрутизация для тегов: {res['routed_tags']}")
        elif args.cmd == "ufw-hint":
            tcp, udp, panel_port = compute_ufw_ports(args.db, args.env)
            if args.json:
                print(json.dumps({"tcp": tcp, "udp": udp, "panel_port": panel_port}))
            else:
                print("Рекомендуемые правила UFW (не забудьте свой SSH-порт):")
                for port in tcp:
                    print(f"  sudo ufw allow {port}/tcp")
                for port in udp:
                    print(f"  sudo ufw allow {port}/udp")
                print(f"  sudo ufw allow from <ВАШ_IP> to any port {panel_port} proto tcp")
                print(f"  sudo ufw allow from <IP_БОТА> to any port {panel_port} proto tcp")
    except CliHelperError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
