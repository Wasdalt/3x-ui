#!/bin/bash
# ============================================================================
# Интерактивное русское CLI-меню управления 3x-ui fork (а-ля remnawave-reverse)
# ============================================================================

set -e

red='\033[0;31m'
green='\033[0;32m'
yellow='\033[0;33m'
cyan='\033[0;36m'
bold='\033[1m'
plain='\033[0m'

DB_PATH="${XUI_DB_PATH:-/etc/x-ui/x-ui.db}"
PROJECT_DIR="${XUI_FORK_PROJECT_DIR:-}"
if [ -z "$PROJECT_DIR" ]; then
    PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
fi

FORK_CLI="${PROJECT_DIR}/x-ui-fork.sh"
[ -x /usr/bin/x-ui-fork ] && FORK_CLI="/usr/bin/x-ui-fork"

HELPER_PY="${PROJECT_DIR}/fork-cli-helper.py"
[ -f "$HELPER_PY" ] || HELPER_PY="/usr/local/x-ui/fork-cli-helper.py"

ENV_FILE="/etc/x-ui/.env"
if [ ! -f "$ENV_FILE" ] && [ -f "${PROJECT_DIR}/.env" ]; then
    ENV_FILE="${PROJECT_DIR}/.env"
fi

ENV_EXAMPLE="${PROJECT_DIR}/.env.example"
[ -f "$ENV_EXAMPLE" ] || ENV_EXAMPLE="/usr/local/x-ui/.env.example"

pause_screen() {
    echo ""
    read -r -p "Нажмите Enter, чтобы вернуться в меню..." _
}

env_val() {
    local key="$1" def="${2:-}"
    if [ -f "$ENV_FILE" ]; then
        local v
        v=$(grep -E "^${key}=" "$ENV_FILE" 2>/dev/null | tail -n 1 | cut -d= -f2- | tr -d '"' | tr -d "'" || true)
        [ -n "$v" ] && { echo "$v"; return 0; }
    fi
    echo "$def"
}

svc_badge() {
    local unit="$1"
    if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet "$unit" 2>/dev/null; then
        echo -e "${green}ВКЛ${plain}"
    else
        echo -e "${yellow}ВЫКЛ${plain}"
    fi
}

script_path() {
    local name="$1"
    if [ -f "${PROJECT_DIR}/${name}" ]; then
        echo "${PROJECT_DIR}/${name}"
    elif [ -f "/usr/local/x-ui/${name}" ]; then
        echo "/usr/local/x-ui/${name}"
    else
        return 1
    fi
}

run_fork_cmd() {
    bash "${PROJECT_DIR}/x-ui-fork.sh" "$@"
}

choose_preset_code() {
    echo ""
    echo -e "${cyan}Выберите схему входов и портов:${plain}" >&2
    echo "  1) Всё на порту 443 через SNI-router (studio + media) — рекомендуется для нового VPS" >&2
    echo "  2) Прямой 443 + запасной 8448 (один домен studio, без SNI-router)" >&2
    echo "  3) Обходной без 443 (20443/tcp, 24443/udp, 8448/tcp — если 443 уже под блоком)" >&2
    read -r -p "Ваш выбор [1]: " p_choice
    case "${p_choice:-1}" in
        1) echo "all443" ;;
        2) echo "direct443_8448" ;;
        3) echo "no443" ;;
        *) echo "all443" ;;
    esac
}

apply_post_changes() {
    local preset="$1"
    local init_sh
    if init_sh=$(script_path "init-config.sh"); then
        echo -e "${yellow}Применение конфигурации и сертификатов...${plain}"
        bash "$init_sh" || true
    fi
    if command -v systemctl >/dev/null 2>&1; then
        systemctl restart x-ui || true
    fi
    if [ "$preset" = "all443" ] || [ "$preset" = "ru_bridge_443" ] || [ "$(env_val XUI_SNI_ROUTER_ENABLE false)" = "true" ]; then
        echo -e "${yellow}Проверка и запуск SNI-router на 443/tcp...${plain}"
        run_fork_cmd sni-router plan || true
        run_fork_cmd sni-router apply || true
    fi
}

