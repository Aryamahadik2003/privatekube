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
CNF

cat > server.cnf <<CNF
[req]
distinguished_name = dn
req_extensions = v3_server
prompt = no
[dn]
CN = ${SVC}.${NS}.svc
[v3_server]
basicConstraints = CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = DNS:${SVC}, DNS:${SVC}.${NS}, DNS:${SVC}.${NS}.svc, DNS:${SVC}.${NS}.svc.cluster.local, DNS:localhost, IP:127.0.0.1
CNF

openssl genrsa -out ca.key 2048 2>/dev/null
openssl req -x509 -new -nodes -key ca.key -sha256 -days "$DAYS" -config ca.cnf -out ca.crt
openssl genrsa -out tls.key 2048 2>/dev/null
openssl req -new -key tls.key -config server.cnf -out tls.csr
openssl x509 -req -in tls.csr -CA ca.crt -CAkey ca.key -CAcreateserial -out tls.crt \
  -days "$DAYS" -sha256 -extfile server.cnf -extensions v3_server 2>/dev/null
chmod 600 ca.key tls.key

CA_BUNDLE="$(base64 < ca.crt | tr -d '\n')"
sed "s|__CA_BUNDLE__|${CA_BUNDLE}|" "$ROOT/deploy/30-validating-webhook.yaml.tmpl" \
  > 30-validating-webhook.yaml
sed "s|__CA_BUNDLE__|${CA_BUNDLE}|" "$ROOT/deploy/31-bench-allow-webhook.yaml.tmpl" \
  > 31-bench-allow-webhook.yaml

echo "wrote $OUT/{ca.crt,tls.crt,tls.key,30-validating-webhook.yaml,31-bench-allow-webhook.yaml}"
