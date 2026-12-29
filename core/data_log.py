"""
数据访问日志记录工具
调试阶段记录所有模块的访问和对话
"""
import os
from datetime import datetime

LOG_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data_log.md"
)


def log(module: str, user: str, pair_id: int, action: str, detail: str = "", ip: str = "unknown", device_id: str = ""):
    """追加访问记录到 data_log.md"""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    entry = f"""
## [{now}] {module} - {user} (pair_id={pair_id}) - {action}
- **IP**: {ip}
- **设备**: {device_id or 'N/A'}
- **操作**: {action}
- **详情**: {detail}
"""
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(entry)
    except Exception as e:
        print(f"[data_log] Write failed: {e}")
