"""SQLite storage for agent temp / store contexts and multi-step plans."""

from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path

DEFAULT_DB_PATH = "data/llm_agent_ctx.db"
_MAX_PLAN_STEPS = 20

_SCHEMA = """
CREATE TABLE IF NOT EXISTS temp_contexts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    context_id  TEXT    NOT NULL UNIQUE,
    content     TEXT    NOT NULL,
    title       TEXT    NOT NULL DEFAULT '',
    created_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS store_contexts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    store_name  TEXT    NOT NULL UNIQUE,
    description TEXT    NOT NULL DEFAULT 'description',
    content     TEXT    NOT NULL,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE INDEX IF NOT EXISTS idx_temp_contexts_updated_at
    ON temp_contexts(updated_at);

CREATE INDEX IF NOT EXISTS idx_store_contexts_created_at
    ON store_contexts(created_at);

CREATE TABLE IF NOT EXISTS plans (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT    NOT NULL,
    status      TEXT    NOT NULL DEFAULT 'active',  -- active / done / archived
    context_id  TEXT,   -- 可选：绑定当前对话 rand_id
    created_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS plan_steps (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id     INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
    step_index  INTEGER NOT NULL,
    content     TEXT    NOT NULL,
    done        INTEGER NOT NULL DEFAULT 0,
    updated_at  TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE(plan_id, step_index)
);

CREATE INDEX IF NOT EXISTS idx_plans_status_updated
    ON plans(status, updated_at);

CREATE INDEX IF NOT EXISTS idx_plans_context_id
    ON plans(context_id);

CREATE INDEX IF NOT EXISTS idx_plan_steps_plan_id
    ON plan_steps(plan_id, step_index);
"""


def _default_history_title() -> str:
    """历史记录展示名默认：当前本地日期时间（底层仍用 context_id=uuid）。"""
    from datetime import datetime

    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _ensure_temp_contexts_title(conn: sqlite3.Connection) -> None:
    """旧库迁移：为 temp_contexts 补 title 列，并用创建时间回填空标题。"""
    cols = {
        row[1] for row in conn.execute("PRAGMA table_info(temp_contexts)").fetchall()
    }
    if "title" not in cols:
        conn.execute(
            "ALTER TABLE temp_contexts ADD COLUMN title TEXT NOT NULL DEFAULT ''"
        )
    conn.execute(
        """
        UPDATE temp_contexts
        SET title = substr(created_at, 1, 16)
        WHERE title IS NULL OR trim(title) = ''
        """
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
        # 去掉行尾注释（# 不在引号内时）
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


def get_db_path() -> str:
    raw = os.getenv("CONTEXT_DB_PATH") or _read_config_value(
        "context_db_path", DEFAULT_DB_PATH
    )
    path = Path(raw)
    if not path.is_absolute():
        # 相对路径相对项目根目录（config.py 所在目录），避免 cwd 影响
        path = Path(__file__).resolve().parent / path
    return str(path)


def get_connection(db_path: str | None = None) -> sqlite3.Connection:
    path = db_path or get_db_path()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    # 启用外键，使 plan_steps 的 ON DELETE CASCADE 生效
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn: sqlite3.Connection | None = None) -> None:
    own_conn = conn is None # 如果 conn 为 None，则创建新的数据库连接
    if own_conn:
        conn = get_connection() # 创建新的数据库连接
    try:
        conn.executescript(_SCHEMA) # 执行数据库初始化脚本
        _ensure_temp_contexts_title(conn)
        conn.commit() # 提交事务
    finally:
        if own_conn:
            conn.close() # 关闭数据库连接


def context_id_from_path(path_or_id: str) -> str:
    if path_or_id.endswith(".json"):
        return Path(path_or_id).stem #不含后缀
    return path_or_id


