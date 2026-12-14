# Changelog

All notable changes to this project are documented here.

## [Unreleased]

### Changed

- Document the 0.2.0 features in the README: where the per-client limit entities and the **Sync client names** button live, a `tenda_be3600.sync_client_names` service example with the order of name sources and the summary log line, and the stored MAC-to-name map and its privacy impact.
- Describe the separate `devQosManage` read, the retry and new login after an answer without encrypted data, the pre-0.2.0 `Missing encrypted response data` outages, and how to enable debug logging.
- List firmware `V16.03.60.67_multi` and Home Assistant Core 2026.12.2 as tested.

## [0.2.0] - 2026-12-14

### Added

- Per-client upload and download bandwidth limits (number entities, KB/s).
- `tenda_be3600.sync_client_names` service and **Sync client names** button: write the client names Home Assistant knows, by MAC address, to the router with `setDeviceInfo`, keeping each client's current limits. Placeholder names such as `unknown`/`unknow` are never sent. The MAC-to-name map is stored and survives restarts, and is used as the client name when the router reports a placeholder.

### Fixed

- `Missing encrypted response data` no longer makes every entity unavailable: `devQosManage` is read separately every 10 minutes, and a failed read keeps the last known client limits.
- An answer without encrypted data is retried once; a non-zero `errCode` in such an answer is treated as an expired session and triggers one new login. The answer's key names and `errCode` are logged at debug level, never values or session tokens.

## [0.1.6] - 2026-12-12

### Fixed

- Look up the controller device with `async_get_device_by_identifier`, scoped to the config entry, instead of the `async_get_device` call deprecated in Home Assistant 2026.12.

## [0.1.5] - 2026-12-12

### Fixed

- Raise the router request timeout from 10 to 25 seconds and retry a timed-out read-only data request once, so a single slow router answer no longer makes every entity unavailable.
- Include the failure type or HTTP status in connection errors, for example `Router request failed (TimeoutError)`.
- Link mesh satellites to the controller with `via_device_id` on Home Assistant 2026.8 and newer, replacing the deprecated `via_device`; older versions keep `via_device`.

## [0.1.4] - 2026-08-01

### Fixed

- Associate client trackers with the existing Tenda mesh-node device serving each client at setup.
- Expose a privacy-safe `mesh_node` attribute that follows roaming without frequent Device Registry writes.

## [0.1.3] - 2026-08-01

### Changed

- Enable new client device trackers by default.
- Safely enable existing Tenda entities disabled by the integration while preserving entities disabled by the user.

## [0.1.2] - 2026-08-01

### Added

- HACS-compatible repository metadata, documentation, validation, and automated release packaging.
- A local integration brand icon.

### Fixed

- Capture and reuse the router's dynamic authentication cookie.
- Retry one time after an expired HTML login response without reporting a false password error.
- Use Home Assistant's scanner entity base for client trackers while preserving stable MAC-based unique IDs.
- Remove stale foreign device-registry links previously associated with this config entry.

### Security

- Keep session tokens and cookies in memory only.
- Limit diagnostics to an explicit non-identifying allowlist.

[Unreleased]: https://github.com/Dmxsir/tenda-be3600-home-assistant/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/Dmxsir/tenda-be3600-home-assistant/compare/v0.1.6...v0.2.0
[0.1.6]: https://github.com/Dmxsir/tenda-be3600-home-assistant/compare/v0.1.5...v0.1.6
[0.1.5]: https://github.com/Dmxsir/tenda-be3600-home-assistant/compare/v0.1.4...v0.1.5
[0.1.4]: https://github.com/Dmxsir/tenda-be3600-home-assistant/compare/v0.1.3...v0.1.4
[0.1.3]: https://github.com/Dmxsir/tenda-be3600-home-assistant/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/Dmxsir/tenda-be3600-home-assistant/releases/tag/v0.1.2
