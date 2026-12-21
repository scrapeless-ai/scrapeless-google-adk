"""Account actions use an explicit, application-owned permission list."""

import asyncio
import ipaddress
import json
import os
import re
import secrets
import zipfile
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote, urlsplit

import requests
from google.adk.tools import FunctionTool
from requests import RequestException
from scrapeless import ScrapelessError
from scrapeless.types.actor import IActorRunOptions, IRunActorData
from scrapeless.types.profile import ProfilePaginationParams
from scrapeless.types.storage import (
    IDatasetListParams,
    IKVValueData,
    IObjectCreateParams,
    IPaginationParams,
    IQueueCreateParams,
    IQueuePushParams,
    IQueueUpdateParams,
)

from ._common import client, error, request_error, valid_id


def proxy_url(
    kind: str,
    country: str = "",
    state: str = "",
    city: str = "",
    minutes: int = 0,
    session_id: str = "",
    *,
    api_key: str | None = None,
) -> str:
    """Return a connection URL to the host application only. Never send it to an LLM."""
    if kind not in ("residential", "isp", "datacenter", "ipv6"):
        raise ValueError("Invalid proxy type.")
    prefix = "SCRAPELESS_PROXY_" + kind.upper() + "_"
    gateway, user, password = (
        os.getenv(prefix + k, "") for k in ("GATEWAY", "USERNAME", "PASSWORD")
    )
    # Explicit opt-in to the same gateway syntax as the official CLI.
    # Never send an account API key to an arbitrary gateway.
    region = os.getenv("SCRAPELESS_PROXY_REGION", "")
    if (
        not any((gateway, user, password))
        and region in ("ap", "us", "eu")
        and kind != "isp"
    ):
        gateway = f"gw-{region}.scrapeless.io:8789"
        password = (
            api_key or os.getenv("SCRAPELESS_API_KEY") or os.getenv("SCRAPELESS_KEY")
        )
        user = f"CHANNEL-proxy.{kind}-country_{country.upper() or 'US'}-r_{minutes or 10}m-s_{session_id or secrets.token_hex(6)}"
    if (
        not user
        or not password
        or not re.fullmatch(r"[A-Za-z0-9.-]+:[0-9]{1,5}", gateway)
        or not urlsplit("http://" + gateway).port
    ):
        raise ValueError("Configure this channel's gateway, username and password.")
    if not 0 <= minutes <= 60 or any(
        v and not re.fullmatch(r"[a-zA-Z0-9_]{1,48}", v)
        for v in (country, state, city, session_id)
    ):
        raise ValueError("Invalid proxy options.")
    if country and not re.fullmatch("[A-Za-z]{2}", country):
        raise ValueError("Invalid country.")
    if country or state or city or minutes or session_id:
        if kind == "isp" or (
            kind != "residential" and not user.startswith(f"CHANNEL-proxy.{kind}-")
        ):
            raise ValueError("Use the full dashboard username for this channel.")
        base = re.split(r"-(?:country|state|city|r|s)_", user)[0]
        existing = dict(re.findall(r"-(country|state|city|r|s)_([^-]+)", user))
        changed = country and country.upper() != existing.get("country")
        options = {
            "country": country.upper() or existing.get("country"),
            "state": state or (None if changed else existing.get("state")),
            "city": city or (None if changed or state else existing.get("city")),
            "r": f"{minutes}m" if minutes else existing.get("r", "10m"),
            "s": session_id or existing.get("s") or secrets.token_hex(6),
        }
        user = base + "".join(f"-{key}_{val}" for key, val in options.items() if val)
    return f"http://{quote(user, safe='')}:{quote(password, safe='')}@{gateway}"


def exit_endpoint(kind):
    return (
        "https://api6.ipify.org?format=json"
        if kind == "ipv6"
        else "https://api64.ipify.org?format=json"
    )


def parse_exit(kind, data):
    if not isinstance(data, dict) or not isinstance(data.get("ip"), str):
        raise TypeError("Missing proxy exit.")
    ip = ipaddress.ip_address(data["ip"])
    if (
        not ip.is_global
        or ip.is_multicast
        or (kind == "ipv6" and (ip.version != 6 or ip.ipv4_mapped))
    ):
        raise ValueError("Unexpected proxy exit.")
    return ip


