import type { ReactNode } from "react";

export function AuthCard({ title, intro, children }: { title: string; intro?: string; children: ReactNode }) {
  return (
    <main id="main" tabIndex={-1} className="mx-auto flex min-h-screen w-full max-w-md flex-col justify-center gap-6 px-4 py-12">
      <header>
        <h1 className="text-2xl font-semibold">{title}</h1>
        {intro && <p className="mt-2 text-muted">{intro}</p>}
      </header>
      <div className="rounded-lg border border-line bg-surface p-6">{children}</div>
    </main>
  );
}
