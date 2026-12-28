# sdr-mcp

An [MCP](https://modelcontextprotocol.io/) server that lets an AI client explore the radio bands with
one RTL-SDR dongle (24-1766 MHz, receive only). Streamable HTTP on `:8080/mcp`, bearer token required.

| Tool | What |
|---|---|
| `sdr_status` | Dongle and tuner check, or what is running now |
| `list_bands` | Approximate Norwegian band plan |
| `scan_spectrum` | Sweep a range (`rtl_power`): list of signals plus a spectrum/waterfall image |
| `analyze_signal` | One frequency without hopping (`rtl_sdr`): bandwidth, bursts, envelope, image |
| `decode_ism` | 433/868 MHz sensors (`rtl_433`), grouped per device |
| `decode_gsm` | GSM 900 downlink (`gr-gsm` + `tshark`): cells (MCC/MNC/LAC/CI), IMSI/TMSI, SMS text |

It does not demodulate voice or decode pagers or TETRA. One operation runs at a time; a second
call gets a "busy" error. Cancelling a call in the client stops it and frees the dongle at once. A
client that only loses its connection does not cancel (as MCP specifies): the call then runs until it
is done, a few minutes at most.

| Variable | Default | |
|---|---|---|
| `SDR_MCP_TOKEN` | (required) | At least 32 characters |
| `RTLSDR_SERIAL` | first dongle | USB serial, when several are visible |
| `RTLSDR_PPM` | `0` | Frequency correction |
| `PORT` | `8080` | |

Add it to Claude Code (the token is read from your environment, not stored in the config):

```bash
claude mcp add-json --scope user sdr \
  '{"type":"http","url":"https://sdr-mcp.example/mcp","headers":{"Authorization":"Bearer ${SDR_MCP_TOKEN}"}}'
```

Tests, without a dongle: `bash scripts/smoke-test.sh sdr-mcp`.
