"use client";

import { createContext, useContext, type ReactNode } from "react";
import type { Role } from "@/lib/tenant";

export type TenantStatus = "active" | "suspended" | "frozen";
export type TenantValue = { tenantId: string; slug: string; role: Role; status: string };

const TenantContext = createContext<TenantValue | null>(null);

export function TenantProvider({ value, children }: { value: TenantValue; children: ReactNode }) {
  return <TenantContext.Provider value={value}>{children}</TenantContext.Provider>;
}

export function useTenant(): TenantValue {
  const value = useContext(TenantContext);
  if (!value) throw new Error("useTenant must be used inside a TenantProvider");
  return value;
}
