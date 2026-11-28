"""`cloud_storage` 各家 provider 的 HTTP 分支（档 1：上传/下载静默失败）。

## 为什么逐家都要测

五家的接口形态完全不同（夸克/迅雷/阿里/百度/WebDAV），但**错法一致**：
HTTP 非 200 时 `return False`。少一条这种分支，表现就是
"同步显示跑完了，但远端没有那个文件"。

判据集中在三处：
1. **非 200 必须返回 False**（不能"看起来成功"）；
2. **响应缺关键字段也要 False**（例如夸克的 `upload_id` 为空）；
3. **异常必须被吞成 False**（网络抖动不该让整批同步崩掉）。
"""

from __future__ import annotations

import pytest

from app import cloud_storage as cs


class Resp:
    def __init__(self, status_code=200, payload=None, headers=None, chunks=None, text=""):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.headers = headers or {}
        self._chunks = chunks if chunks is not None else []
        self.text = text

    def json(self):
        return self._payload

    def iter_bytes(self):
        yield from self._chunks

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Client:
    """按 URL 后缀路由响应的假客户端。"""

    def __init__(self, routes: dict | None = None, *, default: Resp | None = None):
        self.routes = routes or {}
        self.default = default or Resp()
        self.calls: list[tuple] = []

    def _pick(self, url):
        for needle, resp in self.routes.items():
            if needle in str(url):
                return resp
        return self.default

    def get(self, url, **kw):
        self.calls.append(("GET", url, kw))
        return self._pick(url)

    def post(self, url, **kw):
        self.calls.append(("POST", url, kw))
        return self._pick(url)

    def put(self, url, **kw):
        self.calls.append(("PUT", url, kw))
        return self._pick(url)

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        return self._pick(url)

    def stream(self, method, url, **kw):
        self.calls.append(("STREAM", url, kw))
        return self._pick(url)

    def close(self):
        pass


def _provider(cls, config: dict | None = None, client: Client | None = None):
    provider = cls(config or {"url": "https://x", "cookie": "c", "access_token": "t", "refresh_token": "r"})
    provider.client = client or Client()
    return provider


# ============================================================ WebDAV


class TestWebDAV:
    def test_download_non_200(self, tmp_path):
        provider = _provider(cs.WebDAVProvider, client=Client(default=Resp(404)))

        assert provider.download("/a.txt", tmp_path / "a.txt") is False

    def test_download_success(self, tmp_path):
        provider = _provider(cs.WebDAVProvider, client=Client(default=Resp(chunks=[b"ok"])))

        assert provider.download("/a.txt", tmp_path / "a.txt") is True
        assert (tmp_path / "a.txt").read_bytes() == b"ok"

    def test_download_exception(self, tmp_path):
        class Boom(Client):
            def stream(self, *_a, **_kw):
                raise ConnectionError("断网")

        assert _provider(cs.WebDAVProvider, client=Boom()).download("/a.txt", tmp_path / "a.txt") is False

    def test_list_files_accepts_207(self):
        xml = """<?xml version="1.0"?><d:multistatus xmlns:d="DAV:">
        <d:response><d:href>/dav/a.txt</d:href><d:propstat><d:prop>
        <d:getcontentlength>12</d:getcontentlength></d:prop></d:propstat></d:response>
        </d:multistatus>"""
        provider = _provider(cs.WebDAVProvider, client=Client(default=Resp(207, text=xml)))

        items = provider.list_files("/dav")

        assert [i["name"] for i in items] == ["a.txt"]

    def test_list_files_non_200_returns_empty(self):
        provider = _provider(cs.WebDAVProvider, client=Client(default=Resp(403)))

        assert provider.list_files("/dav") == []

    def test_list_files_exception_returns_empty(self):
        class Boom(Client):
            def request(self, *_a, **_kw):
                raise ConnectionError("断网")

        assert _provider(cs.WebDAVProvider, client=Boom()).list_files("/dav") == []


