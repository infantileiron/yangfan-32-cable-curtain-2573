# 缆幕展陈·悬挂织幕张力预调

为缩比展幕找到能达到目标垂量的台架档位，生成逐档试调卡。

缆幕展陈打样组 · 6 人，每周为室内装置制作小型织幕台架标样。美术组交尺幅和目标垂量，台架工按过往的力计和垂尺读数逐幅试，遇到限力夹具就缩短试样跨距重挂。

- 张力增加后的垂量下降先快后慢，线性外推会跳过低力可用档。
- 不同张力上限的台架共用试单，容易把不可操作的档位发给试条工。
- 只有目标垂量没有逐档停止口径，工人之间重测结果难比较。

**上游** 接收缩比标样的跨度、面密度、卷边、布种、实测张力与垂量及待调目标和台架限力。

**下游** 台架工按试调卡至多升到建议档，观察实测垂量进入目标带后停止；改跨与补曲线样件转美术组。

## 业务接口

| 模块 | 接口 |
|---|---|
| 台架张力批 | `GET /api/datasets` 查询，`POST /api/datasets` 按内容哈希登记 CSV |
| 织幕预调单 | `POST /api/runs` 提交异步计算，`GET /api/runs/{id}` 读取状态、结果和指标 |
| 试调张力档 | `GET /api/domain/curtain-trial/{run_id}` 提供下游结构化数据，`GET /api/runs/{id}/csv` 导出明细 |
| 补测班次 | `POST /api/probe-shifts/runs/{run_id}` 规划本班名额，`GET /api/probe-shifts/{shift_id}` 读取可领测点，`POST /api/probe-shifts/{shift_id}/claims` 领单，`POST /api/probe-shifts/{shift_id}/measurements/{probe_id}` 回报实测 |
| 试条试调卡 | `POST /api/runs/{id}/review` 复核签发，`GET /api/runs/{id}/handoff.csv` 导出已签发项目 |
| 审计 | `GET /api/audit` 读取导入、计算、签发、退回记录 |

## 模型与输入

**三次 B 样条变换、岭回归与张力档位反求**

对台架实测张力做 6 个等距节点的三次 B 样条展开，拼入跨度、布重、卷边与布种编码。以训练集标准化和 α=0.15 的岭回归估算垂量。独立留出比较相同条件下的线性张力基线，并取绝对残差 P90。待调扫描台架限值和训练范围内每 0.5 N 一档，取预测垂量上下各加 P90 后仍落入目标带的最小档位。

| CSV 字段 | 含义 | 格式 |
|---|---|---|
| `sample_id` | 台架标样编号 | text |
| `split` | 记录用途 | 训练 / 留出 / 待调 |
| `exhibit` | 幕条标样 | text |
| `fabric` | 布种 | 细绢 / 仿麻 / 短绒 |
| `span_cm` | 横向跨度（cm） | 15–120 |
| `cloth_g_m2` | 布重（g/m²） | 40–500 |
| `edge_fold_cm` | 卷边尺寸（cm） | 0–12 |
| `trial_tension_n` | 实测张力（N） | 1–25 · 可空 |
| `measured_drop_mm` | 垂尺垂量（mm） | 1–120 · 可空 |
| `target_drop_mm` | 美术目标垂量（mm） | 3–100 · 可空 |
| `rack_limit_n` | 缩比台架限张力（N） | 1–25 · 可空 |

运行参数 `drop_tolerance_mm` 默认 2，范围 0.5–8。目标值两侧允许的偏差，须同时容纳留出误差 P90。

数据不足或输入口径不成立时，任务返回 `failed` 及诊断信息。演示使用固定种子；可用数据版本 SHA-256、运行参数与依赖版本复现。

## 启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:19521/healthz
```

API `http://127.0.0.1:19521`，OpenAPI 入口 `/docs`，数据库端口 `18021`（loopback）。
网关、FastAPI、计算 worker、MySQL 8、Redis 均由 Compose 管理。SQLAlchemy 负责持久化，scikit-learn/NumPy 与 SciPy 用于计算。

