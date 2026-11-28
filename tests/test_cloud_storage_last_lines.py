"""`cloud_storage` 最后 11 行：双重防御与失败清理。

## 这三类为什么值得补

1. **双重防御不是冗余**：`_safe_local_target` 已经做过 resolve 校验，
   `download_novel.walk` 里还各有一道 `is_relative_to(root)`。
   看起来重复，但防的是 **TOCTOU** —— 检查通过到真正使用之间，
   路径可能被替换成符号链接。只有把"上层这道也生效"测出来，
   才能确认它是活的防御而不是摆设。

2. **失败清理本身也会失败**：`.part` 文件删不掉时只记 debug。
   不测就会在"磁盘满 + 文件被占用"时抛出去，把原始错误盖掉。

3. **分片上传的中间失败**：第 2 片 500 时要立刻返回 False，
   不能继续传（否则百度会收到不完整 block_list）。
"""

from __future__ import annotations

from pathlib import Path

from app import cloud_storage as cs

# ---------------------------------------------------------------- 通用替身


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


class SequencedClient:
    """按调用顺序弹出响应（用于"预上传成功、分片失败"这类序列）。"""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls: list[str] = []
        self.timeout = None

    def _next(self):
        return self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]

    def post(self, url, **kw):
        self.calls.append(f"POST {url}")
        return self._next()

    def get(self, url, **kw):
        self.calls.append(f"GET {url}")
        return self._next()

    def put(self, url, **kw):
        self.calls.append(f"PUT {url}")
        return self._next()

    def close(self):
        pass


class FakeProvider:
    supports_recursive_listing = False

    def __init__(self, tree=None):
        self.tree = tree or {}
        self.connected = True
        self.name = "假网盘"
        self.downloaded: list[tuple] = []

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
        Path(local).parent.mkdir(parents=True, exist_ok=True)
        Path(local).write_text("x", encoding="utf-8")
        return True

    def upload(self, local, remote):
        return True


class FakeManager(cs.CloudStorageManager):
    def __init__(self, provider):
        self.config_file = Path("/dev/null")
        self._secure_config = None
        self.config = {}
        self.providers = {"fake": provider}
        self._sync_lock = None


# ---------------------------------------------------------------- 失败清理


class TestPartCleanup:
    def test_unlink_failure_is_swallowed(self, tmp_path, monkeypatch):
        """`.part` 删不掉只记 debug —— 不能把原始下载错误盖成"清理失败"。"""
        monkeypatch.setattr(cs, "_MAX_DOWNLOAD_BYTES", 10)
        provider = cs.WebDAVProvider({"url": "https://x"})
        target = tmp_path / "a.txt"
        resp = Resp(chunks=[b"x" * 20])  # 超限 ⇒ 走失败分支

        def boom(*_a, **_kw):
            raise OSError("文件被占用")

        monkeypatch.setattr(Path, "unlink", boom)

        assert provider._stream_to_file(resp, target) is False

    def test_real_cleanup_happens(self, tmp_path, monkeypatch):
        """对照组：正常情况下 `.part` 必须被删掉。"""
        monkeypatch.setattr(cs, "_MAX_DOWNLOAD_BYTES", 10)
        provider = cs.WebDAVProvider({"url": "https://x"})
        target = tmp_path / "b.txt"
        resp = Resp(chunks=[b"x" * 20])

        provider._stream_to_file(resp, target)

        assert not target.exists()
        assert not (tmp_path / "b.txt.part").exists()


# ---------------------------------------------------------------- 分片上传


class TestBaiduChunkFailure:
    """❗ `_iter_file_chunks(handle, size=_UPLOAD_CHUNK_BYTES)` 的 `size` 是
    **默认参数**，定义时已绑定 —— `monkeypatch.setattr(cs, "_UPLOAD_CHUNK_BYTES", 4)`
    完全无效（仍然按 4 MB 分片，小文件只有 1 片）。必须替换函数本身。"""

    @staticmethod
    def _small_chunks(monkeypatch, size: int):
        original = cs._iter_file_chunks
        monkeypatch.setattr(cs, "_iter_file_chunks", lambda handle, _size=size: original(handle, _size))

    def _provider(self, client):
        provider = cs.BaiduPanProvider({"access_token": "t", "refresh_token": "r"})
        provider.client = client
        return provider

    def test_second_chunk_failure_returns_false(self, tmp_path, monkeypatch):
        """第 2 片 500 ⇒ 立刻 False，不能继续传（百度会收到不完整 block_list）。"""
        self._small_chunks(monkeypatch, 4)
        f = tmp_path / "a.bin"
        f.write_bytes(b"x" * 20)  # 5 片
        client = SequencedClient([Resp(200, {"uploadid": "uid"}), Resp(500)])
        provider = self._provider(client)

        assert provider.upload(f, "/apps/x") is False
        # 预上传 1 次 + 第 1 片失败 = 2 次；失败后不得再传后面的片
        assert len(client.calls) == 2, f"失败后继续上传了：{client.calls}"

    def test_all_chunks_ok_then_merge_fails(self, tmp_path, monkeypatch):
        """分片都成功但合并失败 ⇒ False（不能因为"片传完了"就当成功）。"""
        self._small_chunks(monkeypatch, 8)
        f = tmp_path / "b.bin"
        f.write_bytes(b"x" * 16)
        client = SequencedClient([Resp(200, {"uploadid": "uid"}), Resp(200), Resp(200), Resp(500)])
        provider = self._provider(client)

        assert provider.upload(f, "/apps/x") is False


