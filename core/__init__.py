"""通用智能体底座 —— 核心基础层。

模块职责：
    config   配置与路径（.env / 领域包 / 数据库）
    clock    业务时钟（全系统唯一时间源）
    logging  结构化日志
    storage  SQLite：审计 / 快照 / 幂等 / 路由决策
    llm      模型目录与用途槽位
"""

__version__ = "0.1.0"
