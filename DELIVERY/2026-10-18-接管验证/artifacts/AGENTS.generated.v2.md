# AGENTS.md — 订单导出流式化

> 由 AI 交接看板生成 · 2026-10-18 01:56 · 给 AI 编码代理的项目上下文

## 项目概述

订单导出目前一次性把全部行读进内存，10 万行时 OOM。目标是把 export_orders 改成分块流式写入，同时保持导出 API 的返回结构不变。

## 构建与测试

- 代码路径：`C:\Users\ADMIN~1\AppData\Local\Temp\handoff_target_c6a9682f`
- 精确构建/测试命令：请查看仓库 README 或 package.json / pyproject.toml 的 scripts

## 交接说明（请务必先读）

先读 README 和 src/orders.py 的 export_orders。当前分支有 Agent A 未提交的流式实现草稿；不要覆盖用户改动。

## 当前进度与下一步

- 状态：进行中（进度 45%）
- 下一步：审查 Agent A 的流式导出草稿，补并发导出测试，再更新 README。

## 任务清单（按依赖排序）

- [待办] 更新导出文档与运维说明（优先级 中） — 涉及：README.md — 验收：README 有分块/内存/重试说明
- [待审查] 实现 export_orders 分块流式写入（优先级 高） — 涉及：src/orders.py:export_orders、tests/test_orders.py — 验收：10 万行导出不 OOM；现有 test_export_orders_keeps_contract 通过；返回结构仍为 {rows,total}
- [待办] 补并发导出测试（优先级 高） — 涉及：tests/test_orders.py，前置：实现 export_orders 分块流式写入 — 验收：两个并发导出都成功；目标文件内容完整；无临时文件残留

## 验收标准（Definition of Done）

- **更新导出文档与运维说明**
  - README 有分块/内存/重试说明
- **实现 export_orders 分块流式写入**
  - 10 万行导出不 OOM
  - 现有 test_export_orders_keeps_contract 通过
  - 返回结构仍为 {rows,total}
- **补并发导出测试**
  - 两个并发导出都成功
  - 目标文件内容完整
  - 无临时文件残留

## 项目记忆（决策 / 坑 / 约定）

- 【决策】导出 API 返回结构不能改：客户端依赖 rows 和 total。（2026-10-18 01:50）
- 【坑】Windows 路径统一用 pathlib，不要拼反斜杠字符串。（2026-10-18 01:50）
- 【约定】大文件按 8192 行/块流式写入，内存峰值目标 < 50MB。（2026-10-18 01:50）
