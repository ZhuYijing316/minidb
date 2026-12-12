# minidb

> A relational database kernel written from scratch in pure Python — SQL parser, B+ tree index, paged storage, WAL transactions and query executor.

`minidb` 是一个**从零手写的关系型数据库内核**。它没有用 SQLite 或任何数据库库，而是自己实现了数据库的每一层：SQL 词法/语法分析 → AST → 查询执行器 → B+ 树索引 → 页式存储管理器 → WAL 日志与事务。它支持 `CREATE TABLE / INSERT / SELECT / WHERE / UPDATE / DELETE / 聚合 / 排序 / LIMIT / 索引` 等常用 SQL，数据真正持久化到磁盘文件（4 KiB 定长页），并通过 WAL 保证事务原子性。

## 特性

- **SQL 层**：手写 Tokenizer + 递归下降 Parser，输出 AST。支持算术、比较、逻辑运算、聚合函数（`COUNT/SUM/AVG/MIN/MAX`）、`ORDER BY`、`LIMIT`、列别名。
- **查询执行器**：过滤、投影、聚合、排序；当 WHERE 是 `col = value` 且该列有索引时自动切换到 **B+ 树索引扫描**（可用 `EXPLAIN` 查看执行计划）。
- **B+ 树索引**：手写 B+ 树，支持插入、精确查找、范围扫描、删除；内部节点与叶子节点分裂、叶子兄弟链表，可处理重复键（多值索引）。
- **页式存储**：4 KiB 定长页 + 页头 + 长度前缀记录；`DiskManager` 负责文件读写与页分配，`BufferPool` 提供 LRU 缓存和脏页回写。
- **事务与 WAL**：写前日志记录 `BEGIN/INSERT/UPDATE/DELETE/COMMIT/ROLLBACK`；事务回滚用 undo Log 反向恢复并重建索引；启动时只重放已提交事务，实现崩溃恢复与原子性。
- **主键约束**：`PRIMARY KEY` 列自动建唯一索引，重复插入会被拒绝。

## 快速开始

```python
from minidb import Database

db = Database("app.db")

db.execute("CREATE TABLE users (id INT PRIMARY KEY, name TEXT, age INT)")
db.execute("INSERT INTO users VALUES (1, 'Alice', 30)")
db.execute("INSERT INTO users VALUES (2, 'Bob', 25)")
db.execute("INSERT INTO users VALUES (3, 'Carol', 35)")

# 查询 + 过滤 + 排序 + 限制
res = db.execute("SELECT name, age FROM users WHERE age >= 30 ORDER BY age DESC")
print(res.as_list())   # [['Carol', 35], ['Alice', 30]]

# 聚合
res = db.execute("SELECT COUNT AS n, AVG(age) AS avg_age FROM users")
print(res.rows)        # [{'n': 3, 'avg_age': 30.0}]

# 索引与执行计划
db.execute("CREATE INDEX ON users(age)")
print(db.explain("SELECT * FROM users WHERE age = 30"))  # INDEX SCAN on users.age

# 事务回滚
with db.transaction() as tx:
    db.execute("INSERT INTO users VALUES (4, 'Dave', 40)")
    tx.rollback()
assert len(db.execute("SELECT * FROM users")) == 3

db.close()
```

## 支持的 SQL

```sql
CREATE TABLE t (id INT PRIMARY KEY, name TEXT, score FLOAT, active BOOL);
CREATE INDEX ON t(score);
INSERT INTO t VALUES (1, 'a', 9.5, true);
INSERT INTO t (id, name) VALUES (2, 'b');
SELECT * FROM t;
SELECT name, score FROM t WHERE score > 9 AND id != 3 ORDER BY score DESC LIMIT 10;
SELECT COUNT AS n, AVG(score) AS avg FROM t;
UPDATE t SET score = 10 WHERE id = 1;
DELETE FROM t WHERE id = 2;
EXPLAIN SELECT * FROM t WHERE id = 1;
```

数据类型：`INT / INTEGER`、`TEXT / STRING / VARCHAR`、`FLOAT / REAL / DOUBLE`、`BOOL / BOOLEAN`。

## 架构

```
SQL text
   │
   ▼
sql.py         tokenize() -> Parser -> AST (Select/Insert/CreateTable/...)
   │
   ▼
executor.py    execute() -> 过滤/投影/聚合/排序 + 索引扫描决策
   │                              │
   │                              ▼
   │                         btree.py   B+Tree 索引
   ▼
db.py          Database: 表元数据、rid、事务、DDL/DML 调度
   │                              │
   ├──────────────► wal.py         WAL: BEGIN/UPDATE/COMMIT/ROLLBACK + 恢复
   │
   ▼
storage.py     DiskManager (4KiB 页) + BufferPool (LRU 脏页回写)
```

关键设计点：

- **rid 与物理页解耦**：逻辑行号 rid 映射到页内偏移；`_rewrite_table` 支持 UPDATE/DELETE 时整表重写，避免多条更新时 rid 漂移。
- **B+ 树分隔键语义**：内部节点的 key 是右子树的最小键；叶子分裂时提升键保留在右叶（作为数据），内部节点分裂时提升键不上移到任一节点——这是 B+ 树与 B 树的核心区别。
- **WAL 原子性**：只有带 COMMIT 记录的事务才会被重放；未提交事务的写在恢复时被丢弃。事务回滚用 undo before-image 反向恢复，并重建索引（索引不在页镜像里）。
- **索引扫描优化**：执行器把 `col = literal` 识别为可索引谓词，直接通过 B+ 树拿到候选 rid，避免全表扫描；`EXPLAIN` 输出扫描方式。

## 测试

```bash
python -m unittest discover -s tests
```

28 项测试覆盖类型强制转换、B+ 树插入/重复键/范围扫描/乱序插入后有序/删除、SQL 词法与语法解析、建表插入查询、WHERE 过滤、主键唯一性、UPDATE/DELETE、聚合、排序与 LIMIT、索引扫描与更新、事务提交/回滚、持久化重载、跨页存储和 EXPLAIN。

## 为什么做这个项目

数据库是软件工程面试里区分度最高的领域之一。这个项目把「一条 SQL 从字符串变成磁盘上的字节，再变回结果集」的完整链路都实现了一遍：SQL 解析考语法树，B+ 树考数据结构，页式存储考系统思维，WAL 考事务语义。每一层都能单独讲解和追问，非常适合作为简历上的 flagship 项目。

## License

MIT
