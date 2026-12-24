"""Band plan for Norway, as a guide to what a signal may be. Approximate; Nkom has the real one."""

from typing import NamedTuple


class Band(NamedTuple):
    low_mhz: float
    high_mhz: float
    name: str
    notes: str
    # Width of the narrowest normal signal, in bands where all of them are wide. 0 = unknown.
    signal_khz: float = 0


BANDS = [
    Band(87.5, 108.0, "FM broadcast", "Local stations only; national radio moved to DAB in 2017. 200 kHz wide.", 100),
    Band(108.0, 117.975, "Aviation navigation", "VOR and ILS beacons."),
    Band(117.975, 137.0, "Airband", "AM voice, 8.33/25 kHz channels, short transmissions."),
    Band(137.0, 138.0, "Weather satellites", "Meteor-M LRPT, ~120 kHz wide, only during a pass."),
    Band(144.0, 146.0, "Amateur 2 m", "APRS on 144.800, repeaters 145.6-145.8."),
    Band(156.0, 162.05, "Marine VHF", "FM voice, channel 16 is 156.800. AIS on 161.975 and 162.025."),
    Band(169.4, 169.8125, "SRD 169 MHz", "Meter reading and alarms, narrowband."),
    Band(174.0, 240.0, "DAB+", "OFDM blocks 1.536 MHz wide with a flat top.", 1536),
    Band(380.0, 385.0, "TETRA uplink", "Nodnett emergency network, encrypted. 25 kHz carriers."),
    Band(390.0, 395.0, "TETRA downlink", "Nodnett base stations, encrypted. Continuous 25 kHz carriers."),
    Band(432.0, 438.0, "Amateur 70 cm", "Shared with the 433 MHz SRD band."),
    Band(433.05, 434.79, "ISM/SRD 433", "Weather stations, remotes, sensors, tyre pressure. Try decode_ism."),
    Band(446.0, 446.2, "PMR446", "Licence-free handheld radios, 12.5 kHz channels."),
    Band(450.0, 470.0, "Mobile 450 and land mobile", "LTE 450 and professional radio."),
    Band(470.0, 694.0, "Digital terrestrial TV", "DVB-T2, 8 MHz wide flat blocks.", 7600),
    Band(758.0, 788.0, "Mobile 700 downlink", "LTE/5G, 5-10 MHz wide.", 4500),
    Band(791.0, 821.0, "Mobile 800 downlink", "LTE, 10 MHz wide.", 9000),
    Band(832.0, 862.0, "Mobile 800 uplink", "LTE phones nearby, bursty."),
    Band(863.0, 870.0, "ISM/SRD 868", "LoRa, wireless M-Bus (868.95), Z-Wave (868.42), alarms. Try decode_ism."),
    Band(880.0, 915.0, "Mobile 900 uplink", "Phones nearby, bursty."),
    Band(921.0, 925.0, "GSM-R downlink", "Railway radio, 200 kHz carriers.", 200),
    Band(925.0, 960.0, "Mobile 900 downlink", "GSM (200 kHz), LTE and 5G carriers.", 200),
    Band(1029.0, 1031.0, "SSR interrogation", "Radar interrogating aircraft transponders."),
    Band(1088.0, 1092.0, "ADS-B", "Aircraft transponders, 1090 MHz, microsecond pulses."),
    Band(1215.0, 1240.0, "GNSS L2", "Below the noise floor; not visible in a scan."),
    Band(1240.0, 1300.0, "Amateur 23 cm", "Shared with radar and GNSS."),
    Band(1525.0, 1559.0, "L-band satellite downlink", "Inmarsat; needs a patch antenna and LNA."),
    Band(1559.0, 1610.0, "GNSS L1", "GPS 1575.42; below the noise floor, not visible in a scan."),
    Band(1616.0, 1626.5, "Iridium", "Short bursts; needs a clear sky view."),
    Band(1675.0, 1710.0, "Weather satellites L-band", "Needs a dish and LNA."),
]


def find(freq_mhz: float) -> Band | None:
    """The narrowest band that covers the frequency."""
    hits = [b for b in BANDS if b.low_mhz <= freq_mhz <= b.high_mhz]
    return min(hits, key=lambda b: b.high_mhz - b.low_mhz) if hits else None


def lookup(freq_mhz: float) -> str | None:
    band = find(freq_mhz)
    return band.name if band else None
