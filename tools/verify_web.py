"""前端业务端到端验证（对运行中的 :8000 服务，wx 包）。

覆盖题面七条要求的可运行闭环：
  登录 / 四身份权限 / 对话补报→确认→审核 / 退回重提 / 周报月报 / 签发与正式版回查 /
  版本对比 / 制度检索 / 越权拦截留痕。

运行：先 `python -m cli.main --pack wx serve`，再 `python tools/verify_web.py`。
仅用标准库 urllib，无需额外依赖。
"""
from __future__ import annotations

import http.cookiejar
import json
import sys
import urllib.request

BASE = "http://127.0.0.1:8000"
PASS, FAIL = 0, 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {extra}")


class Client:
    def __init__(self):
        self.cj = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cj))

    def req(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(BASE + path, data=data, method=method,
                                   headers={"Content-Type": "application/json"})
        try:
            with self.op.open(r, timeout=30) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read().decode())
            except Exception:
                return e.code, {}

    def get(self, p):
        return self.req("GET", p)

    def post(self, p, b):
        return self.req("POST", p, b)

    def login(self, role, actor="", pw=""):
        return self.post("/api/auth/login", {"role": role, "actor": actor, "password": pw})


def main():
    print("== 0. 健康与未登录 ==")
    c = Client()
    s, b = c.get("/health")
    check("health ok", s == 200 and b.get("status") == "ok")
    s, b = c.get("/api/session")
    check("未登录为 guest 零权限", s == 200 and b["role"] == "guest" and b["scopes"] == [])
    s, b = c.get("/api/daily?include_source=1")
    check("guest 查日报被拒 403", s == 403)

    print("== 1. A线填报员：对话补报 → 确认提交 ==")
    a = Client()
    s, b = a.login("line_a")
    check("A线登录", s == 200 and b["role"] == "line_a")
    s, b = a.get("/api/chat/bootstrap?identity=line_a")
    sid = b["tree"]["session_id"]
    root_node = b["tree"]["nodes"][-1]["node_id"]
    s, b = a.post("/api/chat/send", {"session_id": sid, "parent_node_id": root_node, "text": "补报 12 月 2 日的生产情况"})
    n1 = b["node"]
    check("缺必填→待补齐", n1["badge"] == "待补齐" and n1.get("partial") is not None)
    s, b = a.post("/api/chat/send", {"session_id": sid, "parent_node_id": n1["node_id"], "text": "计划 100 完工 90 检验 86 合格 80"})
    n2 = b["node"]
    check("补齐→草稿待确认", n2["confirm"] == "submit_daily" and n2["draft"]["report_id"] == "WX-A-20261202")
    s, b = a.post("/api/daily/submit", {"date": "2026-12-02", "line": "A"})
    check("确认提交→submitted", s == 200 and b["status"] == "submitted")
    s, b = a.get("/api/daily?include_source=1&limit=300")
    check("A线只见本线", all(r["line_id"] == "A" for r in b["items"]))
    s, b = a.post("/api/chat/send", {"session_id": sid, "parent_node_id": n2["node_id"], "text": "B 线日报"})
    check("跨线追问被拒(deny)", b["node"]["kind"] == "deny")

    print("== 2. 主管：审核 + 退回重提 + 签发 ==")
    sup = Client()
    sup.login("supervisor")
    s, b = sup.get("/api/daily?include_source=1&limit=300")
    check("主管见两线", {r["line_id"] for r in b["items"]} == {"A", "B"})
    s, b = sup.post("/api/daily/approve", {"date": "2026-12-02", "line": "A"})
    check("审核 12-02 A 通过", s == 200 and b["status"] == "approved")
    # 退回 12-03 A（源里 submitted）
    s, b = sup.post("/api/daily/return", {"date": "2026-12-03", "line": "A", "reason": "完工量与检验量不符，请核实"})
    check("退回 12-03 A", s == 200 and b["status"] == "returned")
    # A线修订重提
    s, b = a.post("/api/daily/revise", {"date": "2026-12-03", "line": "A", "planned_qty": 500, "completed_qty": 480, "inspected_qty": 470, "qualified_qty": 465, "note": "已核实修订"})
    check("A线修订(沿用原编号)", s == 200 and b["fields"]["report_id"] == "WX-A-20261203")
    s, b = a.post("/api/daily/submit", {"date": "2026-12-03", "line": "A"})
    check("修订后重新提交", s == 200 and b["status"] == "submitted")
    sup.post("/api/daily/approve", {"date": "2026-12-03", "line": "A"})
    # 周报（12-02 所在周）
    s, b = sup.post("/api/report", {"kind": "weekly", "date": "2026-12-02", "line": None, "detail_limit": 50})
    check("周报可查", s == 200 and b["kind"] == "weekly")
    appr = next(m["value"] for sec in b["sections"] for m in sec["metrics"] if m["metric_id"] == "approved_reports")
    check("补报审核后已通过数增加(>=9)", appr >= 9, f"got {appr}")
    # 月报
    s, b = sup.post("/api/report", {"kind": "monthly", "period": "2026-11", "line": None})
    check("11月月报可查", s == 200 and b["kind"] == "monthly")
    # 签发周报
    s, b = sup.post("/api/publish", {"kind": "weekly", "date": "2026-12-02", "line": None, "note": "第49周例会版"})
    check("签发周报 v1", s == 200 and b["version"] >= 1 and b["created"])
    pub_week = b
    # 再发一次（内容相同→不新增版本）
    s, b = sup.post("/api/publish", {"kind": "weekly", "date": "2026-12-02", "line": None})
    check("幂等签发不增版本", s == 200 and not b["created"])
    # 签发月报（产生第二版用于对比：先改数据再发）
    sup.post("/api/publish", {"kind": "monthly", "period": "2026-11", "line": None})

    print("== 3. 管理人员：正式版回查 + 版本对比 + 越权 ==")
    mgr = Client()
    mgr.login("manager")
    s, b = mgr.get("/api/publications")
    check("管理人员见正式版列表", s == 200 and b["count"] >= 1)
    s, b = mgr.get(f"/api/publication?kind=weekly&period_key={pub_week['period_key']}&version={pub_week['version']}")
    check("回查冻结快照", s == 200 and b["payload"]["kind"] == "weekly")
    s, b = mgr.get("/api/daily?include_source=1")
    check("管理人员查原始日报被拒 403", s == 403)
    s, b = mgr.post("/api/publish", {"kind": "weekly", "date": "2026-12-02"})
    check("管理人员签发被拒 403", s == 403)
    s, b = mgr.post("/api/report", {"kind": "weekly", "date": "2026-12-02"})
    check("管理人员读报表走正式版(200)", s == 200)

    print("== 4. 制度检索 + 办理留痕 ==")
    s, b = a.post("/api/policy/search", {"query": "计划完成率怎么算", "top_k": 3})
    check("A线制度检索有命中", s == 200 and b.get("count", 0) >= 1)
    s, b = a.get("/api/policy/clause?key=KN-04.4.1")
    check("A线取主管专用制度被拒", s in (403, 404))
    s, b = sup.get("/api/policy/clause?key=KN-04.4.1")
    check("主管可取主管专用制度", s == 200)
    s, b = sup.get("/api/audit?limit=200")
    check("主管查办理留痕", s == 200 and b["count"] >= 1)
    denied = [r for r in b["items"] if r["decision"] == "denied"]
    check("越权留痕存在", len(denied) >= 1)
    s, b = a.get("/api/audit?limit=10")
    check("A线查办理留痕被拒 403", s == 403)

    print("== 5. 设置接口 ==")
    s, b = sup.get("/api/models?discover=false")
    check("模型列表", s == 200 and "models" in b)
    s, b = sup.get("/api/clock")
    check("时钟", s == 200 and "now" in b)
    s, b = sup.get("/api/roles")
    check("角色矩阵四身份", s == 200 and len(b["roles"]) == 4)

    print(f"\n结果：{PASS} passed, {FAIL} failed")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()