prompt_domains_config() {
    local default_dom="$1"
    DOM_BASE="$default_dom"
    DOM_PANEL=""
    DOM_SUB=""
    DOM_SNIS=""
    DOM_SNI_COUNT=2

    echo "" >&2
    echo -e "${cyan}Как задать домены:${plain}" >&2
    echo "  1) Быстро от одного домена (workspace.<домен>, studio.<домен>, media.<домен>)" >&2
    echo "  2) Вручную (свои имена для панели/подписки и 1..N разных доменов для VPN/SelfSteal)" >&2
    read -r -p "Выбор [1]: " d_mode
    if [ "${d_mode:-1}" = "2" ]; then
        DOM_BASE=""
        read -r -p "Домен панели (например panel.site.ru): " DOM_PANEL
        read -r -p "Домен подписки [Enter — как у панели]: " DOM_SUB
        read -r -p "Домены для VPN/SelfSteal/SNI-router через запятую (1..N, например a.one.ru,b.two.org): " DOM_SNIS
        DOM_SNIS=$(printf '%s' "$DOM_SNIS" | tr ' ' ',' | sed 's/,\+/,/g; s/^,//; s/,$//')
        if [ -z "$DOM_PANEL" ] || [ -z "$DOM_SNIS" ]; then
            echo -e "${red}Домен панели и минимум один домен VPN обязательны${plain}" >&2
            return 1
        fi
        DOM_SNI_COUNT=$(printf '%s' "$DOM_SNIS" | tr ',' '\n' | grep -c .)
    else
        read -r -p "Базовый или рабочий домен (например p1.netstability.ru) [${default_dom:-не задан}]: " DOM_BASE
        DOM_BASE="${DOM_BASE:-$default_dom}"
        if [ -z "$DOM_BASE" ]; then
            echo -e "${red}Домен не может быть пустым${plain}" >&2
            return 1
        fi
    fi
}

