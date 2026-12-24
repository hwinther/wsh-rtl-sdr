"""Turns rtl_power CSV and raw IQ into numbers. No I/O here."""

import math
from dataclasses import dataclass

import numpy as np

from .bands import find


@dataclass
class Scan:
    freqs: np.ndarray  # Hz, one per bin
    sweeps: np.ndarray  # dB, sweeps x bins

    @property
    def mean(self) -> np.ndarray:
        # Average power, not dB.
        return 10 * np.log10(np.mean(10 ** (self.sweeps / 10), axis=0))

    @property
    def peak(self) -> np.ndarray:
        return self.sweeps.max(axis=0)


def parse_rtl_power(text: str) -> Scan:
    """rtl_power writes one row per tuner hop; the rows of one sweep share a timestamp."""
    sweeps: dict[str, list[tuple[np.ndarray, np.ndarray]]] = {}
    for line in text.splitlines():
        fields = [f.strip() for f in line.split(",")]
        if len(fields) < 7:
            continue
        try:
            low, step = float(fields[2]), float(fields[4])
            values = np.array([float(v) for v in fields[6:] if v])
        except ValueError:
            continue  # a row cut off at exit
        # The last value of every row repeats the one before it.
        if len(values) > 1:
            values = values[:-1]
        freqs = low + step * np.arange(len(values))
        sweeps.setdefault(f"{fields[0]} {fields[1]}", []).append((freqs, values))

    grid: np.ndarray | None = None
    rows = []
    for hops in sweeps.values():
        freqs = np.concatenate([h[0] for h in hops])
        values = np.concatenate([h[1] for h in hops])
        order = np.argsort(freqs, kind="stable")
        freqs, values = freqs[order], values[order]
        if grid is None:
            grid = freqs
        if len(freqs) == len(grid):
            rows.append(values)
    if grid is None or len(grid) == 0:
        raise ValueError("rtl_power returned no measurements")
    data = np.array(rows)
    finite = np.isfinite(data)
    if not finite.any():
        raise ValueError("rtl_power returned no valid measurements")
    return Scan(grid, np.where(finite, data, data[finite].min()))