class TestPropfindParsing:
    def _xml(self, body: str) -> str:
        return f'<?xml version="1.0"?><d:multistatus xmlns:d="DAV:">{body}</d:multistatus>'

    def _entry(self, href: str, *, collection: bool = False, size: str | None = None) -> str:
        extra = "<d:collection/>" if collection else ""
        length = f"<d:getcontentlength>{size}</d:getcontentlength>" if size else ""
        return (
            f"<d:response><d:href>{href}</d:href><d:propstat><d:prop>{extra}{length}</d:prop></d:propstat></d:response>"
        )

    def test_directory_flag(self):
        provider = _provider(cs.WebDAVProvider)
        xml = self._xml(self._entry("/dav/sub/", collection=True))

        items = provider.parse_propfind(xml, "/dav")

        assert items[0]["isdir"] is True

    def test_bad_size_falls_back_to_minus_one(self):
        """`getcontentlength` 不是数字时要给 -1 而不是抛。"""
        provider = _provider(cs.WebDAVProvider)
        xml = self._xml(self._entry("/dav/a.txt", size="不是数字"))

        items = provider.parse_propfind(xml, "/dav")

        assert items[0]["size"] == -1

    def test_entry_without_href_skipped(self):
        provider = _provider(cs.WebDAVProvider)
        xml = self._xml("<d:response><d:propstat/></d:response>")

        assert provider.parse_propfind(xml, "/dav") == []

    def test_self_reference_skipped(self):
        provider = _provider(cs.WebDAVProvider)
        xml = self._xml(self._entry("/dav"))

        assert provider.parse_propfind(xml, "/dav") == []


# ============================================================ 夸克