menu_setup_wizard() {
    clear 2>/dev/null || true
    echo -e "${green}=== 1. Мастер быстрой установки / настройки ===${plain}"
    echo "  1) Нода локации (зарубежный VPS: p1, f2, ...)"
    echo "  2) RU-мост / RU-панель (r1, r2, ...)"
    echo "  0) Назад"
    read -r -p "Выберите роль сервера: " role_choice
    case "$role_choice" in
        1|2) ;;
        0|"") return 0 ;;
        *) echo -e "${red}Неверный выбор${plain}"; pause_screen; return 0 ;;
    esac

    local default_dom="" preset="all443"
    if [ -f "$DB_PATH" ]; then
        default_dom=$(python3 "$HELPER_PY" detect-old-domain --db "$DB_PATH" 2>/dev/null | python3 -c "import json,sys; d=json.load(sys.stdin); print(d.get('base_domain') or d.get('web_domain') or '')" 2>/dev/null || true)
    fi
    [ -n "$default_dom" ] || default_dom=$(env_val XUI_DOMAIN "")

    if ! prompt_domains_config "$default_dom"; then
        pause_screen
        return 0
    fi

    if [ "$role_choice" = "1" ]; then
        preset=$(choose_preset_code)
    else
        echo ""
        echo -e "${cyan}Для RU-моста:${plain}"
        echo "  1) Настроить RU-сервер на 443 через SNI-router (рекомендуется)"
        echo "  2) Настроить RU-сервер на 443 + 8448 (без SNI-router)"
        read -r -p "Выбор [1]: " ru_c
        case "${ru_c:-1}" in
            2) preset="direct443_8448" ;;
            *) preset="ru_bridge_443" ;;
        esac
    fi

    if [ "$DOM_SNI_COUNT" -eq 1 ] && { [ "$preset" = "all443" ] || [ "$preset" = "ru_bridge_443" ]; }; then
        echo ""
        echo -e "${yellow}Внимание: указан только 1 VPN-домен (${DOM_SNIS}). Для SNI-router с двумя REALITY нужны >= 2 разных домена.${plain}"
        echo "Автоматически переключаем схему на direct443_8448 (443 + 8448 на одном домене)."
        preset="direct443_8448"
    fi

    echo ""
    echo -e "${cyan}Шаблон сайта-заглушки SelfSteal:${plain}"
    echo "  1) tech (по умолчанию)  2) shopflow  3) blog  4) corporate  5) converter"
    read -r -p "Выбор шаблона [1]: " tpl_c
    local tpl_name="tech"
    case "${tpl_c:-1}" in
        2) tpl_name="shopflow" ;;
        3) tpl_name="blog" ;;
        4) tpl_name="corporate" ;;
        5) tpl_name="converter" ;;
        *) tpl_name="tech" ;;
    esac

    read -r -p "Путь к готовому .db бэкапу (Enter — настроить с нуля / загрузить позже в веб-панели): " backup_file

    local target_env="${PROJECT_DIR}/.env"
    [ -d "${PROJECT_DIR}" ] || target_env="$ENV_FILE"
    if ! python3 "$HELPER_PY" apply-env \
        --env "$target_env" \
        --example "$ENV_EXAMPLE" \
        --preset "$preset" \
        --domain "$DOM_BASE" \
        --panel-domain "$DOM_PANEL" \
        --sub-domain "$DOM_SUB" \
        --selfsteal-domains "$DOM_SNIS" \
        --template "$tpl_name" \
        --clear-domain-overrides; then
        pause_screen
        return 0
    fi
    if [ "$target_env" != "/etc/x-ui/.env" ]; then
        mkdir -p /etc/x-ui
        ln -sf "$target_env" /etc/x-ui/.env
        ENV_FILE="/etc/x-ui/.env"
    fi

    if [ ! -x /usr/local/x-ui/x-ui ]; then
        echo ""
        read -r -p "3x-ui ещё не установлен. Запустить установку v3.7.0 сейчас? [Y/n]: " do_inst
        if [[ "${do_inst:-Y}" =~ ^[YyДд]$ ]]; then
            local inst_sh
            inst_sh=$(script_path "native-install.sh") || { echo -e "${red}native-install.sh не найден${plain}"; pause_screen; return 0; }
            bash "$inst_sh" 3.7.0
        fi
    fi

    if [ -n "$backup_file" ]; then
        if [ ! -f "$backup_file" ]; then
            echo -e "${red}Файл бэкапа не найден: ${backup_file}${plain}"
            pause_screen
            return 0
        fi
        systemctl stop x-ui 2>/dev/null || true
        cp -f "$backup_file" "$DB_PATH"
        chmod 644 "$DB_PATH"
    fi

    if [ -f "$DB_PATH" ]; then
        echo ""
        read -r -p "Перегенерировать ключи REALITY (нужно при клонировании на новый сервер)? [y/N]: " regen_ans
        local regen_flag=""
        [[ "${regen_ans:-N}" =~ ^[YyДд]$ ]] && regen_flag="--regen-keys"
        python3 "$HELPER_PY" apply-preset \
            --db "$DB_PATH" \
            --preset "$preset" \
            --domain "$DOM_BASE" \
            --panel-domain "$DOM_PANEL" \
            --sub-domain "$DOM_SUB" \
            --sni-domains "$DOM_SNIS" \
            $regen_flag
    fi

    apply_post_changes "$preset"

    if [ "$role_choice" = "2" ]; then
        echo ""
        read -r -p "Настроить выход (outbound) RU-моста на зарубежную ноду прямо сейчас? [y/N]: " add_exit
        if [[ "${add_exit:-N}" =~ ^[YyДд]$ ]]; then
            menu_bridge_exit_wizard
        fi
    fi

    echo ""
    python3 "$HELPER_PY" ufw-hint --db "$DB_PATH" --env "$ENV_FILE"
    pause_screen
}

