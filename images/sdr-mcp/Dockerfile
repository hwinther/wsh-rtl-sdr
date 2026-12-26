# syntax=docker/dockerfile:1
#
# sdr-mcp: an MCP server (streamable HTTP, bearer token) for exploring the radio bands with one
# RTL-SDR dongle. It wraps rtl_power, rtl_sdr, rtl_433 and gr-gsm + tshark, and returns measurements
# plus rendered spectrum/waterfall images. Receive only; it does not demodulate voice or decode
# pagers or TETRA.
#
# debian:trixie-slim (rtl-sdr, rtl-433, gr-gsm and tshark come from Debian, as in sdr-toolbox),
# uid 65532: the device plugin's containerd drop-in gives the dongle to the pod's uid/gid.
# gr-gsm pulls in gnuradio, which makes the image much larger than the others.
#
# Updates: Dependabot bumps the debian digest and requirements.txt.

FROM debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979 AS deps
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-pip
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --no-deps --only-binary :all: --target /opt/deps -r /tmp/requirements.txt \
    && PYTHONPATH=/opt/deps python3 -m pip check \
    # The packages' own tests, type stubs and headers: ~17 MB that a Pi would write to its SD card.
    # The .pyc files stay, since compiling at every start is slow there.
    && find /opt/deps -type d -name tests -prune -exec rm -r {} + \
    && find /opt/deps -type f \( -name '*.pyi' -o -name '*.h' -o -name '*.a' \) -delete

FROM debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979 AS app
LABEL maintainer="Hans Christian Winther-Sørensen <docker@wsh.no>"
# fonts-dejavu-core: axis labels in the rendered images.
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 rtl-sdr rtl-433 gr-gsm tshark fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
COPY --from=deps /opt/deps /opt/deps
COPY sdr_mcp /srv/sdr_mcp

# SDR_MCP_TOKEN is intentionally NOT set here: it comes from a Secret, and the server refuses to
# start without it. RTLSDR_SERIAL empty = first dongle.
ENV PYTHONPATH="/opt/deps:/srv" \
    PYTHONDONTWRITEBYTECODE="1" \
    PYTHONUNBUFFERED="1" \
    OPENBLAS_NUM_THREADS="2" \
    RTLSDR_SERIAL="" \
    RTLSDR_PPM="0" \
    PORT="8080"

USER 65532:65532
WORKDIR /tmp
EXPOSE 8080
ENTRYPOINT ["/usr/bin/python3", "-m", "sdr_mcp"]

# Unit tests and the smoke test's MCP client (docker-compose.test.yml). Not published.
FROM app AS test
COPY tests /srv/tests
ENTRYPOINT []

# Last stage = the default target.
FROM app
