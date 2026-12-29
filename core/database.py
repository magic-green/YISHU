import os
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase
from core.config import settings

# 创建异步数据库引擎
# SQL echo 默认关闭（DEBUG 时也不打）：每条 SQL 打印到 service-run.log，
# 实测日志涨到 4GB+ 且同步写盘拖慢 DB/对话；需要排查时设 SQL_ECHO=1。
_SQL_ECHO = os.environ.get("SQL_ECHO", "0").lower() in ("1", "true", "yes", "on")
engine = create_async_engine(
    settings.DATABASE_URL,
    echo=_SQL_ECHO,
    future=True,
    connect_args={"check_same_thread": False}
)

# 创建会话工厂
AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False
)

# ORM 基类
class Base(DeclarativeBase):
    pass

async def init_db():
    """初始化数据库表结构"""
    # 🔴 create_all 只建「已被 import 过的模型」对应的表。
    # 这里显式引入注册表，避免新模型依赖某个 router 的间接 import 才生效
    # （历史事故：新表要等某接口首次被调用才出现，重启验证误判"建表失败"）。
    from core.models import db_models  # noqa: F401

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # WAL 模式：允许读写并发，消除 database is locked
        from sqlalchemy import text
        try:
            await conn.execute(text("PRAGMA journal_mode=WAL"))
            await conn.execute(text("PRAGMA busy_timeout=5000"))
        except Exception:
            pass
        # Auto-migration: 给已有表添加新字段（SQLite不支持IF NOT EXISTS for columns）
        await _migrate_add_columns(conn)


async def _migrate_add_columns(conn):
    """自动添加缺失的数据库列"""
    from sqlalchemy import text, inspect
    try:
        inspector = await conn.run_sync(lambda sync_conn: inspect(sync_conn))

        # CompanionPair.device_id / module
        cols = [c["name"] for c in await conn.run_sync(lambda sync_conn: inspector.get_columns("companion_pairs"))]
        if "device_id" not in cols:
            await conn.execute(text("ALTER TABLE companion_pairs ADD COLUMN device_id VARCHAR(100)"))
        if "module" not in cols:
            await conn.execute(text("ALTER TABLE companion_pairs ADD COLUMN module VARCHAR(50) DEFAULT 'memoir' NOT NULL"))

        # messages.audio_data / audio_format
        msg_cols = [c["name"] for c in await conn.run_sync(lambda sync_conn: inspector.get_columns("messages"))]
        if "audio_data" not in msg_cols:
            await conn.execute(text("ALTER TABLE messages ADD COLUMN audio_data BLOB"))
        if "audio_format" not in msg_cols:
            await conn.execute(text("ALTER TABLE messages ADD COLUMN audio_format VARCHAR(20)"))

        # memories.embedding
        mem_cols = [c["name"] for c in await conn.run_sync(lambda sync_conn: inspector.get_columns("memories"))]
        if "embedding" not in mem_cols:
            await conn.execute(text("ALTER TABLE memories ADD COLUMN embedding BLOB"))

        # 2026-11-27 方案 B/C：四列一次加齐（均可空），只重启一次。
        # 🔴 create_all 不会给已存在的表加列，必须显式 ALTER。
        ev_cols = [c["name"] for c in await conn.run_sync(lambda sync_conn: inspector.get_columns("memoir_events"))]
        for col, typ in (
            ("time_raw", "VARCHAR(100)"),
            ("time_source", "VARCHAR(20)"),
            ("time_confidence", "VARCHAR(10)"),
            ("kind", "VARCHAR(16)"),
        ):
            if col not in ev_cols:
                await conn.execute(text(f"ALTER TABLE memoir_events ADD COLUMN {col} {typ}"))

        # 方案 D：快照算法版本
        snap_cols = [c["name"] for c in await conn.run_sync(
            lambda sync_conn: inspector.get_columns("memoir_graph_snapshots"))]
        if "builder_version" not in snap_cols:
            await conn.execute(text(
                "ALTER TABLE memoir_graph_snapshots ADD COLUMN builder_version VARCHAR(20)"))

        # 方案 C 补充：地点别名（"子弟小学" / "电厂子弟小学" 归并）
        place_cols = [c["name"] for c in await conn.run_sync(
            lambda sync_conn: inspector.get_columns("memoir_places"))]
        if "aliases" not in place_cols:
            await conn.execute(text("ALTER TABLE memoir_places ADD COLUMN aliases JSON"))

        # 2026-11-28 token 留痕：成文后要展示"这次用了多少 token"。
        # OpenAI 兼容接口的 usage 已抓到 LLMService，这里补落库列。
        llm_cols = [c["name"] for c in await conn.run_sync(
            lambda sync_conn: inspector.get_columns("memoir_llm_calls"))]
        for col in ("prompt_tokens", "completion_tokens", "total_tokens"):
            if col not in llm_cols:
                await conn.execute(text(f"ALTER TABLE memoir_llm_calls ADD COLUMN {col} INTEGER DEFAULT 0"))
        if "prompt_sha1" not in llm_cols:
            await conn.execute(text(
                "ALTER TABLE memoir_llm_calls ADD COLUMN prompt_sha1 VARCHAR(40)"))

    except Exception as e:
        print(f"[Migration] Warning: {e}")

async def close_db():
    """关闭数据库连接"""
    await engine.dispose()

async def get_session() -> AsyncSession:
    """获取数据库会话（依赖注入）"""
    async with AsyncSessionLocal() as session:
        try:
            yield session
        finally:
            await session.close()
