import logging
import os
import json
from datetime import datetime
from core.config import settings

# 配置日志
logging.basicConfig(
    level=logging.DEBUG if settings.DEBUG else logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler('companion.log', encoding='utf-8')
    ]
)

# 2026-12-07：DEBUG=True 时 SQLAlchemy echo + aiosqlite 把每条 SQL 都写进 companion.log，
# worker 每 3 秒轮询一次，日志三天涨到 3.1GB。业务日志照留，只把 SQL 明细压到 WARNING。
logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
logging.getLogger("aiosqlite").setLevel(logging.WARNING)

logger = logging.getLogger("CompanionAgent")

# 前端错误日志
FRONTEND_ERROR_LOG = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data", "frontend_errors.log"
)


def log_frontend_error(error_type: str, message: str, url: str = "", 
                       line: int = 0, column: int = 0, stack: str = ""):
    """记录前端 JavaScript 错误"""
    os.makedirs(os.path.dirname(FRONTEND_ERROR_LOG), exist_ok=True)
    
    entry = {
        "time": datetime.now().isoformat(),
        "type": error_type,
        "message": message,
        "url": url,
        "line": line,
        "column": column,
        "stack": stack[:500] if stack else "",
        "user_agent": ""
    }
    
    with open(FRONTEND_ERROR_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    
    # 同时写入主日志
    logger.warning(f"[Frontend] {error_type}: {message} @ {url}:{line}:{column}")


def get_frontend_errors(limit: int = 50) -> list:
    """读取前端错误日志"""
    if not os.path.exists(FRONTEND_ERROR_LOG):
        return []
    
    errors = []
    try:
        with open(FRONTEND_ERROR_LOG, "r", encoding="utf-8") as f:
            lines = f.readlines()
        for line in reversed(lines):
            line = line.strip()
            if line:
                try:
                    errors.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
            if len(errors) >= limit:
                break
    except Exception:
        pass
    
    return errors