def proxy_exit(kind, address):
    with requests.Session() as session:
        session.trust_env = False
        r = session.get(
            exit_endpoint(kind),
            proxies={"https": address},
            timeout=(10, 15),
            headers={"Cache-Control": "no-cache"},
            allow_redirects=False,
        )
        if r.status_code != 200:
            raise ValueError("Proxy probe failed.")
        return parse_exit(kind, r.json())


def proxy_config(*, api_key=None):
    async def proxy_config(
        kind: str,
        country: str = "",
        state: str = "",
        city: str = "",
        minutes: int = 0,
        session_id: str = "",
        verify: bool = False,
    ) -> dict:
        """Check residential, isp, datacenter or ipv6 settings. Use verify=true for an actual HTTPS exit check via ipify. Credentials and IPs stay private."""
        try:
            address = proxy_url(
                kind, country, state, city, minutes, session_id, api_key=api_key
            )
        except ValueError:
            return error("Check the channel configuration and options.")
        result = {
            "status": "success",
            "configured": True,
            "kind": kind,
            "network_tested": verify,
        }
        if verify:
            try:
                result["ip_version"] = (
                    await asyncio.to_thread(proxy_exit, kind, address)
                ).version
            except (RequestException, ValueError, TypeError):
                return {
                    **result,
                    **error(
                        "No verified IPv6 exit."
                        if kind == "ipv6"
                        else "The configured proxy failed the HTTPS exit check."
                    ),
                }
        return result

    return FunctionTool(proxy_config)


def verify_webhook(payload: bytes, headers: dict, secret: str):
    """Verify a Svix delivery using its original bytes before processing it."""
    from svix.webhooks import Webhook

    return Webhook(secret).verify(payload, headers)


def _safe(data):
    if isinstance(data, dict):
        return {
            k: _safe(v)
            for k, v in data.items()
            if not re.search(
                r"token|password|secret|access.key|api.?key|authorization|cookie|signed.?url|webhook|logs|input",
                k,
                re.IGNORECASE,
            )
        }
    if isinstance(data, list):
        return [_safe(v) for v in data[:50]]
    if isinstance(data, str):
        if re.match("(?:https?|wss?)://", data, re.IGNORECASE):
            parts = urlsplit(data)
            if parts.username or parts.scheme.startswith("ws"):
                return "[redacted]"
            return data.split("?")[0].split("#")[0][:2000]
        return data[:2000]
    return data


def _extension_file(service, files, params, extension_id=None):
    # Trusted host aliases only. Never accept a filesystem path from tool arguments.
    path = Path(files[params["archive"]])
    if path.suffix.lower() != ".zip" or not zipfile.is_zipfile(path):
        raise ValueError
    name = params["name"]
    if not isinstance(name, str) or not name.strip():
        raise ValueError
    with path.open("rb") as data:
        res = requests.request(
            "PUT" if extension_id else "POST",
            f"{service.base_url}/browser/extensions/{extension_id or 'upload'}",
            headers={"x-api-token": service.api_key},
            files={"file": (path.name, data, "application/zip")},
            data={"name": name},
            timeout=45,
            allow_redirects=False,
        )
    if not 200 <= res.status_code < 300:
        raise ValueError
    body = res.json()
    if (
        not isinstance(body, dict)
        or body.get("error")
        or body.get("success") is False
        or body.get("code") not in (None, 0, 200)
    ):
        raise ValueError
    obj = body.get("data", body)
    if not isinstance(obj, dict) or not valid_id(obj.get("extensionId", extension_id)):
        raise ValueError
    return {"extensionId": obj.get("extensionId", extension_id)}


