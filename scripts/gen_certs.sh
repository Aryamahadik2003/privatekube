#!/usr/bin/env bash
# Generate a throw-away CA + serving certificate for the webhook and render the
# ValidatingWebhookConfiguration with the CA bundle. Needs only `openssl`.
#   usage: scripts/gen_certs.sh [outdir]      (default: deploy/certs)
set -euo pipefail

OUT="${1:-deploy/certs}"
NS="${PFW_NAMESPACE:-privacy-firewall}"
SVC="${PFW_SERVICE:-pfw-webhook}"
DAYS="${PFW_CERT_DAYS:-365}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OPENSSL_BIN="${PFW_OPENSSL_BIN:-openssl}"
# Python 3.14 verifies certificate extensions strictly. Prefer OpenSSL 3 on macOS
# when it is installed; Apple's LibreSSL cannot emit the server AKI with x509 -req.
if [[ "$OPENSSL_BIN" == openssl ]]; then
  for candidate in /opt/homebrew/opt/openssl@3/bin/openssl /usr/local/opt/openssl@3/bin/openssl; do
    if [[ -x "$candidate" ]]; then OPENSSL_BIN="$candidate"; break; fi
  done
fi

mkdir -p "$OUT"
cd "$OUT"

cat > ca.cnf <<CNF
[req]
distinguished_name = dn
x509_extensions = v3_ca
prompt = no
[dn]
CN = pfw-webhook-ca
[v3_ca]
basicConstraints = critical, CA:TRUE
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always
CNF

cat > server.cnf <<CNF
[req]
distinguished_name = dn
prompt = no
[dn]
CN = ${SVC}.${NS}.svc
[v3_server]
basicConstraints = CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectKeyIdentifier = hash
subjectAltName = DNS:${SVC}, DNS:${SVC}.${NS}, DNS:${SVC}.${NS}.svc, DNS:${SVC}.${NS}.svc.cluster.local, DNS:localhost, IP:127.0.0.1
CNF

if "$OPENSSL_BIN" version | grep -q '^OpenSSL '; then
  printf 'authorityKeyIdentifier = keyid,issuer\n' >> server.cnf
fi

"$OPENSSL_BIN" genrsa -out ca.key 2048 2>/dev/null
"$OPENSSL_BIN" req -x509 -new -nodes -key ca.key -sha256 -days "$DAYS" -config ca.cnf -out ca.crt
"$OPENSSL_BIN" genrsa -out tls.key 2048 2>/dev/null
"$OPENSSL_BIN" req -new -key tls.key -config server.cnf -out tls.csr
"$OPENSSL_BIN" x509 -req -in tls.csr -CA ca.crt -CAkey ca.key -CAcreateserial -out tls.crt \
  -days "$DAYS" -sha256 -extfile server.cnf -extensions v3_server 2>/dev/null
chmod 600 ca.key tls.key

CA_BUNDLE="$(base64 < ca.crt | tr -d '\n')"
sed "s|__CA_BUNDLE__|${CA_BUNDLE}|" "$ROOT/deploy/30-validating-webhook.yaml.tmpl" \
  > 30-validating-webhook.yaml
sed "s|__CA_BUNDLE__|${CA_BUNDLE}|" "$ROOT/deploy/31-bench-allow-webhook.yaml.tmpl" \
  > 31-bench-allow-webhook.yaml

echo "wrote $OUT/{ca.crt,tls.crt,tls.key,30-validating-webhook.yaml,31-bench-allow-webhook.yaml}"
