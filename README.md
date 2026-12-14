# Tenda BE3600 Mesh for Home Assistant

[![Validate](https://github.com/Dmxsir/tenda-be3600-home-assistant/actions/workflows/validate.yml/badge.svg)](https://github.com/Dmxsir/tenda-be3600-home-assistant/actions/workflows/validate.yml)
[![GitHub release](https://img.shields.io/github/v/release/Dmxsir/tenda-be3600-home-assistant)](https://github.com/Dmxsir/tenda-be3600-home-assistant/releases)
[![HACS](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/)

A local Home Assistant integration for the Tenda ME3 Pro BE3600 mesh system. It polls the router directly on the local network; no cloud account is required.

> [!IMPORTANT]
> This is an independent community project. It is not affiliated with, endorsed by, or supported by Tenda.

## Compatibility

- Tenda ME3 Pro BE3600, internally reported as `MX12V3.0`
- Tested firmware: `V16.03.60.62_multi` and `V16.03.60.67_multi`
- Tested topology: one controller and two Ethernet-backhauled agents
- Validated on Home Assistant Core 2026.7.4 and 2026.12.2; older versions have not been tested

The router API is undocumented and may change in future firmware releases.

## Features

- One Home Assistant device per mesh node, linked to the controller
- WAN and internet connectivity state
- WAN download/upload throughput and connection duration
- System uptime
- Mesh node count and total connected client count
- Per-node online state, connected clients, connection duration, and wired-backhaul state
- Dynamic client device trackers associated with their serving Tenda mesh-node device
- Per-client upload and download bandwidth limits in KB/s; `0` means Unlimited (`64`–`128000` for custom limits)
- **Sync client names** button and `tenda_be3600.sync_client_names` service that write the names Home Assistant knows for each client MAC to the router, keeping the current limits
- Client names that survive restarts: when the router reports a placeholder such as `unknow`, entities keep the last known name instead of falling back to the MAC address
- Redacted diagnostics based on a strict allowlist

All entities, including client trackers, are enabled by default. When upgrading from 0.1.2 or earlier, entities previously disabled by the integration are enabled automatically; entities disabled manually by the user remain disabled.

Each tracker exposes a friendly `mesh_node` attribute. To avoid frequent Device Registry writes, roaming updates this attribute immediately but moves the tracker's device-page association only after the integration is reloaded or Home Assistant restarts.

The integration only writes per-client bandwidth limits and client names through the router's local `setDeviceInfo` API. It does not expose switches, reboot controls, client blocking, or other configuration changes.

### Bandwidth limits

Each client gets an **Upload limit** and a **Download limit** number entity in KB/s, listed under **Configuration** on the page of the mesh node serving that client. `0` means Unlimited; custom limits must be between `64` and `128000`. Setting either value writes both limits for that client, keeping the other one as it is. A limit changed in the router's own web interface appears in Home Assistant within about 10 minutes, the interval at which limits are read.

### Client names

Press **Sync client names** under **Controls** on the controller's device page, or call the service:

```yaml
action: tenda_be3600.sync_client_names
data: {}  # optional: config_entry_id of one mesh; all loaded meshes otherwise
response_variable: result
```

Each client's name is taken, in order, from:

1. a name you gave the client's Tenda tracker entity;
2. another integration's device that lists the client's MAC address as a connection, using the name you gave that device first;
3. the stored name of an earlier sync, or a real name the router reported earlier.

Placeholders (`unknown`, `unknow`, `--`, `n/a`) and names that are only a MAC address are never sent, and clients without a known name are left unchanged. Before writing, the integration reads every client's current limits from the router and sends them back unchanged with the new name; if they cannot be read, nothing is written. The service response, and an `INFO` log line, report how many names were updated, already matched, had no known name, or failed:

```text
Tenda client name sync: 0 updated, 16 unchanged, 19 without a known name, 0 failed
```

The MAC-to-name map is kept in Home Assistant's `.storage` folder (`tenda_be3600.<entry_id>.client_names`), so names survive restarts and router reboots. It is deleted when the integration entry is removed.

## Install with HACS

1. Open HACS in Home Assistant.
2. Select **Integrations**.
3. Open the three-dot menu and choose **Custom repositories**.
4. Add `https://github.com/Dmxsir/tenda-be3600-home-assistant` with category **Integration**.
5. Search for **Tenda BE3600 Mesh** and install it.
6. Restart Home Assistant.
7. Open **Settings → Devices & services → Add integration**, search for **Tenda BE3600 Mesh**, and enter the router host and administrator password.

Use the router's local IP address if `tendawifi.com` does not resolve from Home Assistant.

## Manual installation

Download the versioned ZIP and checksum from the [latest release](https://github.com/Dmxsir/tenda-be3600-home-assistant/releases/latest), verify the SHA-256 checksum, and extract it into the Home Assistant configuration directory. The final path must be:

```text
/config/custom_components/tenda_be3600/
```

Restart Home Assistant, then add the integration from **Settings → Devices & services**.

## How it works

The integration authenticates directly with the router, stores only the uppercase MD5 digest required by the local API, and keeps session tokens and cookies in memory. The digest is password-equivalent and must be protected like the original password. A single coordinator polls safe modules every 30 seconds with a 25-second request timeout, retrying a timed-out data request once before the update fails. Per-client limits (`devQosManage`) are read separately every 10 minutes, or 2 minutes after a failed read; if that read fails, the last known limits are kept and the other entities stay available. An answer without encrypted data is retried once, and a non-zero `errCode` in it triggers one new login. Bandwidth and name changes use the authenticated local API and are not retried after a request timeout because the router may already have applied them.

No telemetry is sent by this integration. Home Assistant may still retain entity history according to your recorder settings. The stored client-name map contains MAC addresses and client names, so treat Home Assistant backups that include `.storage` accordingly.

## Known limitations

- No CPU, memory, temperature, Ethernet port speed, or duplex telemetry is exposed by the known API modules.
- Client RSSI values reported as `0` are treated as unavailable.
- New mesh nodes may require an integration reload before their entities appear.
- A roaming client remains listed under the node selected at the last integration setup until the integration is reloaded; its `mesh_node` attribute remains current.
- Only the model and firmware listed above have been verified.

## Troubleshooting

### Valid password is rejected

- Confirm the same password works in the router web interface.
- Prefer the router IP address over `tendawifi.com`.
- Wait before trying again if the router reports a temporary login lockout. The router exposes a three-attempt limit.
- Make sure another browser or application is not repeatedly replacing the router session.

### Entities are unavailable

- Confirm Home Assistant can reach the router on the local network.
- Reload the integration once after the router or Home Assistant restarts.
- Check that the router firmware has not changed.

Before 0.2.0, a `Missing encrypted response data` error made every entity unavailable for about 30 seconds, recurring every few minutes. It came from the per-client limits module; since 0.2.0 that module is read separately and a failure there only keeps the previous limits.

### Debug logging

Open **Settings → Devices & services → Tenda BE3600 Mesh**, choose **Enable debug logging** from the three-dot menu, reproduce the problem, then choose **Disable** to download the log. Debug logging can also be set in `configuration.yaml`:

```yaml
logger:
  logs:
    custom_components.tenda_be3600: debug
```

Debug lines for an answer without data list only its key names and `errCode`, never values, session tokens, or URLs.

When sharing logs, remove passwords, password digests, cookies, `stok`, `sign`, URLs containing session tokens, IP addresses, MAC addresses, serial numbers, client names, and hostnames. Never attach raw HAR, CFG, or diagnostics files to a public issue.

## Removal

Remove the integration entry from **Settings → Devices & services**; this also deletes its stored client-name map. If installed manually, also delete `/config/custom_components/tenda_be3600` and restart Home Assistant. HACS installations can be removed from HACS.

## Reporting issues

Use the [issue templates](https://github.com/Dmxsir/tenda-be3600-home-assistant/issues/new/choose) and include Home Assistant version, integration version, router model, firmware version, and sanitized error text. Security issues must be reported privately as described in [SECURITY.md](SECURITY.md).

## Roadmap

- Optional per-client throughput and link-rate sensors
- LED, IPTV, and IGMP status
- Dynamic discovery of newly added mesh nodes without a reload
- Additional node, Ethernet port, Wi-Fi channel, channel width, and IPv6 telemetry when safe API captures become available

## Development

```powershell
python -m unittest discover -s tests -p "test_*.py" -v
python -m compileall -q custom_components tests
powershell -File scripts/build_release.ps1
powershell -File scripts/verify_release.ps1
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for contribution and privacy requirements.

## License

[MIT](LICENSE)
