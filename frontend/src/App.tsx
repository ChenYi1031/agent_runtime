import { Link, Route, Routes, useNavigate } from "react-router-dom";
import { Layout, Select, Space, Typography } from "antd";
import TaskList from "./pages/TaskList";
import TaskDetail from "./pages/TaskDetail";
import BenchmarkBoard from "./pages/BenchmarkBoard";
import ChatPlanner from "./pages/ChatPlanner";
import Settings from "./pages/Settings";
import { DEMO_USERS, useIdentity } from "./store";

const { Header, Content } = Layout;

export default function App() {
  const { tenantId, userId, setIdentity } = useIdentity();
  const navigate = useNavigate();
  return (
    <Layout style={{ minHeight: "100vh" }}>
      <Header style={{ background: "#001529", display: "flex", alignItems: "center",
        justifyContent: "space-between", paddingInline: 24 }}>
        <Space size={24}>
          <Typography.Title level={4} style={{ color: "#fff", margin: 0, cursor: "pointer" }}
            onClick={() => navigate("/")}>
            Agent Runtime
          </Typography.Title>
          <Link to="/" style={{ color: "#9fb4ff" }}>任务</Link>
          <Link to="/benchmark" style={{ color: "#9fb4ff" }}>Benchmark</Link>
          <Link to="/chat" style={{ color: "#9fb4ff" }}>对话规划</Link>
          <Link to="/settings" style={{ color: "#9fb4ff" }}>设置</Link>
        </Space>
        <Space>
          <span style={{ color: "#8ca6ff", fontSize: 12 }}>demo 身份（dev 便捷头）</span>
          <Select size="small" style={{ minWidth: 260 }}
            value={userId}
            onChange={(uid) => setIdentity("t1", uid)}
            options={DEMO_USERS.map((u) => ({ value: u.userId, label: u.label }))} />
          <span style={{ color: "#666", fontSize: 12 }}>tenant {tenantId}</span>
        </Space>
      </Header>
      <Content>
        <Routes>
          <Route path="/" element={<TaskList />} />
          <Route path="/tasks/:runId" element={<TaskDetail />} />
          <Route path="/benchmark" element={<BenchmarkBoard />} />
          <Route path="/chat" element={<ChatPlanner />} />
          <Route path="/settings" element={<Settings />} />
        </Routes>
      </Content>
    </Layout>
  );
}
