#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
将 temp_context_json / store_context 目录下的 JSON 文件导入 SQLite。

用法:
    uv run python migrate_json_to_sqlite.py
"""

from __future__ import annotations

import json
from pathlib import Path

from context_db import (
    get_db_path,
    init_db,
    save_store_context,
    save_temp_context,
)


def _read_config_value(key: str, default: str) -> str:
    config_path = Path("config.py")
    if not config_path.exists():
        return default

    prefix = f"{key} ="
    for line in config_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line.startswith(prefix):
            continue
        _, value = line.split("=", 1)
        value = value.strip()
        if "#" in value:
            in_quote = False
            quote_char = ""
            cut = len(value)
            for i, ch in enumerate(value):
                if ch in "\"'" and (not in_quote or ch == quote_char):
                    if not in_quote:
                        in_quote = True
                        quote_char = ch
                    else:
                        in_quote = False
                        quote_char = ""
                elif ch == "#" and not in_quote:
                    cut = i
                    break
            value = value[:cut].strip()
        return value.strip().strip('"').strip("'")
    return default


def migrate_temp(temp_dir: str, db_path: str) -> int:
    directory = Path(temp_dir)
    if not directory.is_dir():
        print(f"[跳过] 临时目录不存在: {temp_dir}")
        return 0

    files = sorted(directory.glob("*.json"))
    count = 0
    print(f"\n[Temp] 扫描 {temp_dir} ({len(files)} 个文件)")
    for fp in files:
        try:
            raw = fp.read_text(encoding="utf-8").strip()
            json.loads(raw)
            save_temp_context(fp.stem, raw, db_path=db_path)
            count += 1
            print(f"  -> context_id={fp.stem}")
        except json.JSONDecodeError:
            print(f"  [跳过] {fp.name} 不是合法 JSON")
    print(f"[OK] Temp 导入 {count}/{len(files)} 条")
    return count


def migrate_store(store_dir: str, db_path: str) -> int:
    directory = Path(store_dir)
    if not directory.is_dir():
        print(f"[跳过] 存储目录不存在: {store_dir}")
        return 0

    files = sorted(directory.glob("*.json"))
    count = 0
    print(f"\n[Store] 扫描 {store_dir} ({len(files)} 个文件)")
    for fp in files:
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                description = data.get("description", "description")
                content = data.get("content", "")
                if not isinstance(content, str):
                    content = json.dumps(content, ensure_ascii=False)
            elif isinstance(data, list):
                description = "description"
                content = json.dumps(data, ensure_ascii=False)
            else:
                description = "description"
                content = str(data)

            save_store_context(fp.stem, description, content, db_path=db_path)
            count += 1
            print(f"  -> store_name={fp.stem}")
        except json.JSONDecodeError:
            print(f"  [跳过] {fp.name} 不是合法 JSON")
    print(f"[OK] Store 导入 {count}/{len(files)} 条")
    return count


def main() -> None:
    temp_dir = _read_config_value("temp_context_dir", "temp_context_json")
    store_dir = _read_config_value("store_context_dir", "store_context")
    db_path = get_db_path()

    print("=" * 60)
    print(" JSON -> SQLite 迁移")
    print("=" * 60)
    print(f"数据库: {db_path}")
    print(f"Temp 目录: {temp_dir}")
    print(f"Store 目录: {store_dir}")

    init_db()
    migrate_temp(temp_dir, db_path)
    migrate_store(store_dir, db_path)
    print("\n迁移完成。")


if __name__ == "__main__":
    main()
