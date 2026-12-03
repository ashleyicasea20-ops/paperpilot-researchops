import { HealthStatus } from "@/app/components/health-status";
import Link from "next/link";

export default function StatusPage() {
  return <main className="status-page"><Link href="/">← 返回文献工作台</Link><h1>API 连接状态</h1><HealthStatus /></main>;
}
