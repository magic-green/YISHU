from sqlalchemy import Column, Integer, String, Text, DateTime, ForeignKey, JSON, Float, Date, LargeBinary, UniqueConstraint, Index
from sqlalchemy.orm import relationship
from datetime import datetime, timezone
from core.database import Base


class CompanionPair(Base):
    """陪伴关系 - 核心隔离单元

    每段陪伴关系 = 一个 AI + 一个人类用户，按 (user_name, module) 隔离。
    AI 可以同时服务多个人，但每段关系的数据完全隔离。
    """
    __tablename__ = "companion_pairs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_name = Column(String(100), nullable=False, comment="用户姓名")
    user_nickname = Column(String(100), nullable=True, comment="昵称")
    module = Column(String(50), nullable=False, default="memoir", comment="模块标识")
    device_id = Column(String(100), nullable=True, comment="设备标识(MAC或UUID)")
    ai_name = Column(String(100), default="助手", comment="AI名称")
    ai_persona = Column(Text, nullable=True, comment="AI人设（用户自定义，覆盖模块默认）")
    ai_relationship = Column(String(100), nullable=True, comment="AI与用户的关系定位")
    is_active = Column(Integer, default=1, comment="是否活跃")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint('user_name', 'module', name='uq_pair_user_module'),
    )

    # 关系
    conversations = relationship("Conversation", back_populates="pair", cascade="all, delete-orphan")
    memories = relationship("Memory", back_populates="pair", cascade="all, delete-orphan")
    diaries = relationship("Diary", back_populates="pair", cascade="all, delete-orphan")
    shared_knowledge = relationship("SharedKnowledge", back_populates="pair", cascade="all, delete-orphan")
    user_profile = relationship("UserProfile", back_populates="pair", uselist=False, cascade="all, delete-orphan")
    aliases = relationship("UserAlias", back_populates="pair", cascade="all, delete-orphan")


class UserAlias(Base):
    """用户别名 — 多个名字指向同一个 pair_id

    比如同一人的本名、昵称、英文名都指向同一个 pair_id。
    """
    __tablename__ = "user_aliases"

    id = Column(Integer, primary_key=True, autoincrement=True)
    pair_id = Column(Integer, ForeignKey("companion_pairs.id"), nullable=False, comment="关联的用户配对ID")
    alias = Column(String(100), nullable=False, unique=True, comment="别名（不区分大小写）")
    created_at = Column(DateTime, default=datetime.utcnow)

    pair = relationship("CompanionPair", back_populates="aliases")


class Conversation(Base):
    """对话会话"""
    __tablename__ = "conversations"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    pair_id = Column(Integer, ForeignKey("companion_pairs.id"), nullable=True)
    title = Column(String(200), nullable=True)
    source = Column(String(50), default="web", comment="来源: web/esp32/api")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    pair = relationship("CompanionPair", back_populates="conversations")
    messages = relationship("Message", back_populates="conversation", cascade="all, delete-orphan")


class Message(Base):
    """对话消息"""
    __tablename__ = "messages"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    conversation_id = Column(Integer, ForeignKey("conversations.id"), nullable=False)
    role = Column(String(20), nullable=False, comment="user/assistant/system")
    content = Column(Text, nullable=False)
    audio_data = Column(LargeBinary, nullable=True, comment="用户录音数据")
    audio_format = Column(String(20), nullable=True, comment="录音格式: wav/mp3/webm")
    created_at = Column(DateTime, default=datetime.utcnow)
    
    conversation = relationship("Conversation", back_populates="messages")


class Memory(Base):
    """AI记忆"""
    __tablename__ = "memories"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    pair_id = Column(Integer, ForeignKey("companion_pairs.id"), nullable=True)
    category = Column(String(50), nullable=False, comment="preference/fact/event/goal/relationship/emotion/rule/habit/judgment/method/self_view")
    content = Column(Text, nullable=False)
    source = Column(String(50), default="chat", comment="chat/diary/manual/smart_extract")
    importance = Column(Float, default=3.0)
    module = Column(String(50), nullable=True, comment="模块标识")
    is_active = Column(Integer, default=1)
    is_expired = Column(Integer, default=0, comment="0=有效, 1=已过期(被修正)")
    embedding = Column(LargeBinary, nullable=True, comment="BGE embedding vector (float32 numpy bytes)")
    last_accessed = Column(DateTime, nullable=True, comment="上次被检索/引用的时间")
    meta_json = Column("metadata", JSON, nullable=True, comment="扩展元数据(field/value等)")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    pair = relationship("CompanionPair", back_populates="memories")


