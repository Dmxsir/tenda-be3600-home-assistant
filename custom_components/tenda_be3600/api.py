"""Small async client for the local Tenda BE3600 web API."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
import time
from typing import Any
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7

_IV = b"EU5H62G9ICGRNI43"
_MODULES = (
    "meshTopo",
    "wanStatus",
    "deviceListNotNeedRate",
    "systemCfg",
    "apModeStatus",
    "workMode",
    "deviceVersionList",
)
# devQosManage is read on its own, rarely: a failure there must not fail the
# whole snapshot, so the last known per-client limits are kept instead.
_QOS_MODULES = ("devQosManage",)
# Seconds between successful devQosManage reads.
_QOS_REFRESH_INTERVAL = 600
# Seconds before devQosManage is read again after a failed read.
_QOS_RETRY_INTERVAL = 120
_SAFE_NAME = re.compile(r"^[A-Za-z0-9_]+$")
_TOKEN = re.compile(r"^[0-9a-fA-F]{32}$")
_LOGGER = logging.getLogger(__name__)

# Seconds allowed for one router request. The router occasionally takes longer
# than 10 seconds to answer getModules, so allow more time before failing.
REQUEST_TIMEOUT = 25
# Seconds to wait before the single retry of a read-only request that timed out.
_TIMEOUT_RETRY_DELAY = 1
# Seconds to wait before the single retry of a read whose answer had no data.
_MISSING_DATA_RETRY_DELAY = 1
# shortcut: this firmware exposes 128000 KB/s; upgrade when the router exposes
# its QoS maximum through the API.
_MAX_CLIENT_LIMIT_KBPS = 128000


class TendaError(Exception):
    """Base API error."""


class TendaAuthError(TendaError):
    """Authentication failed."""


class TendaLockedError(TendaError):
    """The router has temporarily locked administrator login."""


class TendaConnectionError(TendaError):
    """The router could not be reached."""


class TendaProtocolError(TendaError):
    """The router returned an unexpected response."""


class _SessionExpired(Exception):
    pass


class _RequestTimeout(Exception):
    """A single request attempt timed out; the message is safe to log."""


def hash_password(password: str) -> str:
    """Return the uppercase MD5 form expected by the router."""
    return hashlib.md5(password.encode(), usedforsecurity=False).hexdigest().upper()


class TendaApi:
    """Client using an injected aiohttp-compatible session."""

    def __init__(self, session: Any, host: str, password_digest: str) -> None:
        candidate = host.strip()
        parts = urlsplit(candidate if "://" in candidate else f"http://{candidate}")
        if (
            parts.scheme not in {"http", "https"}
            or not parts.netloc
            or parts.username is not None
            or parts.path not in {"", "/"}
            or parts.query
            or parts.fragment
        ):
            raise ValueError("Invalid router host")
        if not re.fullmatch(r"[0-9A-Fa-f]{32}", password_digest):
            raise ValueError("Invalid password digest")

        self._session = session
        self._base_url = f"{parts.scheme}://{parts.netloc}"
        self._password_digest = password_digest.upper()
        self._stok: str | None = None
        self._sign: str | None = None
        self._cookie: str | None = None
        # Last devQosManage module answer, and when to read it again
        # (time.monotonic seconds).
        self._qos: dict[str, Any] | None = None
        self._qos_next_refresh = 0.0

    async def async_close(self) -> None:
        """Close the owned HTTP session."""
        await self._session.close()

    async def async_login(self) -> None:
        """Authenticate without consuming an attempt while already locked."""
        self._cookie = None
        info = _json_object(
            await self._request(
                "GET", "/goform/loginInfo", params={"rand": time.time_ns()}
            )
        )
        info = info.get("loginInfo", info)
        if not isinstance(info, dict):
            raise TendaProtocolError("Invalid login status response")
        left = _integer(info.get("leftTimes"))
        if _truthy(info.get("isLocked")) or (
            _truthy(info.get("isLimit")) and left is not None and left <= 0
        ):
            raise TendaLockedError("Router login is temporarily locked")

        response = _json_object(
            await self._request(
                "POST",
                "/login/Auth",
                json={"userName": "admin", "password": self._password_digest},
                capture_cookie=True,
            )
        )
        if _integer(response.get("errCode")) != 0:
            raise TendaAuthError("Invalid router credentials")

        sign, stok = response.get("sign"), response.get("stok")
        if (
            not isinstance(sign, str)
            or len(sign.encode()) != 16
            or not isinstance(stok, str)
            or not _TOKEN.fullmatch(stok)
        ):
            raise TendaProtocolError("Invalid login response")
        self._sign, self._stok = sign, stok

    async def async_get_snapshot(self, *, require_qos: bool = False) -> dict[str, Any]:
        """Fetch and normalize one complete read-only snapshot.

        Per-client limits come from devQosManage, which is read separately and
        only every few minutes. When that read fails the last known limits are
        used. With require_qos the limits are read now and a failure raises, for
        callers that write the limits back to the router.
        """
        raw = await self._async_authenticated(
            lambda: self._async_get_modules(_MODULES)
        )
        if require_qos:
            await self._async_authenticated(self._async_read_qos)
        else:
            await self._async_refresh_qos_if_due()
        if self._qos is not None:
            raw = {**raw, "devQosManage": self._qos}
        return parse_snapshot(raw)

    async def _async_refresh_qos_if_due(self) -> None:
        """Read devQosManage when due, keeping the last values when it fails."""
        if time.monotonic() < self._qos_next_refresh:
            return
        try:
            await self._async_read_qos()
        except (TendaError, _SessionExpired) as err:
            # A rejected session is left to the next snapshot, which logs in.
            _LOGGER.debug(
                "Tenda devQosManage read failed (%s); keeping %s client limits",
                str(err) or type(err).__name__,
                "last known" if self._qos is not None else "per-device",
            )

    async def _async_read_qos(self) -> None:
        self._qos_next_refresh = time.monotonic() + _QOS_RETRY_INTERVAL
        raw = await self._async_get_modules(_QOS_MODULES, retry_on_timeout=False)
        qos = raw.get("devQosManage")
        if not isinstance(qos, dict):
            raise TendaProtocolError("Invalid QoS response")
        self._qos = qos
        self._qos_next_refresh = time.monotonic() + _QOS_REFRESH_INTERVAL

    def _remember_client_limits(self, mac: str, upload: int, download: int) -> None:
        """Apply a successful limit change to the cached devQosManage answer."""
        qos_list = self._qos.get("devList") if self._qos is not None else None
        if not isinstance(qos_list, list):
            # Nothing reliable to patch: read the router's values next time.
            self._qos_next_refresh = 0.0
            return
        kept = [
            item
            for item in qos_list
            if not (isinstance(item, dict) and _mac(item.get("mac")) == _mac(mac))
        ]
        if upload or download:
            kept.append(
                {"mac": mac, "upLimit": str(upload), "downLimit": str(download)}
            )
        self._qos = {**self._qos, "devList": kept}

    async def _async_authenticated(self, call: Any) -> Any:
        """Run one authenticated call, logging in again once if needed."""
        if not self._stok or not self._sign:
            await self.async_login()

        for attempt in range(2):
            try:
                return await call()
            except _SessionExpired:
                self._stok = self._sign = self._cookie = None
                if attempt:
                    raise TendaProtocolError(
                        "Router rejected authenticated session"
                    ) from None
                await self.async_login()
        raise AssertionError("unreachable")

    async def async_set_client_bandwidth(
        self,
        mac: str,
        upload_kbps: int | float,
        download_kbps: int | float,
        hostname: str | None = None,
    ) -> None:
        """Set one client's upload and download limits in KB/s."""
        normalized_mac = _mac(mac)
        if not normalized_mac or len(
            re.sub(r"[^0-9A-Fa-f]", "", normalized_mac)
        ) != 12:
            raise ValueError("Invalid client MAC address")
        upload = _validate_limit(upload_kbps)
        download = _validate_limit(download_kbps)
        device_info = {
            "mac": normalized_mac.upper(),
            "upLimit": str(upload),
            "downLimit": str(download),
            "controlEn": bool(upload or download),
        }
        if hostname and hostname.strip().lower() not in {
            "unknown",
            "unknow",
            "--",
            "n/a",
        }:
            device_info["hostname"] = hostname.strip()
        payload = {"setDeviceInfo": device_info}
        await self._async_authenticated(lambda: self._async_set_modules(payload))
        self._remember_client_limits(device_info["mac"], upload, download)

    async def _async_get_modules(
        self, modules: tuple[str, ...], *, retry_on_timeout: bool = True
    ) -> dict[str, Any]:
        if not self._stok or not self._sign:
            raise _SessionExpired
        if not all(_SAFE_NAME.fullmatch(module) for module in modules):
            raise ValueError("Invalid module name")

        for attempt in range(2):
            text = await self._request(
                "GET",
                f"/;stok={self._stok}/goform/getModules",
                params={
                    "rand": time.time_ns(),
                    "modules": ",".join(modules),
                    "timerRefresh": 1,
                },
                retry_on_timeout=retry_on_timeout,
            )
            if _is_html(text):
                raise _SessionExpired
            wrapped = _json_object(text)
            data = wrapped.get("data")
            if isinstance(data, str):
                return _decrypt_data(data, self._sign)
            err_code = _log_missing_data("getModules", modules, wrapped, attempt)
            if _session_rejected(err_code):
                raise _SessionExpired
            if not attempt:
                await asyncio.sleep(_MISSING_DATA_RETRY_DELAY)
        raise TendaProtocolError("Missing encrypted response data")

    async def _async_set_modules(self, payload: dict[str, Any]) -> None:
        if not self._stok or not self._sign:
            raise _SessionExpired
        text = await self._request(
            "POST",
            f"/;stok={self._stok}/goform/setModules",
            params={"modules": "setDeviceInfo"},
            json={"data": _encrypt_data(payload, self._sign)},
        )
        if _is_html(text):
            raise _SessionExpired
        wrapped = _json_object(text)
        data = wrapped.get("data")
        if not isinstance(data, str):
            # A write is never repeated: the router may already have applied it.
            err_code = _log_missing_data("setModules", ("setDeviceInfo",), wrapped, 0)
            if _session_rejected(err_code):
                raise _SessionExpired
            raise TendaProtocolError("Missing encrypted response data")
        response = _decrypt_data(data, self._sign)
        if _integer(response.get("errCode")) != 0:
            raise TendaProtocolError("Router rejected client settings")

    async def _request(
        self,
        method: str,
        path: str,
        *,
        retry_on_timeout: bool = False,
        **kwargs: Any,
    ) -> str:
        endpoint = path.partition("?")[0].rsplit("/", 1)[-1]
        attempts = 2 if retry_on_timeout else 1
        for attempt in range(1, attempts + 1):
            try:
                return await self._request_once(method, path, endpoint, dict(kwargs))
            except _RequestTimeout as err:
                if attempt == attempts:
                    raise TendaConnectionError(str(err)) from None
                _LOGGER.debug(
                    "Tenda %s request timed out; retrying once (%s)", endpoint, err
                )
                await asyncio.sleep(_TIMEOUT_RETRY_DELAY)
        raise AssertionError("unreachable")

    async def _request_once(
        self, method: str, path: str, endpoint: str, kwargs: dict[str, Any]
    ) -> str:
        capture_cookie = kwargs.pop("capture_cookie", False)
        kwargs.setdefault("timeout", REQUEST_TIMEOUT)
        headers = {
            "Accept-Encoding": "identity",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": f"{self._base_url}/index.html",
        }
        if path.startswith("/;stok=") and self._cookie:
            headers["Cookie"] = self._cookie
        kwargs.setdefault("headers", headers)
        try:
            response = await self._session.request(
                method, f"{self._base_url}{path}", **kwargs
            )
        except Exception as err:
            error_type = type(err).__name__
            _LOGGER.debug("Tenda %s request failed (%s)", endpoint, error_type)
            # Do not chain the underlying exception: it may contain the stok URL.
            # Only the exception type name is reported, never its message.
            message = f"Router request failed ({error_type})"
            if isinstance(err, TimeoutError):
                raise _RequestTimeout(message) from None
            raise TendaConnectionError(message) from None
        try:
            if response.status >= 400:
                raise TendaConnectionError(
                    f"Router request failed (HTTP {response.status})"
                )
            text = await response.text()
            if capture_cookie and (
                raw_cookie := response.headers.get("Set-Cookie")
            ):
                cookie = raw_cookie.partition(";")[0].strip()
                if cookie.startswith("_:USERNAME:_="):
                    self._cookie = cookie
            return text
        except TendaError:
            raise
        except Exception as err:
            error_type = type(err).__name__
            _LOGGER.debug("Tenda %s response read failed (%s)", endpoint, error_type)
            message = f"Router response could not be read ({error_type})"
            if isinstance(err, TimeoutError):
                raise _RequestTimeout(message) from None
            raise TendaConnectionError(message) from None
        finally:
            response.release()


