import { notFound } from "next/navigation";
import { requireAppContext } from "@/lib/auth";
import { OpsCenter } from "@/components/ops/ops-center";

export const metadata = { title: "Central de Autonomia" };

export default async function Page() {
  const ctx = await requireAppContext();
  if (!ctx.isHouse) notFound();
  return <OpsCenter />;
}
