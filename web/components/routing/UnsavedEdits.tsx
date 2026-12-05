"use client";

import { createContext, useContext, useState, type ReactNode } from "react";

type Unsaved = { dirty: boolean; setDirty: (dirty: boolean) => void };

const UnsavedContext = createContext<Unsaved>({ dirty: false, setDirty: () => {} });

/** Shares whether the rule editor holds unsaved edits with the simulator, which runs the saved rules. */
export function UnsavedEdits({ children }: { children: ReactNode }) {
  const [dirty, setDirty] = useState(false);
  return <UnsavedContext.Provider value={{ dirty, setDirty }}>{children}</UnsavedContext.Provider>;
}

export const useUnsaved = () => useContext(UnsavedContext);