menu_presets() {
    clear 2>/dev/null || true
    echo -e "${green}=== 2. Сниппеты и схемы входов ===${plain}"
    python3 "$HELPER_PY" summary --db "$DB_PATH" --env "$ENV_FILE"
    echo ""
    echo "  1) Применить схему: Всё на 443 через SNI-router (all443, 2..N доменов)"
    echo "  2) Применить схему: Прямой 443 + запасной 8448 (direct443_8448)"
    echo "  3) Применить схему: Обходной без 443 (20443/24443/8448)"
    echo "  4) Добавить ещё один REALITY-профиль на 443 со своим доменом (SNI-router)"
    echo "  5) Перегенерировать ключи X25519 + shortId для REALITY-входящего"
    echo "  6) Синхронизировать Hosts с входящими (x-ui-fork hosts sync)"
    echo "  0) Назад"
    read -r -p "Выберите действие: " ch
    case "$ch" in
        1|2|3)
            local p="all443"
            [ "$ch" = "2" ] && p="direct443_8448"
            [ "$ch" = "3" ] && p="no443"
            local def_d=""
            def_d=$(python3 "$HELPER_PY" detect-old-domain --db "$DB_PATH" 2>/dev/null | python3 -c "import json,sys; d=json.load(sys.stdin); print(d.get('base_domain') or d.get('web_domain') or '')" 2>/dev/null || true)
            [ -n "$def_d" ] || def_d=$(env_val XUI_DOMAIN "")
            if ! prompt_domains_config "$def_d"; then
                pause_screen
                return 0
            fi
            if [ "$DOM_SNI_COUNT" -eq 1 ] && [ "$p" = "all443" ]; then
                echo -e "${yellow}Для all443 нужны >= 2 разных домена; переключаю схему на direct443_8448.${plain}"
                p="direct443_8448"
            fi
            run_fork_cmd backup || true
            python3 "$HELPER_PY" apply-env --env "$ENV_FILE" --example "$ENV_EXAMPLE" --preset "$p" --domain "$DOM_BASE" --panel-domain "$DOM_PANEL" --sub-domain "$DOM_SUB" --selfsteal-domains "$DOM_SNIS" --clear-domain-overrides
            python3 "$HELPER_PY" apply-preset --db "$DB_PATH" --preset "$p" --domain "$DOM_BASE" --panel-domain "$DOM_PANEL" --sub-domain "$DOM_SUB" --sni-domains "$DOM_SNIS"
            apply_post_changes "$p"
            pause_screen
            ;;
        4)
            read -r -p "Новый домен/SNI для 443/tcp (например edge.site.ru): " new_sni
            [ -z "$new_sni" ] && return 0
            echo "Транспорт: 1) TCP+Vision+REALITY  2) XHTTP+REALITY"
            read -r -p "Выбор [1]: " tr_c
            local net="tcp" xpath="/api/v2/session"
            if [ "${tr_c:-1}" = "2" ]; then
                net="xhttp"
                read -r -p "XHTTP path [/api/v2/session]: " xp
                xpath="${xp:-/api/v2/session}"
            fi
            run_fork_cmd backup || true
            python3 "$HELPER_PY" add-sni-profile --db "$DB_PATH" --domain "$new_sni" --network "$net" --path "$xpath"
            run_fork_cmd selfsteal certificate || true
            apply_post_changes "all443"
            pause_screen
            ;;
        5)
            read -r -p "ID входящего (Enter — все REALITY-входящие): " iid
            local flag=""
            [ -n "$iid" ] && flag="--inbound-id $iid"
            run_fork_cmd backup || true
            python3 "$HELPER_PY" regen-keys --db "$DB_PATH" $flag
            systemctl restart x-ui || true
            pause_screen
            ;;
        6)
            run_fork_cmd hosts sync
            pause_screen
            ;;
        0|"") return 0 ;;
    esac
}

