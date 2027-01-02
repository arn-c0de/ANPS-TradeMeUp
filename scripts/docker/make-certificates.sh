#!/usr/bin/env bash
# Creates the certificates for HTTPS in certs/ (or TRADEMEUP_CERT_DIR):
#   ca/ca.crt       certificate authority of this installation: import it once in
#                   every browser or device that opens the dashboard
#   ca/ca.key       its private key; stays on this computer, no container sees it
#   server/tls.*    certificate of the proxy, for the names and private addresses
#                   of this computer
# Run again, it renews the server certificate only when an address or name is new
# or it expires within 30 days. The authority stays, so nothing is imported twice.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DIR="${TRADEMEUP_CERT_DIR:-$ROOT_DIR/certs}"
MONTH=$((30 * 24 * 3600))

command -v openssl >/dev/null 2>&1 || { echo "openssl is required to create the HTTPS certificates" >&2; exit 1; }

umask 077
mkdir -p -- "$DIR/ca" "$DIR/server"
work="$(mktemp -d "$DIR/.new.XXXXXXXX")"
trap 'rm -rf -- "$work"' EXIT

new_key() { openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$1" 2>/dev/null; }

host="$(hostname | tr '[:upper:]' '[:lower:]')"
host="${host%%.*}"
[[ "$host" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?$ ]] || host=localhost

# Devices trust this authority for whatever it signs. The constraints limit it to
# local names and private addresses, so a stolen key cannot imitate a website.
if [ ! -s "$DIR/ca/ca.crt" ] || [ ! -s "$DIR/ca/ca.key" ]; then
    cat >"$work/ca.cnf" <<CNF
[req]
distinguished_name = dn
x509_extensions = ext
prompt = no
[dn]
O = TradeMeUp
CN = TradeMeUp local CA ($host)
[ext]
basicConstraints = critical, CA:TRUE, pathlen:0
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
nameConstraints = critical, @permitted
[permitted]
permitted;DNS.1 = localhost
permitted;DNS.2 = $host
permitted;DNS.3 = local
permitted;DNS.4 = fritz.box
permitted;DNS.5 = lan
permitted;DNS.6 = home.arpa
permitted;IP.1 = 127.0.0.0/255.0.0.0
permitted;IP.2 = 10.0.0.0/255.0.0.0
permitted;IP.3 = 172.16.0.0/255.240.0.0
permitted;IP.4 = 192.168.0.0/255.255.0.0
permitted;IP.5 = ::1/ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff
CNF
    new_key "$work/ca.key"
    openssl req -x509 -new -sha256 -days 3650 -key "$work/ca.key" -config "$work/ca.cnf" -out "$work/ca.crt"
    mv -f -- "$work/ca.key" "$DIR/ca/ca.key"
    mv -f -- "$work/ca.crt" "$DIR/ca/ca.crt"
fi

# Private addresses of this computer, without the bridges of Docker
addresses() {
    command -v ip >/dev/null 2>&1 || return 0
    ip -4 -o addr show scope global 2>/dev/null \
        | awk '$2 !~ /^(docker|br-|veth|virbr)/ { sub(/\/.*/, "", $4); print $4 }' \
        | grep -E '^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)' | sort -u || true
}

names="DNS:localhost,IP:127.0.0.1,IP:::1"
[ "$host" = localhost ] || names+=",DNS:$host"
for domain in local fritz.box lan home.arpa; do
    [ "$host" = localhost ] || names+=",DNS:$host.$domain"
done
while read -r address; do
    [ -z "$address" ] || names+=",IP:$address"
done < <(addresses)

if [ ! -s "$DIR/server/tls.key" ] \
    || [ "$(cat "$DIR/server/names" 2>/dev/null)" != "$names" ] \
    || ! openssl x509 -checkend "$MONTH" -noout -in "$DIR/server/tls.crt" >/dev/null 2>&1 \
    || ! openssl verify -CAfile "$DIR/ca/ca.crt" "$DIR/server/tls.crt" >/dev/null 2>&1; then
    cat >"$work/server.cnf" <<CNF
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature
extendedKeyUsage = serverAuth
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
subjectAltName = $names
CNF
    new_key "$work/tls.key"
    openssl req -new -sha256 -key "$work/tls.key" -subj "/O=TradeMeUp/CN=localhost" -out "$work/tls.csr"
    # Apple devices reject certificates that are valid for much longer than a year
    openssl x509 -req -sha256 -days 397 -in "$work/tls.csr" -extfile "$work/server.cnf" \
        -CA "$DIR/ca/ca.crt" -CAkey "$DIR/ca/ca.key" -set_serial "0x$(openssl rand -hex 16)" \
        -out "$work/tls.crt" 2>/dev/null
    openssl verify -CAfile "$DIR/ca/ca.crt" "$work/tls.crt" >/dev/null
    mv -f -- "$work/tls.key" "$DIR/server/tls.key"
    mv -f -- "$work/tls.crt" "$DIR/server/tls.crt"
    printf '%s\n' "$names" >"$DIR/server/names"
    echo "new HTTPS certificate: $names"
fi

# Under sudo, and the proxy runs with the uid of the calling user
if [ "$(id -u)" = 0 ] && [ -n "${SUDO_UID:-}" ]; then
    chown -hR -- "$SUDO_UID:${SUDO_GID:-$SUDO_UID}" "$DIR"
fi
