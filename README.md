# 在线卡牌对战服务（React + TypeScript / FastAPI + PostgreSQL）

双人在线回合制卡牌对战。两名玩家在**不同浏览器**对战，场面实时同步，
而各自手里的**暗牌互相不可读取**。仅使用本地虚构账号与内置小牌库，
**不含任何收费或真实交易**。

---

## 1. 技术栈与目录

```
.
├── backend/                FastAPI + SQLAlchemy 2 + PostgreSQL
│   ├── app/
│   │   ├── main.py         入口：建表、演示账号、CORS、路由
│   │   ├── engine.py       规则引擎 + 并发协议 + 视角过滤（核心）
│   │   ├── models.py       ORM 模型（卡牌实体/动作流水/事件）
│   │   ├── cards.py        内置牌库与套牌配方
│   │   ├── schemas.py      Pydantic 请求/响应模型
│   │   ├── security.py     密码哈希与登录令牌
│   │   └── routers/        auth、game 路由
│   ├── tests/              pytest：规则/并发/暗牌 23 项
│   └── scripts/e2e_check.py 真实 HTTP 双浏览器端到端脚本
├── frontend/               Vite + React 18 + TypeScript
│   └── src/
│       ├── api.ts          API 客户端、请求号、409/重试处理
│       ├── pages/          登录 / 大厅 / 房间 / 对战
│       └── components/     卡牌、单位、玩家面板
├── docker-compose.yml      一键编排：db + backend + frontend(nginx)
└── .env.example
```

---

## 2. 一键启动（Docker Compose）

前置：安装 Docker 与 Docker Compose。

```bash
docker compose up --build
```

启动后：

| 服务 | 地址 | 说明 |
| --- | --- | --- |
| 前端（含 nginx 反代 /api） | http://localhost:8080 | 浏览器打开此地址 |
| 后端 API | http://localhost:8000 | 健康检查 `/api/health` |
| PostgreSQL | localhost:5432 | 库/用户/密码 `ccdev` |

前端 nginx 已把 `/api/` 同源反代到后端，并为长轮询关闭缓冲、放宽读超时。

停止：`docker compose down`（加 `-v` 可同时清空数据库卷）。

---

## 3. 本地开发启动（不用 Docker）

容器内已预装 Python 3.12 / Node 22 / PostgreSQL 18。

### 3.1 准备数据库

```bash
# 库/用户/密码默认 ccdev；服务启动时自动 create_all 建表并写入演示账号
PGPASSWORD=ccdev /opt/postgresql-18/bin/psql -h 127.0.0.1 -U ccdev -d ccdev -c 'select 1;'
```

### 3.2 后端

```bash
cd backend
/opt/python-3.12/bin/python3 -m venv ../.venv
../.venv/bin/pip install -r requirements.txt
DATABASE_URL="postgresql+psycopg://ccdev:ccdev@127.0.0.1:5432/ccdev" \
  ../.venv/bin/uvicorn app.main:app --reload --port 8000
```

### 3.3 前端（另开终端）

```bash
cd frontend
/opt/node-22/bin/npm install --cache=./.npm-cache   # 若全局 npm 缓存无写权限
/opt/node-22/bin/npm run dev
# 打开 http://localhost:5173 ，/api 已代理到 127.0.0.1:8000
```

---

## 4. 测试账号（本地虚构账号）

服务首次启动自动写入，也可在登录页自行注册新账号：

| 用户名 | 密码 |
| --- | --- |
| `alice` | `demo1234` |
| `bob` | `demo1234` |

### 双人对战操作路径

1. 浏览器 A 用 `alice` 登录 → 大厅「创建房间」→ 得到 6 位房间码。
2. 浏览器 B（可开无痕窗口）用 `bob` 登录 → 输入房间码「加入房间」。
3. 双方都点「确认规则版并准备开局」（规则版必须一致，均为 `1.0.0`）。
4. 系统随机决定先手，自动进入对战页。

---

## 5. 卡牌规则（规则版 1.0.0）

- 每人**生命 6、起手手牌 3**；自己**回合初能量回 3 并抽 1 张**。
- **空牌堆**不能抽牌时，改为**失去 1 点生命（疲劳）**。
- 单位有费用/攻/血，法术有费用/伤害；仅在**自己回合且能量足够**时才能从手牌出牌。
- 单位**登场回合禁攻**，之后**每回合最多攻击一次**。
- 敌方**守卫在场时只能选守卫**为目标（单位攻击与法术指向均受此约束，不能绕开打主角）；
  否则可攻击敌方单位或主角。
- 单位互击**同时造成伤害**，所有伤害结算后**统一移入墓地**。
- 主角生命 **≤0 即结束**；同一次结算双方主角都归零判**平局**。
- 单个动作的出牌、能量、伤害、死亡与胜负在**同一数据库事务内原子提交**。

内置牌库（`backend/app/cards.py`）：7 种单位（含 2 种守卫）+ 4 种法术，
每位玩家一副 20 张的固定配方，开局各自洗牌、生成独立卡牌实体。

---

## 6. 并发与一致性协议（本题重点）

采用题目所述的**「局面版本比较 + 事务重试」**方案，不依赖常驻队列：

1. **行锁串行同局请求**：每个动作事务先
   `SELECT ... FOR UPDATE` 锁定 `game_sessions` 行，同一局的请求天然串行，
   不同对局互不阻塞。
2. **请求号 `request_id`（幂等）**：`(game_id, request_id)` 唯一约束。
   客户端对“一个用户意图”只生成一次请求号；提交后丢回复再重试时复用同一号，
   服务端识别为重复请求，直接重放当前局面，不重复生效。
