import { redirect } from "next/navigation";
import { LibraryApp } from "@/app/components/library-app";
export const instant = false;
export default function LegacyLibrary() {
  if (process.env.NEXT_PUBLIC_TEST_MODE !== "mock") redirect("/library");
  return <LibraryApp />;
}
