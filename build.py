#!/usr/bin/env python3
"""绿茶狗表情 · 开源表情项目与静态展示站构建脚本。

读取 catalog.tsv，把 emojis/ 下的原图复制到输出目录，并生成：

- <out>/index.html      全量表情墙（搜索、灯箱、复制链接、下载）
- <out>/emojis.json     表情索引（开发者可直接接入）
- <out>/emojis/<包ID>/  全部表情原图
- <out>/*.md            许可协议、署名模板与范围说明

产物可直接部署到 GitHub Pages、对象存储或任意静态服务器。

用法：
    python build.py --out _site --base-url https://name.github.io/lvchagou-emoji/
    python build.py --out _site --base-url ... --zip _site/lvchagou-emojis.zip

只依赖 Python 标准库（3.8+）。
"""

from __future__ import annotations

import argparse
import html
import json
import re
import shutil
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent
CATALOG_TSV = ROOT / "catalog.tsv"
TEMPLATE = ROOT / "index.template.html"
IMAGE_DIR = "emojis"

PROJECT_NAME = "绿茶狗表情"
AUTHOR_GITHUB = "fdhrthrth"
AUTHOR_NAME = "dream"
# 拿到表情开源仓库地址后填到这里，再重新构建；留空时页面显示“待补充”。
REPO_URL = "https://github.com/fdhrthrth/lvchagou-emoji"

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
ITEM_ID_RE = re.compile(r"^[\w][\w.\-]{0,63}$", re.UNICODE)
FILE_RE = re.compile(r"^[\w\-][\w.\-]*\.(?:webp|png|jpe?g|gif)$", re.IGNORECASE)

ICON_COPY = (
    '<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">'
    '<rect x="9" y="9" width="11" height="11" rx="2" stroke="currentColor" stroke-width="1.8"/>'
    '<path d="M5 15V6a2 2 0 0 1 2-2h9" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>'
    "</svg>"
)
ICON_DOWNLOAD = (
    '<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">'
    '<path d="M12 4v11m0 0 4-4m-4 4-4-4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>'
    '<path d="M5 19h14" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>'
    "</svg>"
)


def read_catalog(path: Path) -> list:
    """解析 catalog.tsv，返回 [{id,label,items:[{id,label,file}]}]。

    格式：@包ID<TAB>包名，随后每行 表情ID<TAB>名称<TAB>文件名。
    第 3 列可省略，缺省为 <表情ID>.webp。
    """
    packs = []
    current = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith("@"):
            pack_id, _, label = line[1:].partition("\t")
            pack_id = pack_id.strip()
            if not ID_RE.fullmatch(pack_id):
                raise ValueError("非法包 ID：%r" % pack_id)
            current = {"id": pack_id, "label": label.strip() or pack_id, "items": []}
            packs.append(current)
            continue
        if current is None:
            continue
        parts = line.split("\t")
        item_id = parts[0].strip()
        if not ITEM_ID_RE.fullmatch(item_id):
            raise ValueError("非法表情 ID：%r" % item_id)
        label = parts[1].strip() if len(parts) > 1 else ""
        file_name = parts[2].strip() if len(parts) > 2 and parts[2].strip() else item_id + ".webp"
        if not FILE_RE.fullmatch(file_name):
            raise ValueError("非法文件名：%r（只允许字母、数字、中文、下划线、短横线、点）" % file_name)
        current["items"].append({"id": item_id, "label": label or item_id, "file": file_name})
    if not packs:
        raise ValueError("catalog.tsv 里没有读到任何表情包")
    for pack in packs:
        if not pack["items"]:
            raise ValueError("表情包 %s 没有任何表情" % pack["id"])
    return packs


def safe_remove(path: Path) -> None:
    """删除旧的构建目录，拒绝删除项目根目录及其上级。"""
    resolved = path.resolve()
    root = ROOT.resolve()
    if resolved == root or resolved in root.parents:
        raise SystemExit("拒绝删除目录：%s" % resolved)
    if path.exists():
        shutil.rmtree(path)


def emojis_payload(packs: list) -> dict:
    items = []
    for pack in packs:
        for item in pack["items"]:
            items.append(
                {
                    "id": item["id"],
                    "label": item["label"],
                    "file": item["file"],
                    "pack": pack["id"],
                    "path": "%s/%s/%s" % (IMAGE_DIR, pack["id"], item["file"]),
                }
            )
    return {
        "name": PROJECT_NAME,
        "author": {"github": AUTHOR_GITHUB, "name": AUTHOR_NAME},
        "license": {
            "name": "Lvchagou Emoji License 1.0",
            "file": "LICENSE-EMOJI.md",
            "commercial": False,
            "attribution": True,
        },
        "homepage": REPO_URL,
        "count": len(items),
        "packs": [
            {
                "id": pack["id"],
                "label": pack["label"],
                "count": len(pack["items"]),
                "path": "%s/%s/" % (IMAGE_DIR, pack["id"]),
            }
            for pack in packs
        ],
        "items": items,
    }