menu_domains() {
    clear 2>/dev/null || true
    echo -e "${green}=== 3. Домены и сертификаты ===${plain}"
    local cur_json cur_web cur_base
    cur_json=$(python3 "$HELPER_PY" detect-old-domain --db "$DB_PATH" 2>/dev/null || echo '{"web_domain":"","base_domain":""}')
    cur_web=$(echo "$cur_json" | python3 -c "import json,sys; print(json.load(sys.stdin).get('web_domain',''))")
    cur_base=$(echo "$cur_json" | python3 -c "import json,sys; print(json.load(sys.stdin).get('base_domain',''))")
    echo -e "Текущий домен панели: ${cyan}${cur_web:-не задан}${plain} (база: ${cur_base:-не задана})"
    echo ""
    echo "  1) Сменить общий домен по шаблону (старый_домен -> новый_домен)"
    echo "  2) Назначить домены гибко (панель, подписка, произвольные 1..N VPN-доменов)"
    echo "  3) Выпустить/расширить SAN-сертификат SelfSteal (selfsteal certificate)"
    echo "  4) Проверить DNS домена (check-dns.sh)"
    echo "  5) Показать URL панели (x-ui-fork url)"
    echo "  0) Назад"
    read -r -p "Выберите действие: " ch
    case "$ch" in
        1)
            read -r -p "Старый базовый домен [${cur_base:-$cur_web}]: " old_d
            old_d="${old_d:-${cur_base:-$cur_web}}"
            read -r -p "Новый базовый домен (например p2.netstability.ru): " new_d
            if [ -z "$old_d" ] || [ -z "$new_d" ]; then
                echo -e "${red}Нужно указать оба домена${plain}"
                pause_screen
                return 0
            fi
            run_fork_cmd backup || true
            run_fork_cmd migrate-domain "$old_d" "$new_d"
            run_fork_cmd selfsteal certificate || true
            apply_post_changes "$([ "$(env_val XUI_SNI_ROUTER_ENABLE false)" = "true" ] && echo all443 || echo direct443_8448)"
            pause_screen
            ;;
        2)
            read -r -p "Домен панели [${cur_web}]: " p_dom
            p_dom="${p_dom:-$cur_web}"
            read -r -p "Домен подписки [Enter — как у панели]: " s_dom
            read -r -p "VPN/SNI домены через запятую (1..N, Enter — без изменений): " vpn_doms
            run_fork_cmd backup || true
            python3 "$HELPER_PY" set-domains --db "$DB_PATH" --panel-domain "$p_dom" --sub-domain "$s_dom" --sni-domains "$vpn_doms"
            local cur_preset="direct443_8448"
            [ "$(env_val XUI_SNI_ROUTER_ENABLE false)" = "true" ] && cur_preset="all443"
            python3 "$HELPER_PY" apply-env --env "$ENV_FILE" --example "$ENV_EXAMPLE" --preset "$cur_preset" --panel-domain "$p_dom" --sub-domain "$s_dom" --clear-domain-overrides
            run_fork_cmd selfsteal certificate || true
            apply_post_changes "$cur_preset"
            pause_screen
            ;;
        3)
            run_fork_cmd selfsteal certificate
            pause_screen
            ;;
        4)
            local dns_sh
            if dns_sh=$(script_path "check-dns.sh"); then
                read -r -p "Домен для проверки DNS [${cur_web}]: " dns_d
                bash "$dns_sh" "${dns_d:-$cur_web}" || true
            else
                echo -e "${yellow}check-dns.sh не найден${plain}"
            fi
            pause_screen
            ;;
        5)
            run_fork_cmd url
            pause_screen
            ;;
        0|"") return 0 ;;
    esac
}