class Diary(Base):
    """日记"""
    __tablename__ = "diaries"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    pair_id = Column(Integer, ForeignKey("companion_pairs.id"), nullable=True)
    title = Column(String(200), nullable=True)
    content = Column(Text, nullable=False)
    mood = Column(String(50), nullable=True, comment="happy/sad/neutral/angry/anxious/excited")
    tags = Column(JSON, default=list)
    date = Column(Date, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    pair = relationship("CompanionPair", back_populates="diaries")


class UserProfile(Base):
    """用户档案 - 完整的个人画像
    
    每个陪伴关系对应一份用户档案，包含性格、偏好、关系定义等
    """
    __tablename__ = "user_profiles"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    pair_id = Column(Integer, ForeignKey("companion_pairs.id"), unique=True, nullable=False)
    
    # 基本信息
    real_name = Column(String(100), nullable=True, comment="真实姓名")
    age = Column(Integer, nullable=True, comment="年龄")
    birthday = Column(String(20), nullable=True, comment="生日(MM-DD格式)")
    gender = Column(String(20), nullable=True, comment="性别")
    
    # 性格画像
    personality = Column(Text, nullable=True, comment="性格描述")
    communication_style = Column(Text, nullable=True, comment="沟通风格偏好")
    
    # 关系定义
    relationship_with_ai = Column(Text, nullable=True, comment="与AI的关系定义")
    important_context = Column(Text, nullable=True, comment="重要背景信息")
    
    # 偏好汇总（由AI从对话中提炼）
    likes = Column(JSON, default=list, comment="喜欢的事物")
    dislikes = Column(JSON, default=list, comment="不喜欢的事物")
    boundaries = Column(JSON, default=list, comment="底线/原则")
    goals = Column(JSON, default=list, comment="目标/期望")
    
    # 元信息
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # 关联
    pair = relationship("CompanionPair", back_populates="user_profile")


class SharedKnowledge(Base):
    """共享知识追踪 - AI告诉过对方什么
    
    防止AI重复说同一件事
    """
    __tablename__ = "shared_knowledge"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    pair_id = Column(Integer, ForeignKey("companion_pairs.id"), nullable=False)
    
    content = Column(Text, nullable=False, comment="AI分享的知识/信息")
    knowledge_type = Column(String(50), default="general", comment="general/advice/story/fact")
    shared_at = Column(DateTime, default=datetime.utcnow, comment="分享时间")
    mention_count = Column(Integer, default=1, comment="提到次数")
    
    # 关联
    pair = relationship("CompanionPair", back_populates="shared_knowledge")


class UserPreference(Base):
    """用户偏好设置（全局，不属于某个pair）"""
    __tablename__ = "user_preferences"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    key = Column(String(100), unique=True, nullable=False, comment="偏好键")
    value = Column(Text, nullable=True, comment="偏好值")
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class AdminUser(Base):
    """后台管理员用户"""
    __tablename__ = "admin_users"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(100), unique=True, nullable=False, comment="管理员用户名")
    password_hash = Column(String(255), nullable=False, comment="密码哈希")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class LearningProgress(Base):
    """学习进度追踪 - 通用学科教学记录
    
    记录AI教过学生的每个知识点/句型/练习，实现渐进式教学。
    适用于德语、数学、物理等任何学科模块。
    """
    __tablename__ = "learning_progress"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    pair_id = Column(Integer, ForeignKey("companion_pairs.id"), nullable=False)
    module = Column(String(50), nullable=False, comment="模块标识")
    subject = Column(String(50), nullable=False, comment="学科: Deutsch/Mathematik/Physik")
    
    # 知识点定义
    category = Column(String(50), nullable=False, comment="类别: grammar/vocabulary/pattern/exercise/concept/formula/theorem/method")
    topic = Column(String(200), nullable=False, comment="主题: 形容词词尾变化/Wechselpräpositionen/二次方程")
    sub_topic = Column(String(200), nullable=True, comment="子主题: 第一格/第二格/因式分解")
    level = Column(String(20), nullable=True, comment="难度级别: A1/A2/B1/B2/C1 或 grade1-12")
    
    # 掌握情况
    mastery = Column(Float, default=2.0, comment="掌握程度 1.0(初见)-5.0(精通)")
    session_count = Column(Integer, default=1, comment="练习轮次")
    practice_count = Column(Integer, default=1, comment="实际练习次数")
    mistakes = Column(Integer, default=0, comment="错误次数")
    last_practiced = Column(DateTime, default=datetime.utcnow, comment="最后练习时间")
    first_taught = Column(DateTime, default=datetime.utcnow, comment="首次教授时间")
    
    # 补充信息
    notes = Column(Text, nullable=True, comment="AI教学备注: 学生在此处容易混淆...")
    status = Column(String(20), default="active", comment="active/reviewed/mastered/archived")
    
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# =============================================================================
# 回忆录 · 个人历史数据库（memoir_*）
# 方案见 specs/memoir-database.md
#
# 三条硬约定（改表前先读）：
#   1. 隔离单元 = pair_id，与 memories/diaries 一致；任何查询必须带 pair_id。
#   2. 不依赖 DB 级 ON DELETE CASCADE —— SQLite 默认 foreign_keys=OFF，
#      删除一律 status='archived' 软删，物理删除由应用层显式处理子表。
#   3. 时间只存 year_start/year_end/month_start + time_precision；
#      记不清就留 NULL，禁止猜年份（排序时 NULL 统一沉到末尾）。
# =============================================================================