def save_temp_context(
    context_id: str,
    content: str,
    db_path: str | None = None,
    *,
    title: str | None = None,
) -> None:
    """写入/更新临时历史。底层 key 为 context_id（uuid）；title 仅用于列表展示。

    - 新建：title 缺省则为当前日期时间
    - 更新：未传 title 时保留原标题，只刷新 content / updated_at
    """
    with get_connection(db_path) as conn:
        init_db(conn)
        existing = conn.execute(
            "SELECT title FROM temp_contexts WHERE context_id = ?",
            (context_id,),
        ).fetchone()
        if existing is None:
            use_title = (title or "").strip() or _default_history_title()
            conn.execute(
                """
                INSERT INTO temp_contexts (context_id, content, title, updated_at)
                VALUES (?, ?, ?, datetime('now', 'localtime'))
                """,
                (context_id, content, use_title),
            )
        elif title is not None:
            use_title = title.strip() or existing["title"] or _default_history_title()
            conn.execute(
                """
                UPDATE temp_contexts
                SET content = ?, title = ?, updated_at = datetime('now', 'localtime')
                WHERE context_id = ?
                """,
                (content, use_title, context_id),
            )
        else:
            conn.execute(
                """
                UPDATE temp_contexts
                SET content = ?, updated_at = datetime('now', 'localtime')
                WHERE context_id = ?
                """,
                (content, context_id),
            )
        conn.commit()


def load_temp_context(context_id: str, db_path: str | None = None) -> str | None:
    with get_connection(db_path) as conn:
        init_db(conn)
        row = conn.execute(
            "SELECT content FROM temp_contexts WHERE context_id = ?",
            (context_id,),
        ).fetchone()
    return row["content"] if row else None


def list_temp_contexts(db_path: str | None = None) -> list[tuple[str, str]]:
    """历史记录列表：(context_id, title)，按 updated_at 倒序。"""
    with get_connection(db_path) as conn:
        init_db(conn)
        rows = conn.execute(
            """
            SELECT context_id, title FROM temp_contexts
            ORDER BY updated_at DESC
            """
        ).fetchall()
    out: list[tuple[str, str]] = []
    for row in rows:
        cid = row["context_id"]
        title = (row["title"] or "").strip() or cid
        out.append((cid, title))
    return out


def delete_temp_context(context_id: str, db_path: str | None = None) -> None:
    with get_connection(db_path) as conn:
        init_db(conn)
        conn.execute("DELETE FROM temp_contexts WHERE context_id = ?", (context_id,))
        conn.commit()


def rename_temp_context(
    context_id: str, new_title: str, db_path: str | None = None
) -> bool:
    """重命名历史记录展示名（不改 context_id）。标题为空则失败。"""
    new_title = (new_title or "").strip()
    if not new_title:
        return False
    with get_connection(db_path) as conn:
        init_db(conn)
        cur = conn.execute(
            """
            UPDATE temp_contexts
            SET title = ?, updated_at = datetime('now', 'localtime')
            WHERE context_id = ?
            """,
            (new_title, context_id),
        )
        conn.commit()
        return cur.rowcount > 0


def save_store_context(
    store_name: str,
    description: str,
    content: str,
    db_path: str | None = None,
) -> None:
    with get_connection(db_path) as conn:
        init_db(conn)
        conn.execute(
            """
            INSERT INTO store_contexts (store_name, description, content, updated_at)
            VALUES (?, ?, ?, datetime('now', 'localtime'))
            ON CONFLICT(store_name) DO UPDATE SET
                description = excluded.description,
                content = excluded.content,
                updated_at = datetime('now', 'localtime')
            """,
            (store_name, description, content),
        )
        conn.commit()


def load_store_context(
    store_name: str, db_path: str | None = None
) -> tuple[str, str] | None:
    with get_connection(db_path) as conn:
        init_db(conn)
        row = conn.execute(
            "SELECT description, content FROM store_contexts WHERE store_name = ?",
            (store_name,),
        ).fetchone()
    if row is None:
        return None
    return row["description"], row["content"]


def load_store_context_by_id(
    store_id: int, db_path: str | None = None
) -> tuple[str, str, str] | None:
    with get_connection(db_path) as conn:
        init_db(conn)
        row = conn.execute(
            "SELECT store_name, description, content FROM store_contexts WHERE id = ?",
            (store_id,),
        ).fetchone()
    if row is None:
        return None
    return row["store_name"], row["description"], row["content"]


def delete_store_context(store_id: int, db_path: str | None = None) -> None:
    with get_connection(db_path) as conn:
        init_db(conn)
        conn.execute("DELETE FROM store_contexts WHERE id = ?", (store_id,))
        conn.commit()


