#!/usr/bin/env bash
# Install sleepcycle on a nova compute node for Autocare (run as root).
#
#   install.sh --source <sleepcycle checkout> [--monitoring] [--no-export]
#   install.sh --source <sleepcycle checkout> --monitoring-only
#
# - builds the unmodified sleepcycle from --source (make; SVM=1 on AMD) and
#   installs it as /usr/local/bin/sleepcycle;
# - sleepcycle-scale.service: "sleepcycle scale" in tmux for nova-compute
#   Autocare (GET /actions), its live view ("openstack nova sleepcycle tui
#   attach"), Prometheus metrics and its logs in /var/log/sleepcycle;
# - sleepcycle-export.service: sleepcycle's own unit (deploy/systemd of the
#   checkout), per-vCPU counters for Prometheus on 127.0.0.1:9101;
# - --monitoring: a Prometheus (:9090) and a Grafana (:3030) for OpenStack
#   in Docker, separate from any other (e.g. Ceph's), scraping sleepcycle
#   and nova Autocare, with sleepcycle's dashboards and nova Autocare's;
# - --monitoring-only: only that (e.g. new dashboards), without rebuilding
#   or restarting sleepcycle (a restart starts its windows over).
# Idempotent: run it again after updating the checkout.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
SOURCE=""
MONITORING=0
ONLY_MONITORING=0
EXPORT=1
PROM_IMAGE=${PROM_IMAGE:-prom/prometheus:v2.53.3}
GRAFANA_IMAGE=${GRAFANA_IMAGE:-grafana/grafana-oss:11.3.1}
GRAFANA_PORT=${GRAFANA_PORT:-3030}
PROM_LISTEN=${PROM_LISTEN:-0.0.0.0:9090}

while [ $# -gt 0 ]; do
    case "$1" in
        --source) SOURCE=$2; shift 2 ;;
        --monitoring) MONITORING=1; shift ;;
        --monitoring-only) MONITORING=1; ONLY_MONITORING=1; shift ;;
        --no-export) EXPORT=0; shift ;;
        -h|--help) sed -n '2,21p' "$0"; exit 0 ;;
        *) echo "unknown option $1" >&2; exit 2 ;;
    esac
done
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
[ -n "$SOURCE" ] && [ -f "$SOURCE/Makefile" ] && [ -d "$SOURCE/src/bpf" ] \
    || { echo "--source must be a sleepcycle checkout" >&2; exit 2; }

say() { echo "==> $*"; }

if [ "$ONLY_MONITORING" = 0 ]; then
say "build dependencies"
missing=""
for pkg in clang libbpf-dev libelf-dev make gcc pkg-config tmux; do
    dpkg -s "$pkg" >/dev/null 2>&1 || missing="$missing $pkg"
done
if [ -n "$missing" ]; then
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq $missing
fi
BPFTOOL=$(ls /usr/lib/linux-tools/"$(uname -r)"/bpftool 2>/dev/null \
          || command -v bpftool)

say "build sleepcycle from $SOURCE"
SVM=""
grep -qw svm /proc/cpuinfo && SVM="SVM=1"
make -C "$SOURCE" clean >/dev/null
make -C "$SOURCE" BPFTOOL="$BPFTOOL" $SVM
install -m 0755 "$SOURCE/sleepcycle" /usr/local/bin/sleepcycle
/usr/local/bin/sleepcycle discover | head -20 || true

say "sleepcycle-scale.service (nova Autocare)"
install -d -m 0755 /usr/local/libexec/sleepcycle /var/log/sleepcycle
install -m 0755 "$HERE/nova-scale" /usr/local/libexec/sleepcycle/nova-scale
install -m 0644 "$HERE/systemd/sleepcycle-scale.service" /etc/systemd/system/
[ -f /etc/default/sleepcycle-nova ] \
    || install -m 0644 "$HERE/sleepcycle-nova.default" /etc/default/sleepcycle-nova
install -m 0644 "$HERE/sleepcycle.logrotate" /etc/logrotate.d/sleepcycle

if [ "$EXPORT" = 1 ]; then
    say "sleepcycle-export.service (sleepcycle's own unit)"
    install -m 0644 "$SOURCE/deploy/systemd/sleepcycle-export.service" \
        /etc/systemd/system/
    [ -f /etc/default/sleepcycle ] \
        || install -m 0644 "$SOURCE/deploy/systemd/sleepcycle.default" \
            /etc/default/sleepcycle
fi

systemctl daemon-reload
systemctl enable sleepcycle-scale.service >/dev/null
systemctl restart sleepcycle-scale.service
if [ "$EXPORT" = 1 ]; then
    systemctl enable sleepcycle-export.service >/dev/null
    systemctl restart sleepcycle-export.service
fi
fi  # ONLY_MONITORING

if [ "$MONITORING" = 1 ]; then
    say "Prometheus ($PROM_LISTEN) and Grafana (:$GRAFANA_PORT) for OpenStack"
    ETC=/etc/openstack-monitoring
    DASH=/var/lib/openstack-monitoring/dashboards
    install -d -m 0755 "$ETC" "$ETC/grafana" "$DASH"
    node=$(hostname -s)
    sed "s/@NODE@/$node/g" "$HERE/monitoring/prometheus.yml.in" \
        > "$ETC/prometheus.yml"
    rm -rf "$ETC/grafana/provisioning"
    cp -r "$HERE/monitoring/grafana/provisioning" "$ETC/grafana/"
    install -m 0644 "$HERE/monitoring/grafana/dashboards/"*.json "$DASH/"
    install -m 0644 "$SOURCE/deploy/grafana/"*.json "$DASH/"
    if [ ! -s "$ETC/grafana-admin-password" ]; then
        (umask 077; head -c 18 /dev/urandom | base64 | tr -d '/+=' \
            > "$ETC/grafana-admin-password")
    fi

    docker rm -f openstack-prometheus openstack-grafana >/dev/null 2>&1 || true
    docker run -d --name openstack-prometheus --network host \
        --restart unless-stopped \
        -v "$ETC/prometheus.yml:/etc/prometheus/prometheus.yml:ro" \
        -v openstack-prometheus-data:/prometheus \
        "$PROM_IMAGE" \
        --config.file=/etc/prometheus/prometheus.yml \
        --storage.tsdb.retention.time=30d \
        --web.listen-address="$PROM_LISTEN" >/dev/null
    docker run -d --name openstack-grafana --network host \
        --restart unless-stopped \
        -e GF_SERVER_HTTP_PORT="$GRAFANA_PORT" \
        -e GF_SECURITY_ADMIN_PASSWORD="$(cat "$ETC/grafana-admin-password")" \
        -e GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH=/var/lib/grafana/dashboards/nova-autocare.json \
        -v "$ETC/grafana/provisioning:/etc/grafana/provisioning:ro" \
        -v "$DASH:/var/lib/grafana/dashboards:ro" \
        -v openstack-grafana-data:/var/lib/grafana \
        "$GRAFANA_IMAGE" >/dev/null
    echo "Grafana: http://$(hostname -I | awk '{print $1}'):$GRAFANA_PORT" \
         "(admin / password in $ETC/grafana-admin-password)"
fi

say "status"
sleep 3
systemctl --no-pager --lines=0 status sleepcycle-scale.service || true
echo
echo "Enable Autocare in nova-compute (nova.conf of the compute node):"
echo "  [autocare]"
echo "  enabled = True"
echo "  sleepcycle_url = http://$(. /etc/default/sleepcycle-nova; echo "$SLEEPCYCLE_LISTEN")"
echo "  auth_type = password, auth_url, username, password, ... (e.g. the nova service user)"