menu_selfsteal() {
    clear 2>/dev/null || true
    echo -e "${green}=== 4. SelfSteal и сайт-заглушка ===${plain}"
    echo "  1) Статус SelfSteal"
    echo "  2) Список доступных шаблонов"
    echo "  3) Сменить шаблон сайта-заглушки"
    echo "  4) План изменений (plan)"
    echo "  5) Применить / перегенерировать Nginx SelfSteal (apply)"
    echo "  6) Вкл/Выкл прокси панели и подписок через 443 (Remnawave-стиль)"
    echo "  0) Назад"
    read -r -p "Выберите действие: " ch
    case "$ch" in
        1) run_fork_cmd selfsteal status; pause_screen ;;
        2) run_fork_cmd selfsteal templates; pause_screen ;;
        3)
            run_fork_cmd selfsteal templates
            echo ""
            read -r -p "Введите имя шаблона (tech/shopflow/blog/corporate/converter): " tname
            [ -n "$tname" ] && run_fork_cmd selfsteal template "$tname"
            pause_screen
            ;;
        4) run_fork_cmd selfsteal plan; pause_screen ;;
        5) run_fork_cmd selfsteal apply; pause_screen ;;
        6)
            local cur_pp next_pp
            cur_pp=$(env_val XUI_SELFSTEAL_PANEL_PROXY false)
            next_pp="true"
            [ "$cur_pp" = "true" ] && next_pp="false"
            if [ -f "$ENV_FILE" ]; then
                if grep -qE '^XUI_SELFSTEAL_PANEL_PROXY=' "$ENV_FILE"; then
                    sed -i "s|^XUI_SELFSTEAL_PANEL_PROXY=.*|XUI_SELFSTEAL_PANEL_PROXY=${next_pp}|" "$ENV_FILE"
                else
                    printf '\nXUI_SELFSTEAL_PANEL_PROXY=%s\n' "$next_pp" >> "$ENV_FILE"
                fi
                echo -e "${green}XUI_SELFSTEAL_PANEL_PROXY=${next_pp}${plain}"
                run_fork_cmd selfsteal apply || true
            else
                echo -e "${red}.env не найден: ${ENV_FILE}${plain}"
            fi
            pause_screen
            ;;
        0|"") return 0 ;;
    esac
}

menu_sni_router() {
    clear 2>/dev/null || true
    echo -e "${green}=== 5. SNI-router (443/tcp) и Автоконтроллер ===${plain}"
    echo "  1) Показать план SNI-router (plan)"
    echo "  2) Проверить бэкенды и включить SNI-router на 443/tcp (apply)"
    echo "  3) Статус SNI-router"
    echo "  4) Остановить SNI-router (stop)"
    echo "  5) Статус / план Автоконтроллера (panel-controller)"
    echo "  6) Запустить разовый цикл контроллера (controller once)"
    echo "  0) Назад"
    read -r -p "Выберите действие: " ch
    case "$ch" in
        1) run_fork_cmd sni-router plan; pause_screen ;;
        2) run_fork_cmd sni-router apply; pause_screen ;;
        3) run_fork_cmd sni-router status; pause_screen ;;
        4) run_fork_cmd sni-router stop; pause_screen ;;
        5) run_fork_cmd controller status; run_fork_cmd controller plan; pause_screen ;;
        6) run_fork_cmd controller once; pause_screen ;;
        0|"") return 0 ;;
    esac
}

menu_backups() {
    clear 2>/dev/null || true
    echo -e "${green}=== 6. Бэкап и восстановление БД ===${plain}"
    echo "Доступные локальные бэкапы:"
    ls -lh /etc/x-ui/x-ui_backup_*.db 2>/dev/null || echo "  (в /etc/x-ui/ пока нет бэкапов)"
    echo ""
    echo "  1) Создать бэкап сейчас"
    echo "  2) Восстановить БД из файла .db (с автоприменением конфигурации)"
    echo "  0) Назад"
    read -r -p "Выберите действие: " ch
    case "$ch" in
        1) run_fork_cmd backup; pause_screen ;;
        2)
            read -r -p "Путь к .db файлу (Enter — выбрать последний в /etc/x-ui/): " bpath
            if [ -n "$bpath" ]; then
                run_fork_cmd restore "$bpath"
            else
                run_fork_cmd restore
            fi
            pause_screen
            ;;
        0|"") return 0 ;;
    esac
}

