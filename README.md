# SIP 寻线演练台

一个值班台号码打一次电话，让 2～6 台本地样例分机都获得接听机会。用 FastAPI
构建，按填写的秒数做真实 UDP SIP 寻线演练。

## 它做什么

1. 在 `/docs`（Swagger UI）填写 2～6 台样例分机各自的振铃秒数、总时限，以及最多
   同时振铃几台。
2. 先做可行性排程：把每台分机的振铃时段放进总时限内，任何时刻同时振铃的分机数
   不超过上限。这是一个精确的非抢占式排程（每台分机就是一个作业，容量就是并行
   机台数），有解才拨号。
3. **无解时不发任何 SIP 包**，返回 422 并用中文说明原因、总需求/供给秒数，以及
   最短可行方案需要多少秒。
4. 有解时按排程通过真实 UDP 向本地样例分机发送 SIP：`INVITE → 180 → ...`。
   - 首台分机在**自己的振铃时段内**接听后：立即停拨还未拨出的分机，向仍在振铃的
     分支发送 `CANCEL`。
   - 未被选中的分支即使在取消之后才回 `200 OK` 给 INVITE，演练台也会补发 `ACK`
     和 `BYE`（样例分机支持"CANCEL 时恰好回 INVITE 的 200"的竞态行为）。
5. 查询接口返回接通分机、每台话机是否仍在通话、以及实际收发的每一条信令。

## 实时与快进两种模式

创建演练时通过 `mode` 选择：

- `realtime`（默认）：按墙钟真实流逝拨号/取消，一场 600 秒的演练就要跑 600 秒。
- `fast_forward`（快进）：**仍通过真实 UDP 收发 SIP**，但由虚拟时钟逐秒驱动，
  每场快进演练独立计时：
  - 报文时间戳（`at_seconds`）和振铃实测时长全部使用"演练秒"，与墙钟解耦；
  - 虚拟时钟停在某一秒时，必须把这一秒发出的报文以及同秒触发的信令全部收发
    处理完，才会推进到下一秒或对外公布拨号结果；
  - 同秒事件固定顺序：**先处理已振铃分机到点接听，再拨同秒待拨分机**；一旦
    接听成功，后续待拨分机直接跳过（`skipped`，不发 INVITE）；
  - 等待预期报文超过收包超时（默认 2 秒墙钟）即判定演练失败，查询返回
    `status="failed"` 与 `failure_reason`；
  - 600 秒振铃的无人接听样例，开场后 5 秒墙钟内即可查到 `no_answer`，该分机
    仍记录为响铃 600 秒。

快进场与实时场相互独立，可同时运行；原 `GET /api/drills/{id}` 查询与
`POST /api/drills/{id}/hangup` 挂断对两种模式都适用。查询快照额外给出
`mode`、`failure_reason`、`elapsed_seconds`（演练秒）与
`wall_elapsed_seconds`（实际墙钟秒）。

## 样例分机行为

每台分机可设置为：

- `no_answer`：一直响铃不接，收到 `CANCEL` 回 `200`，并给 INVITE 回 `487`。
- `answer`：收到 INVITE 后第 `answer_after_seconds` 秒接听（须小于振铃秒数）。
- `answer_on_cancel`：收到 `CANCEL` 时恰好给仍在等待的 INVITE 回 `200 OK`，
  用来演练竞态下的补 `ACK` + `BYE`。

## 快速启动（docker compose）

```bash
docker compose up --build
```

打开 <http://localhost:8000/docs> 调接口，或 <http://localhost:8000/> 使用网页端。

> 位置：样例分机与呼叫方都是容器内的本地 UDP 端点（绑定 `127.0.0.1` 的随机端口），
> 不依赖外部 SIP 网络。

## 本地运行

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

## API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/drills/plan` | 只校验排程，不拨号 |
| POST | `/api/drills` | 排程并开始真实拨号；`mode=realtime/fast_forward`；无解返回 422 且不拨号 |
| GET | `/api/drills/{id}` | 接通分机、各分机是否在通话、信令记录（快进场含失败原因与墙钟/演练秒） |
| POST | `/api/drills/{id}/hangup` | 对已接通通话发 BYE |
| GET | `/docs` | Swagger UI |

请求示例：

```json
{
  "extensions": [
    {"extension": "101", "ring_seconds": 20, "behavior": "answer", "answer_after_seconds": 8},
    {"extension": "102", "ring_seconds": 15, "behavior": "no_answer"},
    {"extension": "103", "ring_seconds": 10, "behavior": "answer_on_cancel"}
  ],
  "total_limit_seconds": 60,
  "max_concurrent": 2,
  "mode": "realtime"
}
```

把 `mode` 改为 `"fast_forward"` 即得到同排程的快进演练；排程内容（各分机振铃
窗口）不变，只是时钟由虚拟秒驱动。

`POST /api/drills` 成功返回 `201` 与 `drill_id`/`plan`。无解时 `422` 的 `detail`
形如：

```json
{
  "feasible": false,
  "reason": "total ringing demand is 40s, but 1 concurrent line(s) for 30s only provide 30s",
  "demand_seconds": 40,
  "supply_seconds": 30,
  "shortest_possible_seconds": 40,
  "example_optimal_lanes": [...]
}
```

`GET /api/drills/{id}` 返回 `status`（`running`/`connected`/`no_answer`/`ended`/
`failed`）、`mode`、`failure_reason`、`connected_extension`、每台分机的
`state`/`still_in_call`/`ring_seconds_observed`，以及 `signaling` 数组中按时间
排序的实际收发报文（含原始 SIP 文本）。快进场里 `elapsed_seconds` 是演练秒，
`wall_elapsed_seconds` 是真实墙钟秒。

## 排程语义

- 所有振铃窗口都落在 `[0, total_limit_seconds]` 内。
- 每台分机恰好响够配置的秒数。
- 任一时刻同时振铃的分机数 ≤ `max_concurrent`。
- 求解器对 2～6 台分机做精确分支限界，因此无解时给出的"最短可行秒数"是可证的
  最小值，而不是启发式估计。

## 测试

```bash
pip install pytest pytest-asyncio httpx
pytest
```

测试覆盖：排程与穷举结果逐例对照、SIP 报文编解码、真实 UDP 演练（接听停拨、
无接听响满时长、迟到 200 补 ACK+BYE）、快进演练（600 秒长振铃 5 秒墙钟内完成、
同秒接听优先于待拨、收包超时失败、快进挂断、实时/快进并发）以及 HTTP 接口。
