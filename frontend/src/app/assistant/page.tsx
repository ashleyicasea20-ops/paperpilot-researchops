import { ResearchApp } from "@/app/components/research-workbench";
export default function Page() { return <ResearchApp view="AI Assistant" />; }

// These routes are intentionally gated by memory-only client authentication.
export const instant = false;
