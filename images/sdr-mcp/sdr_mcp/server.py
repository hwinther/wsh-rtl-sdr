"""The MCP tools, and the HTTP app around them."""

import asyncio
import hmac
import json
import math
import socket
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Annotated

import numpy as np
from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.responses import JSONResponse, PlainTextResponse

from . import dsp, gsm
from .bands import BANDS, lookup
from .radio import Radio, RadioError
from .render import render

# R820T/R828D/R860 tuner range. HF needs direct sampling, which is not offered here.
MIN_MHZ, MAX_MHZ = 24.0, 1766.0
SAMPLE_RATE = 2_400_000
OFFSET_HZ = 600_000

INSTRUCTIONS = """\
Explore the radio spectrum with one RTL-SDR receiver (24-1766 MHz, receive only) in Norway.

Work from wide to narrow: scan_spectrum over a band, then analyze_signal on something interesting,
then decode_ism if it looks like a 433/868 MHz sensor, or decode_gsm if it is a 200 kHz bursty
carrier around 935-960 MHz (GSM900 downlink) or 921-925 MHz (GSM-R). list_bands says what to expect.

- One operation at a time; a second call fails while the dongle is busy.
- Levels are relative dB, not dBm. Compare levels only between runs with the same fixed gain_db.
- The antenna decides what is audible. "Nothing found" means nothing received, not nothing sent.
- Known artefacts: a spike at the tuned centre, evenly spaced spurs (multiples of 28.8 MHz), and
  copies of strong FM/DAB/mobile signals when the gain is too high. Confirm a surprising signal by
  repeating with 10-15 dB lower gain: a real one drops by about that much, an overload product more.
"""

Gain = Annotated[
    float | None,
    Field(ge=0, le=50, description="Tuner gain in dB (0-49.6). Omit for automatic. Fix it to compare runs."),
]
Mhz = Annotated[float, Field(ge=MIN_MHZ, le=MAX_MHZ)]
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=True)

radio = Radio()
mcp = MCPServer("sdr", instructions=INSTRUCTIONS)


def _gain(gain_db: float | None) -> list[str]:
    return [] if gain_db is None else ["-g", str(gain_db)]


async def _run(tool: str, args: list[str], timeout: float) -> tuple[bytes, str]:
    try:
        return await radio.run(tool, args, timeout)
    except RadioError as error:
        raise ToolError(str(error)) from error


@mcp.tool(annotations=READ_ONLY, structured_output=False)
async def sdr_status() -> str:
    """Check that the dongle responds, and report its tuner and supported gains."""
    if radio.busy:
        return json.dumps({"busy": radio.busy})
    # -t is the E4000 benchmark: it prints the device and tuner, then gives up on other tuners.
    _, err = await _run("rtl_test", ["-t"], 20)
    keep = ("Using device", "Found ", "Supported gain", "SN:")
    return json.dumps(
        {
            "busy": None,
            "range_mhz": [MIN_MHZ, MAX_MHZ],
            "ppm_correction": radio.ppm,
            "device": [line.strip() for line in err.splitlines() if any(k in line for k in keep)],
        },
        indent=1,
    )


@mcp.tool(annotations=READ_ONLY, structured_output=False)
async def list_bands(
    start_mhz: Annotated[float, Field(description="Only bands above this.")] = MIN_MHZ,
    stop_mhz: Annotated[float, Field(description="Only bands below this.")] = MAX_MHZ,
) -> str:
    """List what is normally found where between 24 and 1766 MHz in Norway (approximate band plan)."""
    return json.dumps(
        [b._asdict() for b in BANDS if b.high_mhz >= start_mhz and b.low_mhz <= stop_mhz], indent=1
    )


