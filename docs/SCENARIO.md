# 公交站点别称词典操作演示

在新数据库中运行 `python3 -m service --db state/demo.sqlite3 demo`。输出包含逐步的动作名和结构化结果。下表按顺序列出动作与每步预期响应。

| 步骤 | 动作 | 预期响应字段 |
| --- | --- | --- |
| 1 | `register_stop` | stop_id |
| 2 | `name_stop` | official_name |
| 3 | `stage_alias` | status |
| 4 | `freeze_plan` | rule_count, stop_count |
| 5 | `check_candidate` | rewritten |
| 6 | `publish_plan` | published |
| 7 | `rewrite_query` | rewritten |
| 8 | `stage_alias` | status |
| 9 | `freeze_plan` | rule_count |
| 10 | `replay_queries` | changed_queries |
| 11 | `publish_plan` | published, previous_head |
| 12 | `rewrite_query` | rewritten, blocked_count |
