# syntax=docker/dockerfile:1
#
# sdr-toolbox: an interactive debugging and experimentation image for the edge SDR dongles. It
# idles (sleep) so you can `kubectl exec` into it, and holds a dongle through the device plugin
# (sdr.wsh.no/*) instead of privileged/hostPath, so the matching decoder has to release it first.
#
#   rtl-sdr        rtl_test, rtl_sdr, rtl_tcp, rtl_power, rtl_fm, rtl_eeprom
#   rtl-433        433/868/915 MHz ISM decoder (weather stations, sensors, remotes, TPMS)
#   multimon-ng    POCSAG/FLEX pagers, DTMF, AFSK, EAS
#   hackrf, airspy, soapysdr-tools (+ rtlsdr/hackrf/airspy modules) for other dongles
#   readsb, AIS-catcher  the static binaries from this repo's own images, for ad-hoc decoder tests
#   sox, socat, netcat, curl, jq, python3 + numpy, usbutils, iproute2, procps, dig
#
# debian:trixie-slim, uid 65532 (the device plugin's containerd drop-in gives the device to the
# pod's uid/gid). A developer tool: the Grype gate reports findings without failing the build.
#
# Updates: Dependabot bumps the debian, readsb and ais-catcher digests.

FROM ghcr.io/hwinther/wsh-rtl-sdr/readsb:0.20.1@sha256:41e5d428817810c75369ac74adcb84149d9b7fd2fc16b2e1cd779b4cae64d1e0 AS readsb
FROM ghcr.io/hwinther/wsh-rtl-sdr/ais-catcher:0.20.1@sha256:d7cf720a2b7b0415f264c4dccea64a05cd299301d0595c9bf17d74a788625995 AS ais-catcher

FROM debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979
LABEL maintainer="Hans Christian Winther-Sørensen <docker@wsh.no>"
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        rtl-sdr rtl-433 multimon-ng \
        hackrf airspy soapysdr-tools soapysdr-module-rtlsdr soapysdr-module-hackrf soapysdr-module-airspy \
        sox socat netcat-openbsd curl ca-certificates jq python3 python3-numpy \
        usbutils iproute2 procps less bind9-dnsutils \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 65532 sdr \
    && useradd --uid 65532 --gid 65532 --create-home --home-dir /home/sdr --shell /bin/bash sdr
COPY --from=readsb /usr/bin/readsb /usr/local/bin/readsb
COPY --from=ais-catcher /usr/bin/AIS-catcher /usr/local/bin/AIS-catcher
USER 65532:65532
WORKDIR /home/sdr
CMD ["sleep", "infinity"]
