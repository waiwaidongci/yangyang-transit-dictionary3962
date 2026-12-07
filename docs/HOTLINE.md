# 热线定站：开头检索与单项提问

热线乘客通常只说出站名的开头，而同一开头可能对应多个站点。本服务在公交别称
词典之上提供一条有状态的热线分流流程：

1. `hotline_start` 按站名开头检索当前词典版本，锚定本次通话的原始候选；
2. 策略引擎在「片区（东区/西区）」与「线路（甲线/乙线）」两个维度中，只选择
   **一个**最能让多数来电一句话定站的问题；
3. `hotline_answer` 提交乘客对该问题的回答，按结果给出三种终态：
   - 剩一站 → `report`，直接报站；
   - 多站 → `choose`，按来电权重排序后念出全部站名供乘客选择；
   - 空集 → `empty`，提示重新搜索；
4. 通话中断后用 `hotline_resume` 恢复，取回的仍是刚才那道问题或已生成的结果；
5. 通话期间词典换版时，只在**开话时的原始候选**内，按新版本重新核对「仍符合
   开头且符合回答」的站点；新版本新增的站点不会进入本次通话；
6. 同一回答重复提交（含相同 `Idempotency-Key` 的 HTTP 重试）返回完全一致的
   报站结果。

## 选问规则

对每个可问维度 `d`，按属性把候选分组并计算：

- `direct_share`：回答后仅剩单站的分组所覆盖的来电权重占比（多数人一句话定站）；
- `worst_list_size`：最大的多站分组规模，即最难选的乘客需要听的站名数；
- `expected_names`：按权重加权的平均念站名数。

选择顺序为：`direct_share` 最大 → `worst_list_size` 最小 → `expected_names`
最小 → 维度固定顺序（`area` 先于 `line`）。

标准四站场景（东区 1 站占 80% 来电，西区 3 站；甲乙两线各 2 站）下：

| 维度 | 单站分支权重 | 最大候选表 | 结论 |
| --- | --- | --- | --- |
| 片区 `area` | 东区 0.8 直接定站 | 西区 3 站 | **选中** |
| 线路 `line` | 两个分组各 2 站，无直接定站 | 2 站 | 不选 |

因此热线先问片区：答「东区」即报东区唯一站；答「西区」则念出三个西站。

## 动作

| 动作 | 输入字段 | 说明 |
| --- | --- | --- |
| `hotline_start` | `session_id?`、`prefix`、`release_id?`、`service_day?`、`weights?`（或 `call_weights`/`call_volumes`/`volumes`/`shares`） | 开始一通电话；返回会话视图与 `question` |
| `hotline_answer` | `session_id`、`answer`（也接受 `value`/`response`/`choice`/`reply`） | 提交对当前问题的回答，返回 `phase` 与 `outcome` |
| `hotline_resume` | `session_id` | 中断恢复，返回原问题或已有结果 |
| `hotline_plan` | 同 `hotline_start` 的检索/权重字段 | 无状态预览选问结果，不落会话 |
| `hotline_record_weights` | `weights`：`{stop_id: 权重}` | 持久化各站来电权重 |

`hotline_start` / `hotline_answer` / `hotline_resume` 另有同义动作名
`start_hotline`、`hotline_open`、`hotline_search`、`answer_hotline`、
`hotline_reply`、`resume_hotline`、`hotline_continue`、`hotline_session`、
`get_hotline_session`、`hotline_policy`。

回答文本容忍全角、大小写、空格与常见说法：`东区/东/east/E`、`西区/西/west/W`、
`甲线/甲/jia/a`、`乙线/乙/yi/b` 均可归一到对应分组；站点自身登记的
`line`/`area` 值（如 `jia`、`east`、中文「东区」）同样参与分组。

## 结果结构

```json
{
  "session_id": "call-main",
  "phase": "choose",
  "chosen_dimension": "area",
  "question": {
    "dimension": "area",
    "prompt": "请问您要选的片区是：东区 还是 西区？",
    "options": [
      {"value": "east", "label": "东区", "count": 1, "stop_count": 1,
       "weight": 0.8, "stop_ids": ["qwan-east"]},
      {"value": "west", "label": "西区", "count": 3, "stop_count": 3,
       "weight": 0.2, "stop_ids": ["qwan-west-1", "qwan-west-2", "qwan-west-3"]}
    ],
    "evaluations": {"area": {}, "line": {}}
  },
  "outcome": {
    "status": "choose",
    "state": "ambiguous",
    "action": "read_candidates",
    "candidate_count": 3,
    "names": ["琼湾西站", "琼湾桥站", "琼湾广场站"],
    "stations": [{"stop_id": "qwan-west-1", "name": "琼湾西站", "...": "..."}]
  }
}
```

`outcome.status` 三态：`report`（`state=resolved`，`stop` 为唯一站）、
`choose`（`state=ambiguous`，`stations` 按权重降序、`stop_id` 升序）、
`empty`（`state=empty`，`action=search_again`）。

## 命令行与 HTTP 示例

```sh
python3 -m service --db state/hotline.sqlite3 demo --scenario fixtures/hotline.json

python3 -m service --db state/hotline.sqlite3 hotline_start \
  --json '{"session_id":"call-1","prefix":"琼湾","service_day":"2026-10-04",
           "weights":{"qwan-east":0.8,"qwan-west-1":0.08,"qwan-west-2":0.06,"qwan-west-3":0.06}}'

python3 -m service --db state/hotline.sqlite3 hotline_answer \
  --json '{"session_id":"call-1","answer":"东区"}'

python3 -m service --db state/hotline.sqlite3 hotline_resume \
  --json '{"session_id":"call-1"}'
```

HTTP 入口与其它动作一致：`POST /v1/actions/hotline_start`、
`POST /v1/actions/hotline_answer`、`POST /v1/actions/hotline_resume`；
对三个会话动作使用 `Idempotency-Key` 时，重试直接返回首次回执。
完整回放见 `fixtures/hotline.json`（23 步，含换版、中断恢复与重试一致性）。