def _log_missing_data(
    endpoint: str, modules: tuple[str, ...], wrapped: dict[str, Any], attempt: int
) -> int | None:
    """Log the shape of an answer without data; return its errCode.

    Only key names that look like plain field names and the numeric errCode are
    logged, never values, tokens or URLs.
    """
    keys = sorted(
        key
        for key in wrapped
        if isinstance(key, str)
        and len(key) <= 32
        and _SAFE_NAME.fullmatch(key)
        and not _TOKEN.fullmatch(key)
    )
    err_code = _integer(wrapped.get("errCode"))
    _LOGGER.debug(
        "Tenda %s answer without encrypted data (modules=%s, attempt=%d, "
        "keys=%s, errCode=%s)",
        endpoint,
        ",".join(modules),
        attempt + 1,
        keys,
        err_code if err_code is not None else "absent",
    )
    return err_code


def _session_rejected(err_code: int | None) -> bool:
    """Whether an answer without data reports an error rather than a hiccup.

    An authenticated request whose answer has no data but a non-zero errCode is
    treated as a rejected session: the caller logs in once and tries again.
    """
    return err_code is not None and err_code != 0


def _decrypt_data(encoded: str, sign: str) -> dict[str, Any]:
    try:
        ciphertext = base64.b64decode(encoded, validate=True)
        decryptor = Cipher(algorithms.AES(sign.encode()), modes.CBC(_IV)).decryptor()
        padded = decryptor.update(ciphertext) + decryptor.finalize()
        unpadder = PKCS7(128).unpadder()
        clear = unpadder.update(padded) + unpadder.finalize()
        value = json.loads(clear.decode())
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
        raise TendaProtocolError("Invalid encrypted response") from None
    if not isinstance(value, dict):
        raise TendaProtocolError("Invalid decrypted response")
    return value