menu_bridge_exit_wizard() {
    clear 2>/dev/null || true
    echo -e "${green}=== 7. Настройка выхода RU-моста -> зарубежная нода ===${plain}"
    read -r -p "Имя тега выхода (например p1-out): " tag
    read -r -p "Домен или IP зарубежной ноды (например media.p1.netstability.ru): " host
    read -r -p "Порт зарубежной ноды [443]: " port
    read -r -p "UUID клиента на зарубежной ноде: " uuid
    read -r -p "PublicKey (pbk) REALITY: " pbk
    if [ -z "$tag" ] || [ -z "$host" ] || [ -z "$uuid" ] || [ -z "$pbk" ]; then
        echo -e "${red}Тег, адрес, UUID и PublicKey обязательны${plain}"
        pause_screen
        return 0
    fi
    read -r -p "ShortId (sid) REALITY [пусто если любой]: " sid
    read -r -p "SNI [${host}]: " sni
    echo "Транспорт: 1) tcp (Vision)  2) xhttp"
    read -r -p "Выбор [1]: " tr_c
    local proto="tcp" xhttp_path="/api/v1/update"
    if [ "${tr_c:-1}" = "2" ]; then
        proto="xhttp"
        read -r -p "XHTTP path [/api/v1/update]: " xp
        xhttp_path="${xp:-/api/v1/update}"
    fi
    read -r -p "Теги входящих через запятую (Enter — все активные входящие): " in_tags

    run_fork_cmd backup || true
    python3 "$HELPER_PY" set-bridge-exit \
        --db "$DB_PATH" \
        --tag "$tag" \
        --host "$host" \
        --port "${port:-443}" \
        --uuid "$uuid" \
        --pbk "$pbk" \
        --sid "${sid:-}" \
        --sni "${sni:-$host}" \
        --proto "$proto" \
        --path "$xhttp_path" \
        --inbound-tags "$in_tags"
    systemctl restart x-ui || true
    echo -e "${green}✓ Выход моста применён и x-ui перезапущен${plain}"
    pause_screen
}

menu_services_fw() {
    clear 2>/dev/null || true
    echo -e "${green}=== 8. Службы, порты, логи и UFW-файрвол ===${plain}"
    echo "  1) Статус служб (x-ui / decoy / sni-router)"
    echo "  2) Открытые порты (ss -tlnpu)"
    echo "  3) Последние 50 строк логов x-ui"
    echo "  4) Подсказка правил UFW по текущей БД и .env"
    echo "  5) Перезапустить x-ui"
    echo "  0) Назад"
    read -r -p "Выберите действие: " ch
    case "$ch" in
        1)
            for u in x-ui x-ui-decoy x-ui-sni-router x-ui-panel-controller; do
                echo -e "  ${u}: $(svc_badge "$u")"
            done
            pause_screen
            ;;
        2)
            ss -tlnpu 2>/dev/null | grep -E 'xray|nginx|haproxy|x-ui|:80 |:443 ' || ss -tlnpu
            pause_screen
            ;;
        3)
            journalctl -u x-ui -n 50 --no-pager || true
            pause_screen
            ;;
        4)
            python3 "$HELPER_PY" ufw-hint --db "$DB_PATH" --env "$ENV_FILE"
            pause_screen
            ;;
        5)
            run_fork_cmd restart
            pause_screen
            ;;
        0|"") return 0 ;;
    esac
}

