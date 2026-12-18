import { create } from "zustand";

interface IdentityState {
  tenantId: string;
  userId: string;
  setIdentity: (tenantId: string, userId: string) => void;
}

// demo 身份切换（dev/test 便捷头；生产环境应为 JWT 登录）
const USERS = [
  { userId: "t1_analyst_1", label: "analyst 张 Analyst（可创建任务/发起审批）" },
  { userId: "t1_intern_1", label: "intern 实习生（只读，写工具被拦）" },
  { userId: "t1_risk_approver_1", label: "risk_approver 风控审批人" },
  { userId: "t1_admin_1", label: "admin 管理员" },
] as const;

export const DEMO_USERS = USERS;

export const useIdentity = create<IdentityState>((set) => ({
  tenantId: localStorage.getItem("tenant_id") || "t1",
  userId: localStorage.getItem("user_id") || "t1_analyst_1",
  setIdentity: (tenantId, userId) => {
    localStorage.setItem("tenant_id", tenantId);
    localStorage.setItem("user_id", userId);
    set({ tenantId, userId });
  },
}));
