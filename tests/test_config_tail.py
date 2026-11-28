"""`config` 最后 19 行：迁移留档、Profile 边界、密钥明文拒绝。

## 这批判据的后果

`config` 是全应用配置的唯一入口。这里每一行都对应一次**事故**：

| 分支 | 错了会怎样 |
|---|---|
| 迁移前留档失败只告警 | 留档不了就算了，但不能让迁移本身失败（否则用户打不开应用） |
| 留档文件已存在就跳过 | 同一天多次迁移不覆盖上一份留档 —— 那是回滚依据 |
| `active_profile` 读不到回落 default | 不能返回 None，否则 `get()` 里 `prof` 是 None 直接崩 |
| `profiles` 结构坏了给默认骨架 | 面板要能直接画，不能抛 |
| 无加密后端时 refused 写非默认 Profile 密钥 | 否则密钥**明文落盘**（S8 同类问题） |
| `get()` 敏感字段优先走 SecureConfig | 托盘/设置页读密钥必须拿到解密值 |
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import config as cfg
from app.config import AI_PROFILE_DEFAULTS, DEFAULT_PROFILE_NAME, PROFILES_SECTION, AppConfig


@pytest.fixture
def home(tmp_path, monkeypatch):
    """把 `Path.home()` 指到临时目录 —— 不碰开发机上的真实配置。"""
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    return tmp_path


@pytest.fixture
def app_config(home) -> AppConfig:
    return AppConfig()


class TestSecureConfigInitFailure:
    def test_init_failure_sets_none(self, home, monkeypatch):
        """加密组件初始化失败 ⇒ `_secure_config is None`（237-238），**不能阻断启动**。

        密钥文件可能来自别的账户、或磁盘损坏 —— 这种情况下应用仍要能打开，
        只是"不保存密钥"。
        """
        import app.secure_config as sc

        monkeypatch.setattr(sc, "SecureConfig", lambda: (_ for _ in ()).throw(RuntimeError("密钥文件坏了")))

        config = AppConfig()

        assert config._secure_config is None
        assert config.config, "配置没有加载（启动会直接失败）"


class TestNonObjectRoot:
    def test_list_root_raises_value_error(self, home):
        """配置根节点是数组 ⇒ `_load` 内部抛 ValueError（262）。

        这是"配置被写坏"的信号，`_load` 外层会捕获并回落默认值。
        """
        config_dir = home / ".ai_novel_writer"
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / "config.json").write_text("[]", encoding="utf-8")

        config = AppConfig()

        assert isinstance(config.config, dict), "坏配置没有回落默认值"


class TestMigrationBackup:
    def test_backup_created_once(self, app_config, home):
        """迁移前留档要真的写文件，且**同一天只留一份**（412 行跳过重复）。

        留档是回滚到单 Profile 格式的唯一依据 —— 被覆盖就失去意义。
        """
        config_dir = home / ".ai_novel_writer"
        app_config.config_file.write_text(json.dumps({"model": "m"}), encoding="utf-8")

        app_config._write_migration_backup()
        first = list(config_dir.glob("config.pre-v3-profiles-*.json"))
        app_config._write_migration_backup()
        second = list(config_dir.glob("config.pre-v3-profiles-*.json"))

        assert first, "没有生成迁移留档"
        assert len(second) == len(first), "同一天多次迁移覆盖了留档"

    def test_backup_oserror_only_warns(self, app_config, monkeypatch):
        """留档失败只告警（415-416）—— 不能因此让迁移失败、应用打不开。"""
        logs: list[str] = []
        monkeypatch.setattr(cfg.logger, "warning", lambda msg, *a: logs.append(str(msg)))

        app_config.config_file.write_text("{}", encoding="utf-8")
        monkeypatch.setattr(Path, "write_bytes", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("磁盘满")))

        app_config._write_migration_backup()  # 不抛即通过

        assert any("留档" in line for line in logs), "留档失败没有留下告警"


class TestActiveProfileFallback:
    def test_missing_active_falls_back_to_default(self, app_config):
        """`active_profile` 读不到有效名字 ⇒ 回落 `default`（427）。

        返回 None 的话 `get()` 里 `prof` 就是 None，读任何字段都崩。
        """
        section = app_config.config.setdefault(PROFILES_SECTION, {})
        section["active_profile"] = ""

        assert app_config.active_profile == DEFAULT_PROFILE_NAME

    def test_unknown_active_is_returned_as_is(self, app_config):
        """⚠️ 实测：`active_profile` 只对**空值**回落 default；
        指向不存在的档案时**原样返回**。

        这是有意还是遗漏，从代码看不出（没有注释）。用例按实测行为写，
        并标注这个不一致 —— 若将来改成"未知也回落"，这条会红。
        """
        section = app_config.config.setdefault(PROFILES_SECTION, {})
        section["active_profile"] = "根本不存在的档案"

        assert app_config.active_profile == "根本不存在的档案"

        # 但读该档案的字段时会走 `_active_profile_dict` 的 setdefault 兜底，
        # 得到一个"字段全默认"的档案 —— 不会 KeyError。
        assert app_config.get("model") == AI_PROFILE_DEFAULTS["model"]


class TestProfileNamesAndDict:
    def test_default_inserted_when_missing(self, app_config):
        """`profile_names` 必须**包含** default（458）—— 即便存档里没有它。

        少了它，设置页的下拉框里就没有"默认"选项，用户切不回去。
        """
        section = app_config.config.setdefault(PROFILES_SECTION, {})
        section["profiles"] = {"工作": {"model": "m"}}

        assert DEFAULT_PROFILE_NAME in app_config.profile_names()
        assert app_config.profile_names()[0] == DEFAULT_PROFILE_NAME, "default 不在首位"

    def test_broken_profiles_returns_skeleton(self, app_config):
        """`profiles` 结构坏了 ⇒ 返回只含 default 的骨架（468），不抛。"""
        app_config.config[PROFILES_SECTION] = {"profiles": "不是字典"}

        profiles = app_config.profiles()

        assert list(profiles) == [DEFAULT_PROFILE_NAME]
        assert profiles[DEFAULT_PROFILE_NAME] == dict(AI_PROFILE_DEFAULTS)


class TestCreateProfileNormalization:
    def test_missing_section_is_normalized(self, app_config):
        """`ai` 段不存在时先规范化再写（528-529）。

        不规范化的话 `section` 仍是 None，下一句 `section.setdefault` 直接
        AttributeError —— 表现为"新建档案按钮点了报错"。
        """
        app_config.config.pop(PROFILES_SECTION, None)

        name = app_config.create_profile("新档案")

        assert name == "新档案"
        assert app_config.config[PROFILES_SECTION]["profiles"]["新档案"]


class TestDeleteProfileGuards:
    def test_unknown_raises(self, app_config):
        with pytest.raises(ValueError, match="不存在"):
            app_config.delete_profile("根本没有")

    def test_last_profile_cannot_be_deleted(self, app_config):
        profiles = app_config.profiles()
        if len(profiles) > 1:
            pytest.skip("默认就有多个档案")
        only = next(iter(profiles))

        with pytest.raises(ValueError, match="至少要保留"):
            app_config.delete_profile(only)


class TestRenameProfileGuards:
    def test_unknown_old_raises(self, app_config):
        with pytest.raises(ValueError, match="不存在"):
            app_config.rename_profile("没有这个", "新名")

    def test_conflict_raises(self, app_config):
        app_config.create_profile("乙")
        profile_names = app_config.profile_names()
        if len(profile_names) < 2:
            pytest.skip("需要至少两个档案")

        with pytest.raises(ValueError, match="已存在"):
            app_config.rename_profile(profile_names[0], profile_names[1])


class TestPlaintextRefusal:
    def test_non_default_profile_without_secure_config_raises(self, app_config, monkeypatch):
        """🔴 无加密后端时，给**非默认** Profile 存密钥必须拒绝（606-607）。

        默认 Profile 的密钥走顶层 `api_key`（v2 兼容），非默认的只能进
        `ai_keys` 容器 —— 而容器是加密的。没有后端就写进去 = 明文落盘。
        """
        app_config._secure_config = None
        app_config.create_profile("工作")
        app_config.switch_profile("工作") if hasattr(app_config, "set_active_profile") else None
        section = app_config.config.setdefault(PROFILES_SECTION, {})
        section["active_profile"] = "工作"

        with pytest.raises(RuntimeError, match="拒绝以明文保存"):
            app_config._set_active_api_key("sk-secret-value")

    def test_default_profile_without_secure_config_is_allowed(self, app_config):
        """默认 Profile 可以（v2 兼容：它本来就存顶层 `api_key`）。"""
        app_config._secure_config = None
        section = app_config.config.setdefault(PROFILES_SECTION, {})
        section["active_profile"] = DEFAULT_PROFILE_NAME

        app_config._set_active_api_key("sk-secret-value")

        assert app_config.config["api_key"] == "sk-secret-value"


class TestGetSensitiveFallback:
    def test_secure_config_value_preferred(self, app_config, monkeypatch):
        """敏感字段优先走 SecureConfig（630-632）—— 那是解密后的真值。"""

        class FakeSecure:
            def get_ai_key(self, name):
                return f"解密后的{name}"

            def set_ai_key(self, *_a):
                pass

            def _decrypt(self, value):
                return value

            def _encrypt(self, value):
                return value

        app_config._secure_config = FakeSecure()

        # ❗ 敏感字段的取值入口是 `profile_api_key()`（内部走 `get_ai_key`），
        # 不是 `_secure_config.get(key)`。
        assert app_config.profile_api_key() == f"解密后的{app_config.active_profile}"

    def test_empty_secure_value_falls_back_to_config(self, app_config):
        """SecureConfig 返回空 ⇒ 回落到内存配置（632 行不返回）。"""

        class EmptySecure:
            def get_ai_key(self, _name):
                return ""

            def set_ai_key(self, *_a):
                pass

            def _decrypt(self, value):
                return value

            def _encrypt(self, value):
                return value

        app_config._secure_config = EmptySecure()
        app_config.config["api_key"] = "内存里的值"

        assert app_config.profile_api_key() == "内存里的值"


class TestGetNonApiSensitiveField:
    """`get()` 对**非 api_key** 的敏感字段走 `SecureConfig.get(key)`（630-632）。

    `api_key` 有专用分支（`profile_api_key`，支持多档案），其余敏感字段
    （`refresh_token` / `proxy_password` 之类）走这条通用路径。
    """

    def test_other_sensitive_field_prefers_secure_config(self, app_config):
        field = next((f for f in AppConfig.SENSITIVE_FIELDS if f != "api_key"), None)
        if field is None:
            pytest.skip("本版本没有除 api_key 外的敏感字段")

        class FakeSecure:
            def get(self, key):
                return f"解密后的{key}"

            def get_ai_key(self, _name):
                return ""

            def set_ai_key(self, *_a):
                pass

            def _decrypt(self, value):
                return value

            def _encrypt(self, value):
                return value

        app_config._secure_config = FakeSecure()

        assert app_config.get(field) == f"解密后的{field}"

    def test_other_sensitive_field_empty_falls_back(self, app_config):
        field = next((f for f in AppConfig.SENSITIVE_FIELDS if f != "api_key"), None)
        if field is None:
            pytest.skip("本版本没有除 api_key 外的敏感字段")

        class EmptySecure:
            def get(self, _key):
                return ""

            def get_ai_key(self, _name):
                return ""

            def set_ai_key(self, *_a):
                pass

            def _decrypt(self, value):
                return value

            def _encrypt(self, value):
                return value

        app_config._secure_config = EmptySecure()
        app_config.config[field] = "内存值"

        assert app_config.get(field) == "内存值", "加密值取不到时没有回落到内存配置"