class MemoirRecording(Base):
    """回忆录·录音原始记录（所有下游内容的回溯源头）"""
    __tablename__ = "memoir_recordings"

    id = Column(String(32), primary_key=True, comment="uuid4 hex")
    pair_id = Column(Integer, ForeignKey("companion_pairs.id"), nullable=False)
    audio_path = Column(String(500), nullable=True, comment="相对项目根的音频路径")
    transcript_path = Column(String(500), nullable=True, comment="转写稿路径（md/txt）")
    transcript_chars = Column(Integer, default=0, comment="转写字数，列表页免读文件")
    duration = Column(Integer, default=0, comment="时长（秒）")
    recorded_at = Column(DateTime, nullable=True, comment="录音时间")
    source_type = Column(String(20), default="manual", comment="manual/interview/watch")
    status = Column(String(20), default="transcribed", comment="transcribed/extracted/reviewed/failed")
    note = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        Index("ix_mr_pair_status", "pair_id", "status"),
        Index("ix_mr_pair_time", "pair_id", "recorded_at"),
    )


class MemoirPlace(Base):
    """回忆录·地点"""
    __tablename__ = "memoir_places"

    id = Column(String(32), primary_key=True)
    pair_id = Column(Integer, ForeignKey("companion_pairs.id"), nullable=False)
    name = Column(String(200), nullable=False)
    aliases = Column(JSON, default=list, comment='别名数组（方案 C 补充："子弟小学"/"电厂子弟小学"）')
    type = Column(String(50), nullable=True, comment="老家/单位/迁居地/出生地")
    note = Column(Text, nullable=True)

    __table_args__ = (
        Index("ix_mp_pair_name", "pair_id", "name"),
    )


class MemoirPerson(Base):
    """回忆录·人物档案"""
    __tablename__ = "memoir_people"

    id = Column(String(32), primary_key=True)
    pair_id = Column(Integer, ForeignKey("companion_pairs.id"), nullable=False)
    name = Column(String(100), nullable=False, comment="姓名或称呼")
    aliases = Column(JSON, default=list, comment='别名数组 ["老王","王老师"]')
    relation = Column(String(100), nullable=True)
    background = Column(Text, nullable=True)
    first_seen_year = Column(Integer, nullable=True)
    status = Column(String(20), default="pending", comment="pending/confirmed/merged")
    note = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        Index("ix_mpeople_pair_name", "pair_id", "name"),
        Index("ix_mpeople_pair_status", "pair_id", "status"),
    )