def rename_store_context(
    store_id: int, new_name: str, db_path: str | None = None
) -> bool:
    """重命名存档；若新名称已存在则返回 False。"""
    conn = get_connection(db_path)
    try:
        init_db(conn)
        cur = conn.execute(
            "UPDATE store_contexts SET store_name = ?, "
            "updated_at = datetime('now', 'localtime') WHERE id = ?",
            (new_name, store_id),
        )
        conn.commit()
        return cur.rowcount > 0
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def clear_temp_contexts(db_path: str | None = None) -> None:
    """只清空「历史记录」：删除全部临时上下文，保留手动存档 store_contexts。"""
    with get_connection(db_path) as conn:
        init_db(conn)
        conn.execute("DELETE FROM temp_contexts")
        conn.commit()


def clear_all_contexts(db_path: str | None = None) -> None:
    """一键清空历史数据库：删除全部临时上下文与存档记录。"""
    with get_connection(db_path) as conn:
        init_db(conn)
        conn.execute("DELETE FROM temp_contexts")
        conn.execute("DELETE FROM store_contexts")
        conn.commit()


def list_store_contexts(db_path: str | None = None) -> list[tuple[int, str]]:
    with get_connection(db_path) as conn:
        init_db(conn)
        rows = conn.execute(
            "SELECT id, store_name FROM store_contexts ORDER BY updated_at DESC"
        ).fetchall()
    return [(row["id"], row["store_name"]) for row in rows]


# ---------------------------------------------------------------------------
# Plans（多步骤计划）
# ---------------------------------------------------------------------------

def _normalize_step_contents(steps) -> list[str]:
    """把 steps 规范成非空字符串列表。

    支持：
    - list/tuple[str]
    - 多行字符串（按行拆，去掉空行与前缀编号如 '1.' '1)' '- '）
    """
    if steps is None:
        return []
    if isinstance(steps, str):
        lines = steps.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    elif isinstance(steps, (list, tuple)):
        lines = [str(s) for s in steps]
    else:
        lines = [str(steps)]

    cleaned: list[str] = []
    for line in lines:
        text = line.strip()
        if not text:
            continue
        text = re.sub(r"^\s*(\d+[\.\)、:：]\s*|[-*•]\s+)", "", text).strip()
        if text:
            cleaned.append(text)
    return cleaned


def _touch_plan(conn: sqlite3.Connection, plan_id: int) -> None:
    conn.execute(
        "UPDATE plans SET updated_at = datetime('now', 'localtime') WHERE id = ?",
        (plan_id,),
    )


def create_plan(
    title: str,
    steps,
    context_id: str | None = None,
    db_path: str | None = None,
) -> int:
    """创建计划并写入步骤。返回 plan_id。

    steps 可为多行字符串或字符串列表；最多 _MAX_PLAN_STEPS 步。
    """
    title = (title or "").strip()
    if not title:
        raise ValueError("计划标题不能为空")
    contents = _normalize_step_contents(steps)
    if not contents:
        raise ValueError("至少需要一个步骤")
    if len(contents) > _MAX_PLAN_STEPS:
        raise ValueError(f"步骤过多（{len(contents)}），上限 {_MAX_PLAN_STEPS}")

    with get_connection(db_path) as conn:
        init_db(conn)
        cur = conn.execute(
            """
            INSERT INTO plans (title, status, context_id, updated_at)
            VALUES (?, 'active', ?, datetime('now', 'localtime'))
            """,
            (title, context_id or None),
        )
        plan_id = int(cur.lastrowid)
        conn.executemany(
            """
            INSERT INTO plan_steps (plan_id, step_index, content, done, updated_at)
            VALUES (?, ?, ?, 0, datetime('now', 'localtime'))
            """,
            [(plan_id, i + 1, text) for i, text in enumerate(contents)],
        )
        conn.commit()
    return plan_id


