# Asterisk 20 from Ubuntu 24.04: includes AudioSocket (app_audiosocket) and CURL() (func_curl).
FROM ubuntu:24.04
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      asterisk asterisk-modules asterisk-core-sounds-en-gsm gettext-base \
 && rm -rf /var/lib/apt/lists/*
COPY config/modules.conf config/logger.conf config/rtp.conf /etc/asterisk/
COPY config/pjsip.conf.template config/extensions.conf.template /etc/asterisk/templates/
COPY entrypoint.sh /entrypoint.sh
EXPOSE 5060/udp 10000-10020/udp
HEALTHCHECK --interval=15s --timeout=5s CMD asterisk -rx "core show uptime" >/dev/null || exit 1
ENTRYPOINT ["/entrypoint.sh"]