class MemoirEvent(Base):
    """回忆录·历史事件（时间线主干）

    year_start 为 NULL 表示"记不清具体年份"，是合法状态，不是缺数据。
    """
    __tablename__ = "memoir_events"

    id = Column(String(32), primary_key=True)
    pair_id = Column(Integer, ForeignKey("companion_pairs.id"), nullable=False)
    time_label = Column(String(100), nullable=True, comment="原文时间表述：1985年冬/二十岁左右")
    year_start = Column(Integer, nullable=True)
    year_end = Column(Integer, nullable=True)
    month_start = Column(Integer, nullable=True, comment="1-12，未知为 NULL")
    time_precision = Column(String(10), default="year", comment="day/month/season/year/decade/fuzzy")
    # 2026-11-27 方案 B/C：时间来源拆开 + 事件类型（一次迁移加齐，均可空）
    # time_label 仍保留后缀以兼容旧读取方；time_raw 只存原话，新读取方切 time_display。
    time_raw = Column(String(100), nullable=True, comment="原话时间表述（不含推断后缀）")
    time_source = Column(String(20), nullable=True,
                         comment="stated/inferred/none；细分 from_age/from_grade/from_period")
    time_confidence = Column(String(10), nullable=True, comment="high/medium/low（枚举，非浮点）")
    kind = Column(String(16), nullable=True,
                  comment="episode/habit/setting；NULL=未标注读取方当 episode")
    place_id = Column(String(32), nullable=True)
    summary = Column(String(300), nullable=False, comment="一句话概括")
    content = Column(Text, nullable=True, comment="详细经过，保留口述细节")
    original_quote = Column(Text, nullable=True, comment="老人原话，逐字")
    quote_offset = Column(Integer, nullable=True, comment="原话在转写稿中的字符偏移，供回跳核对")
    emotion = Column(Text, nullable=True)
    chapter = Column(String(50), nullable=True, comment="童年/求学/工作/成家/晚年")
    # 2026-11-26（用户要求）：光有「人生阶段」太粗，讲着讲着事件就串成一团。
    # topic   = 主题，闭集（见 modules/ai/memoir/topics.py），老人看得懂的 8 类
    # story_* = 故事线：同一条口述里的同一段往事，几条事件共享一个 story_id，点开能顺着看
    topic = Column(String(24), nullable=True, comment="主题（闭集）")
    story_id = Column(String(32), nullable=True, comment="故事线 id")
    story_title = Column(String(60), nullable=True, comment="故事线名字")
    # 2026-12-02（owner 定的口径）：归属。簇讲的是一个故事，但书只在一个节里讲它，
    # 别处出现只能是回指一句。机器按录音坐标算候选，人拍板后写进来。
    #   primary_section = 主叙事节标题（book.json 里的节名）
    #   echo            = 回指说明；空 = 别处不提
    primary_section = Column(String(100), nullable=True,
                             comment="主叙事节（book.json 节名），人确认后写")
    echo = Column(String(200), nullable=True,
                  comment="别处怎么提一句；空表示不回指")
    status = Column(String(20), default="pending", comment="pending/confirmed/conflict/archived")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        Index("ix_me_pair_status", "pair_id", "status"),
        Index("ix_me_pair_year", "pair_id", "year_start", "year_end"),
        Index("ix_me_pair_chapter", "pair_id", "chapter"),
        Index("ix_me_pair_topic", "pair_id", "topic"),
        Index("ix_me_pair_story", "pair_id", "story_id"),
    )


class MemoirEventRecording(Base):
    """回忆录·事件-录音关联（替代 source_recording_ids JSON 数组，可反查）"""
    __tablename__ = "memoir_event_recordings"

    event_id = Column(String(32), primary_key=True)
    recording_id = Column(String(32), primary_key=True)

    __table_args__ = (
        Index("ix_mer_recording", "recording_id"),
    )