def _operations(c, p, extension_files=None):
    # Only explicitly enumerated operations. No file path or SDK method is supplied by a model.
    a = c.actor
    d, k, o, q = c.storage.dataset, c.storage.kv, c.storage.object, c.storage.queue
    f = c.profiles
    page = IPaginationParams(p.get("page", 1), p.get("page_size", 20))
    if not (1 <= page.page_size <= 100 and page.page >= 1):
        raise ValueError

    def ident(key="id"):
        value = p[key]
        if not valid_id(value):
            raise ValueError
        return value

    def sessions(live=False):
        path = f"/browser/{ident()}/live" if live else "/browser/running"
        result = f.request(
            path,
            additional_headers={"x-api-token": f.api_key},
            response_with_status=True,
        )
        body = result["data"]
        if result["status"] != 200 or body.get("code") != 200:
            raise ValueError
        if not live:
            return [
                {
                    k: row[k]
                    for k in ("taskId", "state", "createTime", "expireTime")
                    if k in row
                }
                for row in body["data"]
            ]
        from .pages import save_capture

        link = body["data"]
        if not isinstance(link, str) or not link.startswith("https://"):
            raise ValueError
        return save_capture(link.encode(), "txt")

    def extension(path, method="GET"):
        response = c.browser.extension.request(
            "/browser/extensions/" + path,
            method,
            additional_headers={"x-api-token": f.api_key},
            response_with_status=True,
        )
        if response["status"] not in (200, 204):
            raise ValueError
        data = response["data"]
        if method == "DELETE" and response["status"] == 204:
            return {"deleted": True}
        if isinstance(data, dict):
            if (
                data.get("error")
                or data.get("success") is False
                or data.get("code") not in (None, 0, 200)
            ):
                raise ValueError
            data = data.get("data", data)
        if path == "list" and not isinstance(data, list):
            raise ValueError
        if (
            method == "GET"
            and path != "list"
            and (not isinstance(data, dict) or data.get("extensionId") != path)
        ):
            raise ValueError
        return data

    return {
        "extension.list": lambda: extension("list"),
        "extension.get": lambda: extension(ident()),
        "extension.delete": lambda: extension(ident(), "DELETE"),
        "extension.upload": lambda: _extension_file(
            c.browser.extension, extension_files or {}, p
        ),
        "extension.update": lambda: _extension_file(
            c.browser.extension, extension_files or {}, p, ident()
        ),
        "session.list": sessions,
        "session.live": lambda: sessions(True),
        "profile.list": lambda: f.list(
            ProfilePaginationParams(page.page, page.page_size)
        ),
        "profile.get": lambda: f.get(ident()),
        "profile.create": lambda: f.create(p["name"]),
        "profile.delete": lambda: f.delete(ident()),
        "actor.run": lambda: a.run(
            ident(),
            IRunActorData(
                input=p["input"], run_options=IActorRunOptions(**p.get("options", {}))
            ),
        ),
        "actor.runs": lambda: a.get_run_list(page),
        "actor.status": lambda: a.get_run_info(ident("run_id")),
        "actor.abort": lambda: a.abort_run(ident(), ident("run_id")),
        "actor.build": lambda: a.build(ident()),
        "actor.build_status": lambda: a.get_build_status(ident(), ident("build_id")),
        "actor.abort_build": lambda: a.abort_build(ident(), ident("build_id")),
        "dataset.list": lambda: d.list_datasets(
            IDatasetListParams(page.page, page.page_size)
        ),
        "dataset.create": lambda: d.create_dataset(p["name"]),
        "dataset.get": lambda: d.get_dataset(ident()),
        "dataset.rename": lambda: d.update_dataset(ident(), p["name"]),
        "dataset.append": lambda: d.add_items(ident(), p["items"]),
        "dataset.items": lambda: d.get_items(ident(), page),
        "dataset.delete": lambda: d.del_dataset(ident()),
        "kv.list": lambda: k.list_namespaces(page),
        "kv.create": lambda: k.create_namespace(p["name"]),
        "kv.get": lambda: k.get_namespace(ident()),
        "kv.rename": lambda: k.rename_namespace(ident(), p["name"]),
        "kv.delete": lambda: k.del_namespace(ident()),
        "kv.keys": lambda: k.list_keys(ident(), page),
        "kv.read": lambda: k.get_value(ident(), ident("key")),
        "kv.write": lambda: k.set_value(
            ident(), IKVValueData(ident("key"), p["value"], p.get("expiration"))
        ),
        "kv.bulk_write": lambda: k.bulk_set_value(ident(), p["items"]),
        "kv.bulk_remove": lambda: k.bulk_del_value(ident(), p["keys"]),
        "kv.remove": lambda: k.del_value(ident(), ident("key")),
        "object.list": lambda: o.list_buckets(
            SimpleNamespace(page=page.page, pageSize=page.page_size)
        ),
        "object.create": lambda: o.create_bucket(IObjectCreateParams(p["name"])),
        "object.get": lambda: o.get_bucket(ident()),
        "object.delete": lambda: o.delete_bucket(ident()),
        "object.items": lambda: o.list(ident(), page),
        "object.read": lambda: _object(o, ident(), ident("object_id")),
        "object.write": lambda: _object(o, ident(), ident("name"), p["text"]),
        "object.remove": lambda: o.delete(ident(), ident("object_id")),
        "queue.list": lambda: q.list(page),
        "queue.get": lambda: q.get(p["name"], p.get("id")),
        "queue.create": lambda: q.create(
            IQueueCreateParams(p["name"], ident("actor_id"), ident("run_id"))
        ),
        "queue.update": lambda: q.update(
            ident(), IQueueUpdateParams(p["name"], p.get("description"))
        ),
        "queue.delete": lambda: q.delete(ident()),
        "queue.push": lambda: q.push(
            ident(),
            IQueuePushParams(
                p["name"],
                p["payload"],
                p.get("retry", 0),
                p.get("timeout", 60),
                p["deadline"],
            ),
        ),
        "queue.pull": lambda: q.pull(ident(), page.page_size),
        "queue.ack": lambda: q.ack(ident(), ident("message_id")),
    }


