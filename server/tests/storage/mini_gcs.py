"""A minimal in-process fake of the GCS JSON API, for local runs without Docker.

It implements only what ``GCSStore`` calls (media upload, get with ranges, metadata, list, delete,
rewrite, compose) with the behaviour documented by Google. It is a convenience for development and
for fault injection (``fail_next``); fake-gcs-server in CI and a real bucket in the scheduled
workflow are the references that count.
"""

import asyncio
import base64
import hashlib
import socket
import threading
from datetime import UTC, datetime
from typing import Any

from aiohttp import web

BUCKET = "mini-bucket"


def _error(status: int, reason: str, message: str) -> web.Response:
    body = {"error": {"code": status, "message": message, "errors": [{"reason": reason}]}}
    return web.json_response(body, status=status, reason=reason)


class MiniGCS:
    """Run with ``with MiniGCS() as gcs:``; ``gcs.url`` is the endpoint to give ``GCSConfig``."""

    def __init__(self) -> None:
        self.objects: dict[str, dict[str, Any]] = {}
        self.generation = 0
        self.fail_next: list[int] = []  # statuses to answer instead of handling the next requests
        self.requests: list[tuple[str, str]] = []
        # Bucket-level settings for the connection checks (OP-016); tests set these.
        self.bucket_metadata: dict[str, Any] = {
            "location": "EUROPE-WEST1",
            "locationType": "region",
        }
        self.iam_policy: dict[str, Any] = {"bindings": []}
        self.deny_bucket_api = False  # answer 403 to bucket metadata and IAM requests
        self.url = ""
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._stop: asyncio.Future[None] | None = None

    # -- object model ------------------------------------------------------------------------

    def _store(self, name: str, data: bytes, content_type: str) -> dict[str, Any]:
        self.generation += 1
        self.objects[name] = {
            "data": data,
            "contentType": content_type,
            "generation": self.generation,
            "updated": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "composite": False,
        }
        return self.objects[name]

    def _resource(self, name: str) -> dict[str, Any]:
        obj = self.objects[name]
        resource: dict[str, Any] = {
            "name": name,
            "bucket": BUCKET,
            "size": str(len(obj["data"])),
            "generation": str(obj["generation"]),
            "updated": obj["updated"],
            "contentType": obj["contentType"],
        }
        if not obj["composite"]:  # composite objects have no MD5, like on GCS
            resource["md5Hash"] = base64.b64encode(hashlib.md5(obj["data"]).digest()).decode()  # noqa: S324
        return resource

    # -- handlers ----------------------------------------------------------------------------

    @web.middleware
    async def _middleware(self, request: web.Request, handler: Any) -> web.StreamResponse:
        self.requests.append((request.method, request.path))
        if self.fail_next:
            status = self.fail_next.pop(0)
            return _error(status, "backendError", "injected failure")
        if request.match_info.get("bucket", BUCKET) != BUCKET:
            return _error(404, "notFound", "The specified bucket does not exist.")
        return await handler(request)

    @staticmethod
    def _precondition_failed(request: web.Request, exists: bool) -> bool:
        return request.query.get("ifGenerationMatch") == "0" and exists

    async def get_bucket(self, request: web.Request) -> web.Response:
        if self.deny_bucket_api:
            return _error(403, "forbidden", "caller does not have storage.buckets.get")
        return web.json_response({"name": BUCKET, **self.bucket_metadata})

    async def get_iam(self, request: web.Request) -> web.Response:
        if self.deny_bucket_api:
            return _error(403, "forbidden", "caller does not have storage.buckets.getIamPolicy")
        return web.json_response(self.iam_policy)

    async def upload(self, request: web.Request) -> web.Response:
        name = request.query["name"]
        if self._precondition_failed(request, name in self.objects):
            return _error(412, "conditionNotMet", "Precondition Failed")
        content_type = request.headers.get("Content-Type") or "application/octet-stream"
        self._store(name, await request.read(), content_type)
        return web.json_response(self._resource(name))

    async def get_object(self, request: web.Request) -> web.StreamResponse:
        name = request.match_info["name"]
        if name not in self.objects:
            return _error(404, "notFound", "No such object")
        if request.query.get("alt") != "media":
            return web.json_response(self._resource(name))
        data: bytes = self.objects[name]["data"]
        header = request.headers.get("Range")
        if not header:
            return web.Response(body=data, content_type="application/octet-stream")
        spec = header.removeprefix("bytes=")
        first, _, last = spec.partition("-")
        start = int(first)
        if start >= len(data):
            return _error(416, "requestedRangeNotSatisfiable", "Requested range not satisfiable")
        stop = len(data) if not last else min(int(last) + 1, len(data))
        return web.Response(body=data[start:stop], status=206)

    async def delete_object(self, request: web.Request) -> web.Response:
        name = request.match_info["name"]
        if name not in self.objects:
            return _error(404, "notFound", "No such object")
        del self.objects[name]
        return web.Response(status=204)

    async def rewrite(self, request: web.Request) -> web.Response:
        source, target = request.match_info["name"], request.match_info["dest"]
        if source not in self.objects:
            return _error(404, "notFound", "No such object")
        obj = self.objects[source]
        self._store(target, obj["data"], obj["contentType"])
        return web.json_response({"done": True, "resource": self._resource(target)})

    async def compose(self, request: web.Request) -> web.Response:
        target = request.match_info["name"]
        body = await request.json()
        sources = [s["name"] for s in body["sourceObjects"]]
        if not 1 <= len(sources) <= 32:
            return _error(400, "invalid", "Compose needs between 1 and 32 source objects")
        if any(s not in self.objects for s in sources):
            return _error(404, "notFound", "No such object")
        if self._precondition_failed(request, target in self.objects):
            return _error(412, "conditionNotMet", "Precondition Failed")
        content_type = (body.get("destination") or {}).get(
            "contentType"
        ) or "application/octet-stream"
        data = b"".join(self.objects[s]["data"] for s in sources)
        self._store(target, data, content_type)["composite"] = True
        return web.json_response(self._resource(target))

    async def list_objects(self, request: web.Request) -> web.Response:
        query = request.query
        prefix, offset = query.get("prefix", ""), query.get("startOffset", "")
        limit = int(query.get("maxResults", "1000"))
        names = sorted(n for n in self.objects if n.startswith(prefix) and n >= offset)
        if query.get("pageToken"):
            names = [n for n in names if n > query["pageToken"]]
        page = names[:limit]
        result: dict[str, Any] = {"items": [self._resource(n) for n in page]}
        if len(names) > limit:
            result["nextPageToken"] = page[-1]
        return web.json_response(result)

    # -- lifecycle ---------------------------------------------------------------------------

    def _app(self) -> web.Application:
        app = web.Application(middlewares=[self._middleware], client_max_size=1 << 30)
        o = "/storage/v1/b/{bucket}/o"
        app.router.add_get("/storage/v1/b/{bucket}", self.get_bucket)
        app.router.add_get("/storage/v1/b/{bucket}/iam", self.get_iam)
        app.router.add_post("/upload/storage/v1/b/{bucket}/o", self.upload)
        app.router.add_get(o, self.list_objects)
        app.router.add_post(o + "/{name:.+}/compose", self.compose)
        app.router.add_post(o + "/{name:.+}/rewriteTo/b/{dest_bucket}/o/{dest:.+}", self.rewrite)
        app.router.add_get(o + "/{name:.+}", self.get_object)
        app.router.add_delete(o + "/{name:.+}", self.delete_object)
        return app

    def __enter__(self) -> "MiniGCS":
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"

        def run() -> None:
            loop = asyncio.new_event_loop()
            self._loop = loop
            asyncio.set_event_loop(loop)
            runner = web.AppRunner(self._app())
            loop.run_until_complete(runner.setup())
            loop.run_until_complete(web.TCPSite(runner, "127.0.0.1", port).start())
            self._stop = loop.create_future()
            self._ready.set()
            loop.run_until_complete(self._stop)
            loop.run_until_complete(runner.cleanup())
            loop.close()

        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()
        self._ready.wait(15)
        return self

    def __exit__(self, *exc_info: object) -> None:
        if self._loop is not None and self._stop is not None:
            stop = self._stop
            self._loop.call_soon_threadsafe(lambda: stop.set_result(None))
        if self._thread is not None:
            self._thread.join(10)


__all__ = ["BUCKET", "MiniGCS"]
