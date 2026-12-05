import type { ReactNode, Ref } from "react";

export function FormError({ message, innerRef, children }: { message?: string; innerRef?: Ref<HTMLDivElement>; children?: ReactNode }) {
  return (
    <div ref={innerRef} tabIndex={-1} role="alert" aria-live="assertive" className="min-h-0 outline-none">
      {message && (
        <p className="rounded-md border border-danger bg-surface px-4 py-3 text-sm text-danger">
          {message}
          {children && <> {children}</>}
        </p>
      )}
    </div>
  );
}
