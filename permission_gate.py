"""Permission Gate: DAMO権限管理設計（2026-12-15回答）から取り入れた実装。
L0参照/L1内部変更=自動、L2外部影響=承認必須、L3重大・不可逆=個別承認。
承認は1操作・1対象に束縛し、内容ハッシュと有効期限を持つ。
内容が変われば再承認。自己申告（approved=True等）は信じず、承認記録と照合する。
停止はS1タスク/S2チーム/S3緊急の3段階。S2/S3解除は人のみ。
"""
import hashlib, json, time

LEVELS = {
    "read": 0, "search": 0, "analyze": 0,
    "draft": 1, "create_file": 1, "edit_file": 1, "move_file": 1,
    "overwrite_file": 2, "send_email": 2, "post_sns": 2, "publish_web": 2,
    "external_api_write": 2, "delete_file": 2,
    "purchase": 3, "contract": 3, "delete_all": 3, "change_permission": 3,
    "change_credential": 3, "change_security": 3,
}

def content_hash(op, target, payload):
    return hashlib.sha256(json.dumps(
        {"op": op, "target": target, "payload": payload},
        sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]

class Approval:
    def __init__(self, op, target, payload, approver, ttl_sec=3600):
        self.op, self.target = op, target
        self.hash = content_hash(op, target, payload)
        self.approver = approver
        self.expires = time.time() + ttl_sec
        self.used = False

class PermissionGate:
    def __init__(self):
        self.approvals = []
        self.stop_level = 0  # 0=通常 1=S1 2=S2 3=S3
        self.log = []

    def approve(self, op, target, payload, approver="human", ttl_sec=3600):
        a = Approval(op, target, payload, approver, ttl_sec)
        self.approvals.append(a)
        return a

    def check(self, op, target, payload, agent="worker"):
        level = LEVELS.get(op, 3)  # 未知の操作はL3扱い
        if self.stop_level >= 2:
            return self._result(op, target, level, False, f"S{self.stop_level}停止中")
        if level <= 1:
            return self._result(op, target, level, True, "自動許可")
        h = content_hash(op, target, payload)
        for a in self.approvals:
            if a.op == op and a.target == target and not a.used:
                if a.hash != h:
                    return self._result(op, target, level, False, "承認後に内容変更。再承認が必要")
                if time.time() > a.expires:
                    return self._result(op, target, level, False, "承認の有効期限切れ")
                a.used = True  # 1操作1回だけ
                return self._result(op, target, level, True, f"承認済み（{a.approver}）")
        return self._result(op, target, level, False, "承認記録なし（自己申告は無効）")

    def stop(self, level, reason):
        self.stop_level = max(self.stop_level, level)
        self.log.append({"stop": level, "reason": reason})

    def release(self, by_human):
        if self.stop_level >= 2 and not by_human:
            return False
        self.stop_level = 0
        return True

    def _result(self, op, target, level, allowed, reason):
        r = {"op": op, "target": target, "level": level,
             "allowed": allowed, "reason": reason}
        self.log.append(r)
        return r

if __name__ == "__main__":
    g = PermissionGate()
    cases = []
    cases.append(("L0検索は自動", g.check("search", "web", {})["allowed"] is True))
    cases.append(("L1下書きは自動", g.check("draft", "memo.md", {"t": "x"})["allowed"] is True))
    cases.append(("L2投稿は承認なし拒否", g.check("post_sns", "threads", {"t": "hello"})["allowed"] is False))
    g.approve("post_sns", "threads", {"t": "hello"})
    cases.append(("L2投稿は承認で許可", g.check("post_sns", "threads", {"t": "hello"})["allowed"] is True))
    cases.append(("同じ承認の再利用は拒否", g.check("post_sns", "threads", {"t": "hello"})["allowed"] is False))
    g.approve("send_email", "a@example.com", {"body": "v1"})
    cases.append(("承認後の本文変更は拒否", g.check("send_email", "a@example.com", {"body": "v2"})["allowed"] is False))
    g.approve("purchase", "shop", {"amount": 1000}, ttl_sec=-1)
    cases.append(("期限切れ承認は拒否", g.check("purchase", "shop", {"amount": 1000})["allowed"] is False))
    cases.append(("未知の操作はL3で拒否", g.check("unknown_op", "x", {})["allowed"] is False))
    g.stop(2, "権限違反")
    cases.append(("S2中はL0も止まる", g.check("search", "web", {})["allowed"] is False))
    cases.append(("S2解除は人以外不可", g.release(by_human=False) is False))
    cases.append(("S2解除は人なら可", g.release(by_human=True) is True))
    for name, ok in cases:
        print(("OK " if ok else "NG ") + name)
    print(f"{sum(ok for _, ok in cases)}/{len(cases)} passed")