def _encrypt_data(value: dict[str, Any], sign: str) -> str:
    """Encrypt a request payload; retained for future setModules calls."""
    padder = PKCS7(128).padder()
    clear = json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()
    padded = padder.update(clear) + padder.finalize()
    encryptor = Cipher(algorithms.AES(sign.encode()), modes.CBC(_IV)).encryptor()
    return base64.b64encode(encryptor.update(padded) + encryptor.finalize()).decode()


def parse_snapshot(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize the HAR-derived module response into stable plain dictionaries."""
    system_raw = _mapping(raw.get("systemCfg"))
    wan_raw = _mapping(raw.get("wanStatus"))
    access_raw = _mapping(raw.get("apModeStatus"))
    work_raw = _mapping(raw.get("workMode"))

    system = {
        "uptime": _integer(system_raw.get("runTime")),
        "model": _text(system_raw.get("productName")),
        "software_version": _text(system_raw.get("softVersion")),
        "hardware_version": _text(system_raw.get("hardVersion")),
        "work_mode": _text(work_raw.get("workMode")),
    }
    wan = {
        "connected": _truthy(wan_raw.get("connectStatus")),
        "internet": _truthy(access_raw.get("isInternet")),
        "download_mbps": _rate_mbps(wan_raw.get("wanDownSpeed")),
        "upload_mbps": _rate_mbps(wan_raw.get("wanUpSpeed")),
        "connection_duration": _integer(wan_raw.get("connectTime")),
        "type": _text(wan_raw.get("wanType")),
    }

    groups = raw.get("deviceList")
    if not isinstance(groups, list):
        groups = raw.get("deviceListNotNeedRate")
    groups = groups if isinstance(groups, list) else []
    groups_by_sn = {
        str(group.get("sn")): group
        for group in groups
        if isinstance(group, dict) and group.get("sn") is not None
    }

    versions = raw.get("deviceVersionList")
    if isinstance(versions, dict):
        versions = next(
            (
                versions[key]
                for key in ("list", "deviceList", "versionList")
                if isinstance(versions.get(key), list)
            ),
            [],
        )
    versions_by_sn = (
        {
            str(item.get("sn")): item
            for item in versions
            if isinstance(item, dict) and item.get("sn") is not None
        }
        if isinstance(versions, list)
        else {}
    )

    qos_raw = _mapping(raw.get("devQosManage"))
    qos_list = qos_raw.get("devList")
    qos_by_mac: dict[str, dict[str, Any]] = {}
    qos_available = isinstance(qos_list, list)
    if qos_available:
        for item in qos_list:
            if isinstance(item, dict) and (qos_mac := _mac(item.get("mac"))):
                qos_by_mac[qos_mac] = item

    nodes: list[dict[str, Any]] = []

    def walk(value: Any) -> None:
        if not isinstance(value, dict):
            return
        sn = _text(value.get("sn"))
        group = groups_by_sn.get(sn, {})
        version = versions_by_sn.get(sn, {})
        status = _text(value.get("connectStatus"))
        nodes.append(
            {
                "sn": sn,
                "mac": _mac(value.get("nodeMac")),
                "name": _text(value.get("nodeName") or group.get("nodeName")),
                "model": _text(value.get("devModel") or group.get("devModel")),
                "node_type": _text(value.get("nodeType") or group.get("nodeType")),
                "online": _node_online(status),
                "status": status,
                "connection_type": _text(value.get("connectType")),
                "connection_duration": _integer(value.get("connectTime")),
                "client_count": _integer(value.get("clientNum")),
                "firmware": _text(version.get("currentVersion")),
                "hardware_version": _text(version.get("hardVersion")),
            }
        )
        children = value.get("childNode")
        if isinstance(children, list):
            for child in children:
                walk(child)

    topology = raw.get("meshTopo")
    if isinstance(topology, list):
        for root in topology:
            walk(root)
    else:
        walk(topology)

    clients_by_mac: dict[str, dict[str, Any]] = {}
    for group in groups:
        if not isinstance(group, dict):
            continue
        group_sn = _text(group.get("sn"))
        for list_name in ("onlineList", "offlineList", "guestList"):
            entries = group.get(list_name)
            if not isinstance(entries, list):
                continue
            for item in entries:
                if not isinstance(item, dict):
                    continue
                mac = _mac(item.get("mac"))
                if not mac:
                    continue
                qos = qos_by_mac.get(mac, {})
                limits = qos if qos_available else item
                control_en = bool(qos) if qos_available else _truthy(
                    item.get("controlEn")
                )
                access_node = _mapping(item.get("accessNode"))
                connected = list_name != "offlineList" and not _truthy(
                    item.get("offline")
                )
                client = {
                    "mac": mac,
                    "hostname": _text(item.get("hostname")),
                    "ip": _text(item.get("ip")),
                    "connected": connected,
                    "node_sn": _text(access_node.get("sn")) or group_sn,
                    "connection_type": _text(item.get("connectType")),
                    "connection_duration": _integer(item.get("connectTime")),
                    "rssi": _rssi(item.get("rssi")),
                    "upload_kbps": _number(item.get("upSpeed")),
                    "download_kbps": _number(item.get("downSpeed")),
                    "upload_limit_kbps": _client_limit(
                        limits.get("upLimit"), control_en
                    ),
                    "download_limit_kbps": _client_limit(
                        limits.get("downLimit"), control_en
                    ),
                    "bandwidth_control": control_en,
                    "link_rate_mbps": _number(item.get("deviceRate")),
                    "wifi_generation": _integer(item.get("wifiGen")),
                    "guest": list_name == "guestList",
                }
                previous = clients_by_mac.get(mac)
                if previous is None or connected and not previous["connected"]:
                    clients_by_mac[mac] = client

    connected_per_node: dict[str, int] = {}
    for client in clients_by_mac.values():
        if client["connected"] and client["node_sn"]:
            connected_per_node[client["node_sn"]] = (
                connected_per_node.get(client["node_sn"], 0) + 1
            )
    for node in nodes:
        if node["client_count"] is None:
            node["client_count"] = connected_per_node.get(node["sn"], 0)

    return {
        "system": system,
        "wan": wan,
        "nodes": nodes,
        "clients": list(clients_by_mac.values()),
    }


def _json_object(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        raise TendaProtocolError("Invalid JSON response") from None
    if not isinstance(value, dict):
        raise TendaProtocolError("Invalid JSON response")
    return value


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str | None:
    return str(value) if value is not None and str(value) != "" else None


def _number(value: Any) -> int | float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return int(number) if number.is_integer() else number


def _client_limit(value: Any, enabled: Any) -> int:
    """Normalize the router's per-client limit, where zero means unlimited."""
    if not _truthy(enabled):
        return 0
    number = _integer(value)
    return max(0, min(_MAX_CLIENT_LIMIT_KBPS, number or 0))


def _validate_limit(value: int | float) -> int:
    if isinstance(value, bool) or not float(value).is_integer():
        raise ValueError("Client bandwidth limits must be whole KB/s values")
    limit = int(value)
    if 0 < limit < 64:
        raise ValueError("Client bandwidth limit must be 0 or at least 64 KB/s")
    if not 0 <= limit <= _MAX_CLIENT_LIMIT_KBPS:
        raise ValueError("Client bandwidth limit is out of range")
    return limit


def _integer(value: Any) -> int | None:
    number = _number(value)
    return int(number) if number is not None else None


def _rate_mbps(value: Any) -> float | None:
    number = _number(value)
    return round(float(number) / 128, 3) if number is not None else None


def _rssi(value: Any) -> int | None:
    number = _integer(value)
    return number if number not in {None, 0} else None


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
        "up",
        "online",
        "connected",
        "good",
        "normal",
        "success",
    }


def _node_online(value: Any) -> bool:
    """The UI treats good, normal and poor links as online."""
    status = str(value).strip().lower() if value is not None else ""
    return bool(status) and status not in {"0", "false", "offline", "disconnected"}


def _mac(value: Any) -> str | None:
    if value is None:
        return None
    compact = re.sub(r"[^0-9A-Fa-f]", "", str(value))
    if len(compact) == 12:
        return ":".join(compact[index : index + 2] for index in range(0, 12, 2)).lower()
    return str(value).strip().lower() or None


def _is_html(text: str) -> bool:
    start = text.lstrip().lower()
    return start.startswith("<!doctype html") or start.startswith("<html")