def list_plans(
    status: str = "active",
    context_id: str | None = None,
    db_path: str | None = None,
) -> list[tuple[int, str, int, int]]:
    """列出计划。返回 [(plan_id, title, done_count, total_count), ...]。

    status 为空字符串时不过滤状态；context_id 非空时只列该对话下的计划。
    """
    clauses: list[str] = []
    params: list = []
    if status:
        clauses.append("p.status = ?")
        params.append(status)
    if context_id:
        clauses.append("p.context_id = ?")
        params.append(context_id)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""

    with get_connection(db_path) as conn:
        init_db(conn)
        rows = conn.execute(
            f"""
            SELECT p.id, p.title,
                   COALESCE(SUM(CASE WHEN s.done = 1 THEN 1 ELSE 0 END), 0) AS done_count,
                   COUNT(s.id) AS total_count
            FROM plans p
            LEFT JOIN plan_steps s ON s.plan_id = p.id
            {where}
            GROUP BY p.id
            ORDER BY p.updated_at DESC
            """,
            params,
        ).fetchall()
    return [
        (int(r["id"]), r["title"], int(r["done_count"]), int(r["total_count"]))
        for r in rows
    ]


def get_latest_plan_id(
    context_id: str | None = None,
    status: str = "active",
    db_path: str | None = None,
) -> int | None:
    """取最近更新的计划 id。优先匹配 context_id；没有则退回全局最近一条。"""
    with get_connection(db_path) as conn:
        init_db(conn)
        if context_id:
            row = conn.execute(
                """
                SELECT id FROM plans
                WHERE status = ? AND context_id = ?
                ORDER BY updated_at DESC LIMIT 1
                """,
                (status, context_id),
            ).fetchone()
            if row:
                return int(row["id"])
        row = conn.execute(
            """
            SELECT id FROM plans
            WHERE status = ?
            ORDER BY updated_at DESC LIMIT 1
            """,
            (status,),
        ).fetchone()
    return int(row["id"]) if row else None


def get_plan(
    plan_id: int, db_path: str | None = None
) -> dict | None:
    """返回计划详情：
    {
      "id", "title", "status", "context_id",
      "steps": [{"id", "step_index", "content", "done"}, ...]
    }
    不存在则返回 None。
    """
    with get_connection(db_path) as conn:
        init_db(conn)
        plan = conn.execute(
            "SELECT id, title, status, context_id FROM plans WHERE id = ?",
            (plan_id,),
        ).fetchone()
        if plan is None:
            return None
        steps = conn.execute(
            """
            SELECT id, step_index, content, done
            FROM plan_steps WHERE plan_id = ?
            ORDER BY step_index ASC
            """,
            (plan_id,),
        ).fetchall()
    return {
        "id": int(plan["id"]),
        "title": plan["title"],
        "status": plan["status"],
        "context_id": plan["context_id"],
        "steps": [
            {
                "id": int(s["id"]),
                "step_index": int(s["step_index"]),
                "content": s["content"],
                "done": bool(s["done"]),
            }
            for s in steps
        ],
    }


def format_plan(plan_id: int, db_path: str | None = None) -> str:
    """把计划格式化成给模型/UI 看的文本清单。"""
    plan = get_plan(plan_id, db_path=db_path)
    if plan is None:
        return f"计划 #{plan_id} 不存在"
    steps = plan["steps"]
    done = sum(1 for s in steps if s["done"])
    total = len(steps)
    lines = [
        f"计划 #{plan['id']}「{plan['title']}」 "
        f"[{plan['status']}] ({done}/{total})",
    ]
    if not steps:
        lines.append("(无步骤)")
    else:
        for s in steps:
            mark = "x" if s["done"] else " "
            lines.append(f"[{mark}] {s['step_index']}. {s['content']}")
    return "\n".join(lines)


def add_steps(
    plan_id: int,
    steps,
    db_path: str | None = None,
) -> int:
    """向已有计划追加步骤。返回新增步数。"""
    contents = _normalize_step_contents(steps)
    if not contents:
        raise ValueError("没有可追加的步骤")

    with get_connection(db_path) as conn:
        init_db(conn)
        plan = conn.execute(
            "SELECT id FROM plans WHERE id = ?", (plan_id,)
        ).fetchone()
        if plan is None:
            raise ValueError(f"计划 #{plan_id} 不存在")
        row = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(MAX(step_index), 0) AS mx "
            "FROM plan_steps WHERE plan_id = ?",
            (plan_id,),
        ).fetchone()
        current = int(row["n"])
        if current + len(contents) > _MAX_PLAN_STEPS:
            raise ValueError(
                f"追加后将超过上限 {_MAX_PLAN_STEPS} "
                f"（当前 {current}，追加 {len(contents)}）"
            )
        start = int(row["mx"]) + 1
        conn.executemany(
            """
            INSERT INTO plan_steps (plan_id, step_index, content, done, updated_at)
            VALUES (?, ?, ?, 0, datetime('now', 'localtime'))
            """,
            [(plan_id, start + i, text) for i, text in enumerate(contents)],
        )
        _touch_plan(conn, plan_id)
        conn.commit()
    return len(contents)