class TestQuark:
    def _cls(self):
        return cs.QuarkPanProvider

    @pytest.mark.parametrize(("file_type", "expected"), [(1, True), (0, False), ("1", True), ("0", False)])
    def test_is_dir_numeric_field(self, file_type, expected):
        assert _provider(self._cls()).is_dir({"file_type": file_type}) is expected

    def test_upload_non_200(self, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("x", encoding="utf-8")
        provider = _provider(self._cls(), client=Client(default=Resp(500)))

        assert provider.upload(f, "/dir") is False

    def test_upload_missing_upload_id(self, tmp_path):
        """响应 200 但没有 `upload_id` ⇒ False（不能拿空 id 去 PUT）。"""
        f = tmp_path / "a.txt"
        f.write_text("x", encoding="utf-8")
        provider = _provider(self._cls(), client=Client(routes={"/file": Resp(200, {})}, default=Resp(200)))

        assert provider.upload(f, "/dir") is False

    def test_upload_put_failure(self, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("x", encoding="utf-8")
        provider = _provider(
            self._cls(),
            # ❗ 路由按插入顺序子串匹配：更具体的 `/upload/` 必须放在 `/file` 之前，
            # 否则 PUT 也会命中预创建响应，用例变成"永远成功"。
            client=Client(routes={"/file/upload/": Resp(403), "/file": Resp(200, {"data": {"upload_id": "id1"}})}),
        )

        assert provider.upload(f, "/dir") is False

    def test_upload_success(self, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("x", encoding="utf-8")
        provider = _provider(
            self._cls(),
            client=Client(routes={"/file": Resp(200, {"data": {"upload_id": "id1"}}), "/upload/": Resp(200)}),
        )

        assert provider.upload(f, "/dir") is True

    def test_upload_exception(self, tmp_path):
        class Boom(Client):
            def post(self, *_a, **_kw):
                raise ConnectionError("断网")

        f = tmp_path / "a.txt"
        f.write_text("x", encoding="utf-8")

        assert _provider(self._cls(), client=Boom()).upload(f, "/dir") is False

    def test_download_non_200(self, tmp_path):
        provider = _provider(self._cls(), client=Client(default=Resp(404)))

        assert provider.download("/fid", tmp_path / "a.txt") is False

    def test_download_success(self, tmp_path):
        provider = _provider(self._cls(), client=Client(default=Resp(chunks=[b"ok"])))

        assert provider.download("/fid", tmp_path / "a.txt") is True

    def test_download_exception(self, tmp_path):
        class Boom(Client):
            def stream(self, *_a, **_kw):
                raise ConnectionError("断网")

        assert _provider(self._cls(), client=Boom()).download("/fid", tmp_path / "a.txt") is False

    def test_list_files_parses_data_list(self):
        provider = _provider(self._cls(), client=Client(default=Resp(200, {"data": {"list": [{"file_name": "a"}]}})))

        assert provider.list_files("/") == [{"file_name": "a"}]

    def test_list_files_non_200(self):
        provider = _provider(self._cls(), client=Client(default=Resp(500)))

        assert provider.list_files("/") == []

    def test_list_files_exception(self):
        class Boom(Client):
            def get(self, *_a, **_kw):
                raise ConnectionError("断网")

        assert _provider(self._cls(), client=Boom()).list_files("/") == []

    def test_delete_non_200(self):
        provider = _provider(self._cls(), client=Client(default=Resp(500)))

        assert provider.delete_file("/fid") is False

    def test_delete_exception(self):
        class Boom(Client):
            def post(self, *_a, **_kw):
                raise ConnectionError("断网")

        assert _provider(self._cls(), client=Boom()).delete_file("/fid") is False


# ============================================================ 迅雷


class TestXunlei:
    def _cls(self):
        return cs.XunleiPanProvider

    @pytest.mark.parametrize(
        ("kind", "expected"),
        [("drive#folder", True), ("drive#file", False), ("DRIVE#FOLDER", True), ("", False)],
    )
    def test_is_dir_kind_field(self, kind, expected):
        provider = _provider(self._cls())
        info = {"kind": kind} if kind else {}

        assert provider.is_dir(info) is expected

    def test_connect_no_token(self):
        provider = cs.XunleiPanProvider({"access_token": ""})

        assert provider.connect() is False

    def test_connect_non_200(self):
        provider = _provider(self._cls(), client=Client(default=Resp(401)))

        assert provider.connect() is False

    def test_connect_exception(self):
        class Boom(Client):
            def get(self, *_a, **_kw):
                raise ConnectionError("断网")

        assert _provider(self._cls(), client=Boom()).connect() is False

    def test_upload_non_200(self, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("x", encoding="utf-8")
        provider = _provider(self._cls(), client=Client(default=Resp(500)))

        assert provider.upload(f, "/dir") is False

    def test_upload_success(self, tmp_path):
        """迅雷预创建返回的字段是 `id`（不是 `upload_id`）。"""
        f = tmp_path / "a.txt"
        f.write_text("x", encoding="utf-8")
        provider = _provider(
            self._cls(),
            client=Client(routes={"/file/": Resp(200), "/file": Resp(200, {"id": "fid1"})}),
        )

        assert provider.upload(f, "/dir") is True

    def test_upload_exception(self, tmp_path):
        class Boom(Client):
            def post(self, *_a, **_kw):
                raise ConnectionError("断网")

        f = tmp_path / "a.txt"
        f.write_text("x", encoding="utf-8")

        assert _provider(self._cls(), client=Boom()).upload(f, "/dir") is False

    def test_download_non_200(self, tmp_path):
        provider = _provider(self._cls(), client=Client(default=Resp(404)))

        assert provider.download("/fid", tmp_path / "a.txt") is False

    def test_download_success(self, tmp_path):
        provider = _provider(self._cls(), client=Client(default=Resp(chunks=[b"ok"])))

        assert provider.download("/fid", tmp_path / "a.txt") is True

    def test_download_exception(self, tmp_path):
        class Boom(Client):
            def stream(self, *_a, **_kw):
                raise ConnectionError("断网")

        assert _provider(self._cls(), client=Boom()).download("/fid", tmp_path / "a.txt") is False

    def test_list_files_non_200(self):
        provider = _provider(self._cls(), client=Client(default=Resp(500)))

        assert provider.list_files("/") == []

    def test_list_files_exception(self):
        class Boom(Client):
            def get(self, *_a, **_kw):
                raise ConnectionError("断网")

        assert _provider(self._cls(), client=Boom()).list_files("/") == []

    def test_create_folder_non_200(self):
        provider = _provider(self._cls(), client=Client(default=Resp(500)))

        assert provider.create_folder("/new") is False

    def test_create_folder_exception(self):
        class Boom(Client):
            def post(self, *_a, **_kw):
                raise ConnectionError("断网")

        assert _provider(self._cls(), client=Boom()).create_folder("/new") is False


# ============================================================ 阿里云盘


class TestAliyun:
    def _cls(self):
        return cs.AliyunPanProvider

    @pytest.mark.parametrize(("value", "expected"), [("folder", True), ("file", False), ("FOLDER", True), ("", False)])
    def test_is_dir_type_field(self, value, expected):
        provider = _provider(self._cls())
        info = {"type": value} if value else {}

        assert provider.is_dir(info) is expected

    def test_connect_no_token(self):
        provider = cs.AliyunPanProvider({"access_token": ""})

        assert provider.connect() is False

    def test_connect_non_200(self):
        provider = _provider(self._cls(), client=Client(default=Resp(401)))

        assert provider.connect() is False

    def test_connect_exception(self):
        class Boom(Client):
            def post(self, *_a, **_kw):
                raise ConnectionError("断网")

        assert _provider(self._cls(), client=Boom()).connect() is False

    def test_upload_missing_upload_url(self, tmp_path):
        """响应 200 但拿不到 `upload_url` ⇒ False（不能拿空地址去 PUT）。"""
        f = tmp_path / "a.txt"
        f.write_text("x", encoding="utf-8")
        provider = _provider(
            self._cls(),
            client=Client(routes={"/file/create": Resp(200, {})}, default=Resp(200)),
        )

        assert provider.upload(f, "/dir") is False

    def test_upload_exception(self, tmp_path):
        class Boom(Client):
            def post(self, *_a, **_kw):
                raise ConnectionError("断网")

        f = tmp_path / "a.txt"
        f.write_text("x", encoding="utf-8")

        assert _provider(self._cls(), client=Boom()).upload(f, "/dir") is False

    def test_upload_success(self, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("x", encoding="utf-8")
        # `upload_url` 在**顶层**（不是 part_info_list 里），且必须是 https
        create = Resp(200, {"upload_url": "https://upload.example/put"})
        provider = _provider(
            self._cls(),
            client=Client(routes={"upload.example": Resp(200), "/file/create": create}),
        )

        assert provider.upload(f, "/dir") is True

    def test_download_missing_url(self, tmp_path):
        provider = _provider(self._cls(), client=Client(default=Resp(200, {})))

        assert provider.download("/fid", tmp_path / "a.txt") is False

    def test_download_non_200(self, tmp_path):
        provider = _provider(self._cls(), client=Client(default=Resp(404)))

        assert provider.download("/fid", tmp_path / "a.txt") is False

    def test_download_stream_non_200(self, tmp_path):
        """拿到下载地址但真正拉流时 403（签名过期）⇒ False。"""
        provider = _provider(
            self._cls(),
            client=Client(
                routes={
                    "/get_download_url": Resp(200, {"url": "https://cdn.example/f"}),
                    "cdn.example": Resp(403),
                }
            ),
        )

        assert provider.download("/fid", tmp_path / "a.txt") is False

    def test_download_success(self, tmp_path):
        provider = _provider(
            self._cls(),
            client=Client(
                routes={
                    "/get_download_url": Resp(200, {"url": "https://cdn.example/f"}),
                    "cdn.example": Resp(chunks=[b"ok"]),
                }
            ),
        )

        assert provider.download("/fid", tmp_path / "a.txt") is True

    def test_download_exception(self, tmp_path):
        class Boom(Client):
            def post(self, *_a, **_kw):
                raise ConnectionError("断网")

        assert _provider(self._cls(), client=Boom()).download("/fid", tmp_path / "a.txt") is False

    def test_list_files_non_200(self):
        provider = _provider(self._cls(), client=Client(default=Resp(500)))

        assert provider.list_files("/") == []

    def test_list_files_exception(self):
        class Boom(Client):
            def post(self, *_a, **_kw):
                raise ConnectionError("断网")

        assert _provider(self._cls(), client=Boom()).list_files("/") == []

    def test_delete_non_200(self):
        provider = _provider(self._cls(), client=Client(default=Resp(500)))

        assert provider.delete_file("/fid") is False

    def test_create_folder_exception(self):
        class Boom(Client):
            def post(self, *_a, **_kw):
                raise ConnectionError("断网")

        assert _provider(self._cls(), client=Boom()).create_folder("/new") is False


# ============================================================ 百度


class TestBaidu:
    def test_upload_non_200(self, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("x", encoding="utf-8")
        provider = _provider(cs.BaiduPanProvider, client=Client(default=Resp(500)))

        assert provider.upload(f, "/apps/x") is False

    def test_upload_missing_uploadid(self, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("x", encoding="utf-8")
        provider = _provider(
            cs.BaiduPanProvider,
            client=Client(routes={"/precreate": Resp(200, {"return_type": 1, "info": {}})}, default=Resp(200)),
        )

        assert provider.upload(f, "/apps/x") is False

    def test_upload_exception(self, tmp_path):
        class Boom(Client):
            def post(self, *_a, **_kw):
                raise ConnectionError("断网")

        f = tmp_path / "a.txt"
        f.write_text("x", encoding="utf-8")

        assert _provider(cs.BaiduPanProvider, client=Boom()).upload(f, "/apps/x") is False


class TestManagerInit:
    def test_secure_config_failure_is_tolerated(self, tmp_path, monkeypatch):
        """加密后端初始化失败只告警 —— 启动不能因此挂掉。"""
        import app.secure_config as sc

        def boom(*_a, **_kw):
            raise RuntimeError("密钥文件损坏")

        monkeypatch.setattr(sc, "SecureConfig", boom)

        manager = cs.CloudStorageManager(config_file=tmp_path / "c.json")

        assert manager._secure_config is None
        assert manager.providers == {}
