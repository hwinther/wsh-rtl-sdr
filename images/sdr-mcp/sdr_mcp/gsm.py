"""GSM downlink decoding: collect gsmtap datagrams from gr-gsm, packetise them, let tshark decode.

grgsm_livemon_headless demodulates one carrier and sends gsmtap frames as UDP datagrams to a
collector. The server binds that collector port itself (no packet capture, so no capabilities are
needed), writes a plain pcap and hands it to tshark, whose gsmtap dissector decodes the RR/CM layers.
"""

import json
import struct
from collections import Counter

# grgsm_livemon_headless runs its own control server on 127.0.0.1:4729 (its --serverport default),
# so the collector listens elsewhere.
COLLECTOR_PORT = 4730
# tshark dissects UDP on the port gsmtap is registered on, whatever the collector actually used.
GSMTAP_UDP_PORT = 4729

# gsmtap.type values (gsmtap.h, GSM_Types).
SUBTYPES = {
    0: "FCCH", 1: "SCH", 2: "BCCH", 3: "CCCH", 4: "SD/TCCH", 5: "SACCH/SDCCH",
    6: "SACCH/TCH", 7: "CBCH", 8: "TCH/F", 9: "TCH/H", 10: "TCH/HP",
}

# Substring matches on the flattened tshark field path (lowercased).
_IMSI = ("imsi",)
_TMSI = ("tmsi",)
_LAC = ("lac",)
_CI = ("cell_ci", "cell_identity")
_MCC = ("mcc",)
_MNC = ("mnc",)
_SMS_TEXT = ("sms_text", "sm_text", "cp_data")
_SMS_FROM = ("tp_oa", "rp_oa", "originator")


def write_pcap(datagrams: list[tuple[float, bytes]]) -> bytes:
    """Wrap (timestamp, gsmtap payload) datagrams as Ethernet/IPv4/UDP packets in a pcap."""
    out = [struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)]
    for ts, payload in datagrams:
        udp = struct.pack(">HHHH", GSMTAP_UDP_PORT, GSMTAP_UDP_PORT, 8 + len(payload), 0) + payload
        fixed = struct.pack(">BBHHHBBH", 0x45, 0, 20 + len(udp), 0x1234, 0, 64, 17, 0)
        header = fixed + b"\x7f\x00\x00\x01\x7f\x00\x00\x01"  # checksum zero, src/dst 127.0.0.1
        header = fixed[:10] + struct.pack(">H", _checksum(header)) + header[12:]
        frame = b"\x00" * 12 + b"\x08\x00" + header + udp
        seconds = int(ts)
        out.append(struct.pack("<IIII", seconds, int((ts - seconds) * 1e6), len(frame), len(frame)) + frame)
    return b"".join(out)


def _checksum(header: bytes) -> int:
    total = sum(struct.unpack(">10H", header))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return (~total) & 0xFFFF


def _flatten(layers, into: dict[str, str]) -> None:
    """Collect every leaf of a tshark -T json layers object as path -> value."""
    for name, value in layers.items():
        if isinstance(value, dict):
            _flatten(value, into)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    _flatten({f"{name}.{k}": v for k, v in item.items()}, into)
                else:
                    into[name] = str(item)
        else:
            into[name] = str(value)


def _find(fields: dict[str, str], needles: tuple[str, ...]) -> str | None:
    for path, value in fields.items():
        path = path.lower()
        if any(needle in path for needle in needles) and value:
            return value
    return None


def summarize(tshark_json: str, freq_mhz: float, seconds: int, datagrams: int) -> dict:
    """Turn tshark's gsmtap JSON into a per-cell, per-identity and SMS summary."""
    try:
        entries = json.loads(tshark_json).get("entry", [])
    except (ValueError, AttributeError):
        entries = []
    channels: Counter[str] = Counter()
    cells: dict[str, dict] = {}
    identities: dict[str, dict] = {}
    sms: list[dict] = []
    for packet in entries:
        fields: dict[str, str] = {}
        _flatten(packet.get("layers", {}), fields)
        arfcn = _find(fields, ("gsmtap.arfcn",))
        kind = _find(fields, ("gsmtap.type", "gsmtap.subtype"))
        if kind is not None and kind.isdigit():
            kind = SUBTYPES.get(int(kind), f"type {kind}")
            if arfcn is not None:
                channels[kind] += 1
        if arfcn is not None:
            cell = cells.setdefault(arfcn, {"arfcn": arfcn})
            for key, needles in (("lac", _LAC), ("ci", _CI), ("mcc", _MCC), ("mnc", _MNC)):
                if key not in cell:
                    value = _find(fields, needles)
                    if value is not None:
                        cell[key] = value
        imsi = _find(fields, _IMSI)
        tmsi = _find(fields, _TMSI)
        if imsi or tmsi:
            key = imsi or tmsi
            identity = identities.setdefault(key, {"imsi": imsi, "tmsi": tmsi})
            for field, needles in (("mcc", _MCC), ("mnc", _MNC)):
                if field not in identity:
                    value = _find(fields, needles)
                    if value is not None:
                        identity[field] = value
        text = _find(fields, _SMS_TEXT)
        if text and len(sms) < 20:
            sms.append({"from": _find(fields, _SMS_FROM), "text": text})
    result = {
        "freq_mhz": freq_mhz,
        "seconds": seconds,
        "datagrams": datagrams,
        "decoded_packets": len(entries),
        "channels": dict(channels.most_common()),
        # Only carriers we actually learned something about, not every ARFCN seen.
        "cells": [cell for cell in cells.values() if len(cell) > 1][:10],
        "identities": list(identities.values())[:50],
        "sms": sms,
    }
    if not datagrams:
        result["note"] = (
            "No gsmtap datagrams received. Check with analyze_signal that a 200 kHz bursty carrier "
            "is at this frequency, and try a longer duration_s: an idle cell says little."
        )
    else:
        result["note"] = (
            "Broadcast (BCCH/CCCH) is unencrypted; SDCCH/TCH/SACCH payloads are A5-scrambled without "
            "the subscriber key (Ki), so dedicated-channel content stays unreadable."
        )
    return result
