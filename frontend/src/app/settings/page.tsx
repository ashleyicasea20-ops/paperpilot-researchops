import { ResearchApp } from "@/app/components/research-workbench";
export default function Page() { return <ResearchApp view="Settings" />; }

// These routes are intentionally gated by memory-only client authentication.
export const instant = false;
