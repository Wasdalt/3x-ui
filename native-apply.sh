#!/bin/bash
# ============================================================================
# Apply fork overlay only. Does not install or modify upstream 3x-ui files.
# ============================================================================

set -e

red='\033[0;31m'
green='\033[0;32m'
yellow='\033[0;33m'
plain='\033[0m'

[[ $EUID -ne 0 ]] && echo -e "${red}Ошибка: запустите скрипт от root${plain}" && exit 1

XUI_DIR="/usr/local/x-ui"
XUI_CONFIG_DIR="/etc/x-ui"
XUI_ENV_FILE="${XUI_CONFIG_DIR}/.env"
XUI_SERVICE="/etc/systemd/system/x-ui.service"
XUI_BUNDLED_SERVICE="${XUI_DIR}/x-ui.service"
XUI_FORK_CLI="/usr/bin/x-ui-fork"
XUI_FORK_PROJECT_FILE="${XUI_CONFIG_DIR}/fork-project-dir"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
. "${SCRIPT_DIR}/fork-policy.sh"
if [ -f "${SCRIPT_DIR}/.env" ]; then
    set -a
    . "${SCRIPT_DIR}/.env"
    set +a
elif [ -f "$XUI_ENV_FILE" ]; then
    set -a
    . "$XUI_ENV_FILE"
    set +a
fi
fork_policy_report

echo -e "${green}============================================================================${plain}"
echo -e "${green}  Applying 3x-ui fork overlay${plain}"
echo -e "${green}============================================================================${plain}"

if [ ! -d "$XUI_DIR" ]; then
    echo -e "${red}${XUI_DIR} не найден. Сначала установите официальный 3x-ui.${plain}"
    exit 1
fi

mkdir -p "$XUI_CONFIG_DIR" "${XUI_DIR}/xray-logs"

cp -f "${SCRIPT_DIR}/init-config.sh" "${XUI_DIR}/init-config.sh"
cp -f "${SCRIPT_DIR}/fork-policy.sh" "${XUI_DIR}/fork-policy.sh"
chmod +x "${XUI_DIR}/init-config.sh"
echo -e "${green}  ✓ init-config.sh обновлён${plain}"

if [ -f "${SCRIPT_DIR}/fork-sync.sh" ]; then
    cp -f "${SCRIPT_DIR}/fork-sync.sh" "${XUI_DIR}/fork-sync.sh"
    chmod +x "${XUI_DIR}/fork-sync.sh"
    echo -e "${green}  ✓ fork-sync.sh обновлён${plain}"
fi

if [ -f "${SCRIPT_DIR}/fork-db-apply.sh" ]; then
    cp -f "${SCRIPT_DIR}/fork-db-apply.sh" "${XUI_DIR}/fork-db-apply.sh"
    chmod +x "${XUI_DIR}/fork-db-apply.sh"
    echo -e "${green}  ✓ fork-db-apply.sh обновлён${plain}"
fi

if [ -f "${SCRIPT_DIR}/certbot-domain.sh" ]; then
    cp -f "${SCRIPT_DIR}/certbot-domain.sh" "${XUI_DIR}/certbot-domain.sh"
    chmod +x "${XUI_DIR}/certbot-domain.sh"
    echo -e "${green}  ✓ certbot-domain.sh обновлён${plain}"
fi

if [ -f "${SCRIPT_DIR}/x-ui-fork.sh" ]; then
    chmod +x "${SCRIPT_DIR}/x-ui-fork.sh"
    ln -sf "${SCRIPT_DIR}/x-ui-fork.sh" "$XUI_FORK_CLI"
    ln -sf "$XUI_FORK_CLI" /usr/bin/xf
    echo "$SCRIPT_DIR" > "$XUI_FORK_PROJECT_FILE"
    echo -e "${green}  ✓ x-ui-fork (xf) обновлён${plain}"
fi
if [ -f "${SCRIPT_DIR}/fork-menu.sh" ]; then
    cp -f "${SCRIPT_DIR}/fork-menu.sh" "${XUI_DIR}/fork-menu.sh"
    chmod +x "${XUI_DIR}/fork-menu.sh"
fi
if [ -f "${SCRIPT_DIR}/fork-cli-helper.py" ]; then
    cp -f "${SCRIPT_DIR}/fork-cli-helper.py" "${XUI_DIR}/fork-cli-helper.py"
    chmod +x "${XUI_DIR}/fork-cli-helper.py"
fi
if [ -f "${SCRIPT_DIR}/.env.example" ]; then
    cp -f "${SCRIPT_DIR}/.env.example" "${XUI_DIR}/.env.example"
fi

if [ -f "${XUI_DIR}/x-ui.sh" ]; then
    chmod +x "${XUI_DIR}/x-ui.sh"
    ln -sf "${XUI_DIR}/x-ui.sh" /usr/bin/x-ui
fi

if [ -d "${SCRIPT_DIR}/decoy" ]; then
    mkdir -p "${XUI_DIR}/decoy"
    cp -rf "${SCRIPT_DIR}/decoy/"* "${XUI_DIR}/decoy/"
    echo -e "${green}  ✓ decoy templates обновлены${plain}"
