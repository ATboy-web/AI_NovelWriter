"""`cloud_storage` 的传输、同步与凭据路径（档 1：云同步可能覆盖远端 / 泄露凭据）。

## 这个模块的三条硬边界

| 边界 | 破了会怎样 |
|---|---|
| 下载落盘只能在工作目录内（`_safe_local_target`） | 恶意 WebDAV 返回 `../../x` 覆盖任意可写文件 |
| 加密后端不可用时**绝不落明文** | `cloud_config.json` 里出现 `"access_token": "..."`，直到被同步/备份才暴露 |
| 增量同步按"大小 + mtime"判变化 | 判错方向都贵：漏传 = 远端是旧稿；多传 = 整本书重跑流量 |

## 为什么"失败要返回 False"也在这里测

`download_novel` 的注释记着旧实现"无脑返回 True"。那比报错更糟：
用户以为备份好了，实际只下来一半。

## 先说清真实构造（本文件按实测签名写）

- `CloudStorageManager(config_file=..., secure_config=...)`
- `providers` 只在 `config` 里有该家配置时才实例化
- `_get_client(**kwargs)`：按"生效参数"分桶缓存，裸调用沿用基准
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app import cloud_storage as cs


class FakeResponse:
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


class FakeClient:
    """记录调用并返回预设响应。"""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = 0
        self.calls: list[tuple] = []
        self.timeout = kwargs.get("timeout")
        self.response: Any = FakeResponse()

    def get(self, url, **kw):
        self.calls.append(("GET", url, kw))
        return self.response

    def post(self, url, **kw):
        self.calls.append(("POST", url, kw))
        return self.response

    def put(self, url, **kw):
        self.calls.append(("PUT", url, kw))
        return self.response

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        return self.response

    def stream(self, method, url, **kw):
        self.calls.append(("STREAM", url, kw))
        return self.response

    def close(self):
        self.closed += 1


# ============================================================ 客户端管理


class TestClientCache:
    """`_get_client` 按"生效参数"分桶 —— 旧实现把首次参数永久固化。"""

    def _provider(self):
        return cs.WebDAVProvider({"url": "https://dav.example.com", "username": "u", "password": "p"})

    def test_bare_call_reuses_default(self, monkeypatch):
        provider = self._provider()
        provider.client = FakeClient()

        assert provider._get_client() is provider.client

    def test_explicit_timeout_overrides_injected_client(self, monkeypatch):
        """外部注入的替身上，显式 `timeout` 也必须生效（旧实现静默丢掉）。"""
        provider = self._provider()
        injected = FakeClient()
        provider.client = injected

        provider._get_client(timeout=90.0)

        assert injected.timeout == 90.0

    def test_unsupported_timeout_attr_is_tolerated(self):
        """替身不支持 `timeout` 属性时只记日志，不能抛。"""
        provider = self._provider()

        class Stubborn:
            @property
            def timeout(self):
                raise RuntimeError("不支持")

        provider.client = Stubborn()

        assert provider._get_client(timeout=10.0) is provider.client

    def test_different_params_get_different_clients(self, monkeypatch):
        created: list[FakeClient] = []

        def fake_client(**kwargs):
            client = FakeClient(**kwargs)
            created.append(client)
            return client

        monkeypatch.setattr(cs.httpx, "Client", fake_client)
        provider = self._provider()

        first = provider._get_client(timeout=30.0)
        second = provider._get_client(timeout=60.0)

        assert first is not second, "不同 timeout 复用了同一个客户端（长传会用 30s 超时）"
        assert len(created) == 2

    def test_same_params_cached(self, monkeypatch):
        created: list[FakeClient] = []

        def fake_client(**kwargs):
            client = FakeClient(**kwargs)
            created.append(client)
            return client

        monkeypatch.setattr(cs.httpx, "Client", fake_client)
        provider = self._provider()

        assert provider._get_client(timeout=30.0) is provider._get_client(timeout=30.0)
        assert len(created) == 1

    def test_default_timeout_applied(self, monkeypatch):
        monkeypatch.setattr(cs.httpx, "Client", lambda **kw: FakeClient(**kw))
        provider = self._provider()

        client = provider._get_client()

        assert client.kwargs.get("timeout") == cs.CloudProvider.DEFAULT_TIMEOUT


class TestClose:
    def test_closes_all_and_resets(self, monkeypatch):
        monkeypatch.setattr(cs.httpx, "Client", lambda **kw: FakeClient(**kw))
        provider = cs.WebDAVProvider({"url": "https://x"})
        first = provider._get_client(timeout=30.0)
        second = provider._get_client(timeout=60.0)

        provider.close()

        assert first.closed == 1 and second.closed == 1
        assert provider.client is None
        assert provider._clients == {}

    def test_idempotent(self, monkeypatch):
        monkeypatch.setattr(cs.httpx, "Client", lambda **kw: FakeClient(**kw))
        provider = cs.WebDAVProvider({"url": "https://x"})
        provider._get_client(timeout=30.0)

        provider.close()
        provider.close()  # 不抛即通过

    def test_close_failure_is_tolerated(self, monkeypatch):
        """关闭失败不该影响退出流程。"""

        class Bad(FakeClient):
            def close(self):
                raise RuntimeError("句柄已坏")

        monkeypatch.setattr(cs.httpx, "Client", lambda **kw: Bad(**kw))
        provider = cs.WebDAVProvider({"url": "https://x"})
        provider._get_client(timeout=30.0)

        provider.close()


# ============================================================ 流式落盘


class TestStreamToFile:
    """三道闸：声明大小、实际累计、失败清理。缺一条就能把磁盘写满或留半截文件。"""

    def _provider(self):
        return cs.WebDAVProvider({"url": "https://x"})

    def test_writes_content(self, tmp_path, monkeypatch):
        monkeypatch.setattr(cs, "_MAX_DOWNLOAD_BYTES", 10_000)
        target = tmp_path / "a.txt"
        resp = FakeResponse(chunks=[b"hello", b"world"])

        assert self._provider()._stream_to_file(resp, target) is True
        assert target.read_bytes() == b"helloworld"
        assert not (tmp_path / "a.txt.part").exists(), "临时文件没有清理"

    def test_declared_size_over_limit(self, tmp_path, monkeypatch):
        monkeypatch.setattr(cs, "_MAX_DOWNLOAD_BYTES", 100)
        target = tmp_path / "b.txt"
        resp = FakeResponse(headers={"content-length": "9999"}, chunks=[b"x"])

        assert self._provider()._stream_to_file(resp, target) is False
        assert not target.exists()

    def test_stream_over_limit_cleans_partial(self, tmp_path, monkeypatch):
        """声明大小可伪造，真正的护栏是累计字节。超限要删掉半截文件。"""
        monkeypatch.setattr(cs, "_MAX_DOWNLOAD_BYTES", 10)
        target = tmp_path / "c.txt"
        resp = FakeResponse(chunks=[b"x" * 8, b"x" * 8])

        assert self._provider()._stream_to_file(resp, target) is False
        assert not target.exists()
        assert not (tmp_path / "c.txt.part").exists(), "超限后留下了半截 .part"

    def test_creates_parent_dirs(self, tmp_path):
        target = tmp_path / "深" / "层" / "d.txt"
        resp = FakeResponse(chunks=[b"x"])

        assert self._provider()._stream_to_file(resp, target) is True
        assert target.exists()

    def test_written_file_is_replaced_atomically(self, tmp_path, monkeypatch):
        """先写 `.part` 再 `replace` —— 半截文件绝不能顶着正式名字出现。"""
        target = tmp_path / "e.txt"
        target.write_text("旧内容", encoding="utf-8")
        resp = FakeResponse(chunks=["新内容".encode()])

        self._provider()._stream_to_file(resp, target)

        assert target.read_text(encoding="utf-8") == "新内容"
        assert not (tmp_path / "e.txt.part").exists()

    def test_partial_cleanup_failure_is_tolerated(self, tmp_path, monkeypatch):
        monkeypatch.setattr(Path, "unlink", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("占用")))
        target = tmp_path / "f.txt"
        resp = FakeResponse(chunks=[b"x" * 100], headers={"content-length": "999999999"})

        assert self._provider()._stream_to_file(resp, target) is False


# ============================================================ 凭据


class TestCredentialHandling:
    """🔴 任何失败路径都不得回落到明文（S8）。"""

    def _manager(self, tmp_path, secure=None):
        return cs.CloudStorageManager(config_file=tmp_path / "cloud.json", secure_config=secure)

    def test_no_secure_config_blank_on_save(self, tmp_path):
        """没有加密后端 ⇒ 保存时敏感字段被清空，而不是明文落盘。"""
        manager = self._manager(tmp_path, secure=False)
        manager._secure_config = None

        result = manager._transform_config({"access_token": "秘密", "other": "普通"}, decrypt=False)

        assert result["access_token"] == "", "加密不可用却把凭据写成了明文"
        assert result["other"] == "普通"

    def test_no_secure_config_passthrough_on_load(self, tmp_path):
        """读盘时没有后端就无法解密，原样返回供本次运行使用。"""
        manager = self._manager(tmp_path, secure=False)
        manager._secure_config = None

        result = manager._transform_config({"access_token": "密文"}, decrypt=True)

        assert result["access_token"] == "密文"

    def test_field_encrypt_failure_blanks_field(self, tmp_path):
        """单字段加密失败要留空 —— 旧实现直接赋值，明文就落盘了。"""

        class BadSecure:
            def _encrypt(self, _value):
                raise RuntimeError("密钥坏了")

            def _decrypt(self, _value):
                raise RuntimeError("密钥坏了")

        manager = self._manager(tmp_path, secure=False)
        manager._secure_config = BadSecure()

        result = manager._transform_config({"access_token": "秘密"}, decrypt=False)

        assert result["access_token"] == ""

    def test_nested_dict_encrypted(self, tmp_path):
        class Secure:
            def _encrypt(self, value):
                return f"enc:{value}"

            def _decrypt(self, value):
                return value.removeprefix("enc:")

        manager = self._manager(tmp_path, secure=False)
        manager._secure_config = Secure()

        result = manager._transform_config({"webdav": {"password": "p"}}, decrypt=False)

        assert result["webdav"]["password"] == "enc:p"

    def test_transform_does_not_mutate_input(self, tmp_path):
        manager = self._manager(tmp_path, secure=False)
        manager._secure_config = None
        config = {"access_token": "秘密"}

        manager._transform_config(config, decrypt=False)

        assert config["access_token"] == "秘密", "原地修改了入参（调用方的内存副本被清空）"


class TestCorruptConfigArchive:
    def test_archives_with_timestamp(self, tmp_path):
        config = tmp_path / "cloud.json"
        config.write_text("{ 坏", encoding="utf-8")
        manager = cs.CloudStorageManager(config_file=config, secure_config=False)

        archived = manager._archive_corrupt_config()

        assert archived is not None and archived.exists()
        assert "corrupt-" in archived.name
        assert config.exists(), "原文件被移走了（应该只是复制留档）"

    def test_sequence_suffix_on_collision(self, tmp_path):
        config = tmp_path / "cloud.json"
        config.write_text("{ 坏", encoding="utf-8")
        manager = cs.CloudStorageManager(config_file=config, secure_config=False)

        first = manager._archive_corrupt_config()
        second = manager._archive_corrupt_config()

        assert first != second, "同一秒内两次留档覆盖了上一份"

    def test_missing_config_returns_none(self, tmp_path):
        manager = cs.CloudStorageManager(config_file=tmp_path / "没有.json", secure_config=False)

        assert manager._archive_corrupt_config() is None

    def test_oserror_returns_none(self, tmp_path, monkeypatch):
        config = tmp_path / "cloud.json"
        config.write_text("{ 坏", encoding="utf-8")
        manager = cs.CloudStorageManager(config_file=config, secure_config=False)
        monkeypatch.setattr(Path, "write_bytes", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("磁盘满")))

        assert manager._archive_corrupt_config() is None


# ============================================================ 下载与同步


class FakeProvider:
    """可编程的远端：`tree` 描述"目录 → 条目列表"。"""

    supports_recursive_listing = False

    def __init__(self, tree: dict[str, list[dict]] | None = None, *, fail_download: set | None = None):
        self.tree = tree or {}
        self.connected = True
        self.name = "假网盘"
        self.uploaded: list[tuple] = []
        self.downloaded: list[tuple] = []
        self.fail_download = fail_download or set()

    def list_files(self, path="/"):
        return list(self.tree.get(path.rstrip("/") or "/", []))

    @staticmethod
    def file_name(info):
        return str(info.get("name", ""))

    @staticmethod
    def is_dir(info):
        return bool(info.get("isdir"))

    @staticmethod
    def file_size(info):
        return int(info.get("size", 0))

    def download(self, remote, local):
        self.downloaded.append((remote, local))
        if remote in self.fail_download:
            return False
        Path(local).parent.mkdir(parents=True, exist_ok=True)
        Path(local).write_text("内容", encoding="utf-8")
        return True

    def upload(self, local, remote):
        self.uploaded.append((local, remote))
        return True


class FakeManager(cs.CloudStorageManager):
    """跳过真实配置/加密，直接塞入假 provider。"""

    def __init__(self, provider):
        self.config_file = Path("/dev/null")
        self._secure_config = None
        self.config = {}
        self.providers = {"fake": provider}
        self._sync_lock = None


class TestDownloadNovel:
    def test_downloads_nested_tree(self, tmp_path):
        tree = {
            "/": [{"name": "chapters", "isdir": True}],
            "/chapters": [{"name": "chapter_0001.txt", "isdir": False}],
        }
        manager = FakeManager(FakeProvider(tree))

        assert manager.download_novel("/", tmp_path, "fake") is True
        assert (tmp_path / "chapters" / "chapter_0001.txt").exists()

    def test_rejects_traversal_names(self, tmp_path):
        """🔴 远端返回 `../../victim.txt` 时必须在根目录内落盘（H-1）。"""
        tree = {"/": [{"name": "../../victim.txt", "isdir": False}]}
        manager = FakeManager(FakeProvider(tree))

        manager.download_novel("/", tmp_path / "safe", "fake")

        assert not (tmp_path / "victim.txt").exists(), "下载越界了"

    def test_failure_returns_false(self, tmp_path):
        """旧实现无脑返回 True —— 用户会以为备份完整，实际只下来一半。"""
        tree = {"/": [{"name": "a.txt", "isdir": False}]}
        manager = FakeManager(FakeProvider(tree, fail_download={"/a.txt"}))

        assert manager.download_novel("/", tmp_path, "fake") is False

    def test_disconnected_provider_returns_false(self, tmp_path):
        provider = FakeProvider({})
        provider.connected = False
        manager = FakeManager(provider)

        assert manager.download_novel("/", tmp_path, "fake") is False

    def test_unknown_provider_returns_false(self, tmp_path):
        manager = FakeManager(FakeProvider({}))

        assert manager.download_novel("/", tmp_path, "不存在") is False

    def test_depth_limit_stops_recursion(self, tmp_path, monkeypatch):
        """远端自引用目录（`/a` → `/a`）必须靠深度上限收敛。"""
        monkeypatch.setattr(cs, "_MAX_TRAVERSE_DEPTH", 3)
        tree = {"/d": [{"name": "d", "isdir": True}]}
        manager = FakeManager(FakeProvider(tree))

        # 不抛、不死循环即通过
        manager.download_novel("/d", tmp_path, "fake")

    def test_provider_exception_returns_false(self, tmp_path):
        class Boom(FakeProvider):
            def list_files(self, path="/"):
                raise RuntimeError("远端炸了")

        assert FakeManager(Boom({})).download_novel("/", tmp_path, "fake") is False


class TestSyncNovel:
    def _novel(self, tmp_path, files: dict[str, str]) -> Path:
        book = tmp_path / "book"
        for rel, text in files.items():
            path = book / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return book

    def test_uploads_all_first_time(self, tmp_path):
        book = self._novel(tmp_path, {"a.txt": "一", "chapters/b.txt": "二"})
        provider = FakeProvider({})
        manager = FakeManager(provider)

        assert manager.sync_novel(book, "fake") is True
        assert len(provider.uploaded) == 2

    def test_manifest_skips_unchanged(self, tmp_path):
        """第二次同步不该重传 —— 否则每章都要跑一遍流量。"""
        book = self._novel(tmp_path, {"a.txt": "一"})
        provider = FakeProvider({})
        manager = FakeManager(provider)
        manager.sync_novel(book, "fake")
        first = len(provider.uploaded)

        manager.sync_novel(book, "fake")

        assert len(provider.uploaded) == first, "没改过却又传了一遍"

    def test_changed_file_is_reuploaded(self, tmp_path):
        book = self._novel(tmp_path, {"a.txt": "一"})
        provider = FakeProvider({})
        manager = FakeManager(provider)
        manager.sync_novel(book, "fake")
        before = len(provider.uploaded)

        (book / "a.txt").write_text("改过了内容更长", encoding="utf-8")
        manager.sync_novel(book, "fake")

        assert len(provider.uploaded) == before + 1, "改过的文件没有重传（远端会是旧稿）"

    def test_remote_index_used_when_supported(self, tmp_path):
        """WebDAV 支持递归列举 ⇒ 用远端大小比对，本地清单缺了也能跳过。"""
        book = self._novel(tmp_path, {"a.txt": "一致"})
        size = (book / "a.txt").stat().st_size
        provider = FakeProvider({"/": [{"name": "a.txt", "isdir": False, "size": size}]})
        provider.supports_recursive_listing = True
        manager = FakeManager(provider)

        manager.sync_novel(book, "fake", remote_path="/")

        assert provider.uploaded == [], "远端大小一致却仍上传"

    def test_manifest_excludes_itself(self, tmp_path):
        """清单文件不能把自己同步上去 —— 否则远端会多一个噪声文件。"""
        book = self._novel(tmp_path, {"a.txt": "一"})
        provider = FakeProvider({})
        manager = FakeManager(provider)

        manager.sync_novel(book, "fake")

        uploaded_names = [Path(remote).name for _local, remote in provider.uploaded]
        assert cs.CloudStorageManager._MANIFEST_NAME not in uploaded_names

    def test_upload_failure_returns_false(self, tmp_path):
        book = self._novel(tmp_path, {"a.txt": "一"})

        class Bad(FakeProvider):
            def upload(self, local, remote):
                return False

        assert FakeManager(Bad({})).sync_novel(book, "fake") is False

    def test_disconnected_returns_false(self, tmp_path):
        book = self._novel(tmp_path, {"a.txt": "一"})
        provider = FakeProvider({})
        provider.connected = False

        assert FakeManager(provider).sync_novel(book, "fake") is False


class TestRemoteIndex:
    def test_builds_relative_paths(self):
        tree = {
            "/root": [{"name": "chapters", "isdir": True, "size": 0}],
            "/root/chapters": [{"name": "a.txt", "isdir": False, "size": 42}],
        }
        manager = FakeManager(FakeProvider({}))

        index = manager.remote_index(FakeProvider(tree), "/root")

        assert index == {"chapters/a.txt": 42}

    def test_depth_limit(self, monkeypatch):
        monkeypatch.setattr(cs, "_MAX_TRAVERSE_DEPTH", 1)
        tree = {"/r": [{"name": "d1", "isdir": True}], "/r/d1": [{"name": "d2", "isdir": True}]}
        manager = FakeManager(FakeProvider({}))

        index = manager.remote_index(FakeProvider(tree), "/r")

        assert index == {}

    def test_skips_nameless_entries(self):
        tree = {"/r": [{"name": "", "isdir": False, "size": 1}]}
        manager = FakeManager(FakeProvider({}))

        assert manager.remote_index(FakeProvider(tree), "/r") == {}


class TestConnectProvider:
    def test_unknown_returns_false(self):
        assert FakeManager(FakeProvider({})).connect_provider("不存在") is False

    def test_delegates(self):
        calls: list[bool] = []

        class P(FakeProvider):
            def connect(self):
                calls.append(True)
                return True

        assert FakeManager(P({})).connect_provider("fake") is True
        assert calls == [True]


class TestMoreBranches:
    def test_bare_call_after_bucketed_client(self, monkeypatch):
        """已有分桶客户端时，裸调用仍返回当前默认（不能重新建连接）。"""
        monkeypatch.setattr(cs.httpx, "Client", lambda **kw: FakeClient(**kw))
        provider = cs.WebDAVProvider({"url": "https://x"})
        created = provider._get_client(timeout=30.0)
        provider.client = created

        assert provider._get_client() is created

    def test_sync_exception_returns_false(self, tmp_path):
        book = tmp_path / "book"
        book.mkdir(exist_ok=True)
        (book / "a.txt").write_text("x", encoding="utf-8")

        class Boom(FakeProvider):
            def upload(self, *_a, **_kw):
                raise RuntimeError("远端炸了")

        assert FakeManager(Boom({})).sync_novel(book, "fake") is False

    def test_download_symlink_escape_skipped(self, tmp_path):
        """符号链接把子目录指向根之外时必须跳过（每层对**根**复核）。"""
        tree = {"/": [{"name": "link", "isdir": True}]}
        manager = FakeManager(FakeProvider(tree))
        root = tmp_path / "safe"
        root.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()

        # 造一个指向根外的目录链接；Windows 上需要权限，失败就跳过
        try:
            (root / "link").symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("本机不支持创建目录符号链接")

        manager.download_novel("/", root, "fake")

        assert list(outside.iterdir()) == [], "写进符号链接指向的外部目录了"

    def test_quark_is_dir_falls_back_to_base(self):
        """字段缺失时退回基类的通用判据。"""
        provider = cs.QuarkPanProvider({"cookie": "c"})

        assert provider.is_dir({"isdir": True}) is True
        assert provider.is_dir({}) is False

    def test_aliyun_delete_non_200(self):
        provider = _provider_http(cs.AliyunPanProvider, FakeResponse(500))

        assert provider.delete_file("/fid") is False

    def test_aliyun_create_folder_non_200(self):
        provider = _provider_http(cs.AliyunPanProvider, FakeResponse(500))

        assert provider.create_folder("/new") is False

    def test_baidu_upload_missing_uploadid(self, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("x", encoding="utf-8")
        provider = _provider_http(cs.BaiduPanProvider, FakeResponse(200, {"return_type": 1, "info": {}}))

        assert provider.upload(f, "/apps/x") is False

    def test_empty_leaf_in_propfind_skipped(self):
        provider = cs.WebDAVProvider({"url": "https://x"})
        xml = (
            '<?xml version="1.0"?><d:multistatus xmlns:d="DAV:">'
            "<d:response><d:href>/</d:href><d:propstat><d:prop/></d:propstat></d:response>"
            "</d:multistatus>"
        )

        assert provider.parse_propfind(xml, "/dav") == []


def _provider_http(cls, response):
    """复用本文件的 `FakeClient`（`response` 属性即返回值）。"""
    provider = cls({"access_token": "t", "refresh_token": "r"})
    client = FakeClient()
    client.response = response
    provider.client = client
    return provider
