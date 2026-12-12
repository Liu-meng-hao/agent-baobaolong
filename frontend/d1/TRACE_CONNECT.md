# TRACE 接入契约(后端 → 前端 v2)

前端适配器位置:`d1_ui_mockup_v2.html` 顶部 `TRACE_API` 与 `loadTrace(node)`。
后端就绪后:`const TRACE_API='/api'`(或真实基址),其余零改动。

## GET /api/traces/{trace_id} → 200

```json
{
  "trace_id": "tr-xxxx",
  "total_ms": 343,
  "tools": ["permission.check", "get_inspection_detail"],
  "steps": [
    {"seq":1,"t":"理解问题","tool":null,"desc":"大白话一句","ms":12,
     "deny":false,"params":{},"result":{}},
    {"seq":2,"t":"权限检查","tool":"permission.check","desc":"…→ 拒绝,不调取数工具","ms":2,
     "deny":true,"params":{"role":"filler","line":"A","request":"B"},"result":{"allow":false}}
  ]
}
```

约定:
- `steps` 按执行序;`deny:true` 的步骤前端渲染红色;拒绝场景 trace 仍返回 200(对话内拒绝不是接口错误)
- `tools` = steps 中非 null tool 去重,前端用于回答下 chips 与抽屉汇总
- `desc` 面向管理者的大白话;`params/result` 进折叠"技术细节"
- 每个 chat 节点带 `trace_id`;树/分组/面包屑不依赖 trace

## 会话/消息接口(同批预留)

- GET /api/sessions?identity= → [{session_id,name,node_count}]
- GET /api/sessions/{id}/tree → {nodes:[{node_id,parent_id,kind,title,time,data_time,q,a_markdown,badge,refs,tools,trace_id}]}(**创建序返回;前端不重排**)
- POST /api/chat {session_id,parent_node_id,text} → {node,trace,data_time}
- kind ∈ fill|report|oa|kn|deny|sys(前端着色与分组依据)

## 铁律(前后端共同)

- 消息只追加、parent 不可变;过滤=变淡;分组=独立视图组内时间序
- 受限信息不得进入该身份模型上下文(后端在组 prompt 前过滤,前端不兜底)
- 发布快照定格;追问重读;拒绝留痕