@mcp.tool(annotations=READ_ONLY, structured_output=False)
async def scan_spectrum(
    start_mhz: Mhz,
    stop_mhz: Mhz,
    bin_khz: Annotated[
        float | None, Field(ge=0.1, le=500, description="Resolution. Omit for about 1000 bins over the range.")
    ] = None,
    duration_s: Annotated[int, Field(ge=1, le=120, description="Longer finds intermittent signals.")] = 10,
    gain_db: Gain = None,
    threshold_db: Annotated[float, Field(ge=3, le=40, description="How far above the noise a signal must be.")] = 8,
) -> list[str | Image]:
    """Sweep a frequency range. Returns the signals found and a spectrum + waterfall image.

    A range wider than about 2 MHz is swept in hops, so a short burst can be missed while the tuner
    is elsewhere: use a narrow range or a long duration for bursty bands.

    likely_interference marks spikes far narrower than any normal signal in that band (FM, DAB, TV,
    mobile), usually from nearby electronics; they are listed last. It is never set in bands where
    real signals are narrow, so false there does not mean the signal is real.
    """
    if stop_mhz - start_mhz < 0.1:
        raise ToolError("stop_mhz must be at least 0.1 MHz above start_mhz. Use analyze_signal for narrower views.")
    span_khz = (stop_mhz - start_mhz) * 1e3
    bin_khz = bin_khz or min(500.0, max(0.1, span_khz / 1000))
    if span_khz / bin_khz > 20_000:
        raise ToolError(f"Too many bins; use bin_khz of at least {math.ceil(span_khz / 20_000 * 10) / 10}.")
    # rtl_power misbehaves when a sweep takes longer than the interval; a hop takes tens of ms.
    interval = min(duration_s, max(1, math.ceil(span_khz / 2000 * 0.05)))
    out, _ = await _run(
        "rtl_power",
        ["-f", f"{start_mhz * 1e6:.0f}:{stop_mhz * 1e6:.0f}:{bin_khz * 1e3:.0f}",
         "-i", str(interval), "-e", str(duration_s), "-c", "25%", "-w", "hamming", *_gain(gain_db), "-"],
        duration_s + 90,
    )

    def process() -> tuple[dict, bytes]:
        scan = dsp.parse_rtl_power(out.decode(errors="replace"))
        limit = 40
        signals = dsp.find_signals(scan, threshold_db, limit)
        summary = {
            "range_mhz": [start_mhz, stop_mhz],
            "bin_khz": round(float(np.median(np.diff(scan.freqs))) / 1e3, 3),
            "sweeps": len(scan.sweeps),
            "gain_db": gain_db if gain_db is not None else "auto",
            "median_floor_db": round(float(np.median(dsp.noise_floor(scan.mean))), 1),
            "signals": signals,
        }
        if len(signals) == limit:
            summary["note"] = f"Only the {limit} strongest are listed."
        title = f"{start_mhz:g}-{stop_mhz:g} MHz"
        return summary, render(title, scan.freqs, scan.sweeps, duration_s)

    try:
        summary, png = await asyncio.to_thread(process)
    except ValueError as error:
        raise ToolError(str(error)) from error
    return [json.dumps(summary, indent=1), Image(data=png, format="png")]


