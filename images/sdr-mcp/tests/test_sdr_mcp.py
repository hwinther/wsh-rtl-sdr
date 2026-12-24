"""Run in the image's test stage: python3 -m unittest discover -s /srv/tests"""

import asyncio
import json
import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path

import httpx2
import numpy as np
import uvicorn

from sdr_mcp import dsp, server
from sdr_mcp.bands import BANDS, lookup
from sdr_mcp.radio import Radio, RadioError

RATE = 2_400_000


def to_cu8(iq: np.ndarray) -> np.ndarray:
    out = np.empty(len(iq) * 2)
    out[0::2], out[1::2] = iq.real, iq.imag
    return np.clip(np.round(out * 128 + 127.4), 0, 255).astype(np.uint8)


def noise(n: int, level: float = 0.02) -> np.ndarray:
    rng = np.random.default_rng(1)
    return level * (rng.normal(size=n) + 1j * rng.normal(size=n))


def fake_tool(folder: str, name: str, body: str) -> None:
    path = Path(folder) / name
    path.write_text("#!/usr/bin/python3\nimport sys, time\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class Bands(unittest.TestCase):
    def test_lookup_prefers_the_narrowest(self):
        self.assertEqual(lookup(433.92), "ISM/SRD 433")
        self.assertIsNone(lookup(30))
        self.assertTrue(all(b.low_mhz < b.high_mhz for b in BANDS))


class Scan(unittest.TestCase):
    def csv(self, sweeps: int = 6) -> str:
        rng = np.random.default_rng(2)
        lines = []
        for t in range(sweeps):
            for hop in (100_000_000, 102_000_000):
                v = rng.normal(-30, 0.5, 200)
                if hop == 100_000_000:
                    v[50:60] = -10  # steady, 100 kHz wide, centre 100.545
                elif t == 2:
                    v[100] = -5  # one sweep only
                values = ", ".join(f"{x:.2f}" for x in [*v, v[-1]])
                lines.append(f"2026-12-24, 12:00:{t:02d}, {hop}, {hop + 2_000_000}, 10000.00, 100, {values}")
        return "\n".join(lines) + "\n2026-12-24, 12:01:00, 100"

    def test_finds_steady_and_intermittent(self):
        scan = dsp.parse_rtl_power(self.csv())
        self.assertEqual(scan.sweeps.shape, (6, 400))
        steady, burst = dsp.find_signals(scan, 8, 10)
        self.assertAlmostEqual(steady["center_mhz"], 100.545, places=3)
        self.assertAlmostEqual(steady["width_khz"], 100, delta=1)
        self.assertEqual(steady["seen_in_sweeps_pct"], 100)
        self.assertAlmostEqual(burst["center_mhz"], 103.0, places=3)
        self.assertEqual(burst["seen_in_sweeps_pct"], 17)

    def test_pure_noise_gives_no_signals(self):
        rng = np.random.default_rng(3)
        rows = 10 * np.log10(rng.exponential(size=(10, 2000)))
        self.assertEqual(dsp.find_signals(dsp.Scan(np.arange(2000) * 1e4, rows), 8, 10), [])

    def test_thin_spikes_are_interference_only_where_signals_are_wide(self):
        def scan(start_hz):
            rows = np.random.default_rng(5).normal(-30, 0.3, (5, 1000))
            rows[:, 200] = 0  # strong, but one 10 kHz bin
            rows[:, 700:715] = -15  # 150 kHz wide
            return dsp.find_signals(dsp.Scan(start_hz + np.arange(1000) * 1e4, rows), 8, 10)

        wide, spike = scan(90e6)  # FM: the spike is stronger and lower, but listed last
        self.assertEqual((wide["likely_interference"], spike["likely_interference"]), (False, True))
        self.assertAlmostEqual(spike["center_mhz"], 92.0, places=2)
        self.assertFalse(any(s["likely_interference"] for s in scan(120e6)))  # airband

    def test_empty_output(self):
        with self.assertRaises(ValueError):
            dsp.parse_rtl_power("")


class Analyze(unittest.TestCase):
    def analyze(self, iq, span):
        return dsp.analyze_iq(to_cu8(iq), RATE, 433.32e6, 433.92e6, span).stats

    def test_bursty_fsk(self):
        n = RATE  # 1 s
        t = np.arange(n) / RATE
        bits = np.repeat(np.random.default_rng(4).integers(0, 2, n // 240 + 1), 240)[:n]
        phase = 2 * np.pi * np.cumsum(610e3 + (bits * 2 - 1) * 20e3) / RATE  # centre 433.93
        gate = (t % 0.25) < 0.05  # 4 bursts of 50 ms
        s = self.analyze(noise(n) + 0.4 * np.exp(1j * phase) * gate, 200e3)
        self.assertAlmostEqual(s["occupied_center_mhz"], 433.93, delta=0.003)
        self.assertTrue(35 < s["occupied_bandwidth_khz"] < 90, s)
        self.assertEqual(s["bursts"], 4)
        self.assertAlmostEqual(s["median_burst_ms"], 50, delta=3)
        self.assertLess(s["envelope_variation"], 0.2)
        self.assertEqual(s["clipped_samples_pct"], 0)

    def test_noise_like_signal_has_a_varying_envelope(self):
        n = RATE
        spectrum = np.fft.fft(noise(n, 1.0))
        f = np.fft.fftfreq(n, 1 / RATE)
        spectrum[np.abs(f - 600e3) > 50e3] = 0
        s = self.analyze(noise(n) + np.fft.ifft(spectrum), 300e3)
        self.assertAlmostEqual(s["occupied_bandwidth_khz"], 100, delta=8)
        self.assertGreater(s["envelope_variation"], 0.35)

    def test_noise_only(self):
        s = self.analyze(noise(RATE), 200e3)
        self.assertLess(s["peak_above_noise_db"], 6)

    def test_too_short(self):
        with self.assertRaises(ValueError):
            self.analyze(noise(1000), 200e3)


class Tools(unittest.IsolatedAsyncioTestCase):
    """The tools end to end, with stand-ins for the rtl-sdr programs."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        path = os.environ["PATH"]
        os.environ["PATH"] = f"{self.dir}:{path}"
        self.addCleanup(os.environ.__setitem__, "PATH", path)

    async def test_scan_returns_json_and_png(self):
        csv = Scan().csv()
        fake_tool(self.dir, "rtl_power", f"print({csv!r})")
        text, image = await server.scan_spectrum(100, 104)
        self.assertEqual(len(json.loads(text)["signals"]), 2)
        self.assertTrue(image.data.startswith(b"\x89PNG"))

    async def test_analyze_reads_the_capture(self):
        fake_tool(self.dir, "rtl_sdr",
                  "n = int(sys.argv[sys.argv.index('-n') + 1])\n"
                  "import random; open(sys.argv[-1], 'wb').write(random.Random(1).randbytes(2 * n))")
        text, image = await server.analyze_signal(868.3, duration_s=0.5)
        self.assertEqual(json.loads(text)["band"], "ISM/SRD 868")
        self.assertTrue(image.data.startswith(b"\x89PNG"))

    async def test_decode_groups_by_device(self):
        fake_tool(self.dir, "rtl_433",
                  "print('noise')\nfor t in (1, 2): print('{\"model\": \"X\", \"id\": 7, \"temperature_C\": %d}' % t)")
        result = json.loads(await server.decode_ism(duration_s=5))
        self.assertEqual(result["devices"], [{"messages": 2, "latest": {"model": "X", "id": 7, "temperature_C": 2}}])

    async def test_decode_converts_to_metric(self):
        # The real rtl_433, decoding a Bresser frame (which is sent in Fahrenheit).
        real = shutil.which("rtl_433")
        fake_tool(self.dir, "rtl_433",
                  "import os\nkeep = sys.argv[sys.argv.index('-F'):]\n"
                  f"os.execv({real!r}, ['rtl_433', '-y', '/'.join(['{{40}}4beacfe8ef'] * 4), *keep])")
        device, = json.loads(await server.decode_ism(duration_s=5))["devices"]
        self.assertAlmostEqual(device["latest"]["temperature_C"], 6.0, places=1)

    async def test_missing_dongle_is_a_clear_error(self):
        fake_tool(self.dir, "rtl_test", "sys.stderr.write('No supported devices found.\\n'); sys.exit(1)")
        with self.assertRaisesRegex(Exception, "could not open the dongle"):
            await server.sdr_status()

    async def test_busy_then_cancel_releases_the_dongle(self):
        fake_tool(self.dir, "slow", "time.sleep(60)")
        fake_tool(self.dir, "quick", "print('ok')")
        radio = Radio()
        task = asyncio.create_task(radio.run("slow", [], 60))
        await asyncio.sleep(0.5)
        with self.assertRaisesRegex(RadioError, "busy"):
            await radio.run("quick", [], 5)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual((await radio.run("quick", [], 5))[0], b"ok\n")

    async def test_cancel_notification_over_http_releases_the_dongle(self):
        # Plain HTTP instead of the SDK's client: that one also closes the connection on cancel,
        # which hides a server that ignores the notification.
        fake_tool(self.dir, "rtl_power", "time.sleep(60)")
        token = "t" * 32
        http_server = uvicorn.Server(uvicorn.Config(server.create_app(token), port=0, log_level="error"))
        serving = asyncio.create_task(http_server.serve())
        async with asyncio.timeout(20):
            while not http_server.started:
                await asyncio.sleep(0.05)
            url = "http://127.0.0.1:%d/mcp" % http_server.servers[0].sockets[0].getsockname()[1]
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream",
                       "MCP-Protocol-Version": "2025-06-18"}
            async with httpx2.AsyncClient(headers=headers, timeout=30) as http:

                async def send(method, params=None, **extra):
                    body = {"jsonrpc": "2.0", "method": method, "params": params or {}, **extra}
                    return await http.post(url, json=body)

                hello = await send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                                  "clientInfo": {"name": "test", "version": "1"}}, id=1)
                if session := hello.headers.get("mcp-session-id"):
                    http.headers["mcp-session-id"] = session
                await send("notifications/initialized")
                scan = {"name": "scan_spectrum", "arguments": {"start_mhz": 100, "stop_mhz": 101}}
                call = asyncio.create_task(send("tools/call", scan, id=2))
                while not server.radio.busy:
                    await asyncio.sleep(0.05)
                await send("notifications/cancelled", {"requestId": 2})
                for _ in range(60):
                    if not server.radio.busy:
                        break
                    await asyncio.sleep(0.05)
                released = not server.radio.busy
                call.cancel()
            http_server.should_exit = True
            await serving
        self.assertTrue(released, "the scan kept running after the cancel notification")

    async def test_timeout(self):
        fake_tool(self.dir, "slow", "time.sleep(60)")
        with self.assertRaisesRegex(RadioError, "did not finish"):
            await Radio().run("slow", [], 0.5)


if __name__ == "__main__":
    unittest.main()