默认演示账号的邮箱为 `analyst@demo.local`、`reviewer@demo.local`、`bench@demo.local` 和 `viewer@demo.local`，统一密码 `Yangfan-demo-2026`。

| 角色 | 权限 |
|---|---|
| 分析员 `analyst` | 导入 CSV、提交计算、规划补测班次、读取结果与导出 |
| 复核员 `reviewer` | 检查业务结果、签发或退回复核 |
| 台架工 `bench` | 领取补测测点、回报实测垂量 |
| 观察员 `viewer` | 读取数据、计算、补测看板、交接与审计 |

```bash
curl -fsS http://127.0.0.1:19521/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"analyst@demo.local","password":"Yangfan-demo-2026"}'
```

携带返回的 `token`，以 `Authorization: Bearer <token>` 访问业务接口。

## 补测班次

台架只够给缩比织幕补测几档。分析员用 `POST /api/probe-shifts/runs/{run_id}` 规划本班名额（1–10 档），接口随即给出所有可领测点，以及每个测点预计能帮哪些织幕定档（同一幅织幕只计一次）。建议组按“预计定档幅数最多”贪心选取，再用单点互换补足不重复的织幕。

台架工用 `POST /api/probe-shifts/{shift_id}/claims` 领单，默认领走整组建议测点，也可用 `count` 限量。领走的测点立即占用本班名额；额度以班次行上的计数为准，并发领单时以行锁加原子条件更新保证不超用。已经领走的测点照常试测，不受后到的人重算影响。

台架工在试条上读到垂量后用 `POST /api/probe-shifts/{shift_id}/measurements/{probe_id}` 回报。回报的实测会作为一档补测加入训练集，随后用新读数重算所有待领测点及其预计定档织幕；尚未回报的已领测点保留原测点。同一测点重试回报只把首次读数计入一次，若重试读数不同则拒绝，以免同一档实测被重复计数。

规划接口约定的响应字段：`candidates`（全部可领测点，含 `sample_id`、`tension_n`、`predicted_drop_mm`、`predicted_min_mm`、`predicted_max_mm`、`helps`）、`recommended`（按预计定档幅数最优的一组）、`measurements`（已领/已回报测点）、`slots`/`claimed`/`remaining`（本班名额）。

## 演示班次

种子数据 `缆幕_缩比挂样织条_2026-11-29.csv` 的文件可从数据版本接口导出。

1. 09:00 台架工导出缆幕_缩比挂样织条_2026-11-29.csv。
2. 09:05 分析员核收 112 条训练、36 条留出、5 幅待调。
3. 09:15 输入 2 mm 目标公差，提交试调计算。
4. 09:20 检查留出误差与线性张力基线。
5. 09:30 将背投厚幕转缩跨，折返长跨转补做标样曲线。
6. 09:40 签发回廊细绢，在台架逐档测量直到垂量达标。

## 维护

- 在容器内重播 seed，执行 `docker compose exec -T backend python -m scripts.seed_demo`。同内容只登记一次。
- 补测逻辑的回归测试：进入 `backend/` 后运行 `python -m pytest tests/`（使用临时 SQLite，无需外部服务）。
- 本地开发可安装 `backend/requirements.txt`，进入 `backend/` 后为 API 与 worker 设置相同的数据库和 Redis 连接，再分别运行 `uvicorn src.main:app` 和 `python -m src.worker`。
- `backend/src/business` 存放数据生成、核心算法和业务交接（`probes.py` 为补测规划），`models/routes/services` 管理存储、认证、任务和复核，`scripts/seed_demo.py` 与 `migrations` 负责初始化。
- `BACKEND_PORT`、`DB_PORT` 控制本机端口，`SEED_DEMO` 控制启动演示数据，`DB_PASSWORD` 和 `JWT_SECRET` 配置连接与签名。部署时使用独立签名密钥及数据库密码，并关闭演示数据。
- `Role`、`Stage`、`Decision` 位于 `src/constants/workflow.py`，用于 JWT、运行响应和复核接口。
- 停止本项目用 `docker compose down`，保留数据库与计算产物命名卷。

本项目采用 MIT 许可，详见 LICENSE。