def _object(service, bucket, name, text=None):
    # SDK file upload serializes a file object as JSON. Use multipart for the same endpoint.
    endpoint = f"{service.base_url}{service.base_path}/buckets/{bucket}/"
    kwargs = {
        "headers": {"X-API-Key": service.api_key},
        "timeout": 45,
        "allow_redirects": False,
    }
    if text is None:
        r = requests.get(endpoint + name, **kwargs)
    else:
        r = requests.post(
            endpoint + "object",
            files={"file": (name, text.encode(), "text/plain")},
            **kwargs,
        )
    if not 200 <= r.status_code < 300:
        raise ValueError
    if "application/json" in r.headers.get("Content-Type", ""):
        return r.json()
    if text is not None:
        return {"uploaded": True}
    from .pages import save_capture

    return save_capture(r.content, "bin")


def account_action(*, api_key=None, allowed=None, extension_files=None):
    c = client(api_key)
    enabled = frozenset(allowed or ())
    if enabled - set(_operations(c, {})):
        raise ValueError("Unknown account operation.")

    async def account_action(operation: str, parameters_json: str = "{}") -> dict:
        """Run one enabled account operation using a JSON parameter object. Operations are disabled by default."""
        if operation not in enabled:
            return error("This account operation is not enabled by the application.")
        try:
            params = json.loads(parameters_json)
            if not isinstance(params, dict):
                return error("Expected a JSON object.")
            fn = _operations(c, params, extension_files)[operation]
            data = await asyncio.to_thread(fn)
            if (
                data is None
                or data is False
                or (
                    isinstance(data, dict)
                    and (
                        data.get("error")
                        or data.get("success") is False
                        or data.get("status") in ("error", "failed")
                        or data.get("code") not in (None, 0, 200, "0", "200")
                    )
                )
            ):
                return error("Account operation failed.")
            safe = _safe(data)
            if len(json.dumps(safe)) > 32000:
                return error("Account response too large. Reduce page_size.")
            return {"status": "success", "operation": operation, "data": safe}
        except ScrapelessError as exc:
            return request_error(exc)
        except (
            RequestException,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            OSError,
        ):
            return error("Account operation failed. Check parameters and access.")

    if enabled:
        account_action.__doc__ = (
            "Use parameters_json for one enabled account operation: "
            + ", ".join(sorted(enabled))
        )
    return FunctionTool(account_action)
