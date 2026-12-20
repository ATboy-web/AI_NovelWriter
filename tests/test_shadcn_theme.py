"""新增「极简中性 shadcn」主题的回归：默认值、令牌、换肤与跨端同步。"""

from __future__ import annotations

from app import theme_system as ts
from app.config import DEFAULT_CONFIG
from app.design_tokens import DesignTokens
from app.ui_style import UIStyle

REPO = __import__("pathlib").Path(__file__).resolve().parent.parent
KT_TOKENS = (
    REPO
    / "mobile-app"
    / "novel-app"
    / "app"
    / "src"
    / "main"
    / "java"
    / "com"
    / "ainovelwriter"
    / "ui"
    / "theme"
    / "ThemeTokens.kt"
)


class TestShadcnTheme:
    def test_shadcn_is_registered_and_is_the_default(self):
        assert "shadcn" in ts.THEME_IDS
        assert ts.DEFAULT_THEME == "shadcn"
        assert ts.normalize_theme("shadcn") == "shadcn"
        assert ts.normalize_theme("legacy-light") == "shadcn"

    def test_new_config_defaults_to_shadcn(self):
        assert DEFAULT_CONFIG["theme"] == "shadcn"

    def test_tokens_follow_shadcn_neutral_dark_palette(self):
        pal = ts.THEMES["shadcn"]
        assert pal["bg_dark"] == "#09090b"
        assert pal["bg_card"] == "#18181b" and pal["bg_light"] == "#18181b"
        assert pal["text_primary"] == "#fafafa" and pal["text_muted"] == "#a1a1aa"
        assert pal["accent"] == "#1d4ed8" and pal["border_focus"] == pal["accent_light"]

    def test_style_params_for_compact_shadcn_density(self):
        params = ts.STYLE_PARAMS["shadcn"]
        assert params["borderwidth"] == 1
        assert params["primary_pad"] == (16, 8)
        assert params["tree_row_height"] == 28

    def test_set_palette_and_design_tokens_follow_default(self):
        UIStyle.set_palette("shadcn")
        assert UIStyle.ACTIVE_THEME == "shadcn"
        assert UIStyle.COLORS["bg_dark"] == "#09090b"
        assert DesignTokens.COLORS["bg_primary"] == "#09090b"

    def test_mobile_tokens_generated_with_shadcn(self):
        content = KT_TOKENS.read_text(encoding="utf-8")
        assert '"shadcn" to mapOf(' in content
        assert 'const val DEFAULT_THEME = "shadcn"' in content
        assert '"shadcn" to "极简中性"' in content