menu_updates_policy() {
    clear 2>/dev/null || true
    echo -e "${green}=== 9. Обновление форка и Policy ===${plain}"
    echo "  1) Policy-отчёт (разрешения .env)"
    echo "  2) Обновить скрипты форка (git pull + apply)"
    echo "  3) Обновить официальный 3x-ui + применить форк (update)"
    echo "  0) Назад"
    read -r -p "Выберите действие: " ch
    case "$ch" in
        1) run_fork_cmd policy; pause_screen ;;
        2)
            if [ -d "${PROJECT_DIR}/.git" ]; then
                git -C "$PROJECT_DIR" pull --ff-only
            fi
            run_fork_cmd apply
            pause_screen
            ;;
        3)
            read -r -p "Версия 3x-ui (например 3.7.0 или Enter для текущей/latest): " ver
            run_fork_cmd update "$ver"
            pause_screen
            ;;
        0|"") return 0 ;;
    esac
}

main_loop() {
    while true; do
        clear 2>/dev/null || true
        local cur_dom sni_en decoy_en tpl_en
        cur_dom=$(env_val XUI_DOMAIN "")
        if [ -z "$cur_dom" ] && [ -f "$DB_PATH" ]; then
            cur_dom=$(python3 "$HELPER_PY" detect-old-domain --db "$DB_PATH" 2>/dev/null | python3 -c "import json,sys; print(json.load(sys.stdin).get('web_domain',''))" 2>/dev/null || true)
        fi
        sni_en=$(env_val XUI_SNI_ROUTER_ENABLE false)
        decoy_en=$(env_val XUI_SELFSTEAL_ENABLE false)
        tpl_en=$(env_val XUI_SELFSTEAL_TEMPLATE tech)
        pp_en=$(env_val XUI_SELFSTEAL_PANEL_PROXY false)

        echo -e "${green}====================================================================${plain}"
        echo -e "${bold}                 3x-ui Fork — Панель управления CLI                 ${plain}"
        echo -e "${green}====================================================================${plain}"
        echo -e "  Домен: ${cyan}${cur_dom:-не задан}${plain}   | x-ui: $(svc_badge x-ui) | SelfSteal: $(svc_badge x-ui-decoy) | SNI-router: $(svc_badge x-ui-sni-router)"
        echo -e "  .env:  SelfSteal=${decoy_en} (${tpl_en}) | SNI-router=${sni_en} | Panel-443=${pp_en}"
        echo -e "${green}--------------------------------------------------------------------${plain}"
        echo "   1. Мастер быстрой установки / настройки (Нода локации или RU-мост)"
        echo "   2. Сниппеты и схемы входов (443 sni-router / 443+8448 / без 443 / ключи)"
        echo "   3. Домены и сертификаты (смена домена, SAN, DNS, URL панели)"
        echo "   4. SelfSteal и сайт-заглушка (шаблоны, статус, применить)"
        echo "   5. SNI-router (443/tcp) и Автоконтроллер"
        echo "   6. Бэкап и восстановление БД (.db)"
        echo "   7. Выход RU-моста -> зарубежная нода (outbound в Xray)"
        echo "   8. Службы, порты, логи и UFW-файрвол"
        echo "   9. Обновление форка и Policy-отчёт"
        echo "  10. Оригинальное меню 3x-ui (/usr/bin/x-ui)"
        echo "   0. Выход"
        echo -e "${green}====================================================================${plain}"
        read -r -p "Выберите пункт [0-10]: " choice
        case "$choice" in
            1) menu_setup_wizard ;;
            2) menu_presets ;;
            3) menu_domains ;;
            4) menu_selfsteal ;;
            5) menu_sni_router ;;
            6) menu_backups ;;
            7) menu_bridge_exit_wizard ;;
            8) menu_services_fw ;;
            9) menu_updates_policy ;;
            10)
                if [ -x /usr/bin/x-ui ]; then
                    /usr/bin/x-ui
                else
                    echo -e "${red}/usr/bin/x-ui не найден${plain}"
                    pause_screen
                fi
                ;;
            0) exit 0 ;;
            *) echo -e "${red}Неверный пункт: ${choice}${plain}"; sleep 1 ;;
        esac
    done
}

case "${1:-menu}" in
    wizard|setup) menu_setup_wizard ;;
    *) main_loop ;;
esac
