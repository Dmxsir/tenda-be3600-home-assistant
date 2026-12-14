"""Sanitized checks for the local Tenda API client."""

from __future__ import annotations

import json
import importlib.util
from pathlib import Path
import unittest

_SPEC = importlib.util.spec_from_file_location(
    "tenda_api", Path(__file__).parents[1] / "custom_components/tenda_be3600/api.py"
)
assert _SPEC and _SPEC.loader
_API = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_API)
_API._TIMEOUT_RETRY_DELAY = 0
_API._MISSING_DATA_RETRY_DELAY = 0
TendaApi = _API.TendaApi
TendaConnectionError = _API.TendaConnectionError
TendaLockedError = _API.TendaLockedError
TendaProtocolError = _API.TendaProtocolError
_decrypt_data = _API._decrypt_data
_encrypt_data = _API._encrypt_data
hash_password = _API.hash_password

SIGN = "0123456789ABCDEF"
TOKEN = "a" * 32


class Response:
    def __init__(
        self, body: str, status: int = 200, headers: dict[str, str] | None = None
    ) -> None:
        self.body, self.status, self.headers = body, status, headers or {}

    async def text(self) -> str:
        return self.body

    def release(self) -> None:
        pass


class Session:
    def __init__(self, responses: list[Response]) -> None:
        self.responses = responses
        self.requests: list[tuple[str, str, dict]] = []

    async def request(self, method: str, url: str, **kwargs):
        self.requests.append((method, url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


def encrypted(raw: dict, sign: str = SIGN) -> Response:
    return Response(json.dumps({"data": _encrypt_data(raw, sign)}))


def fixture() -> dict:
    return {
        "systemCfg": {
            "productName": "Test Mesh",
            "runTime": "3600",
            "softVersion": "V0.test",
            "hardVersion": "test-hw",
        },
        "workMode": {"workMode": "router"},
        "wanStatus": {
            "connectStatus": "connected",
            "wanDownSpeed": "256",
            "wanUpSpeed": 128,
            "connectTime": "60",
            "wanType": "dhcp",
        },
        "apModeStatus": {"isInternet": 1},
        "meshTopo": {
            "sn": "NODE-A",
            "nodeMac": "02-00-00-00-00-01",
            "nodeName": "Main",
            "nodeType": "controller",
            "devModel": "TEST",
            "connectStatus": "good",
            "connectType": "unknow",
            "connectTime": "900",
            "clientNum": 1,
            "childNode": [
                {
                    "sn": "NODE-B",
                    "nodeMac": "02-00-00-00-00-02",
                    "nodeName": "Agent",
                    "nodeType": "agent",
                    "devModel": "TEST",
                    "connectStatus": "poor",
                    "connectType": "wire",
                    "connectTime": 800,
                    "clientNum": 1,
                    "childNode": [],
                }
            ],
        },
        # Deliberately reversed: joins must use SN, never list position.
        "deviceList": [
            {
                "sn": "NODE-B",
                "onlineList": [
                    {
                        "mac": "02-10-00-00-00-02",
                        "hostname": "client-b",
                        "ip": "192.0.2.22",
                        "offline": 0,
                        "connectType": "5G",
                        "rssi": "0",
                        "upSpeed": 4,
                        "downSpeed": 8,
                        "upLimit": "0",
                        "downLimit": "0",
                        "controlEn": False,
                        "deviceRate": 1201,
                        "wifiGen": 7,
                    }
                ],
                "offlineList": [],
                "guestList": [],
            },
            {
                "sn": "NODE-A",
                "onlineList": [
                    {
                        "mac": "02-10-00-00-00-01",
                        "hostname": "client-a",
                        "ip": "192.0.2.21",
                        "offline": 0,
                        "connectType": "wire",
                        "upLimit": "256",
                        "downLimit": "64",
                        "controlEn": True,
                        "accessNode": {"sn": "NODE-A"},
                    }
                ],
                "offlineList": [],
                "guestList": [],
            },
        ],
        "deviceVersionList": [
            {"sn": "NODE-B", "currentVersion": "B.1"},
            {"sn": "NODE-A", "currentVersion": "A.1"},
        ],
    }


def qos_fixture() -> dict:
    return {
        "devQosManage": {
            "devList": [
                {
                    "mac": "02:10:00:00:00:02",
                    "upLimit": "128",
                    "downLimit": "64",
                }
            ]
        }
    }


def login_responses() -> list[Response]:
    return [
        Response(json.dumps({"isLocked": False, "leftTimes": 3})),
        Response(
            json.dumps({"errCode": 0, "sign": SIGN, "stok": TOKEN}),
            headers={"Set-Cookie": "_:USERNAME:_=test-session; path=/"},
        ),
    ]


def no_data(**fields) -> Response:
    return Response(json.dumps(fields))


def logged_in_api(responses: list) -> tuple[TendaApi, Session]:
    session = Session(responses)
    api = TendaApi(session, "192.0.2.1", hash_password("test"))
    api._sign, api._stok = SIGN, TOKEN
    return api, session


def module_requests(session: Session) -> list[str]:
    return [
        kwargs["params"]["modules"]
        for _, url, kwargs in session.requests
        if "/goform/getModules" in url
    ]


def client(snapshot: dict, hostname: str) -> dict:
    return next(item for item in snapshot["clients"] if item["hostname"] == hostname)


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_login_decrypt_and_normalize(self) -> None:
        session = Session(
            [
                Response(json.dumps({"isLocked": False, "leftTimes": 3})),
                Response(
                    json.dumps({"errCode": 0, "sign": SIGN, "stok": TOKEN}),
                    headers={
                        "Set-Cookie": "_:USERNAME:_=opaque-test-value; path=/; httponly"
                    },
                ),
                encrypted(fixture()),
                encrypted(qos_fixture()),
            ]
        )
        digest = hash_password("test-password")
        api = TendaApi(session, "192.0.2.1", digest)
        snapshot = await api.async_get_snapshot()

        self.assertEqual(digest, digest.upper())
        self.assertEqual(session.requests[0][2]["timeout"], 25)
        self.assertEqual(session.requests[1][2]["json"]["password"], digest)
        self.assertIn(f"/;stok={TOKEN}/goform/getModules", session.requests[2][1])
        self.assertEqual(
            session.requests[2][2]["headers"],
            {
                "Accept-Encoding": "identity",
                "Accept-Language": "en-US,en;q=0.9",
                "Cookie": "_:USERNAME:_=opaque-test-value",
                "Referer": "http://192.0.2.1/index.html",
            },
        )
        self.assertEqual(snapshot["wan"]["download_mbps"], 2.0)
        self.assertEqual(snapshot["wan"]["upload_mbps"], 1.0)
        self.assertEqual(
            [node["sn"] for node in snapshot["nodes"]], ["NODE-A", "NODE-B"]
        )
        self.assertEqual(snapshot["nodes"][1]["firmware"], "B.1")
        self.assertTrue(snapshot["nodes"][1]["online"])
        client_b = next(
            client
            for client in snapshot["clients"]
            if client["hostname"] == "client-b"
        )
        self.assertEqual(client_b["node_sn"], "NODE-B")
        self.assertIsNone(client_b["rssi"])
        self.assertEqual(client_b["upload_limit_kbps"], 128)
        self.assertEqual(client_b["download_limit_kbps"], 64)
        self.assertTrue(client_b["bandwidth_control"])
        self.assertNotIn("devQosManage", session.requests[2][2]["params"]["modules"])
        self.assertEqual(session.requests[3][2]["params"]["modules"], "devQosManage")
        client_a = next(
            client
            for client in snapshot["clients"]
            if client["hostname"] == "client-a"
        )
        self.assertEqual(client_a["upload_limit_kbps"], 0)
        self.assertEqual(client_a["download_limit_kbps"], 0)
        self.assertFalse(client_a["bandwidth_control"])

    async def test_set_client_bandwidth_posts_encrypted_module(self) -> None:
        session = Session([encrypted({"errCode": 0})])
        api = TendaApi(session, "192.0.2.1", hash_password("test"))
        api._sign, api._stok, api._cookie = SIGN, TOKEN, "_:USERNAME:_=test-session"

        await api.async_set_client_bandwidth(
            "02:10:00:00:00:01", 128, 0, "client-a"
        )

        method, url, kwargs = session.requests[0]
        self.assertEqual(method, "POST")
        self.assertIn(f"/;stok={TOKEN}/goform/setModules", url)
        self.assertEqual(kwargs["params"], {"modules": "setDeviceInfo"})
        self.assertEqual(
            _decrypt_data(kwargs["json"]["data"], SIGN),
            {
                "setDeviceInfo": {
                    "mac": "02:10:00:00:00:01",
                    "upLimit": "128",
                    "downLimit": "0",
                    "controlEn": True,
                    "hostname": "client-a",
                }
            },
        )
        self.assertEqual(kwargs["headers"]["Cookie"], "_:USERNAME:_=test-session")

    async def test_set_client_bandwidth_validates_limit(self) -> None:
        session = Session([])
        api = TendaApi(session, "192.0.2.1", hash_password("test"))
        api._sign, api._stok = SIGN, TOKEN

        with self.assertRaises(ValueError):
            await api.async_set_client_bandwidth("02:10:00:00:00:01", 1000000, 0)
        with self.assertRaises(ValueError):
            await api.async_set_client_bandwidth("02:10:00:00:00:01", 1, 0)
        self.assertEqual(session.requests, [])

    async def test_set_client_bandwidth_disables_zero_rule(self) -> None:
        session = Session([encrypted({"errCode": 0})])
        api = TendaApi(session, "192.0.2.1", hash_password("test"))
        api._sign, api._stok = SIGN, TOKEN

        await api.async_set_client_bandwidth("02:10:00:00:00:01", 0, 0)

        self.assertEqual(
            _decrypt_data(session.requests[0][2]["json"]["data"], SIGN),
            {
                "setDeviceInfo": {
                    "mac": "02:10:00:00:00:01",
                    "upLimit": "0",
                    "downLimit": "0",
                    "controlEn": False,
                }
            },
        )

    async def test_expired_html_reauthenticates_once(self) -> None:
        login = lambda: [
            Response(json.dumps({"isLocked": False, "leftTimes": 3})),
            Response(
                json.dumps({"errCode": 0, "sign": SIGN, "stok": TOKEN}),
                headers={"Set-Cookie": "_:USERNAME:_=test-session; path=/"},
            ),
        ]
        session = Session(
            login()
            + [Response("<!DOCTYPE html><html></html>")]
            + login()
            + [encrypted(fixture()), encrypted(qos_fixture())]
        )
        snapshot = await TendaApi(
            session, "http://192.0.2.1", hash_password("test")
        ).async_get_snapshot()
        self.assertEqual(snapshot["system"]["uptime"], 3600)
        self.assertEqual(
            sum(url.endswith("/login/Auth") for _, url, _ in session.requests), 2
        )

    async def test_lockout_prevents_password_attempt(self) -> None:
        session = Session([Response(json.dumps({"isLocked": True, "leftTimes": 0}))])
        with self.assertRaises(TendaLockedError):
            await TendaApi(session, "192.0.2.1", hash_password("test")).async_login()
        self.assertEqual(len(session.requests), 1)

    async def test_repeated_session_expiry_is_not_bad_password(self) -> None:
        login = lambda: [
            Response(json.dumps({"isLocked": False, "leftTimes": 3})),
            Response(
                json.dumps({"errCode": 0, "sign": SIGN, "stok": TOKEN}),
                headers={"Set-Cookie": "_:USERNAME:_=test-session; path=/"},
            ),
        ]
        session = Session(
            login()
            + [Response("<!DOCTYPE html><html></html>")]
            + login()
            + [Response("<!DOCTYPE html><html></html>")]
        )
        with self.assertRaises(TendaProtocolError):
            await TendaApi(session, "192.0.2.1", hash_password("test")).async_get_snapshot()

    async def test_get_modules_timeout_is_retried_once(self) -> None:
        session = Session(
            [
                Response(json.dumps({"isLocked": False, "leftTimes": 3})),
                Response(json.dumps({"errCode": 0, "sign": SIGN, "stok": TOKEN})),
                TimeoutError(),
                encrypted(fixture()),
                encrypted(qos_fixture()),
            ]
        )
        snapshot = await TendaApi(
            session, "192.0.2.1", hash_password("test")
        ).async_get_snapshot()

        self.assertEqual(snapshot["system"]["uptime"], 3600)
        module_requests = [
            kwargs for _, url, kwargs in session.requests if "/goform/getModules" in url
        ]
        self.assertEqual(len(module_requests), 3)
        self.assertEqual(module_requests[2]["params"]["modules"], "devQosManage")
        self.assertTrue(all(kwargs["timeout"] == 25 for kwargs in module_requests))

    async def test_repeated_timeout_reports_error_type(self) -> None:
        session = Session(
            [
                Response(json.dumps({"isLocked": False, "leftTimes": 3})),
                Response(json.dumps({"errCode": 0, "sign": SIGN, "stok": TOKEN})),
                TimeoutError(),
                TimeoutError(),
            ]
        )
        with self.assertRaises(TendaConnectionError) as ctx:
            await TendaApi(session, "192.0.2.1", hash_password("test")).async_get_snapshot()

        self.assertEqual(str(ctx.exception), "Router request failed (TimeoutError)")
        self.assertNotIn(TOKEN, str(ctx.exception))
        self.assertEqual(len(session.requests), 4)

    async def test_http_error_reports_status_without_retry(self) -> None:
        session = Session(
            [
                Response(json.dumps({"isLocked": False, "leftTimes": 3})),
                Response(json.dumps({"errCode": 0, "sign": SIGN, "stok": TOKEN})),
                Response("", status=503),
            ]
        )
        with self.assertRaises(TendaConnectionError) as ctx:
            await TendaApi(session, "192.0.2.1", hash_password("test")).async_get_snapshot()

        self.assertEqual(str(ctx.exception), "Router request failed (HTTP 503)")
        self.assertEqual(len(session.requests), 3)

    async def test_login_timeout_is_not_retried(self) -> None:
        session = Session([TimeoutError()])
        with self.assertRaises(TendaConnectionError) as ctx:
            await TendaApi(session, "192.0.2.1", hash_password("test")).async_login()

        self.assertEqual(str(ctx.exception), "Router request failed (TimeoutError)")
        self.assertEqual(len(session.requests), 1)

    async def test_connection_error_reports_type_without_retry(self) -> None:
        session = Session(
            [
                Response(json.dumps({"isLocked": False, "leftTimes": 3})),
                Response(json.dumps({"errCode": 0, "sign": SIGN, "stok": TOKEN})),
                ConnectionResetError(f"synthetic /;stok={TOKEN}/goform/getModules"),
            ]
        )
        with self.assertRaises(TendaConnectionError) as ctx:
            await TendaApi(session, "192.0.2.1", hash_password("test")).async_get_snapshot()

        self.assertEqual(
            str(ctx.exception), "Router request failed (ConnectionResetError)"
        )
        self.assertNotIn(TOKEN, str(ctx.exception))
        self.assertEqual(len(session.requests), 3)



class MissingDataTests(unittest.IsolatedAsyncioTestCase):
    async def test_answer_without_data_is_retried_once_and_logged_safely(self) -> None:
        api, session = logged_in_api(
            [
                no_data(errCode=0, extra="value-not-logged"),
                encrypted(fixture()),
                encrypted(qos_fixture()),
            ]
        )
        with self.assertLogs(_API._LOGGER, level="DEBUG") as logs:
            snapshot = await api.async_get_snapshot()

        self.assertEqual(snapshot["system"]["uptime"], 3600)
        self.assertEqual(len(module_requests(session)), 3)
        output = "\n".join(logs.output)
        self.assertIn("keys=['errCode', 'extra']", output)
        self.assertIn("errCode=0", output)
        self.assertNotIn(TOKEN, output)
        self.assertNotIn("value-not-logged", output)

    async def test_repeated_answer_without_data_fails_after_one_retry(self) -> None:
        api, session = logged_in_api([no_data(), no_data()])
        with self.assertRaises(TendaProtocolError) as ctx:
            await api.async_get_snapshot()

        self.assertEqual(str(ctx.exception), "Missing encrypted response data")
        self.assertEqual(len(session.requests), 2)

    async def test_error_code_without_data_logs_in_again(self) -> None:
        api, session = logged_in_api(
            [no_data(errCode=1001)]
            + login_responses()
            + [encrypted(fixture()), encrypted(qos_fixture())]
        )
        snapshot = await api.async_get_snapshot()

        self.assertEqual(snapshot["system"]["uptime"], 3600)
        self.assertEqual(
            sum(url.endswith("/login/Auth") for _, url, _ in session.requests), 1
        )

    async def test_repeated_error_code_reports_rejected_session(self) -> None:
        api, _ = logged_in_api(
            [no_data(errCode=1001)] + login_responses() + [no_data(errCode=1001)]
        )
        with self.assertRaises(TendaProtocolError) as ctx:
            await api.async_get_snapshot()
        self.assertEqual(str(ctx.exception), "Router rejected authenticated session")


class QosRefreshTests(unittest.IsolatedAsyncioTestCase):
    async def test_qos_is_read_rarely(self) -> None:
        api, session = logged_in_api(
            [encrypted(fixture()), encrypted(qos_fixture()), encrypted(fixture())]
        )
        await api.async_get_snapshot()
        snapshot = await api.async_get_snapshot()

        self.assertEqual(
            [modules.count("devQosManage") for modules in module_requests(session)],
            [0, 1, 0],
        )
        self.assertEqual(client(snapshot, "client-b")["upload_limit_kbps"], 128)

    async def test_failed_qos_read_keeps_last_limits(self) -> None:
        api, session = logged_in_api(
            [
                encrypted(fixture()),
                encrypted(qos_fixture()),
                encrypted(fixture()),
                no_data(),
                no_data(),
            ]
        )
        await api.async_get_snapshot()
        api._qos_next_refresh = 0
        snapshot = await api.async_get_snapshot()

        self.assertEqual(len(module_requests(session)), 5)
        self.assertEqual(client(snapshot, "client-b")["upload_limit_kbps"], 128)
        self.assertEqual(client(snapshot, "client-b")["download_limit_kbps"], 64)
        self.assertGreater(api._qos_next_refresh, 0)

    async def test_first_qos_failure_uses_device_list_limits(self) -> None:
        api, session = logged_in_api([encrypted(fixture()), TimeoutError()])
        snapshot = await api.async_get_snapshot()

        # The rare QoS read is not retried after a timeout.
        self.assertEqual(len(session.requests), 2)
        self.assertEqual(client(snapshot, "client-a")["upload_limit_kbps"], 256)
        self.assertTrue(client(snapshot, "client-a")["bandwidth_control"])

    async def test_required_qos_read_raises(self) -> None:
        api, _ = logged_in_api([encrypted(fixture()), no_data(), no_data()])
        with self.assertRaises(TendaProtocolError):
            await api.async_get_snapshot(require_qos=True)

    async def test_required_qos_read_ignores_schedule(self) -> None:
        api, session = logged_in_api(
            [
                encrypted(fixture()),
                encrypted(qos_fixture()),
                encrypted(fixture()),
                encrypted({"devQosManage": {"devList": []}}),
            ]
        )
        await api.async_get_snapshot()
        snapshot = await api.async_get_snapshot(require_qos=True)

        self.assertEqual(len(module_requests(session)), 4)
        self.assertEqual(client(snapshot, "client-b")["upload_limit_kbps"], 0)

    async def test_limit_change_updates_cached_qos(self) -> None:
        api, _ = logged_in_api(
            [
                encrypted(fixture()),
                encrypted(qos_fixture()),
                encrypted({"errCode": 0}),
                encrypted(fixture()),
                encrypted({"errCode": 0}),
                encrypted(fixture()),
            ]
        )
        await api.async_get_snapshot()
        await api.async_set_client_bandwidth("02:10:00:00:00:01", 512, 256)
        snapshot = await api.async_get_snapshot()
        self.assertEqual(client(snapshot, "client-a")["upload_limit_kbps"], 512)
        self.assertEqual(client(snapshot, "client-a")["download_limit_kbps"], 256)

        await api.async_set_client_bandwidth("02:10:00:00:00:02", 0, 0)
        snapshot = await api.async_get_snapshot()
        self.assertFalse(client(snapshot, "client-b")["bandwidth_control"])
        self.assertEqual(client(snapshot, "client-a")["upload_limit_kbps"], 512)

    async def test_set_without_data_is_not_repeated(self) -> None:
        api, session = logged_in_api([no_data(errCode=0)])
        with self.assertRaises(TendaProtocolError):
            await api.async_set_client_bandwidth("02:10:00:00:00:01", 128, 0)
        self.assertEqual(len(session.requests), 1)


if __name__ == "__main__":
    unittest.main()