# ---------------------------------------------------------------- 阿里 delete


class TestAliyunDeleteException:
    def test_client_raises_returns_false(self):
        """`delete_file` 的异常分支 —— 网络抖动不该让整批操作崩掉。"""

        class Boom(SequencedClient):
            def post(self, url, **kw):
                raise ConnectionError("断网")

        provider = cs.AliyunPanProvider({"access_token": "t"})
        provider.client = Boom([Resp()])

        assert provider.delete_file("/fid") is False


# ---------------------------------------------------------------- 双重防御


class TestDoubleGuard:
    """两道 `is_relative_to(root)` 复核：`_safe_local_target` 之外，walk 里还有一道。

    为什么需要两道：`_safe_local_target` 在自己的 resolve 之后返回，
    到 walk 真正落盘之间有一段窗口（TOCTOU）—— 路径可能被替换成符号链接。
    上层这道就是兜住那个窗口。

    ❗ 本组**不用真实符号链接**：Windows 上建目录链接需要额外权限，
    用例会被 skip，而那几行恰好在 skip 里。改为直接构造
    "第一道被绕过"与"resolve 前后不一致"两种情形，跨平台可跑。
    """

    def test_subdir_recheck_catches_outside_path(self, tmp_path, monkeypatch):
        """模拟"`_safe_local_target` 被绕过"（返回了根外路径）⇒ 上层必须拦住。"""
        root = tmp_path / "safe"
        root.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()

        manager = FakeManager(FakeProvider({"/": [{"name": "sub", "isdir": True}], "/sub": []}))
        monkeypatch.setattr(cs, "_safe_local_target", lambda _base, _name: outside)

        result = manager.download_novel("/", root, "fake")

        assert result is False, "越界目录没有被记为失败"
        assert list(outside.iterdir()) == [], "越界路径被当成目录用了"

    def test_directory_level_recheck_catches_toctou(self, tmp_path, monkeypatch):
        """目录层复核：`child` 的 resolve 在两次检查之间"变了" ⇒ 拦下并返回失败。

        真实世界里这是"检查通过后目录被换成符号链接"；
        这里让 `resolve()` 对同一路径先后返回根内/根外，精确复现那个窗口。
        """
        root = tmp_path / "safe"
        root.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()

        real_resolve = Path.resolve
        state = {"seen": 0}

        # `sub` 的 resolve 一共被调 3 次：
        #   ① `_safe_local_target` 内（(base/leaf).resolve()）
        #   ② 1271 的 child 复核
        #   ③ 1256 的 walk 入口复核  ← 从这次起"变了"
        def resolve_spy(self, *a, **kw):
            if self.name == "sub":
                state["seen"] += 1
                return real_resolve(self, *a, **kw) if state["seen"] <= 2 else outside
            return real_resolve(self, *a, **kw)

        monkeypatch.setattr(Path, "resolve", resolve_spy)
        manager = FakeManager(FakeProvider({"/": [{"name": "sub", "isdir": True}], "/sub": []}))

        result = manager.download_novel("/", root, "fake")

        assert result is False, "目录层没有兜住 TOCTOU 窗口"
        assert state["seen"] >= 3, "目录层复核没有被执行（只有一道防线）"

    def test_normal_download_still_works(self, tmp_path):
        """对照组：双重防御不能把正常下载也拦掉。"""
        tree = {"/": [{"name": "sub", "isdir": True}], "/sub": [{"name": "a.txt", "isdir": False}]}
        manager = FakeManager(FakeProvider(tree))

        assert manager.download_novel("/", tmp_path / "safe", "fake") is True
        assert (tmp_path / "safe" / "sub" / "a.txt").exists()