class MemoirEventPerson(Base):
    """回忆录·事件-人物关联（多对多）"""
    __tablename__ = "memoir_event_people"

    event_id = Column(String(32), primary_key=True)
    person_id = Column(String(32), primary_key=True)
    role = Column(String(50), nullable=True, comment="当事人/见证人/对手方")
    is_primary = Column(Integer, default=0, comment="是否事件核心人物 1/0")

    __table_args__ = (
        Index("ix_mep_person", "person_id"),
    )


class MemoirPerspective(Base):
    """回忆录·多视角补充（同一事件的不同说法，不覆盖主记录）"""
    __tablename__ = "memoir_perspectives"

    id = Column(String(32), primary_key=True)
    pair_id = Column(Integer, ForeignKey("companion_pairs.id"), nullable=False)
    event_id = Column(String(32), nullable=False)
    contributor = Column(String(100), nullable=True)
    content = Column(Text, nullable=False)
    conflict_with_event = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        Index("ix_mpersp_event", "event_id"),
    )


class MemoirDoc(Base):
    """回忆录·生成文档（章节/全本，带版本与溯源）"""
    __tablename__ = "memoir_docs"

    id = Column(String(32), primary_key=True)
    pair_id = Column(Integer, ForeignKey("companion_pairs.id"), nullable=False)
    doc_type = Column(String(30), nullable=False, comment="chapter/full_autobiography")
    title = Column(String(200), nullable=True)
    content = Column(Text, nullable=True, comment="正文入库，便于版本比对与检索")
    content_path = Column(String(500), nullable=True, comment="导出文件路径")
    word_count = Column(Integer, default=0)
    source_event_ids = Column(JSON, default=list, comment="取材事件ID，必填，用于溯源")
    version = Column(Integer, default=1)
    reviewed = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("pair_id", "doc_type", "title", "version", name="ux_mdoc_ver"),
    )


class MemoirGraphSnapshot(Base):
    """回忆录·关系图谱快照（每版定格，旧版不删）

    图谱本身是 build_graph 从事件实时算出来的：事件一改，图就变了。
    但回忆录要能回看「写第 3 版的时候圈子长什么样」，所以每次成文时
    把当时完整图谱原样存成一份 JSON 文本。纯文本，占用极小。
    """
    __tablename__ = "memoir_graph_snapshots"

    id = Column(String(32), primary_key=True)
    pair_id = Column(Integer, ForeignKey("companion_pairs.id"), nullable=False)
    doc_id = Column(String(32), nullable=True, comment="同期生成的回忆录文档ID")
    version = Column(Integer, default=1, comment="同一 pair 内的快照序号")
    builder_version = Column(String(20), nullable=True,
                             comment="图谱算法版本（方案 D）：改算法时能知道快照是哪版算的")
    graph_json = Column(Text, nullable=False, comment="build_graph 返回的完整 JSON")
    node_count = Column(Integer, default=0)
    edge_count = Column(Integer, default=0)
    event_count = Column(Integer, default=0)
    note = Column(String(200), nullable=True, comment="触发原因：成文自动 / 手动留存")
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("pair_id", "version", name="ux_gsnap_ver"),
    )


class MemoirOutline(Base):
    """回忆录·自传结构定义（可编辑大纲）

    自传不是单篇文章，而是「分几章、每章几篇、每篇收录哪些事件」。
    这个结构是一个独立环节：先由系统按事件生成建议稿，用户可在 APP 上增删改，
    确认后按结构逐篇成文。每版结构独立保存（version+1），旧版不删，可回看。
    """
    __tablename__ = "memoir_outlines"

    id = Column(String(32), primary_key=True)
    pair_id = Column(Integer, ForeignKey("companion_pairs.id"), nullable=False)
    version = Column(Integer, default=1, comment="同一 pair 内结构版号")
    title = Column(String(200), default="我的回忆录")
    outline_json = Column(Text, nullable=False, comment="完整大纲 JSON：chapters[]→pieces[]→event_ids")
    status = Column(String(20), default="draft", comment="draft=草稿 / confirmed=已确认可生成")
    note = Column(String(200), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("pair_id", "version", name="ux_outline_ver"),
    )