fi

if [ -f "${SCRIPT_DIR}/decoy-setup.sh" ]; then
    cp -f "${SCRIPT_DIR}/decoy-setup.sh" "${XUI_DIR}/decoy-setup.sh"
    chmod +x "${XUI_DIR}/decoy-setup.sh"
    echo -e "${green}  ✓ decoy-setup.sh обновлён${plain}"
fi
cp -f "${SCRIPT_DIR}/hosts-tls-inherit.sh" "${XUI_DIR}/hosts-tls-inherit.sh"
cp -f "${SCRIPT_DIR}/hosts-tls-inherit.py" "${XUI_DIR}/hosts-tls-inherit.py"
chmod +x "${XUI_DIR}/hosts-tls-inherit.sh"
cp -f "${SCRIPT_DIR}/sni-router.sh" "${XUI_DIR}/sni-router.sh"
chmod +x "${XUI_DIR}/sni-router.sh"
cp -f "${SCRIPT_DIR}/panel-controller.sh" "${XUI_DIR}/panel-controller.sh"
cp -f "${SCRIPT_DIR}/panel-controller.py" "${XUI_DIR}/panel-controller.py"
chmod +x "${XUI_DIR}/panel-controller.sh"

if [ -f "${SCRIPT_DIR}/.env" ]; then
    ln -sf "${SCRIPT_DIR}/.env" "$XUI_ENV_FILE"
    echo -e "${green}  ✓ ${XUI_ENV_FILE} → ${SCRIPT_DIR}/.env${plain}"
elif [ ! -f "$XUI_ENV_FILE" ]; then
    echo -e "${yellow}  ⚠ .env не найден: ${SCRIPT_DIR}/.env${plain}"
fi

if [ ! -f "$XUI_SERVICE" ]; then
    if [ -f "$XUI_BUNDLED_SERVICE" ]; then
        cp "$XUI_BUNDLED_SERVICE" "$XUI_SERVICE"
        echo -e "${green}  ✓ systemd service создан из ${XUI_BUNDLED_SERVICE}${plain}"
    else
        echo -e "${red}${XUI_SERVICE} не найден${plain}"
        exit 1
    fi
fi

if [ ! -f "${XUI_SERVICE}.bak" ]; then
    cp "$XUI_SERVICE" "${XUI_SERVICE}.bak"
fi

if ! grep -q "${XUI_ENV_FILE}" "$XUI_SERVICE"; then
    sed -i "/\[Service\]/a EnvironmentFile=-${XUI_ENV_FILE}" "$XUI_SERVICE"
    echo -e "${green}  ✓ EnvironmentFile добавлен${plain}"
fi

if ! grep -q "XUI_XRAY_CONFIG" "$XUI_SERVICE"; then
    if grep -q "EnvironmentFile" "$XUI_SERVICE"; then
        sed -i "/EnvironmentFile/a Environment=XUI_XRAY_CONFIG=${XUI_DIR}/bin/config.json" "$XUI_SERVICE"
    else
        sed -i "/\[Service\]/a Environment=XUI_XRAY_CONFIG=${XUI_DIR}/bin/config.json" "$XUI_SERVICE"
    fi
    echo -e "${green}  ✓ XUI_XRAY_CONFIG добавлен${plain}"
fi

if ! grep -q "init-config.sh" "$XUI_SERVICE"; then
    sed -i "/^ExecStart=/i ExecStartPre=${XUI_DIR}/init-config.sh" "$XUI_SERVICE"
    echo -e "${green}  ✓ ExecStartPre добавлен${plain}"
fi

if [ -f "${XUI_DIR}/fork-sync.sh" ] && ! grep -q "${XUI_DIR}/fork-sync.sh" "$XUI_SERVICE"; then
    if grep -q "^ExecStartPre=.*init-config.sh" "$XUI_SERVICE"; then
        sed -i "\|^ExecStartPre=.*init-config.sh|i ExecStartPre=${XUI_DIR}/fork-sync.sh" "$XUI_SERVICE"
    else
        sed -i "/^ExecStart=/i ExecStartPre=${XUI_DIR}/fork-sync.sh" "$XUI_SERVICE"
    fi
    echo -e "${green}  ✓ Fork sync ExecStartPre добавлен${plain}"
fi

systemctl daemon-reload
systemctl enable x-ui >/dev/null 2>&1 || true
echo -e "${green}  ✓ x-ui autostart enabled${plain}"

if [ -x "${XUI_DIR}/fork-db-apply.sh" ]; then
    cat > /etc/systemd/system/x-ui-fork-db-apply.service <<EOF
[Unit]
Description=Apply x-ui fork DB/env configuration
After=x-ui.service
StartLimitIntervalSec=0

[Service]
Type=oneshot
EnvironmentFile=-${XUI_ENV_FILE}
Environment=XUI_XRAY_CONFIG=${XUI_DIR}/bin/config.json
Environment=XUI_SKIP_PKILL=true
ExecStart=${XUI_DIR}/fork-db-apply.sh
EOF

    cat > /etc/systemd/system/x-ui-fork-db-apply.path <<EOF
