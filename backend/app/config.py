"""应用配置。所有设定均可通过环境变量覆盖，方便容器编排。"""
import os

# 数据库：本地默认指向容器自带 PostgreSQL；compose 中用环境变量覆盖
DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg://ccdev:ccdev@127.0.0.1:5432/ccdev",
)

# 本服务只实现这一个规则版；建房与确认时强校验
RULES_VERSION = os.getenv("RULES_VERSION", "1.0.0")

# 长轮询最长等待秒数与轮询间隔
LONG_POLL_TIMEOUT = float(os.getenv("LONG_POLL_TIMEOUT", "20"))
LONG_POLL_INTERVAL = float(os.getenv("LONG_POLL_INTERVAL", "0.5"))

# 动作事务遇到死锁/序列化冲突时的重试次数
ACTION_MAX_RETRIES = int(os.getenv("ACTION_MAX_RETRIES", "3"))

# 构筑台修复求解默认预算（毫秒）；预算结束只标候选与“未证最优”，不妄断无解
REPAIR_BUDGET_MS = int(os.getenv("REPAIR_BUDGET_MS", "1500"))

# 开局常量
START_HEALTH = 6
START_HAND_SIZE = 3
MAX_ENERGY = 3

# 内置演示账号（仅本地虚构账号，无任何真实交易）
DEMO_USERS = [
    ("alice", "demo1234"),
    ("bob", "demo1234"),
]
