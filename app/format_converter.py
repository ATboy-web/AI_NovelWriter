"""
格式转换器 - 将小说内容转换为多种格式
支持: TXT / HTML / EPUB / PDF / DOCX / Markdown
"""

import hashlib
import inspect
import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from loguru import logger

#: PDF 导出可用的中文字体候选（按优先级）。
#: 覆盖三平台：Windows 系统字体、Linux 常见 CJK 包（Noto / 文泉驿 / 文鼎）、macOS 系统字体。
#: ❗ 测试会引用这个常量判断当前环境能否真的生成 PDF —— 保持"一处定义"，
#: 否则代码加了新路径而测试不知道，又会出现"本地过、CI 红"。
CJK_FONT_CANDIDATES = (
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/simsun.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/arphic/uming.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
)


class FormatConverter:
    """小说格式转换器"""

    # ------------------------------------------------------------------ 原子输出

    @staticmethod
    def _tmp_output(output_file: Path) -> Path:
        """为一次导出创建同目录临时文件（L-7）。

        为什么必须同目录：`os.replace` 只在**同一文件系统**内是原子的；
        跨分区（`%TEMP%` → 用户目录）会退化成复制 + 删除，失去原子性。
        """
        output_file.parent.mkdir(parents=True, exist_ok=True)
        handle, tmp = tempfile.mkstemp(
            prefix=f".{output_file.stem}-",
            suffix=output_file.suffix,
            dir=str(output_file.parent),
        )
        os.close(handle)
        return Path(tmp)

    @staticmethod
    def _commit_output(tmp: Path, output_file: Path) -> None:
        """把临时文件原子替换为目标文件。"""
        os.replace(tmp, output_file)

    @staticmethod
    def _discard_output(tmp: Path) -> None:
        try:
            tmp.unlink(missing_ok=True)
        except OSError as exc:
            logger.debug(f"[format_converter] 已忽略异常（OSError）：{exc}")

    SUPPORTED_FORMATS = {
        "txt": {"name": "TXT纯文本", "ext": ".txt", "desc": "纯文本格式，通用性最强"},
        "html": {"name": "HTML网页", "ext": ".html", "desc": "带样式的网页格式"},
        "markdown": {"name": "Markdown", "ext": ".md", "desc": "Markdown标记格式"},
        "epub": {"name": "EPUB电子书", "ext": ".epub", "desc": "电子书阅读器格式"},
        "pdf": {"name": "PDF文档", "ext": ".pdf", "desc": "PDF文档格式"},
        "docx": {"name": "Word文档", "ext": ".docx", "desc": "Microsoft Word格式"},
    }

    def __init__(self, novel_dir: Path = None):
        self.novel_dir = novel_dir
        #: 本次转换发生的降级说明（供 UI 明确告知用户，避免"选 PDF 却拿到 TXT"）。
        self.degradations: List[str] = []
        #: 本次转换的失败原因（convert 返回 None 时供 UI 展示）。
        self.last_error: str = ""

    def _degrade(self, reason: str, fallback: str) -> None:
        """记录一次显式降级：写日志 + 留痕给调用方，绝不静默。"""
        message = f"{reason}，已降级为 {fallback}"
        self.degradations.append(message)
        logger.warning("[format_converter] {}", message)

    # ------------------------------------------------------------------ 插件导出器

    #: 插件导出的格式 key 前缀（与内置 6 种格式的 key 不会撞名）。
    PLUGIN_FORMAT_PREFIX = "plugin:"

    @staticmethod
    def _sanitize_ext(ext: str) -> str:
        """把插件声明的扩展名规范为 `.ext`（只留字母数字）；空/非法回落到 `.bin`。"""
        cleaned = re.sub(r"[^A-Za-z0-9]+", "", str(ext or "").strip().lstrip("."))
        return f".{cleaned.lower()}" if cleaned else ".bin"

    @staticmethod
    def _plugin_exporter_key(plugin_name: str, exporter_name: str, ext: str) -> str:
        digest = hashlib.sha1(f"{plugin_name}:{exporter_name}:{ext}".encode("utf-8")).hexdigest()[:6]
        return f"plugin:{digest}"

    def _plugin_exporters(self) -> Dict[str, Dict]:
        """已启用插件声明的导出器（只读，不触发插件管理器懒建）。

        只保留「有可调用 handler」的条目：没有 handler 的导出格式只是个名字，
        摆进下拉里点下去也导不出东西 —— 那是"看得见、用不了"的假能力。
        """
        try:
            from .plugin_system import loaded_plugin_manager

            manager = loaded_plugin_manager()
            if manager is None:
                return {}
            declared = manager.all_exporters()
        except Exception as exc:  # noqa: BLE001 - 插件不可用不该阻断导出
            logger.debug("[format_converter] 读取插件导出器失败：{}", exc)
            return {}

        out: Dict[str, Dict] = {}
        for index, item in enumerate(declared):
            if not isinstance(item, dict):
                continue
            handler = item.get("handler")
            if not callable(handler):
                continue
            plugin_name = str(item.get("plugin") or "plugin")
            exporter_name = str(item.get("name") or f"插件格式{index + 1}").strip() or f"插件格式{index + 1}"
            ext = self._sanitize_ext(item.get("ext") or "")
            key = self._plugin_exporter_key(plugin_name, exporter_name, ext)
            out[key] = {
                "name": str(item.get("desc") or exporter_name),
                "ext": ext,
                "desc": f"由插件「{plugin_name}」提供" + (f"：{item.get('desc')}" if item.get("desc") else ""),
                # 私有字段：只给 convert() 分发用；UI 渲染只读 name/ext/desc
                "_handler": handler,
                "_plugin": plugin_name,
            }
        return out

    def get_formats(self) -> Dict:
        """内置 6 种格式 + 已启用插件声明的导出格式（键集与 `SUPPORTED_FORMATS` 分开）。

        ❗ `SUPPORTED_FORMATS` 仍是"出厂 6 种"的字面量（守卫测试断言键集精确等于 6），
        插件格式只在运行时经本方法合并进来，`convert()` 也按同一个前缀分发。
        """
        formats = dict(self.SUPPORTED_FORMATS)
        for key, info in self._plugin_exporters().items():
            formats[key] = {"name": info["name"], "ext": info["ext"], "desc": info["desc"]}
        return formats

    def convert(
        self,
        content: str,
        title: str,
        format_type: str,
        chapters: List[Dict] = None,
        metadata: Dict = None,
        images: Dict[str, bytes] = None,
        output_file: Optional[Path] = None,
    ) -> Optional[str]:
        """转换格式，返回输出文件路径。

        `output_file` 给定时写到指定位置（用于"另存为"），否则写到
        `novel_dir/export/<标题><扩展名>`。

        为什么加这个参数：`chapter_ui._export_txt` 等旧入口是"让用户选路径另存"，
        而统一实现原来只会往固定目录写 —— 不加这个参数就没法把旧入口收敛过来，
        于是同一件"导出"的事会永远停留在两套代码上。
        """
        self.degradations = []
        self.last_error = ""
        plugin_info = None
        if format_type in self.SUPPORTED_FORMATS:
            ext = self.SUPPORTED_FORMATS[format_type]["ext"]
        else:
            # 插件导出格式走动态通道：`SUPPORTED_FORMATS` 保持"出厂 6 种"字面量，
            # 运行时由 `get_formats()` 合并、这里按同一 key 找到 handler。
            plugin_info = self._plugin_exporters().get(format_type)
            if plugin_info is None:
                self.last_error = f"不支持的格式：{format_type}"
                return None
            ext = plugin_info["ext"]
        if output_file is not None:
            # 指定了路径就照用，**不要**再被下面的默认命名覆盖
            output_file = Path(output_file)
        else:
            output_dir = self.novel_dir / "export" if self.novel_dir else Path("export")
            output_dir.mkdir(exist_ok=True)
            safe_title = re.sub(r'[<>:"/\\|?*]', "_", title)
            output_file = output_dir / f"{safe_title}{ext}"

        try:
            if format_type == "txt":
                return self._to_txt(content, title, output_file, chapters)
            elif format_type == "html":
                return self._to_html(content, title, output_file, chapters, metadata, images)
            elif format_type == "markdown":
                return self._to_markdown(content, title, output_file, chapters, metadata)
            elif format_type == "epub":
                return self._to_epub(content, title, output_file, chapters, metadata)
            elif format_type == "pdf":
                return self._to_pdf(content, title, output_file, chapters, metadata)
            elif format_type == "docx":
                return self._to_docx(content, title, output_file, chapters, metadata)
            elif plugin_info is not None:
                return self._to_plugin(
                    plugin_info,
                    content,
                    title,
                    output_file,
                    chapters,
                    metadata,
                    images,
                )
        except Exception as e:
            self.last_error = str(e)
            logger.error("[format_converter] 格式转换失败: {}", e)
            return None

        # 不可达：内置格式的键与上面六个分支**一一对应**（由 tests 里的键集断言钉住），
        # 插件格式必须带 handler 才会进 `_plugin_exporters()`，否则在第 183 行就返回 None。
        return None  # pragma: no cover - 键集与分支一一对应，见守卫测试

    def _to_plugin(
        self,
        info: Dict,
        content: str,
        title: str,
        output_file: Path,
        chapters: List[Dict] = None,
        metadata: Dict = None,
        images: Dict[str, bytes] = None,
    ) -> str:
        """调用插件声明的导出 handler，并保持与内置格式一致的原子落盘语义。

        handler 的三种可接受形态（按 `inspect.signature` 适配，插件写起来最省事）：

        - `handler(output_file, content=..., title=..., chapters=..., metadata=..., images=...)`
          —— 自己写文件；
        - `handler(content, title, chapters=..., metadata=...)` 返回 `str`/`bytes`
          —— 由这里写进同目录临时文件再原子替换；
        - `handler(**kwargs)` 吞掉所有关键字。

        失败一律抛回给 `convert()` 的 `except`（记 `last_error` 并返回 None），
        临时文件由 `_discard_output` 清掉 —— 不能留下半个插件格式的输出。
        """
        handler = info["_handler"]
        kwargs = {
            "content": content,
            "title": title,
            "chapters": chapters,
            "metadata": metadata,
            "images": images,
        }

        # 先按关键字探测 handler 是否自己写文件（有 output_file/output_path 形参）
        try:
            params = inspect.signature(handler).parameters
        except (TypeError, ValueError):  # 内置函数等拿不到签名：按"返回内容"处理
            params = {}

        wants_output_file = any(name in params for name in ("output_file", "output_path", "file_path", "path", "out"))

        if wants_output_file:
            accepted = {
                k: v for k, v in kwargs.items() if k in params or any(p.kind == p.VAR_KEYWORD for p in params.values())
            }
            accepted["output_file"] = str(output_file)
            result = handler(**accepted)
            target = Path(result) if isinstance(result, (str, os.PathLike)) and str(result) else output_file
            if target != output_file:
                # handler 返回了另一个路径：按约定把它搬到请求的 output_file
                if target.is_file():
                    tmp = self._tmp_output(output_file)
                    try:
                        tmp.write_bytes(target.read_bytes())
                        self._commit_output(tmp, output_file)
                    except Exception:
                        self._discard_output(tmp)
                        raise
                else:
                    raise FileNotFoundError(f"插件导出器返回的路径不存在：{target}")
            return str(output_file)

        # 返回内容型：只传 handler 能接受的参数
        accepted = {}
        var_kw = any(p.kind == p.VAR_KEYWORD for p in params.values())
        for name, value in kwargs.items():
            if var_kw or name in params:
                accepted[name] = value
        if not params:  # 拿不到签名时按最保守的 (content=..., title=...) 调
            accepted = {"content": content, "title": title}
        produced = handler(**accepted)

        if isinstance(produced, str) and Path(produced).is_file() and len(produced) < 4096 and "\n" not in produced:
            # handler 自己写了文件并把路径返回
            if Path(produced).resolve() != output_file.resolve():
                tmp = self._tmp_output(output_file)
                try:
                    tmp.write_bytes(Path(produced).read_bytes())
                    self._commit_output(tmp, output_file)
                except Exception:
                    self._discard_output(tmp)
                    raise
            return str(output_file)

        if isinstance(produced, bytes):
            payload: bytes = produced
        elif isinstance(produced, str):
            payload = produced.encode("utf-8")
        else:
            payload = json.dumps(produced, ensure_ascii=False, indent=2).encode("utf-8")

        tmp = self._tmp_output(output_file)
        try:
            tmp.write_bytes(payload)
            self._commit_output(tmp, output_file)
        except Exception:
            self._discard_output(tmp)
            raise
        return str(output_file)

    def _to_txt(self, content: str, title: str, output_file: Path, chapters: List[Dict] = None) -> str:
        """转换为TXT"""
        lines = [f"{'=' * 50}", f"  {title}", f"{'=' * 50}", ""]

        if chapters:
            for ch in chapters:
                ch_title = ch.get("title", f"第{ch.get('num', '?')}章")
                ch_content = ch.get("content", "")
                lines.append(f"\n{'=' * 30}")
                lines.append(f"  {ch_title}")
                lines.append(f"{'=' * 30}\n")
                lines.append(ch_content)
                lines.append("")
        else:
            lines.append(content)

        tmp = self._tmp_output(output_file)
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
            self._commit_output(tmp, output_file)
        except Exception:
            self._discard_output(tmp)
            raise

        return str(output_file)

    def _to_html(
        self,
        content: str,
        title: str,
        output_file: Path,
        chapters: List[Dict] = None,
        metadata: Dict = None,
        images: Dict[str, bytes] = None,
    ) -> str:
        """转换为HTML"""
        meta = metadata or {}
        author = meta.get("author", "未知作者")
        genre = meta.get("genre", "")

        html_parts = [
            f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{title}</title>
    <style>
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}
        body {{ 
            font-family: "Microsoft YaHei", "PingFang SC", sans-serif;
            background: #f5f0e8; color: #2c2c2c;
            max-width: 800px; margin: 0 auto; padding: 40px 20px;
            line-height: 1.8;
        }}
        .cover {{ 
            text-align: center; padding: 60px 0; 
            border-bottom: 2px solid #ddd; margin-bottom: 40px;
        }}
        .cover h1 {{ font-size: 2.5em; color: #1a1a2e; margin-bottom: 10px; }}
        .cover .meta {{ color: #666; font-size: 1.1em; }}
        .chapter {{ margin-bottom: 40px; }}
        .chapter h2 {{ 
            font-size: 1.5em; color: #1a1a2e; 
            border-bottom: 1px solid #ddd; padding-bottom: 10px;
            margin-bottom: 20px;
        }}
        .chapter p {{ 
            text-indent: 2em; margin-bottom: 1em; 
            font-size: 1.1em;
        }}
        .chapter img {{
            max-width: 100%; height: auto;
            display: block; margin: 20px auto;
            border-radius: 8px; box-shadow: 0 4px 12px rgba(0,0,0,0.15);
        }}
        .footer {{ 
            text-align: center; color: #999; 
            margin-top: 60px; padding-top: 20px;
            border-top: 1px solid #ddd;
        }}
    </style>
</head>
<body>
    <div class="cover">
        <h1>{title}</h1>
        <div class="meta">
            {f"<p>作者: {author}</p>" if author != "未知作者" else ""}
            {f"<p>类型: {genre}</p>" if genre else ""}
            <p>生成时间: {datetime.now().strftime("%Y-%m-%d %H:%M")}</p>
        </div>
    </div>
"""
        ]

        # 保存图片并生成引用
        img_dir = output_file.parent / "images"
        if images:
            img_dir.mkdir(exist_ok=True)

        if chapters:
            for i, ch in enumerate(chapters):
                ch_title = ch.get("title", f"第{ch.get('num', i + 1)}章")
                ch_content = ch.get("content", "")

                # 处理内容中的图片标记
                ch_html = self._content_to_html(ch_content, images, img_dir)

                html_parts.append(f"""
    <div class="chapter" id="chapter-{i + 1}">
        <h2>{ch_title}</h2>
        {ch_html}
    </div>
""")
        else:
            content_html = self._content_to_html(content, images, img_dir)
            html_parts.append(f"""
    <div class="chapter">
        {content_html}
    </div>
""")

        html_parts.append("""
    <div class="footer">
        <p>由 AI小说创作工坊 生成</p>
    </div>
</body>
</html>""")

        tmp = self._tmp_output(output_file)
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write("".join(html_parts))
            self._commit_output(tmp, output_file)
        except Exception:
            self._discard_output(tmp)
            raise

        return str(output_file)

    def _content_to_html(self, content: str, images: Dict = None, img_dir: Path = None) -> str:
        """将内容转换为HTML段落"""
        paragraphs = content.split("\n")
        html_parts = []

        for para in paragraphs:
            para = para.strip()
            if not para:
                continue

            # 检查图片标记 ![alt](path)
            img_match = re.match(r"!\[(.*?)\]\((.*?)\)", para)
            if img_match:
                alt = img_match.group(1)
                img_path = img_match.group(2)

                # 如果有图片数据，保存到文件
                if images and img_path in images and img_dir:
                    img_file = img_dir / f"{len(html_parts)}.png"
                    with open(img_file, "wb") as f:
                        f.write(images[img_path])
                    img_path = f"images/{img_file.name}"

                html_parts.append(f'<p><img src="{img_path}" alt="{alt}"></p>')
            else:
                html_parts.append(f"<p>{para}</p>")

        return "\n        ".join(html_parts)

    def _to_markdown(
        self, content: str, title: str, output_file: Path, chapters: List[Dict] = None, metadata: Dict = None
    ) -> str:
        """转换为Markdown"""
        meta = metadata or {}

        md_parts = [
            f"# {title}\n",
        ]

        if meta.get("author"):
            md_parts.append(f"**作者**: {meta['author']}\n")
        if meta.get("genre"):
            md_parts.append(f"**类型**: {meta['genre']}\n")

        md_parts.append(f"*生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}*\n")
        md_parts.append("---\n")

        if chapters:
            for i, ch in enumerate(chapters):
                ch_title = ch.get("title", f"第{ch.get('num', i + 1)}章")
                ch_content = ch.get("content", "")
                md_parts.append(f"\n## {ch_title}\n")
                md_parts.append(ch_content)
                md_parts.append("")
        else:
            md_parts.append(content)

        tmp = self._tmp_output(output_file)
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write("\n".join(md_parts))
            self._commit_output(tmp, output_file)
        except Exception:
            self._discard_output(tmp)
            raise

        return str(output_file)

    def _to_epub(
        self, content: str, title: str, output_file: Path, chapters: List[Dict] = None, metadata: Dict = None
    ) -> str:
        """转换为EPUB"""
        try:
            from ebooklib import epub
        except ImportError as exc:
            # 缺少 ebooklib：仍给出可读产物，但必须让用户知道拿到的是 HTML 而非 EPUB
            self._degrade(f"缺少 ebooklib（{exc}）", "HTML")
            return self._to_html(content, title, output_file.with_suffix(".html"), chapters, metadata)

        book = epub.EpubBook()
        book.set_identifier(f"novel_{int(datetime.now().timestamp())}")
        book.set_title(title)
        book.set_language("zh")

        meta = metadata or {}
        if meta.get("author"):
            book.add_author(meta["author"])

        # 添加样式
        style = """
        body { font-family: "Microsoft YaHei", sans-serif; line-height: 1.8; padding: 20px; }
        h1 { text-align: center; margin-bottom: 30px; }
        h2 { border-bottom: 1px solid #ddd; padding-bottom: 10px; margin: 30px 0 20px; }
        p { text-indent: 2em; margin-bottom: 1em; }
        img { max-width: 100%; height: auto; }
        """
        css = epub.EpubItem(uid="style", file_name="style/default.css", media_type="text/css", content=style.encode())
        book.add_item(css)

        epub_chapters = []
        toc = []

        if chapters:
            for i, ch in enumerate(chapters):
                ch_title = ch.get("title", f"第{ch.get('num', i + 1)}章")
                ch_content = ch.get("content", "")

                # 转换换行为段落
                paragraphs = ch_content.split("\n")
                html_content = "\n".join(f"<p>{p.strip()}</p>" for p in paragraphs if p.strip())

                epub_ch = epub.EpubHtml(title=ch_title, file_name=f"chapter_{i + 1}.xhtml", lang="zh")
                epub_ch.content = f'<html><head><link rel="stylesheet" href="style/default.css"/></head><body><h2>{ch_title}</h2>{html_content}</body></html>'
                epub_ch.add_item(css)
                book.add_item(epub_ch)
                epub_chapters.append(epub_ch)
                toc.append(epub_ch)
        else:
            paragraphs = content.split("\n")
            html_content = "\n".join(f"<p>{p.strip()}</p>" for p in paragraphs if p.strip())

            ch = epub.EpubHtml(title="正文", file_name="content.xhtml", lang="zh")
            ch.content = f'<html><head><link rel="stylesheet" href="style/default.css"/></head><body>{html_content}</body></html>'
            ch.add_item(css)
            book.add_item(ch)
            epub_chapters.append(ch)
            toc.append(ch)

        book.toc = toc
        book.add_item(epub.EpubNcx())
        book.add_item(epub.EpubNav())
        book.spine = ["nav"] + epub_chapters

        tmp = self._tmp_output(output_file)
        try:
            epub.write_epub(str(tmp), book)
            self._commit_output(tmp, output_file)
        except Exception:
            self._discard_output(tmp)
            raise
        return str(output_file)

    def _to_pdf(
        self, content: str, title: str, output_file: Path, chapters: List[Dict] = None, metadata: Dict = None
    ) -> str:
        """转换为PDF"""
        try:
            from fpdf import FPDF
            from fpdf.enums import XPos, YPos
        except ImportError as exc:
            self._degrade(f"缺少 fpdf2（{exc}）", "TXT")
            return self._to_txt(content, title, output_file.with_suffix(".txt"), chapters)

        pdf = FPDF()
        pdf.add_page()

        # 尝试添加中文字体
        #
        # ❗ 必须覆盖三大平台：原先只列了 Windows 字体，在 Linux / macOS 上一个都找不到，
        # 于是回落到 Helvetica —— 而 fpdf2 用 Helvetica 渲染中文会抛
        # `TypeError: expected str, bytes or os.PathLike object, not NoneType`
        # （找不到中文字形）。即"在非 Windows 上导出 PDF 必崩"，CI 上实测复现。
        font_paths = list(CJK_FONT_CANDIDATES)

        font_added = False
        for fp in font_paths:
            if os.path.exists(fp):
                try:
                    pdf.add_font("Chinese", "", fp)
                    pdf.set_font("Chinese", size=12)
                    font_added = True
                    break
                except Exception:
                    continue

        if not font_added:
            # 没有中文字体就别硬渲染：Helvetica 画中文必崩，用户还拿不到任何东西。
            # 降级为 TXT —— 内容完整、可读，比"导出失败"有用。
            self._degrade(f"未找到中文字体（已尝试 {len(font_paths)} 个路径）", "TXT")
            return self._to_txt(content, title, output_file.with_suffix(".txt"), chapters)

        # 标题
        pdf.set_font_size(24)
        pdf.cell(0, 20, title, new_x=XPos.LMARGIN, new_y=YPos.NEXT, align="C")
        pdf.ln(10)

        # 元信息
        meta = metadata or {}
        pdf.set_font_size(10)
        if meta.get("author"):
            pdf.cell(0, 8, f"作者: {meta['author']}", new_x=XPos.LMARGIN, new_y=YPos.NEXT, align="C")
        if meta.get("genre"):
            pdf.cell(0, 8, f"类型: {meta['genre']}", new_x=XPos.LMARGIN, new_y=YPos.NEXT, align="C")
        pdf.cell(
            0,
            8,
            f"生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
            align="C",
        )
        pdf.ln(20)

        # 内容
        pdf.set_font_size(12)

        if chapters:
            for ch in chapters:
                ch_title = ch.get("title", "")
                ch_content = ch.get("content", "")

                pdf.set_font_size(16)
                pdf.cell(0, 12, ch_title, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
                pdf.ln(5)

                pdf.set_font_size(12)
                for para in ch_content.split("\n"):
                    para = para.strip()
                    if para:
                        pdf.multi_cell(0, 8, para)
                        pdf.ln(3)

                pdf.ln(10)
        else:
            for para in content.split("\n"):
                para = para.strip()
                if para:
                    pdf.multi_cell(0, 8, para)
                    pdf.ln(3)

        tmp = self._tmp_output(output_file)
        try:
            pdf.output(str(tmp))
            self._commit_output(tmp, output_file)
        except Exception:
            self._discard_output(tmp)
            raise
        return str(output_file)

    def _to_docx(
        self, content: str, title: str, output_file: Path, chapters: List[Dict] = None, metadata: Dict = None
    ) -> str:
        """转换为DOCX"""
        try:
            from docx import Document
            from docx.enum.text import WD_ALIGN_PARAGRAPH
            from docx.shared import Inches, Pt  # noqa: F401 -- 与上方导入一同用于探测 python-docx 是否可用
        except ImportError as exc:
            self._degrade(f"缺少 python-docx（{exc}）", "TXT")
            return self._to_txt(content, title, output_file.with_suffix(".txt"), chapters)

        doc = Document()

        # 标题
        doc.add_heading(title, 0)

        # 元信息
        meta = metadata or {}
        if meta.get("author"):
            p = doc.add_paragraph(f"作者: {meta['author']}")
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        if meta.get("genre"):
            p = doc.add_paragraph(f"类型: {meta['genre']}")
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER

        doc.add_paragraph("")

        if chapters:
            for ch in chapters:
                ch_title = ch.get("title", "")
                ch_content = ch.get("content", "")

                doc.add_heading(ch_title, level=1)

                for para in ch_content.split("\n"):
                    para = para.strip()
                    if para:
                        doc.add_paragraph(para)

                doc.add_paragraph("")
        else:
            for para in content.split("\n"):
                para = para.strip()
                if para:
                    doc.add_paragraph(para)

        tmp = self._tmp_output(output_file)
        try:
            doc.save(str(tmp))
            self._commit_output(tmp, output_file)
        except Exception:
            self._discard_output(tmp)
            raise
        return str(output_file)


class ImageManager:
    """图片管理器 - 在编辑区插入和管理图片"""

    def __init__(self, novel_dir: Path = None):
        self.novel_dir = novel_dir
        self.images_dir = novel_dir / "images" if novel_dir else None
        if self.images_dir:
            self.images_dir.mkdir(exist_ok=True)
        self.images: Dict[str, Path] = {}  # name -> path

    def import_image(self, source_path: str, name: str = None) -> Optional[str]:
        """导入图片到项目"""
        source = Path(source_path)
        if not source.exists():
            return None

        if not name:
            name = f"img_{int(datetime.now().timestamp())}_{source.name}"

        if not self.images_dir:
            return None

        dest = self.images_dir / name

        import shutil

        shutil.copy2(source, dest)

        self.images[name] = dest
        return str(dest)

    def get_image_path(self, name: str) -> Optional[str]:
        """获取图片路径"""
        if name in self.images:
            return str(self.images[name])
        return None

    def list_images(self) -> List[Dict]:
        """列出所有图片"""
        if not self.images_dir:
            return []

        images = []
        for f in self.images_dir.glob("*"):
            if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"):
                images.append(
                    {
                        "name": f.name,
                        "path": str(f),
                        "size": f.stat().st_size,
                        "size_str": f"{f.stat().st_size / 1024:.1f}KB",
                    }
                )

        return images

    def insert_image_marker(self, content: str, position: int, image_name: str, alt_text: str = "插图") -> str:
        """在内容中插入图片标记"""
        marker = f"![{alt_text}]({image_name})"
        return content[:position] + marker + content[position:]

    def get_images_data(self) -> Dict[str, bytes]:
        """获取所有图片的二进制数据"""
        data = {}
        if not self.images_dir:
            return data

        for f in self.images_dir.glob("*"):
            if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"):
                with open(f, "rb") as fp:
                    data[f.name] = fp.read()

        return data