@mcp.tool(annotations=READ_ONLY, structured_output=False)
async def analyze_signal(
    freq_mhz: Mhz,
    span_khz: Annotated[float, Field(ge=5, le=2000, description="Width to look at; ~3x the signal's width.")] = 200,
    duration_s: Annotated[float, Field(ge=0.2, le=8)] = 2,
    gain_db: Gain = None,
) -> list[str | Image]:
    """Look closely at one frequency without hopping: exact frequency, bandwidth, burst timing.

    Returns measurements and a spectrum + waterfall image. envelope_variation hints at the
    modulation when the signal is well above the noise (15 dB or more): below ~0.15 is constant
    envelope (FM, FSK), around 0.5 is noise-like (OFDM), in between is AM, PSK or QAM. If
    clipped_samples_pct is above ~0.1 the receiver is overloaded: lower gain_db.
    """
    span = span_khz * 1e3
    # Tune beside a narrow signal, so that the receiver's DC spike falls outside the span.
    offset = OFFSET_HZ if span <= 800e3 else 0
    centre = round(freq_mhz * 1e6)
    tuned = centre - offset
    skip = SAMPLE_RATE // 5  # the tuner and AGC settle during the first samples
    count = int(duration_s * SAMPLE_RATE) + skip

    with tempfile.TemporaryDirectory(prefix="sdr-") as folder:
        path = Path(folder) / "capture.cu8"
        await _run(
            "rtl_sdr",
            ["-f", str(tuned), "-s", str(SAMPLE_RATE), "-n", str(count), *_gain(gain_db), str(path)],
            duration_s + 20,
        )

        def process() -> tuple[dict, bytes]:
            raw = np.fromfile(path, dtype=np.uint8)[skip * 2 :]
            result = dsp.analyze_iq(raw, SAMPLE_RATE, tuned, centre, span)
            seconds = len(result.spectrogram) * result.row_seconds
            summary = {
                "freq_mhz": freq_mhz,
                "span_khz": span_khz,
                "seconds": round(seconds, 2),
                "gain_db": gain_db if gain_db is not None else "auto",
                "band": lookup(freq_mhz),
                **result.stats,
            }
            if offset == 0:
                summary["note"] = "A narrow spike exactly at freq_mhz is a receiver artefact at this span."
            title = f"{freq_mhz:g} MHz, span {span_khz:g} kHz"
            return summary, render(title, result.freqs, result.spectrogram, seconds)

        try:
            summary, png = await asyncio.to_thread(process)
        except (ValueError, OSError) as error:
            raise ToolError(f"Capture failed: {error}") from error
    return [json.dumps(summary, indent=1), Image(data=png, format="png")]


@mcp.tool(annotations=READ_ONLY, structured_output=False)
async def decode_ism(
    freq_mhz: Annotated[Mhz, Field(description="433.92 and 868.3 are the common ones; 868.95 for meters.")] = 433.92,
    duration_s: Annotated[int, Field(ge=5, le=180, description="Many sensors send only every 30-60 s.")] = 60,
    gain_db: Gain = None,
) -> str:
    """Listen for ISM-band sensors with rtl_433 and return the devices it recognised.

    Covers weather stations, thermometers, tyre pressure, remotes, energy meters and similar.
    Messages are grouped per device, with the latest message of each.
    """
    rate = "1024k" if freq_mhz > 800 else "250k"
    out, _ = await _run(
        "rtl_433",
        ["-f", f"{freq_mhz * 1e6:.0f}", "-s", rate, "-T", str(duration_s), "-F", "json", "-M", "level", "-C", "si", *_gain(gain_db)],
        duration_s + 30,
    )
    seen: Counter[str] = Counter()
    latest: dict[str, dict] = {}
    for line in out.decode(errors="replace").splitlines():
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict) or "model" not in message:
            continue
        key = f"{message['model']}/{message.get('id', '')}/{message.get('channel', '')}"
        seen[key] += 1
        latest[key] = message
    limit = 50
    return json.dumps(
        {
            "freq_mhz": freq_mhz,
            "seconds": duration_s,
            "devices_total": len(seen),
            "devices": [{"messages": n, "latest": latest[key]} for key, n in seen.most_common(limit)],
        },
        indent=1,
    )


