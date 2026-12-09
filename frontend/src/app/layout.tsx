import type { Metadata } from "next";
import type { ReactNode } from "react";
import "./globals.css";
import "./research.css";
import { ResearchFrame } from "./components/research-workbench";
import { ResearchProvider } from "./components/research-state";

// Memory-only client authentication intentionally gates route content.
// Next 16 authentication guide: opt out of instant-navigation validation.
export const instant = false;

export const metadata: Metadata = {
  title: "PaperPilot ResearchOps",
  description: "AI 科研工作流与实验智能管理平台",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" className="h-full antialiased">
      <body className="min-h-full"><ResearchProvider><ResearchFrame>{children}</ResearchFrame></ResearchProvider></body>
    </html>
  );
}