class MemoirStyleSample(Base):
    """回忆录·文笔训练样本（用户自己写的日记/文章/信件/旧稿）

    为什么单独一张表而不是塞 memoir_docs：
        docs 是**系统产出的成品**（章节/全本），samples 是**用户输入的素材**。
        混在一起后「列我的回忆录」会把日记样本也列出来，语义就脏了。
        而且样本要能单独删、单独算字数、单独算去重——生命周期完全不同。

    默认训练源是录音（memoir_events.original_quote 的口语原话），
    本表是**补充**：用户主动上传的书面文字，用来校准书面语风格。
    """
    __tablename__ = "memoir_style_samples"

    id = Column(String(32), primary_key=True, comment="uuid4 hex")
    pair_id = Column(Integer, ForeignKey("companion_pairs.id"), nullable=False)
    kind = Column(String(20), default="diary", comment="diary日记/article文章/letter书信/other其他")
    title = Column(String(200), nullable=True)
    content = Column(Text, nullable=False, comment="正文原文，不改写")
    chars = Column(Integer, default=0)
    written_at = Column(DateTime, nullable=True, comment="原文写作时间（可选）")
    source = Column(String(30), default="upload", comment="upload粘贴/photoOCR/file文件")
    content_sha = Column(String(64), nullable=True, comment="正文 sha256，防重复导入")
    used_in_version = Column(Integer, nullable=True, comment="参与过哪一版画像蒸馏")
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        Index("ix_mss_pair_kind", "pair_id", "kind"),
        Index("ix_mss_sha", "pair_id", "content_sha"),
    )


class MemoirStyleProfile(Base):
    """回忆录·文笔风格画像（蒸馏结果，带版本，可回溯）

    为什么画像要落库而不是每次现算：
        1. 成文时不能等一轮 LLM 分析（要秒开）；
        2. 换一版画像后要能对比「上一版写出来是什么样」；
        3. 画像本身是**可审核的产物**——用户可以看、可以改、可以否掉。

    profile 里的字段全部来自样本归纳，禁止填「你很文艺」这类空话：
    要给 compose 的是可执行指令（句长区间、人称、口头语清单、比喻密度、禁用词）。
    """
    __tablename__ = "memoir_style_profiles"

    id = Column(String(32), primary_key=True)
    pair_id = Column(Integer, ForeignKey("companion_pairs.id"), nullable=False)
    version = Column(Integer, default=1)
    profile = Column(JSON, default=dict, comment="结构化画像，见 style.PROFILE_KEYS")
    summary = Column(Text, nullable=True, comment="给用户看的自然语言摘要")
    prompt_block = Column(Text, nullable=True, comment="直接拼进成文提示词的片段（缓存，避免每次重拼）")
    sample_count = Column(Integer, default=0, comment="参与蒸馏的样本数")
    sample_chars = Column(Integer, default=0)
    voice_quote_count = Column(Integer, default=0, comment="参与蒸馏的口语原话条数")
    source_mix = Column(JSON, default=dict, comment='{"text":3,"voice":42} 训练来源配比')
    lane = Column(String(10), nullable=True, comment="蒸馏走的通道 local/cloud")
    model = Column(String(100), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("pair_id", "version", name="ux_msp_ver"),
    )