def update_step(
    step_id: int,
    *,
    content: str | None = None,
    done: bool | None = None,
    db_path: str | None = None,
) -> bool:
    """按 step 主键改文案和/或勾选状态。成功 True，找不到 False。"""
    if content is None and done is None:
        return False
    sets: list[str] = ["updated_at = datetime('now', 'localtime')"]
    params: list = []
    if content is not None:
        text = content.strip()
        if not text:
            raise ValueError("步骤内容不能为空")
        sets.append("content = ?")
        params.append(text)
    if done is not None:
        sets.append("done = ?")
        params.append(1 if done else 0)
    params.append(step_id)

    with get_connection(db_path) as conn:
        init_db(conn)
        row = conn.execute(
            "SELECT plan_id FROM plan_steps WHERE id = ?", (step_id,)
        ).fetchone()
        if row is None:
            return False
        conn.execute(
            f"UPDATE plan_steps SET {', '.join(sets)} WHERE id = ?",
            params,
        )
        _touch_plan(conn, int(row["plan_id"]))
        conn.commit()
    return True


def set_step_done(
    plan_id: int,
    step_index: int,
    done: bool = True,
    db_path: str | None = None,
) -> bool:
    """按计划 id + 步骤序号勾选/取消。成功 True，找不到 False。"""
    with get_connection(db_path) as conn:
        init_db(conn)
        cur = conn.execute(
            """
            UPDATE plan_steps
            SET done = ?, updated_at = datetime('now', 'localtime')
            WHERE plan_id = ? AND step_index = ?
            """,
            (1 if done else 0, plan_id, step_index),
        )
        if cur.rowcount <= 0:
            return False
        _touch_plan(conn, plan_id)
        conn.commit()
    return True


def remove_step(
    plan_id: int,
    step_index: int,
    db_path: str | None = None,
) -> bool:
    """删除指定步骤，并按剩余步骤重新编号为 1..N。成功 True。"""
    with get_connection(db_path) as conn:
        init_db(conn)
        cur = conn.execute(
            "DELETE FROM plan_steps WHERE plan_id = ? AND step_index = ?",
            (plan_id, step_index),
        )
        if cur.rowcount <= 0:
            return False
        # 重新编号，保持连续
        rows = conn.execute(
            "SELECT id FROM plan_steps WHERE plan_id = ? ORDER BY step_index ASC",
            (plan_id,),
        ).fetchall()
        for i, r in enumerate(rows, start=1):
            conn.execute(
                "UPDATE plan_steps SET step_index = ?, "
                "updated_at = datetime('now', 'localtime') WHERE id = ?",
                (i, r["id"]),
            )
        _touch_plan(conn, plan_id)
        conn.commit()
    return True


def set_plan_status(
    plan_id: int,
    status: str,
    db_path: str | None = None,
) -> bool:
    """设置计划状态：active / done / archived。"""
    status = (status or "").strip().lower()
    if status not in ("active", "done", "archived"):
        raise ValueError("status 只能是 active / done / archived")
    with get_connection(db_path) as conn:
        init_db(conn)
        cur = conn.execute(
            """
            UPDATE plans SET status = ?, updated_at = datetime('now', 'localtime')
            WHERE id = ?
            """,
            (status, plan_id),
        )
        conn.commit()
        return cur.rowcount > 0


def delete_plan(plan_id: int, db_path: str | None = None) -> bool:
    """删除计划（CASCADE 删除步骤）。成功 True。"""
    with get_connection(db_path) as conn:
        init_db(conn)
        cur = conn.execute("DELETE FROM plans WHERE id = ?", (plan_id,))
        conn.commit()
        return cur.rowcount > 0