[Unit]
Description=Watch x-ui database changes for fork configuration
StartLimitIntervalSec=0

[Path]
PathChanged=${XUI_CONFIG_DIR}/x-ui.db
PathModified=${XUI_CONFIG_DIR}/x-ui.db
PathModified=${XUI_CONFIG_DIR}/x-ui.db-wal
Unit=x-ui-fork-db-apply.service

[Install]
WantedBy=multi-user.target
EOF

    systemctl daemon-reload
    systemctl reset-failed x-ui-fork-db-apply.service x-ui-fork-db-apply.path >/dev/null 2>&1 || true
    if fork_allow XUI_AUTO_DB_APPLY "Запуск фонового наблюдателя БД"; then
        systemctl enable --now x-ui-fork-db-apply.path >/dev/null 2>&1 || true
    else
        systemctl disable --now x-ui-fork-db-apply.path >/dev/null 2>&1 || true
    fi
fi

if [ -f "$XUI_ENV_FILE" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$XUI_ENV_FILE"
    set +a
fi

export XUI_XRAY_CONFIG="${XUI_XRAY_CONFIG:-${XUI_DIR}/bin/config.json}"

# This worker is independent of the full DB-apply watcher and never restarts Xray.
bash "${XUI_DIR}/hosts-tls-inherit.sh" install
bash "${XUI_DIR}/panel-controller.sh" install

# Keep existing nginx sites and services unless explicitly delegated to the fork.
if fork_allow XUI_MANAGE_SYSTEM_NGINX "Остановка/отключение системного nginx" && command -v systemctl >/dev/null 2>&1; then
    systemctl stop nginx 2>/dev/null || true
    systemctl disable nginx 2>/dev/null || true
fi

"${XUI_DIR}/init-config.sh"

case "${XUI_HAPROXY_ENABLE:-false}" in
    true|TRUE|1|yes|YES|on|ON)
        # 1. Native HAProxy service (systemd)
        if command -v haproxy >/dev/null 2>&1 && command -v systemctl >/dev/null 2>&1; then
            echo -e "${yellow}  Настройка нативного сервиса haproxy.service...${plain}"
            mkdir -p /etc/haproxy
            if [ -f "${XUI_CONFIG_DIR}/haproxy.cfg" ]; then
                cp -f "${XUI_CONFIG_DIR}/haproxy.cfg" /etc/haproxy/haproxy.cfg
            fi
            systemctl enable haproxy >/dev/null 2>&1 || true
            systemctl restart haproxy >/dev/null 2>&1 || true
            echo -e "${green}  ✓ haproxy.service включен и запущен (native)${plain}"
        # 2. Docker container fallback
        elif command -v docker >/dev/null 2>&1; then
            if [ ! -f "${XUI_CONFIG_DIR}/haproxy.cfg" ]; then
                touch "${XUI_CONFIG_DIR}/haproxy.cfg"
                chmod 644 "${XUI_CONFIG_DIR}/haproxy.cfg"
            fi

            if ! docker ps --format '{{.Names}}' 2>/dev/null | grep -q "^3x-haproxy$"; then
                if docker ps -a --format '{{.Names}}' 2>/dev/null | grep -q "^3x-haproxy$"; then
                    docker start 3x-haproxy >/dev/null 2>&1 || true
                else
                    docker run -d --name 3x-haproxy \
                        --restart always \
                        --net=host \
                        --user 0:0 \
                        -v "${XUI_CONFIG_DIR}:/etc/x-ui:ro" \
                        haproxy:alpine haproxy -W -db -f /etc/x-ui/haproxy.cfg >/dev/null 2>&1 || echo -e "${yellow}  ⚠ Не удалось запустить 3x-haproxy контейнер${plain}"
                    echo -e "${green}  ✓ 3x-haproxy container created and started${plain}"
                fi
            else
                echo -e "${green}  ✓ 3x-haproxy container is running${plain}"
            fi
        else
            echo -e "${yellow}  ⚠ Ни haproxy, ни Docker не найдены на сервере${plain}"
        fi
        ;;
    *)
        echo -e "${yellow}  [HAPROXY] ВЫКЛЮЧЕН (XUI_HAPROXY_ENABLE=${XUI_HAPROXY_ENABLE:-false})${plain}"
        echo -e "${yellow}  [KEEP] Адреса listen сохранены, если XUI_REWRITE_INBOUNDS не разрешён${plain}"
        if [ -n "${XUI_HAPROXY_ENABLE+x}" ] && command -v systemctl >/dev/null 2>&1; then
            systemctl stop haproxy >/dev/null 2>&1 || true
            systemctl disable haproxy >/dev/null 2>&1 || true
        fi
        if [ -n "${XUI_HAPROXY_ENABLE+x}" ] && command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' 2>/dev/null | grep -q "^3x-haproxy$"; then
            docker stop 3x-haproxy >/dev/null 2>&1 || true
        fi
        ;;
esac

echo "[KEEP] SelfSteal применяется через init-config по разрешениям; отдельного повторного запуска нет"

systemctl restart x-ui

echo -e "${green}  ✓ fork overlay applied${plain}"
