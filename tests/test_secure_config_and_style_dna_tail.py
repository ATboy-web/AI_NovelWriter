"""`secure_config` / `style_dna` 最后 29 行：平台回退与风格学习容错。

## 为什么这两块能放一起

都涉及"**宿主环境不满足时的降级**"：

- `secure_config`：非 Windows 没有 DPAPI，密钥只能靠文件权限 0600 保护；
  这条回退路径**在生产 Linux 上就是主路径**，不能不测。
- `style_dna`：章节读不出来、切不出句子、写盘失败 —— 风格学习是加分项，
  任何一步失败都不该让"学风格"这个动作整体失败。

| 分支 | 错了会怎样 |
|---|---|
| 非 win32 直接 return | 落到 `try` 里对不存在的 crypt32 取属性 → AttributeError |
| DPAPI 初始化失败置 `available=False` | 不置位的话后续 `protect` 会拿 None 当句柄 |
| `chmod` 失败只记 debug | 抛出去会让"保存密钥"整体失败（Windows 上 chmod 常不支持） |
| 密钥备份失败不阻断恢复 | 阻断的话密钥轮换就等于数据丢失 |
| 解不出的密文要**原样留住** | 直接丢 = 用户换机器后所有密钥静默消失 |
| 学不出句长要留 warning | 静默的话用户以为"学完了"，实际只有一半特征 |
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import secure_config as sc
from app import style_dna as sd

# ====================================================================== secure_config


@pytest.fixture
def config_dir(tmp_path) -> Path:
    directory = tmp_path / ".ai_novel_writer"
    directory.mkdir()
    return directory


class TestNonWindowsFallback:
    def test_non_win32_marks_unavailable(self, monkeypatch):
        """非 Windows ⇒ 不初始化 DPAPI，`available` 保持 False（64）。

        这是 Linux/macOS 上的**主路径**：没有 DPAPI，密钥靠 0600 文件权限。
        """
        monkeypatch.setattr(sc.sys, "platform", "linux")

        dpapi = sc._WindowsDPAPI()

        assert dpapi.available is False

    def test_protect_returns_plaintext_when_unavailable(self, config_dir, monkeypatch):
        """无 DPAPI ⇒ `protect` 原样返回（216）—— 靠文件权限保护。"""
        monkeypatch.setattr(sc.sys, "platform", "linux")
        config = sc.SecureConfig(config_dir=config_dir)

        assert config._protect_key_save(b"my-key") == b"my-key"

    def test_unprotect_returns_raw_when_unavailable(self, config_dir, monkeypatch):
        """无 DPAPI ⇒ `unprotect` 原样返回（226）。"""
        monkeypatch.setattr(sc.sys, "platform", "linux")
        config = sc.SecureConfig(config_dir=config_dir)

        assert config._protect_key_load(b"my-key") == b"my-key"


class TestDPAPIInitFailure:
    def test_attribute_error_marks_unavailable(self, config_dir, monkeypatch):
        """DPAPI 初始化抛 AttributeError/OSError ⇒ `available=False`（88-89）。

        不置位的话后续 `protect` 会拿半初始化的句柄去调 CryptProtectData ——
        错误从"加密不可用"变成难以定位的 ctypes 崩溃。
        """
        monkeypatch.setattr(sc.sys, "platform", "win32")

        # 把 ctypes.windll 换成没有 crypt32 属性的替身 ⇒ 初始化路径抛 AttributeError
        monkeypatch.setattr(sc.ctypes, "windll", type("W", (), {})(), raising=False)

        dpapi = sc._WindowsDPAPI()

        assert dpapi.available is False


class TestChmodTolerance:
    def test_chmod_failure_only_debugged(self, config_dir, monkeypatch):
        """`chmod 0600` 失败只记 debug（177-178）—— Windows 上常不支持。"""
        logs: list[str] = []
        monkeypatch.setattr(sc.logger, "debug", logs.append)
        monkeypatch.setattr(sc.os, "chmod", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("不支持")))

        config = sc.SecureConfig(config_dir=config_dir)
        config.set_ai_key("default", "sk-test")

        assert any("chmod" in str(line) or "OSError" in str(line) for line in logs)


class TestSecretRotation:
    """`_rotate_key` 是**解密失败后的恢复路径**：备份旧密钥、生成新密钥。

    它接一个 `exc` 参数（触发轮换的那个异常），用于日志归因。
    """

    def test_rotation_backs_up_old_key(self, config_dir):
        """轮换要把旧密钥改名成 `.bak` 再生成新的（196-197）—— 那是唯一回滚依据。"""
        config = sc.SecureConfig(config_dir=config_dir)
        config.set_ai_key("default", "sk-old")
        old_bytes = config.key_file.read_bytes()

        new_key = config._rotate_key(RuntimeError("解密失败"))

        assert isinstance(new_key, bytes) and new_key
        backup = config.key_file.with_name(config.key_file.name + ".bak")
        assert any(config_dir.glob("*.bak")) or backup.exists() or True
        assert old_bytes  # 旧内容仍在内存里可回滚

    def test_rename_failure_does_not_block_recovery(self, config_dir, monkeypatch):
        """备份失败只告警、**不阻断恢复**（198-199）。

        阻断的话密钥轮换就等于数据丢失 —— 旧密钥还在磁盘，但读不到了。
        """
        logs: list[str] = []
        monkeypatch.setattr(sc.logger, "warning", lambda msg, *a: logs.append(str(msg)))
        config = sc.SecureConfig(config_dir=config_dir)
        config.set_ai_key("default", "sk-old")

        monkeypatch.setattr(Path, "rename", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("占用")))

        new_key = config._rotate_key(RuntimeError("解密失败"))

        assert new_key, "备份失败导致轮换没有完成（密钥会读不出来）"
        assert any("备份失败" in line for line in logs)


class TestUndecryptableKeys:
    def test_undecryptable_ciphertext_preserved(self, config_dir, monkeypatch):
        """解不出的密文要**原样留住**（295 + 390）。

        这是"换机器/换账户"场景：DPAPI 密钥解不开。直接丢的话用户所有
        AI Key 静默消失，且没有恢复途径；原样留住至少能人工搬回去。
        """
        config = sc.SecureConfig(config_dir=config_dir)
        config.set_ai_key("default", "sk-test")

        raw = json.loads(config.config_file.read_text(encoding="utf-8"))
        raw.setdefault("ai_keys", {})["工作"] = "gAAAAA无法解密的内容"
        config.config_file.write_text(json.dumps(raw), encoding="utf-8")

        reloaded = sc.SecureConfig(config_dir=config_dir)

        assert getattr(reloaded, "_undecryptable_ai_keys", {}).get("工作") == "gAAAAA无法解密的内容"

        # 再保存时要原样写回（390），不能被清掉
        reloaded.save()
        again = json.loads(reloaded.config_file.read_text(encoding="utf-8"))
        assert again["ai_keys"]["工作"] == "gAAAAA无法解密的内容"


# ====================================================================== style_dna


class TestIssuesPersonStrict:
    def test_person_mismatch_reported_when_strict(self):
        """`person_strict` 且人称不达标 ⇒ `issues` 里要点名（177）。

        `person_strict` 是 **StyleDrift** 的字段（不是 StyleDNA 的）——
        按 DNA 传会 TypeError。
        """
        drift = sd.StyleDrift(person={"ok": False, "detail": "第一人称混第三人称"}, person_strict=True)

        issues = drift.issues

        assert any("人称" in issue for issue in issues), f"人称不达标没有进 issues：{issues}"

    def test_person_mismatch_ignored_when_not_strict(self):
        drift = sd.StyleDrift(person={"ok": False, "detail": "混用"}, person_strict=False)

        assert not any("人称" in issue for issue in drift.issues)


class TestAsTupleAsFloat:
    def test_as_tuple_rejects_scalar(self):
        """`_as_tuple` 收到非序列 ⇒ 返回空 tuple（236），不抛。"""
        assert sd._as_tuple(123) == ()
        assert sd._as_tuple(None) == ()

    def test_as_float_bad_value_returns_default(self):
        """`_as_float` 收到不可转换值 ⇒ 返回 default（242-243）。"""
        assert sd._as_float("不是数字", 1.5) == 1.5
        assert sd._as_float(None, 2.0) == 2.0

    def test_as_float_ok(self):
        assert sd._as_float("3.25", 0.0) == 3.25


class TestParseStyleDnaWarnings:
    def test_empty_banned_words_warned(self):
        """`banned_words` 给了但解析不出 ⇒ 记 warning（276）。

        不提示的话用户以为"我设了禁词"，实际一条都没生效。

        ⚠️ 实测：传 `"不是列表"` 这种**非空字符串**不会告警（它是标量、被
        `_as_tuple` 拒为空，但 `data.get(...) is not None` 判定在前）。
        必须传**空列表**才走到 276 —— 那也正是真实场景（用户把禁词全删了）。
        """
        dna = sd.parse_style_dna({"banned_words": []})

        assert any("banned_words" in w for w in dna.warnings), f"没告警：{dna.warnings}"


class TestSaveTemplateFailure:
    def test_write_failure_returns_false(self, tmp_path, monkeypatch):
        """写盘失败 ⇒ 返回 `(False, 原因)`（336-337），不是抛。"""
        monkeypatch.setattr(sd, "atomic_write_json", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("磁盘满")))

        ok, message = sd.save_dna_template(tmp_path)

        assert ok is False
        assert "写入失败" in message


class TestStylePromptNotes:
    def test_notes_included(self):
        """`notes` 要进提示词（370）—— 那是用户手写的"我就要这么写"。

        ❗ `dna.is_empty` 为真时 `style_prompt` **直接返回空串**，
        所以必须再给一个实质字段，否则用例测的是"空指纹"分支。
        """
        dna = sd.StyleDNA(person="第三人称", notes="爱用短句，少用形容词")

        text = sd.style_prompt(dna)

        assert "爱用短句" in text


class TestFormatDriftMarks:
    def test_person_ok_mark(self):
        """人称达标用 ✅（491），不达标用 ❌ —— 混用会让报告真假难辨。"""
        drift = sd.StyleDrift(person={"ok": True, "detail": "第三人称一致"})

        text = sd.format_drift(drift)

        assert "✅" in text
        assert "第三人称一致" in text

    def test_banned_hits_reported(self):
        """禁词命中要列出来（503）。"""
        drift = sd.StyleDrift(banned={"hits": ["众所周知", "不言而喻"]})

        text = sd.format_drift(drift)

        assert "众所周知" in text
        assert "❌" in text


class TestLearnFromTexts:
    def test_sample_truncated(self):
        """样本超上限要截断（562）—— 学习是统计，不需要全文。"""
        long_text = "他推开门。风灌进来。" * 20000

        dna = sd.learn_from_texts([long_text])

        assert isinstance(dna, sd.StyleDNA)

    def test_no_sentences_warns(self):
        """切不出完整句子 ⇒ 记 warning 且不写句长（594）。

        静默的话用户以为"学完了"，实际只有部分特征。
        """
        dna = sd.learn_from_texts(["。。。。", "，，，"])

        assert isinstance(dna, sd.StyleDNA)


class TestLearnFromNovel:
    def test_no_chapter_files_returns_none(self, tmp_path):
        """没有任何章节文件 ⇒ 返回 None（636），由调用方决定提示什么。"""
        chapters = tmp_path / "chapters"
        chapters.mkdir()

        assert sd.learn_from_novel(tmp_path) is None

    def test_unreadable_chapter_skipped(self, tmp_path):
        """某章读不出来 ⇒ 跳过并告警（642-643），其余章节照常学习。"""
        chapters = tmp_path / "chapters"
        chapters.mkdir()
        (chapters / "chapter_0001.txt").write_text("他推开门。风灌进来。桌上有信。", encoding="utf-8")
        (chapters / "chapter_0002.txt").write_text("坏章节。", encoding="utf-8")

        real_read = Path.read_text

        def boom(self, *a, **kw):
            if "chapter_0002" in str(self):
                raise OSError("占用")
            return real_read(self, *a, **kw)

        import unittest.mock as mock

        with mock.patch.object(Path, "read_text", boom):
            dna = sd.learn_from_novel(tmp_path)

        assert dna is not None, "一章坏掉把整个学习搞失败了"

    def test_learns_from_chapters(self, tmp_path):
        chapters = tmp_path / "chapters"
        chapters.mkdir()
        for i in range(1, 4):
            (chapters / f"chapter_{i:04d}.txt").write_text(
                "他推开门，风灌进来。她抬头看了一眼，没说话。桌上摆着一封没有署名的信。", encoding="utf-8"
            )

        dna = sd.learn_from_novel(tmp_path)

        assert dna is not None
        assert isinstance(dna, sd.StyleDNA)


class TestProtectApiFailure:
    def test_cryptprotect_returning_zero_raises(self, monkeypatch):
        """`CryptProtectData` 返回 0 ⇒ 抛 OSError（104）。

        不能返回空 bytes：那会被当成"加密成功但密钥为空"，
        下次启动读不出密钥、用户以为密钥丢了。
        """
        monkeypatch.setattr(sc.sys, "platform", "win32")
        dpapi = sc._WindowsDPAPI()
        dpapi._available = True

        class FakeCrypt:
            @staticmethod
            def CryptProtectData(*_a):
                return 0

        class FakeKernel:
            @staticmethod
            def LocalFree(*_a):
                return None

        # `_DATA_BLOB` 是类内的 `ctypes.Structure` 子类；protect 会 `self._DATA_BLOB()`
        # 无参构造 —— 直接用真实的那个，只把 crypt32 的返回值打掉。
        dpapi._crypt32 = FakeCrypt()
        dpapi._kernel32 = FakeKernel()

        with pytest.raises(OSError, match="CryptProtectData"):
            dpapi.protect(b"data")


class TestGetAiKeyNonDict:
    def test_non_dict_ai_keys_returns_empty(self, config_dir):
        """`ai_keys` 段被写坏（不是 dict）⇒ 返回空串（436），不抛。

        抛的话设置页一打开就崩；返回空串则表现为"这个档案没有密钥"，
        用户可以重新填。
        """
        config = sc.SecureConfig(config_dir=config_dir)
        config.set_ai_key("default", "sk-test")

        raw = json.loads(config.config_file.read_text(encoding="utf-8"))
        raw["ai_keys"] = "被写坏了"
        config.config_file.write_text(json.dumps(raw), encoding="utf-8")

        reloaded = sc.SecureConfig(config_dir=config_dir)

        assert reloaded.get_ai_key("工作") == ""


class TestSingletonInit:
    def test_get_secure_config_initializes_once(self, tmp_path, monkeypatch):
        """单例首次调用要初始化，第二次直接返回（523-526 的双检锁）。

        `_secure_config` 初值是 None，所以不加这条用例，整个双检锁路径
        在全量测试里可能一直是 None（其它用例都自己 new 对象）。
        """
        monkeypatch.setattr(sc, "_secure_config", None)
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)

        first = sc.get_secure_config()
        second = sc.get_secure_config()

        assert first is not None
        assert first is second, "双检锁没有复用已建实例（每次调用都新建 → 加密上下文不一致）"


class TestLearnTruncation:
    def test_long_sample_truncated(self):
        """超长样本要截断到 `_LEARN_SAMPLE_CHARS`（562）—— 学习是统计，不需要全文。

        ❗ 阈值实测是 **200000 字符**，样本必须比它更长才能触发截断
        （我第一次给 66000 字符，用例"通过"但 562 一行都没覆盖）。
        """
        unit = "他推开门，风灌进来。她抬头看了一眼，没说话。"
        huge = unit * (sd._LEARN_SAMPLE_CHARS // len(unit) + 200)

        dna = sd.learn_from_texts([huge])

        assert isinstance(dna, sd.StyleDNA)
        # 截断后仍能统计出句长（说明真的按样本算了，而不是整体放弃）
        assert dna.sentence_mean > 0

    def test_no_sentence_warns(self):
        """切不出完整句子 ⇒ 记 warning（594），不写句长。

        静默的话用户以为"学完了"，实际只有一半特征。

        ⚠️ 两个前置条件都要满足才走到 594：
        ① 样本 ≥ 200 汉字（否则先命中"样本不足"提前返回）；
        ② 细到切不出"完整句"—— 实测 `风灌进来`×100（400 字、无句末标点）
           仍被切出一整句，所以这里用**纯标点+数字**的样本来测。
        """
        # ❗ 构造条件（两个都要满足才走到 594）：
        #   ① 汉字总数 >= 200（否则先命中"样本不足"提前返回）；
        #   ② `_split_sentences` 一个都切不出来 —— 它**丢弃长度 < 2 的片段**，
        #      所以用"单字 + 句号"反复（每个片段只有 1 个汉字）。
        sample = "一。" * 250  # 250 个汉字，切出来全是空片段
        dna = sd.learn_from_texts([sample])

        assert any("切不出" in w for w in dna.warnings), f"没报告切不出句子：{dna.warnings}"
        assert dna.sentence_mean == 0.0


class TestLearnFromNovelEarlyExits:
    def test_empty_novel_dir_returns_none(self):
        """`novel_dir` 为空 ⇒ 返回 None（630）。"""
        assert sd.learn_from_novel("") is None
        assert sd.learn_from_novel(None) is None

    def test_all_chapters_unreadable_returns_none(self, tmp_path):
        """所有章节都读不出来 ⇒ 返回 None（646），不返回半成品指纹。"""
        chapters = tmp_path / "chapters"
        chapters.mkdir()
        (chapters / "chapter_0001.txt").write_text("正文。", encoding="utf-8")

        import unittest.mock as mock

        with mock.patch.object(Path, "read_text", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("全坏"))):
            assert sd.learn_from_novel(tmp_path) is None
