"""记忆：四个命名空间 + 一条铁律。

铁律（先于一切）
----------------
> **记忆只存「意图、偏好、决策、指针」，绝不存「数值结果」。**

验收会「更新数据源后再次提问」。任何把数字写进记忆的做法，
都会让系统答出过期数字——这是本题最致命、也最容易犯的错。

四个命名空间
------------
    thread:{id}        会话、待确认草稿        系统写，会话 + 30 天
    user:{id}          偏好、别名              用户显式确认后写
    file:/memories/AGENTS.md   经验             Agent 只写草稿区，人工采纳
    fact.*（SQLite）   快照、审计、幂等键        系统写，只追加

**口径不在这里**，口径在语义层 YAML。运行时的新口径走「口径变更提案」。
"""

from memory.policy import MemoryPolicy
from memory.proposal import MetricChangeProposal, ProposalQueue
from memory.store import MemoryEntry, MemoryStore, Namespace

__all__ = [
    "MemoryStore",
    "MemoryEntry",
    "Namespace",
    "MemoryPolicy",
    "MetricChangeProposal",
    "ProposalQueue",
]