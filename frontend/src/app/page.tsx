import { ResearchApp } from "@/app/components/research-workbench";
export default function Home() { return <ResearchApp view="Dashboard" />; }

// These routes are intentionally gated by memory-only client authentication.
export const instant = false;
