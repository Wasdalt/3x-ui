#!/usr/bin/env python3
"""Generate read-only Nginx Remnawave-style 443 virtual hosts & proxy locations for panel/subscriptions."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import sys


DOMAIN_RE = re.compile(
    r"^(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+"
    r"[a-zA-Z](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$"
)
PATH_RE = re.compile(r"^/[A-Za-z0-9._~!$&'()*+,;=:@/-]+$")
FILE_PATH_RE = re.compile(r"^/[A-Za-z0-9_./-]+$")


class PanelRouteError(ValueError):
    """Validation error for panel/subscription reverse proxy configuration."""


def valid_domain(value):
    if not isinstance(value, str):
        return ""
    cleaned = value.strip().lower().rstrip(".")
    if not cleaned or len(cleaned) > 253 or not DOMAIN_RE.fullmatch(cleaned):
        return ""
    return cleaned


def valid_prefix(value):
    if not isinstance(value, str):
        return ""
    cleaned = value.strip()
    if not cleaned or cleaned == "/" or ".." in cleaned or "//" in cleaned:
        return ""
    if not PATH_RE.fullmatch(cleaned):
        return ""
    # Guard against nginx block/directive syntax edge cases
    if any(ch in cleaned for ch in (";", "{", "}", "$", "'", '"', "\\")):
        return ""
    return cleaned


def valid_port(value):
    try:
        num = int(str(value).strip())
    except (TypeError, ValueError):
        return 0
    return num if 1 <= num <= 65535 else 0


def valid_cert_pair(cert_path, key_path, fallback_domain="", check_files=True):
    candidates = []
    if cert_path and key_path:
        candidates.append((cert_path.strip(), key_path.strip()))
    if fallback_domain:
        candidates.append((
            f"/etc/letsencrypt/live/{fallback_domain}/fullchain.pem",
            f"/etc/letsencrypt/live/{fallback_domain}/privkey.pem",
        ))
    for cert, key in candidates:
        if not (FILE_PATH_RE.fullmatch(cert) and FILE_PATH_RE.fullmatch(key)):
            continue
        if not check_files or (Path(cert).is_file() and Path(key).is_file()):
            return cert, key
    return "", ""


def _setting(conn, key, default=""):
    row = conn.execute("SELECT value FROM settings WHERE key=? ORDER BY id DESC LIMIT 1", (key,)).fetchone()
    return str(row[0]) if row and row[0] is not None else default


def _render_proxy_location(prefix, port, use_tls, websocket=False, is_sub=False):
    scheme = "https" if use_tls else "http"
    lines = [
        f"        location ^~ {prefix} {{",
        f"            proxy_pass {scheme}://127.0.0.1:{port};",
    ]
    if use_tls:
        lines += [
            "            proxy_ssl_verify off;",
            "            proxy_ssl_server_name on;",
        ]
    lines += [
        "            proxy_http_version 1.1;",
        "            proxy_set_header Host $http_host;",
    ]
    if is_sub:
        lines.append("            proxy_set_header X-Forwarded-Host $http_host;")
    lines += [
        "            proxy_set_header X-Real-IP $selfsteal_client_ip;",
        "            proxy_set_header X-Forwarded-For $selfsteal_client_ip;",
        "            proxy_set_header X-Forwarded-Proto https;",
    ]
    if websocket:
        lines += [
            "            proxy_set_header Upgrade $http_upgrade;",
            "            proxy_set_header Connection $selfsteal_connection_upgrade;",
        ]
    else:
        lines.append('            proxy_set_header Connection "";')
    lines += [
        "            proxy_read_timeout 3600s;",
        "            proxy_send_timeout 3600s;",
        "        }",
    ]
    return "\n".join(lines)


def _render_server_block(domain, cert, key, socket_path, backend_port, public_dir, h2_listen, h2_line, locations):
    listen_suffix = f" {h2_listen}".rstrip()
    lines = [
        "    server {",
        f"        listen unix:{socket_path} ssl proxy_protocol{listen_suffix};",
        f"        listen 127.0.0.1:{backend_port} ssl{listen_suffix};",
    ]
    if h2_line:
        lines.append(f"        {h2_line}")
    lines += [
        f"        server_name {domain};",
        f"        ssl_certificate {cert};",
        f"        ssl_certificate_key {key};",
        "        ssl_protocols TLSv1.2 TLSv1.3;",
        "        ssl_session_tickets off;",
        f"        root {public_dir};",
        "        index index.html;",
    ]
    if locations:
        lines.append("\n".join(locations))
    lines += [
        "        location / { try_files $uri $uri/ =404; }",
        r"        location ~ /\. { deny all; }",
        "    }",
    ]
    return "\n".join(lines)


def build_panel_proxy(
    db_path,
    socket_path="/run/x-ui-selfsteal/https.sock",
    backend_port=10444,
    public_dir="/var/www/x-ui-decoy",
    reality_domains=None,
    h2_listen="http2",
    h2_line="",
    check_files=True,
):
    """Build Remnawave-style 443 decoy + panel/subscription reverse-proxy config blocks."""
    path = Path(db_path).resolve()
    if not path.is_file():
        return {"same_domain_locations": "", "server_blocks": "", "notes": []}

    reality_set = {d.strip().lower() for d in (reality_domains or []) if d.strip()}
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=3)) as conn:
        conn.execute("PRAGMA query_only=ON")
        web_dom = valid_domain(_setting(conn, "webDomain"))
        web_port = valid_port(_setting(conn, "webPort"))
        web_base = valid_prefix(_setting(conn, "webBasePath"))
        raw_web_cert = _setting(conn, "webCertFile").strip()
        raw_web_key = _setting(conn, "webKeyFile").strip()
        web_cert, web_key = valid_cert_pair(
            raw_web_cert, raw_web_key,
            fallback_domain=web_dom, check_files=check_files,
        )

        sub_enable = _setting(conn, "subEnable").lower() == "true"
        sub_dom = valid_domain(_setting(conn, "subDomain")) or web_dom
        sub_port = valid_port(_setting(conn, "subPort"))
        raw_sub_cert = _setting(conn, "subCertFile").strip()
        raw_sub_key = _setting(conn, "subKeyFile").strip()
        sub_cert, sub_key = valid_cert_pair(
            raw_sub_cert, raw_sub_key,
            fallback_domain=sub_dom, check_files=check_files,
        )
        sub_prefixes = []
        if sub_enable and sub_port:
            for key_name, flag_name in (
                ("subPath", ""),
                ("subClashPath", "subClashEnable"),
                ("subJsonPath", "subJsonEnable"),
            ):
                if flag_name and _setting(conn, flag_name).lower() != "true":
                    continue
                pref = valid_prefix(_setting(conn, key_name))
                if pref and pref not in sub_prefixes and pref != web_base:
                    sub_prefixes.append(pref)

    web_tls = bool(raw_web_cert and raw_web_key)
    sub_tls = bool(raw_sub_cert and raw_sub_key)

    same_domain_locs = []
    server_blocks = []
    notes = []

    def append_panel_loc(target_list):
        if web_port and web_base:
            target_list.append(_render_proxy_location(web_base, web_port, web_tls, websocket=True, is_sub=False))
            notes.append(f"Панель ({web_dom}) проксируется по секретному пути -> 127.0.0.1:{web_port}")

    def append_sub_locs(target_list, dom_label):
        if sub_port and sub_prefixes:
            for pref in sub_prefixes:
                target_list.append(_render_proxy_location(pref, sub_port, sub_tls, websocket=False, is_sub=True))
            notes.append(f"Подписки ({dom_label}: {','.join(sub_prefixes)}) -> 127.0.0.1:{sub_port}")

    # Case 1: Panel domain
    if web_dom:
        panel_locs = []
        append_panel_loc(panel_locs)
        if not sub_dom or sub_dom == web_dom:
            append_sub_locs(panel_locs, web_dom)
        if web_dom in reality_set:
            same_domain_locs.extend(panel_locs)
        elif web_cert and web_key:
            server_blocks.append(
                _render_server_block(web_dom, web_cert, web_key, socket_path, backend_port, public_dir, h2_listen, h2_line, panel_locs)
            )
            notes.append(f"Заглушка SelfSteal активна и на https://{web_dom}/")
        else:
            notes.append(f"Пропущен server_name {web_dom}: не найдена пара сертификат/ключ")

    # Case 2: Distinct subscription domain
    if sub_dom and sub_dom != web_dom and sub_prefixes:
        sub_locs = []
        append_sub_locs(sub_locs, sub_dom)
        if sub_dom in reality_set:
            same_domain_locs.extend(sub_locs)
        elif sub_cert and sub_key:
            server_blocks.append(
                _render_server_block(sub_dom, sub_cert, sub_key, socket_path, backend_port, public_dir, h2_listen, h2_line, sub_locs)
            )
            notes.append(f"Заглушка SelfSteal активна и на https://{sub_dom}/")
        else:
            notes.append(f"Пропущен server_name подписки {sub_dom}: не найдена пара сертификат/ключ")

    return {
        "same_domain_locations": "\n\n".join(same_domain_locs),
        "server_blocks": "\n\n".join(server_blocks),
        "notes": notes,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("--socket", default="/run/x-ui-selfsteal/https.sock")
    parser.add_argument("--backend-port", type=int, default=10444)
    parser.add_argument("--public-dir", default="/var/www/x-ui-decoy")
    parser.add_argument("--reality-domains", default="")
    parser.add_argument("--h2-listen", default="http2")
    parser.add_argument("--h2-line", default="")
    parser.add_argument("--skip-cert-check", action="store_true")
    args = parser.parse_args()

    domains = [d for d in re.split(r"[\s,]+", args.reality_domains.strip()) if d]
    try:
        res = build_panel_proxy(
            args.db,
            socket_path=args.socket,
            backend_port=args.backend_port,
            public_dir=args.public_dir,
            reality_domains=domains,
            h2_listen=args.h2_listen,
            h2_line=args.h2_line,
            check_files=not args.skip_cert_check,
        )
        print(json.dumps(res, ensure_ascii=False))
    except (PanelRouteError, sqlite3.Error) as exc:
        print(f"[PANEL-PROXY-ERROR] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