def collect_files(packs: list) -> list:
    """校验图片存在，返回 [(源路径, 包ID, 文件名)]。"""
    pairs = []
    for pack in packs:
        src_dir = ROOT / IMAGE_DIR / pack["id"]
        for item in pack["items"]:
            src = src_dir / item["file"]
            if not src.is_file():
                raise FileNotFoundError("找不到图片：%s" % src.relative_to(ROOT))
            pairs.append((src, pack["id"], item["file"]))
    return pairs


def copy_images(pairs: list, out: Path) -> int:
    total = 0
    for src, pack_id, file_name in pairs:
        dst_dir = out / IMAGE_DIR / pack_id
        dst_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst_dir / file_name)
        total += src.stat().st_size
    return total


def copy_docs(out: Path) -> None:
    for name in ("README.md", "LICENSE", "LICENSE-EMOJI.md", "ATTRIBUTION.md", "NOTICE"):
        src = ROOT / name
        if src.is_file():
            shutil.copy2(src, out / name)
    docs = ROOT / "docs"
    if docs.is_dir():
        shutil.copytree(docs, out / "docs", dirs_exist_ok=True)


def package_zip(pairs: list, out_zip: Path, payload: dict) -> None:
    """生成整包下载 ZIP：emojis/ 原图 + emojis.json + 许可与署名文件。"""
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("emojis.json", json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        for src, pack_id, file_name in pairs:
            zf.write(src, arcname="%s/%s/%s" % (IMAGE_DIR, pack_id, file_name))
        for name in ("LICENSE-EMOJI.md", "ATTRIBUTION.md", "NOTICE", "LICENSE"):
            src = ROOT / name
            if src.is_file():
                zf.write(src, arcname=name)


def asset_url(base_url: str, pack_id: str, file_name: str) -> str:
    rel = quote("%s/%s/%s" % (IMAGE_DIR, pack_id, file_name))
    return base_url + rel if base_url else rel


def first_items(packs: list, count: int) -> list:
    items = []
    for pack in packs:
        for item in pack["items"]:
            items.append((pack, item))
            if len(items) >= count:
                return items
    return items


def build_hero(packs: list, base_url: str) -> str:
    parts = []
    for index, (pack, item) in enumerate(first_items(packs, 6), start=1):
        url = asset_url(base_url, pack["id"], item["file"])
        parts.append(
            '<img class="float f%d" src="%s" alt="" loading="eager" decoding="async">'
            % (index, html.escape(url, quote=True))
        )
    return "\n".join(parts)


def build_gallery(packs: list, base_url: str) -> str:
    cards = []
    index = 0
    for pack in packs:
        for item in pack["items"]:
            url = asset_url(base_url, pack["id"], item["file"])
            label = item["label"]
            file_name = item["file"]
            key = (item["id"] + " " + label).lower()
            cards.append(
                '<figure class="emoji-card" style="--i:%d" data-src="%s" data-name="%s" data-file="%s" data-key="%s">'
                '<button class="emoji-hit" type="button" aria-label="查看 %s">'
                '<span class="emoji-art"><img src="%s" alt="%s" loading="lazy" decoding="async"></span>'
                '<span class="emoji-ring" aria-hidden="true"></span>'
                "</button>"
                '<figcaption><span class="emoji-name" title="%s">%s</span>'
                '<span class="emoji-tools">'
                '<button class="mini-btn" type="button" data-copy-url="%s" title="复制图片链接" aria-label="复制 %s 的图片链接">%s</button>'
                '<a class="mini-btn" href="%s" download="%s" title="下载表情" aria-label="下载 %s">%s</a>'
                "</span></figcaption></figure>"
                % (
                    index,
                    html.escape(url, quote=True),
                    html.escape(label, quote=True),
                    html.escape(file_name, quote=True),
                    html.escape(key, quote=True),
                    html.escape(label, quote=True),
                    html.escape(url, quote=True),
                    html.escape(label, quote=True),
                    html.escape(label, quote=True),
                    html.escape(label, quote=True),
                    html.escape(url, quote=True),
                    html.escape(label, quote=True),
                    ICON_COPY,
                    html.escape(url, quote=True),
                    html.escape(file_name, quote=True),
                    html.escape(label, quote=True),
                    ICON_DOWNLOAD,
                )
            )
            index += 1
    return "\n".join(cards)


def normalize_base_url(raw: str) -> str:
    raw = (raw or "").strip()
    return raw.rstrip("/") + "/" if raw else ""


def main() -> None:
    # Windows 控制台默认不是 UTF-8，避免中文提示乱码。
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except Exception:
                pass
    parser = argparse.ArgumentParser(description="构建绿茶狗表情展示站")
    parser.add_argument("--out", default="_site", help="输出目录（默认 _site）")
    parser.add_argument("--base-url", default="", help="站点访问地址，必须带结尾斜杠")
    parser.add_argument("--zip", default="", help="额外生成整包下载 ZIP 路径")
    parser.add_argument("--no-clean", action="store_true", help="保留输出目录里的旧文件")
    args = parser.parse_args()

    packs = read_catalog(CATALOG_TSV)
    pairs = collect_files(packs)
    out = (ROOT / args.out).resolve() if not Path(args.out).is_absolute() else Path(args.out)
    if not args.no_clean:
        safe_remove(out)
    out.mkdir(parents=True, exist_ok=True)

    total_bytes = copy_images(pairs, out)
    size_mb = "%.1f" % (total_bytes / 1048576.0)
    total_items = sum(len(pack["items"]) for pack in packs)

    base_url = normalize_base_url(args.base_url)
    payload = emojis_payload(packs)
    (out / "emojis.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    zip_url = ""
    if args.zip:
        zip_path = (ROOT / args.zip).resolve() if not Path(args.zip).is_absolute() else Path(args.zip)
        package_zip(pairs, zip_path, payload)
        try:
            zip_url = base_url + quote(zip_path.relative_to(out).as_posix())
        except ValueError:
            zip_url = ""

    copy_docs(out)

    first_pack = packs[0]
    first_item = first_pack["items"][0]
    attr_text = "\n".join(
        [
            "表情：%s" % PROJECT_NAME,
            "作者：%s（%s）" % (AUTHOR_GITHUB, AUTHOR_NAME),
            "GitHub：https://github.com/%s" % AUTHOR_GITHUB,
            "仓库：%s" % (REPO_URL or "【待补充：表情开源仓库地址】"),
            "许可：非商业使用；禁止商用（bbs1org 构建的 PHP 论坛已获特别授权）；使用请保留署名",
        ]
    )

    if REPO_URL:
        repo_button = '<a class="btn ghost" href="%s" target="_blank" rel="noopener">GitHub 仓库<span class="arrow">↗</span></a>' % html.escape(REPO_URL, quote=True)
        repo_link = '<a href="%s" target="_blank" rel="noopener">%s</a>' % (html.escape(REPO_URL, quote=True), html.escape(REPO_URL))
    else:
        repo_button = '<span class="btn ghost is-pending">仓库地址待补充</span>'
        repo_link = '<span class="pending">仓库地址待补充</span>'

    if zip_url:
        download_zip = '<a class="btn ghost" href="%s">下载全部 ZIP<span class="arrow">↓</span></a>' % html.escape(zip_url, quote=True)
    else:
        download_zip = '<span class="btn ghost is-pending">ZIP 未生成</span>'

    favicon_url = asset_url(base_url, first_pack["id"], first_item["file"])

    template = TEMPLATE.read_text(encoding="utf-8")
    template = re.sub(r"<!-- TEMPLATE_START -->.*?<!-- TEMPLATE_END -->\n?", "", template, flags=re.S)
    replacements = {
        "{{PROJECT_NAME}}": PROJECT_NAME,
        "{{PACK_LABEL}}": first_pack["label"],
        "{{TOTAL_PACKS}}": str(len(packs)),
        "{{TOTAL_ITEMS}}": str(total_items),
        "{{SIZE_MB}}": size_mb,
        "{{AUTHOR_GITHUB}}": AUTHOR_GITHUB,
        "{{AUTHOR_NAME}}": AUTHOR_NAME,
        "{{GITHUB_URL}}": "https://github.com/%s" % AUTHOR_GITHUB,
        "{{REPO_BUTTON}}": repo_button,
        "{{REPO_LINK}}": repo_link,
        "{{GALLERY}}": build_gallery(packs, base_url),
        "{{HERO_EMOJIS}}": build_hero(packs, base_url),
        "{{ATTR_TEXT}}": html.escape(attr_text),
        "{{DOWNLOAD_ZIP}}": download_zip,
        "{{JSON_URL}}": "emojis.json",
        "{{FAVICON_URL}}": html.escape(favicon_url, quote=True),
        "{{OG_IMAGE}}": html.escape(favicon_url, quote=True),
        "{{LICENSE_URL}}": "LICENSE-EMOJI.md",
        "{{YEAR}}": str(datetime.now().year),
    }
    for key, value in replacements.items():
        template = template.replace(key, value)
    missing = sorted(set(re.findall(r"\{\{[A-Z0-9_]+\}\}", template)))
    if missing:
        raise ValueError("模板存在未替换的占位符：%s" % ", ".join(missing))
    (out / "index.html").write_text(template, encoding="utf-8")

    print("项目：%s" % PROJECT_NAME)
    print("作者：%s（%s）" % (AUTHOR_GITHUB, AUTHOR_NAME))
    print("表情包：%d 套" % len(packs))
    print("表情数：%d 个" % total_items)
    print("体积：%s MB" % size_mb)
    print("输出：%s" % out)
    if args.zip:
        print("ZIP：%s" % args.zip)
    if not base_url:
        print("提示：未提供 --base-url，首页里的图片地址会使用相对路径。", file=sys.stderr)
    if not REPO_URL:
        print("提示：REPO_URL 尚未填写，页面里的仓库地址会显示“待补充”。", file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, FileNotFoundError) as exc:
        print("构建失败：%s" % exc, file=sys.stderr)
        raise SystemExit(1)