3. **所见版本 `expected_version`（乐观检测）**：与库中版本不一致即判定为过期意图，
   返回 **HTTP 409 并携带当前新局面**；服务端**不替玩家修改目标**，由玩家基于新局面重新决策。
4. **死锁/序列化失败重试**：遇 PostgreSQL `40P01/40001` 整事务回滚后有限次重试
   （默认 3 次），请求号保证重试不会重复生效。
5. **先校验后落库**：所有规则校验通过后才修改数据；非法操作直接回滚，**不消耗任何资源**。
6. **长轮询同步**：`GET /api/rooms/{code}/poll?after_version=N`，
   版本推进后立即返回新局面，实现两个浏览器场面同步。

### 暗牌隔离

- 状态接口按玩家视角序列化：**本人**手牌返回完整牌面与实体 uid；
  **对方**只返回 `hand_count` 数量，`hand` 字段为 `null`，
  响应报文中不含任何对方手牌/牌库实体的 uid、牌面或牌序，也不暴露暗牌可查地址。
- 抽牌事件日志只记“某玩家抽了牌”，不写牌面，杜绝侧信道泄露。
- 非房间成员查询局面返回 403。

---

## 7. 主要 HTTP API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/auth/register` `/api/auth/login` | 注册 / 登录，返回 Bearer 令牌 |
| GET | `/api/auth/me` | 校验本地令牌（重连恢复用） |
| POST | `/api/rooms` | 房主建房（带规则版） |
| POST | `/api/rooms/join` | 客方加入（校验规则版一致） |
| POST | `/api/rooms/{code}/confirm` | 确认规则版；双方确认后开局 |
| GET | `/api/rooms/{code}` | 房间信息 |
| GET | `/api/rooms/{code}/state` | 当前局面（按视角过滤暗牌） |
| GET | `/api/rooms/{code}/poll?after_version=N` | 长轮询 |
| POST | `/api/rooms/{code}/actions` | 提交动作（request_id + expected_version） |

动作体示例：

```json
{
  "request_id": "b1e7...",
  "expected_version": 7,
  "action_type": "attack",
  "card_uid": "进攻单位uid",
  "target_type": "unit",
  "target_uid": "敌方目标单位uid"
}
```

`action_type` 取值：`play_card` / `attack` / `end_turn`；
法术与攻击的 `target_type` 为 `hero` 或 `unit`。
返回头 `X-Idempotent-Replay: 1` 表示本次为请求号幂等重放。

> FastAPI 自动生成交互式接口文档：启动后端后访问
> http://localhost:8000/docs （Swagger UI）与 http://localhost:8000/openapi.json 。
> 本项目为全栈应用，前端页面是主要操作入口，该文档仅作接口辅助验证。

---

## 8. 验证方式与已执行的验证结论

> 以下结论均来自本仓库内实际执行过的命令与脚本，未执行的不做断言。

### 8.1 后端单元/集成测试（23 项，全部通过）

```bash
cd backend
DATABASE_URL="postgresql+psycopg://ccdev:ccdev@127.0.0.1:5432/ccdev_test" \
  ../.venv/bin/python -m pytest
# 结果：23 passed
```

覆盖：

- 开局常量（生命 6 / 手牌 3 / 能量 3 / 先手抽牌，且无错误疲劳）；
- 出牌扣能量、能量不足拒绝且局面不变、单位登场回合禁攻；
- 守卫强制目标、互击同时伤害与统一移亡、每回合最多一次攻击；
- 法术伤害与进墓地、回合切换能量回满与抽牌、空牌堆疲劳 -1；
- 主角归零结束、**同次双零判平局（winner_slot=-1）**、结束后禁止再动作；
- 两线程**抢出同一张牌**（200 + 409，实体只入场一次）、攻击与结束回合撞车；
- 同一 `request_id` 串行/并发下**幂等只生效一次**；
- 过期 `expected_version` 返回 409 与新局面、服务端不改目标；
- 模拟死锁 `40P01` 的事务回滚重试与超限放弃；
- 暗牌隔离（对方 `hand=null`、原始报文无暗牌 uid）、重连视角恢复、非成员 403。

### 8.2 真实 HTTP 端到端（双浏览器模拟，全部通过）

先启动后端，再运行：

```bash
cd backend
../.venv/bin/uvicorn app.main:app --port 8000 &
../.venv/bin/python scripts/e2e_check.py
```

该脚本用独立令牌模拟两个浏览器，实测通过：建房/加入/双方确认开局、暗牌隔离、
**两页抢同牌（一个 200 一个 409）**、**丢回复同请求号重试（幂等重放头正确）**、
过期版本 409 返回新局面、长轮询被动作唤醒，并由策略机器人打完一整局直到主角归零，
全程双端局面版本一致。

### 8.3 前端构建与联调

```bash
cd frontend
/opt/node-22/bin/npm run build     # tsc 严格类型检查 + vite 构建，成功
```

并实测 `npm run dev` 下：首页可加载、`/api` 代理到后端、经代理登录成功。
前端对 409 的处理是“刷新到返回的新局面并清空选择、不替玩家改目标”，
网络层失败用同一请求号重试，刷新/重连时凭令牌调用 `/api/auth/me` 与 `state` 恢复。

### 8.4 Docker 交付物

已提供 `backend/Dockerfile`、`frontend/Dockerfile`（多阶段构建 + nginx 反代）
与根目录 `docker-compose.yml`（含 Postgres 健康检查与启动依赖）。
当前工作容器未安装 docker 守护进程，故**未在本环境实际执行 `docker compose build`**；
镜像构建所用基础镜像与命令均为标准用法，需在装有 Docker 的环境执行验证。
