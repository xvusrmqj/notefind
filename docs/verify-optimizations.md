# 优化项验证手册

逐项验证 notefind 的 8 项优化，每项含 **可复制命令 / 预期输出 / 通过标准**。总耗时约 30 分钟（第 4 项的 6 分钟等待可与其它步骤并行）。

前置条件：

- `postgresql` 服务与 ollama 用户服务在运行
- Web 服务已启动：`uv run notefind serve`
- 除第 3 项外，所有命令都在项目根 `~/Documents/code-projects/notefind` 下执行

---

## 1. 每文件独立提交 + COPY 写入

### 1a. 新增文件入库

```sh
# 造一个临时笔记（不动真实笔记）
echo "验证专用临时笔记：PostgreSQL 流复制搭建步骤，主库开启 wal_level=replica。" \
  > /home/olv/Documents/note/Notebooks/test-verify.txt
uv run notefind sync 2>&1 | grep -v skip
```

预期：仅 `test-verify.txt` 一行 `add`，汇总 `扫描 1407 | 新增 1 | 跳过 1406`。

```sh
# COPY 写入验证：分块连续存在
psql "postgresql://notefind:123456@localhost:5432/notefind" -c \
  "SELECT chunk_index, left(content,30) FROM chunks WHERE document_id=(SELECT id FROM documents WHERE file_name='test-verify.txt');"
```

**通过标准**：chunks 有行且 `chunk_index` 从 0 连续编号。

### 1b. 中断续跑（两个终端，最有说服力）

终端 A：

```sh
NOTE_DIRS="zim:/home/olv/Documents/note/Notebooks,obsidian:/home/olv/Documents/note/obsidianVaultNew,markdown:/home/olv/Documents/code-projects/notefind/testnotes" uv run notefind sync
```

看到第一个 `add` 输出后立刻 **Ctrl+C**。终端 B：

```sh
psql "postgresql://notefind:123456@localhost:5432/notefind" -tAc \
  "SELECT count(*) FROM documents WHERE file_path LIKE '%testnotes%';"
```

**通过标准**：终端 B 计数 > 0——中断前已处理的文件**已提交**（旧的大事务行为下中断必然全部回滚、计数为 0）。随后终端 A 重跑同一条命令：从断点继续（已处理的变 skip），最终 `错误 0`。

---

## 2. advisory lock 跨进程互斥

```sh
psql "postgresql://notefind:123456@localhost:5432/notefind" \
  -c "SELECT pg_advisory_lock(1852798053), pg_sleep(30);" &
sleep 2
uv run notefind sync; echo "退出码: $?"
```

**通过标准**：打印 `另一个 notefind 同步正在进行，本次已退出`，退出码 `1`；30 秒锁过期后重跑 `uv run notefind sync` 恢复正常。

---

## 3. .env 锚定项目根（从任意目录启动）

```sh
cd /tmp
uv run --project /home/olv/Documents/code-projects/notefind notefind sync 2>&1 | tail -1
```

**通过标准**：正常输出 `扫描 1407 | ... | 跳过 ...`。若 `.env` 没被读到，会因默认 `NOTE_DIRS` 为空直接报错 `NOTE_DIRS 未配置`。

---

## 4. Ollama 模型常驻（keep_alive）

```sh
curl -s http://localhost:11434/api/ps; echo
# 若列表为空，先随便问一个问题让模型加载，再记录
```

空闲 **6 分钟**以上（超过旧的 5 分钟卸载阈值），再执行一次同样的 curl。

**通过标准**：模型仍在列表中（改动前会被自动卸载、`models` 为空数组）。

---

## 5. Embedding 吞吐（batch 32、无停顿）

```sh
uv run python scripts/bench_embed.py
```

**通过标准**：约 `35 条/秒`（首次运行含模型加载会偏低，跑两次取第二次；旧配置同步实测仅 ~2.3 块/秒）。

---

## 6. 检索质量三项

### 6a. FTS 召回（OR vs 旧 AND）

```sh
psql "postgresql://notefind:123456@localhost:5432/notefind" -tA <<'EOF'
WITH q AS (SELECT to_tsquery('jiebacfg', COALESCE((
  SELECT string_agg(DISTINCT quote_literal(t.lexeme), ' | ')
  FROM unnest(to_tsvector('jiebacfg', '数据库备份是怎么做的')) AS t(lexeme)
  WHERE length(t.lexeme) > 1), '')) AS query)
SELECT '新 OR 方式命中: ' || count(*) FROM chunks, q WHERE content_tsv @@ q.query;
WITH q AS (SELECT plainto_tsquery('jiebacfg', '数据库备份是怎么做的') AS query)
SELECT '旧 AND 方式命中: ' || count(*) FROM chunks, q WHERE content_tsv @@ q.query;
EOF
```

**通过标准**：OR 命中数远大于 AND（本机实测 230 vs 1）。

### 6b. 相似度阈值过滤

```sh
curl -s -X POST http://127.0.0.1:8000/api/search -H 'Content-Type: application/json' \
  -d '{"query":"数据库备份是怎么做的","mode":"hybrid"}' \
  | python3 -c "import json,sys; h=json.load(sys.stdin)['hits']; print('条数:', len(h)); print('最小 sim:', min(x['similarity'] for x in h))"
```

**通过标准**：所有条目 `similarity ≥ 0.3`（`.env` 的 `RELEVANCE_THRESHOLD`）。

### 6c. Rerank A/B 对比

```sh
echo '--- 开启重排（默认） ---'
uv run notefind ask "数据库备份是怎么做的" 2>&1 | grep '^\['
echo '--- 关闭重排 ---'
RERANK_MODEL= uv run notefind ask "数据库备份是怎么做的" 2>&1 | grep '^\['
```

**通过标准**：开启时恰好 **5 条**引用（`RERANK_TOP_N`）、binlog/MySQL 相关更靠前（"小米手机备份"这类离题结果被排后）；关闭时 **10 条**、为原始 RRF 顺序。

---

## 7. 工程化三项

```sh
uv run pytest -q                              # 预期: 10 passed
uv run python scripts/migrate_000.py          # 预期: 幂等成功
curl -s 'http://127.0.0.1:8000/api/documents?q=%25' \
  | python3 -c "import json,sys; print('total:', json.load(sys.stdin)['total'])"
```

**通过标准**：`q=%`（URL 编码的字面百分号）total 为 `0` 而非全部文档——ILIKE 转义生效（未转义时 `%` 是通配符，会匹配所有路径）。

---

## 8. 整体验收 + 清理

1. 浏览器打开 <http://127.0.0.1:8000>，提一个真实问题，确认：流式回答、引用可展开原文。
2. 清理验证数据：

```sh
rm /home/olv/Documents/note/Notebooks/test-verify.txt
uv run notefind sync 2>&1 | tail -1
```

**通过标准**：汇总显示 `删除 1`（若 1b 遗留了 testnotes 条目则一并删除），文档数回到 1406。
