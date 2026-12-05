import { Alert } from "@/components/ui/Alert";

/** Shown instead of contact and lookup content while the workspace's personal-data gate is off. */
export function GateNotice({ message }: { message: string }) {
  return (
    <Alert tone="info">
      <p className="font-medium">Contacts and lookups are turned off</p>
      <p className="mt-1">{message}</p>
    </Alert>
  );
}