class MemoirAccount(Base):
    """回忆录·登录账号（用户名+密码）

    一人一账号，一账号绑定一个 pair_id 和一个上传凭证。
    这是「同一个 APP 多人用」的账号层：数据隔离仍靠 pair_id，
    账号只负责「你是谁」和「你能拿哪个 pair 的凭证」。
    密码只存 salt + PBKDF2 哈希，明文不落库。
    """
    __tablename__ = "memoir_accounts"

    id = Column(String(32), primary_key=True, comment="uuid4 hex")
    username = Column(String(64), unique=True, nullable=False, index=True)
    display_name = Column(String(100), nullable=True)
    password_salt = Column(String(64), nullable=False)
    password_hash = Column(String(128), nullable=False)
    pair_id = Column(Integer, ForeignKey("companion_pairs.id"), nullable=False,
                     comment="该账号专属的数据隔离单元")
    app_id = Column(String(32), ForeignKey("memoir_apps.id"), nullable=True,
                    comment="该账号持有的 APP 实例（凭证在 memoir_apps 里）")
    status = Column(String(20), default="active", comment="active/disabled")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class MemoirApp(Base):
    """回忆录·用户 APP 实例（一人一 APP 一专属端口）    为什么不用 pair 直接代表用户：
        同一个人在本项目里可能有多个 pair。
        APP 是**交付物**，pair 是**数据隔离单元**，两者分开，才能做到
        「换设备不换数据、换模块不换回忆录」。
    """
    __tablename__ = "memoir_apps"

    id = Column(String(32), primary_key=True, comment="uuid4 hex")
    app_name = Column(String(100), nullable=False, comment="显示名，如「爷爷的回忆录」")
    user_name = Column(String(100), nullable=False, comment="归属用户")
    pair_id = Column(Integer, ForeignKey("companion_pairs.id"), nullable=False,
                     comment="数据隔离单元（回忆录归属 pair）")
    upload_token = Column(String(64), unique=True, nullable=False, comment="上传凭证，客户端持有")
    port = Column(Integer, nullable=True, comment="专属端口（外部反代按端口路由）")
    device_id = Column(String(100), nullable=True)
    llm_lane = Column(String(20), default="auto", comment="auto/local/cloud，可按用户强制走某条通道")
    status = Column(String(20), default="active", comment="active/suspended/archived")
    app_version = Column(String(20), nullable=True)
    note = Column(Text, nullable=True)
    last_seen_at = Column(DateTime, nullable=True, comment="最后一次上传/拉配置时间")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        Index("ix_mapp_pair", "pair_id"),
        Index("ix_mapp_status", "status"),
    )


class MemoirJob(Base):
    """回忆录·后台任务队列（单 worker 串行跑，避免 6GB 显存被挤爆）

    为什么落库而不是内存队列：
        抽取一批转写稿要几分钟到几十分钟，服务重启不能丢任务；
        而且后台要能看到「谁的任务卡住了、失败原因是什么」。
    """
    __tablename__ = "memoir_jobs"

    id = Column(String(32), primary_key=True)
    pair_id = Column(Integer, nullable=False)
    app_id = Column(String(32), nullable=True)
    job_type = Column(String(30), nullable=False,
                      comment="register/extract/mirror/compose/full_assemble")
    payload = Column(JSON, default=dict)
    status = Column(String(20), default="queued", comment="queued/running/done/failed/canceled")
    priority = Column(Integer, default=5, comment="数字小优先")
    attempts = Column(Integer, default=0)
    max_attempts = Column(Integer, default=2)
    progress = Column(Integer, default=0)
    result = Column(JSON, nullable=True)
    error = Column(Text, nullable=True)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        Index("ix_mjob_status_pri", "status", "priority", "created_at"),
        Index("ix_mjob_pair", "pair_id"),
    )


class MemoirLlmCall(Base):
    """回忆录·LLM 调用留痕（本地 / 云端双通道审计）

    要看的三件事：走了哪条路、成没成、多慢。
    没有这张表，「两条路都要有」就只是一句口号——出问题无法归因。
    """
    __tablename__ = "memoir_llm_calls"

    id = Column(String(32), primary_key=True)
    pair_id = Column(Integer, nullable=True)
    job_id = Column(String(32), nullable=True)
    task = Column(String(30), nullable=True, comment="extract/compose/probe")
    lane = Column(String(10), nullable=True, comment="local/cloud")
    model = Column(String(100), nullable=True)
    ok = Column(Integer, default=1)
    latency_ms = Column(Integer, default=0)
    prompt_chars = Column(Integer, default=0)
    reply_chars = Column(Integer, default=0)
    # 2026-11-28：真实 token 用量（DeepSeek 余额充足，成文后要展示本次用了多少）
    prompt_tokens = Column(Integer, default=0)
    completion_tokens = Column(Integer, default=0)
    total_tokens = Column(Integer, default=0)
    fallback_from = Column(String(10), nullable=True, comment="从哪条道降级过来的")
    # 2026-12-14 B2：系统提示词 sha1，质量回归时能对上「哪版 prompt 跑出来的」
    prompt_sha1 = Column(String(40), nullable=True, comment="system prompt 文本 sha1")
    error = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        Index("ix_mllm_task_time", "task", "created_at"),
        Index("ix_mllm_lane", "lane"),
    )
