"""Spectrum plot above a waterfall, as PNG."""

import io

import numpy as np
from PIL import Image, ImageDraw, ImageFont

WIDTH, PLOT_H, FALL_H = 1000, 260, 300
LEFT, RIGHT, TOP, GAP, BOTTOM = 60, 15, 30, 30, 25
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
# Dark blue to yellow, perceptually ordered (viridis stops).
STOPS = np.array([[68, 1, 84], [59, 82, 139], [33, 145, 140], [94, 201, 98], [253, 231, 37]], float)


def _resize(data: np.ndarray, width: int) -> np.ndarray:
    """Fit the columns to the image; when shrinking keep the maximum so narrow signals survive."""
    n = data.shape[1]
    if n <= width:
        return data[:, np.arange(width) * n // width]
    return np.maximum.reduceat(data, np.arange(width) * n // width, axis=1)


def render(title: str, freqs: np.ndarray, rows: np.ndarray, seconds: float) -> bytes:
    """rows is dB, time x frequency, oldest first."""
    inner = WIDTH - LEFT - RIGHT
    mean = 10 * np.log10(np.mean(10 ** (rows / 10), axis=0))
    peak = rows.max(axis=0)
    low = float(np.percentile(mean, 2)) - 5
    high = max(float(peak.max()) + 3, low + 20)

    image = Image.new("RGB", (WIDTH, TOP + PLOT_H + GAP + FALL_H + BOTTOM), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(FONT, 12)
    draw.text((LEFT, 8), f"{title}   (dark: average, light: maximum)", "black", font)

    tick = next(t for t in (5, 10, 20, 50, 100) if (high - low) / t <= 8)
    for db in np.arange(np.ceil(low / tick) * tick, high, tick):
        y = TOP + PLOT_H - (db - low) / (high - low) * PLOT_H
        draw.line((LEFT, y, WIDTH - RIGHT, y), "#e0e0e0")
        draw.text((LEFT - 6, y), f"{db:.0f} dB", "#444444", font, anchor="rm")
    decimals = 3 if freqs[-1] - freqs[0] < 20e6 else 1
    for i in range(6):
        x = LEFT + inner * i / 5
        mhz = (freqs[0] + (freqs[-1] - freqs[0]) * i / 5) / 1e6
        draw.line((x, TOP, x, TOP + PLOT_H), "#e0e0e0")
        anchor = "lt" if i == 0 else "rt" if i == 5 else "mt"
        draw.text((x, TOP + PLOT_H + 8), f"{mhz:.{decimals}f} MHz", "#444444", font, anchor=anchor)

    for series, colour in ((peak, "#f0a060"), (mean, "#1f4e8c")):
        columns = np.clip(_resize(series[None, :], inner)[0], low, high)
        ys = TOP + PLOT_H - (columns - low) / (high - low) * PLOT_H
        draw.line([(LEFT + x, float(y)) for x, y in enumerate(ys)], colour, 1)

    if len(rows) > FALL_H:  # keep the maximum in time too, or short bursts vanish
        rows = np.maximum.reduceat(rows, np.arange(FALL_H) * len(rows) // FALL_H, axis=0)
    fall = _resize(rows, inner)[np.arange(FALL_H) * len(rows) // FALL_H]
    level = np.clip((fall - low) / (high - low), 0, 1) * (len(STOPS) - 1)
    rgb = np.stack([np.interp(level, np.arange(len(STOPS)), STOPS[:, c]) for c in range(3)], axis=-1)
    top = TOP + PLOT_H + GAP
    image.paste(Image.fromarray(rgb.astype(np.uint8)), (LEFT, top))
    draw.text((LEFT - 6, top), "0 s", "#444444", font, anchor="rt")
    draw.text((LEFT - 6, top + FALL_H), f"{seconds:.1f} s", "#444444", font, anchor="rb")

    out = io.BytesIO()
    image.save(out, "PNG", optimize=True)
    return out.getvalue()