def noise_floor(db: np.ndarray) -> np.ndarray:
    """A slowly varying floor: a low percentile in each eighth of the scan, interpolated."""
    parts = np.array_split(np.arange(len(db)), max(1, min(8, len(db) // 32)))
    return np.interp(
        np.arange(len(db)),
        [p.mean() for p in parts],
        [np.percentile(db[p], 30) for p in parts],
    )


def find_signals(scan: Scan, threshold_db: float, limit: int) -> list[dict]:
    mean, peak = scan.mean, scan.peak
    above = np.zeros(len(mean), dtype=bool)
    # The mean finds steady signals. The peak hold finds short ones, against its own (higher) floor.
    for db, extra in ((mean, 0.0), (peak, 3.0)):
        residual = db - noise_floor(db)
        spread = np.percentile(residual, 50) - np.percentile(residual, 16)
        above |= residual > max(threshold_db + extra, 5 * spread)

    floor = noise_floor(mean)
    step = float(np.median(np.diff(scan.freqs))) if len(scan.freqs) > 1 else 0.0
    signals = []
    hits = np.flatnonzero(above)
    if len(hits) == 0:
        return []
    for group in np.split(hits, np.flatnonzero(np.diff(hits) > 3) + 1):
        lo, hi = group[0], group[-1]
        top = lo + int(np.argmax(peak[lo : hi + 1]))
        active = (scan.sweeps[:, lo : hi + 1] > floor[lo : hi + 1] + threshold_db).any(axis=1)
        centre = (scan.freqs[lo] + scan.freqs[hi]) / 2
        width_khz = (scan.freqs[hi] - scan.freqs[lo] + step) / 1e3
        band = find(centre / 1e6)
        signals.append(
            {
                "center_mhz": round(centre / 1e6, 5),
                "strongest_mhz": round(scan.freqs[top] / 1e6, 5),
                "width_khz": round(width_khz, 2),
                "peak_db": round(float(peak[top]), 1),
                "above_floor_db": round(float(peak[top] - floor[top]), 1),
                "seen_in_sweeps_pct": round(100 * float(active.mean())),
                "band": band.name if band else None,
                # A thin spike where every real signal is wide. A quarter of the width leaves room
                # for weak signals, of which only the top clears the threshold.
                "likely_interference": bool(band and width_khz < band.signal_khz / 4),
            }
        )
    signals.sort(key=lambda s: (s["likely_interference"], -s["above_floor_db"]))
    return sorted(signals[:limit], key=lambda s: (s["likely_interference"], s["center_mhz"]))


@dataclass
class Analysis:
    freqs: np.ndarray  # Hz, bins inside the span
    spectrogram: np.ndarray  # dB, time x bins
    row_seconds: float
    stats: dict


def analyze_iq(raw: np.ndarray, rate: int, tuned_hz: float, centre_hz: float, span_hz: float) -> Analysis:
    """raw is interleaved unsigned 8-bit IQ as written by rtl_sdr."""
    raw = raw[: len(raw) // 2 * 2]
    n_samples = len(raw) // 2
    # About 256 bins across the span, but keep at least 8 rows.
    nfft = 2 ** math.ceil(math.log2(max(256 * rate / span_hz, 1024)))
    nfft = min(nfft, 65536)
    if n_samples < 8 * nfft:
        raise ValueError("the capture is too short to analyse")

    freqs = tuned_hz + np.fft.fftshift(np.fft.fftfreq(nfft, 1 / rate))
    inside = np.abs(freqs - centre_hz) <= span_hz / 2
    # Noise reference: the whole capture except the filter edges and the DC spike.
    reference = (np.abs(freqs - tuned_hz) < 0.4 * rate) & (np.abs(freqs - tuned_hz) > 5 * rate / nfft)
    window = np.hanning(nfft).astype(np.float32)
    scale = 1 / (np.sum(window**2) * nfft)

    rows, total = [], np.zeros(nfft)
    n_rows = n_samples // nfft
    chunk = max(1, 2**20 // nfft)  # ~1 M samples at a time keeps memory flat
    for start in range(0, n_rows, chunk):
        count = min(chunk, n_rows - start)
        block = raw[start * nfft * 2 : (start + count) * nfft * 2].astype(np.float32)
        iq = ((block[0::2] - 127.4) + 1j * (block[1::2] - 127.4)).reshape(count, nfft) / 128
        power = np.abs(np.fft.fftshift(np.fft.fft(iq * window, axis=1), axes=1)) ** 2 * scale
        total += power.sum(axis=0)
        rows.append(power[:, inside].astype(np.float32))
    spec = np.concatenate(rows)
    mean = total / n_rows
    noise = float(np.percentile(mean[reference], 25)) + 1e-15

    in_mean, in_freqs = mean[inside], freqs[inside]
    signal = np.clip(in_mean - 1.5 * noise, 0, None)
    top = int(np.argmax(in_mean))
    row_seconds = nfft / rate
    stats = {
        "strongest_mhz": round(float(in_freqs[top]) / 1e6, 6),
        "peak_above_noise_db": round(10 * math.log10(in_mean[top] / noise), 1),
        "resolution_hz": round(rate / nfft, 1),
        "clipped_samples_pct": round(100 * float(np.mean((raw == 0) | (raw == 255))), 3),
    }
    if signal.sum() > 0:
        cumulative = np.cumsum(signal) / signal.sum()
        lo, hi = np.searchsorted(cumulative, [0.005, 0.995])
        hi = min(hi, len(in_freqs) - 1)
        stats["occupied_bandwidth_khz"] = round((hi - lo + 1) * rate / nfft / 1e3, 2)
        stats["occupied_center_mhz"] = round(float(in_freqs[lo] + in_freqs[hi]) / 2e6, 6)
        # Activity over time, measured only where the signal is.
        level = spec[:, lo : hi + 1].mean(axis=1) / noise
        # Single-bin rows fluctuate by many dB, so demand more when few bins are averaged.
        on = level > max(2.0, 1 + 6 / math.sqrt(hi - lo + 1))
        edges = np.flatnonzero(np.diff(np.concatenate([[0], on.astype(int), [0]])))
        lengths = (edges[1::2] - edges[0::2]) * row_seconds * 1e3
        stats["active_time_pct"] = round(100 * float(on.mean()), 1)
        stats["bursts"] = len(lengths)
        if len(lengths):
            stats["median_burst_ms"] = round(float(np.median(lengths)), 2)
        stats["time_resolution_ms"] = round(row_seconds * 1e3, 2)
        if on.any():
            cv = _envelope_variation(raw, rate, float(in_freqs[lo] + in_freqs[hi]) / 2 - tuned_hz,
                                     (hi - lo + 1) * rate / nfft, int(np.argmax(level)) * nfft)
            stats["envelope_variation"] = round(cv, 2)
    return Analysis(in_freqs, 10 * np.log10(spec + 1e-15), row_seconds, stats)


def _envelope_variation(raw: np.ndarray, rate: int, offset: float, width: float, around: int) -> float:
    """Std/mean of the amplitude around the strongest moment, filtered to the signal.

    Near 0 for constant-envelope modulation (FM, FSK), ~0.52 for noise and OFDM.
    """
    size = 2**17
    start = int(np.clip(around - size // 2, 0, max(0, len(raw) // 2 - size)))
    block = raw[start * 2 : (start + size) * 2].astype(np.float32)
    spectrum = np.fft.fft((block[0::2] - 127.4) + 1j * (block[1::2] - 127.4))
    freqs = np.fft.fftfreq(len(spectrum), 1 / rate)
    spectrum[np.abs(freqs - offset) > width * 0.6] = 0
    envelope = np.abs(np.fft.ifft(spectrum))
    # Only while it transmits, judged on smoothed power: gating single samples would cut the fades
    # that tell a noise-like signal from a constant envelope.
    length = int(np.clip(20 * rate / width, 1, len(envelope) // 8))
    power = np.convolve(envelope**2, np.ones(length) / length, mode="same")
    envelope = envelope[power > 0.5 * np.percentile(power, 95)]
    return float(envelope.std() / envelope.mean()) if len(envelope) else 0.0
