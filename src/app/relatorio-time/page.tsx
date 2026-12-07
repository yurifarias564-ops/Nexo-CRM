import type { Metadata } from "next";
import { Suspense } from "react";
import { TeamReport } from "@/components/team/report";

export const metadata: Metadata = { title: "Relatório do time", robots: { index: false, follow: false } };

export default function Page() {
  return <Suspense fallback={null}><TeamReport /></Suspense>;
}
