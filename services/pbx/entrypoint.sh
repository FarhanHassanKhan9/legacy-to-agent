#!/bin/sh
set -eu
: "${EXTERNAL_IP:=127.0.0.1}"
: "${BRIDGE_HOST:=bridge}"
: "${SIP_PASSWORD:?set SIP_PASSWORD}"
export EXTERNAL_IP BRIDGE_HOST SIP_PASSWORD
for f in pjsip extensions; do
  envsubst '${EXTERNAL_IP} ${BRIDGE_HOST} ${SIP_PASSWORD}' < /etc/asterisk/templates/$f.conf.template > /etc/asterisk/$f.conf
done
exec asterisk -f -vvv -U asterisk -G asterisk