@mcp.tool(annotations=READ_ONLY, structured_output=False)
async def decode_gsm(
    freq_mhz: Annotated[
        Mhz,
        Field(description="Downlink carrier centre in 200 kHz steps, e.g. 935.4 (GSM900: 935.2-959.8) "
                          "or 921.4-924.8 (GSM-R). Find the carrier with analyze_signal first."),
    ],
    duration_s: Annotated[
        int, Field(ge=5, le=300, description="Longer catches more phones; an idle cell says little."),
    ] = 60,
    gain_db: Annotated[
        int | None, Field(ge=0, le=50, description="Tuner gain in dB. Omit for gr-gsm's default of 30."),
    ] = None,
) -> str:
    """Decode one GSM 900 downlink carrier with gr-gsm and tshark: cells (MCC/MNC/LAC/CI),
    IMSI/TMSI from paging and identity messages, and SMS text.

    Passive, downlink only. Broadcast and CCCH are unencrypted; dedicated-channel payloads
    (SDCCH/TCH/SACCH) are A5-scrambled without the subscriber key. No voice.
    """
    # grgsm_livemon_headless demodulates the carrier and sends gsmtap frames as UDP datagrams to
    # the collector. Its own control server binds 127.0.0.1:4729, so collect on another port.
    with radio.claim("grgsm_livemon_headless"):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind(("127.0.0.1", gsm.COLLECTOR_PORT))
            args = [
                "grgsm_livemon_headless",
                "--collector", "127.0.0.1",
                "--collectorport", str(gsm.COLLECTOR_PORT),
                "-f", f"{freq_mhz}M",
                "-s", "2400k",
                "-T", str(duration_s + 5),  # rec_len in seconds: the receiver stops by itself
            ]
            if radio.serial:
                args += ["--args", f"rtlsdr={radio.serial}"]
            if radio.ppm:
                args += ["-p", str(radio.ppm)]
            if gain_db is not None:
                args += ["-g", str(gain_db)]
            receiver = await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            datagrams: list[tuple[float, bytes]] = []
            deadline = time.monotonic() + duration_s
            try:
                while time.monotonic() < deadline:
                    # The loop body never awaits by itself, so yield once per round to let the
                    # event loop reap a child that exited (returncode stays None until then).
                    await asyncio.sleep(0)
                    if receiver.returncode is not None:
                        break  # died at startup (no device, bad arguments): report below
                    sock.settimeout(min(2.0, max(0.1, deadline - time.monotonic())))
                    try:
                        payload, _ = sock.recvfrom(2048)
                    except TimeoutError:
                        continue
                    datagrams.append((time.time(), payload))
            finally:
                # Distinguish "exited on its own" from "we stopped it after the full duration":
                # look at the exit code before stopping, and give the child watcher a moment.
                await asyncio.sleep(0.1)
                died_early = receiver.returncode is not None
                await radio.stop(receiver)
                stderr = (await receiver.stderr.read()).decode(errors="replace") if receiver.stderr else ""
        finally:
            sock.close()
        if not datagrams and died_early:
            raise ToolError(f"grgsm_livemon_headless exited with {receiver.returncode}:\n{stderr.strip()[-600:]}")
        # tshark needs no dongle and no capture capabilities: it reads the pcap we wrote.
        with tempfile.TemporaryDirectory(prefix="sdr-gsm-") as folder:
            path = Path(folder) / "capture.pcap"
            path.write_bytes(gsm.write_pcap(datagrams))
            tshark = await asyncio.create_subprocess_exec(
                "tshark", "-r", str(path), "-Y", "gsmtap", "-T", "json", "-q",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                out, _ = await asyncio.wait_for(tshark.communicate(), 120)
            except asyncio.TimeoutError:
                await radio.stop(tshark)
                raise ToolError("tshark did not finish within 120 s.") from None
        return json.dumps(gsm.summarize(out.decode(errors="replace"), freq_mhz, duration_s, len(datagrams)), indent=1)


class BearerAuth:
    """Requires the token on everything except /healthz (the kubelet's probes)."""

    def __init__(self, app, token: str) -> None:
        self.app = app
        self.expected = f"Bearer {token}".encode()

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http" and scope["path"] != "/healthz":
            given = dict(scope["headers"]).get(b"authorization", b"")
            if not hmac.compare_digest(given, self.expected):
                response = JSONResponse({"error": "unauthorized"}, 401, {"WWW-Authenticate": "Bearer"})
                return await response(scope, receive, send)
        await self.app(scope, receive, send)


@mcp.custom_route("/healthz", methods=["GET"])
async def healthz(_request) -> PlainTextResponse:
    return PlainTextResponse("ok")


def create_app(token: str) -> BearerAuth:
    # Host checking protects unauthenticated localhost servers from DNS rebinding. Every request
    # here needs the token, which a rebinding page does not have.
    security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    # Sessions, not stateless: a cancel notification is a request of its own, and only a session ties
    # it to the running call, so that cancelling a scan frees the dongle.
    app = mcp.streamable_http_app(stateless_http=False, transport_security=security, host="0.0.0.0")
    return BearerAuth(app, token)
