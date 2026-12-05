"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { useTenant } from "@/components/shell/TenantContext";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { browserApi } from "@/lib/api/browser";
import type { components } from "@/lib/api/schema";
import { messageOf } from "@/lib/api/errors";
import { NETWORK_ERROR } from "@/components/auth/useSubmit";
import { can, type Role } from "@/lib/tenant";

type Member = components["schemas"]["MemberView"];
const ROLES: Role[] = ["owner", "admin", "editor", "analyst", "viewer"];

export function MemberTable({ members, currentUserId }: { members: Member[]; currentUserId: string }) {
  const { tenantId, role, status } = useTenant();
  const router = useRouter();
  const [message, setMessage] = useState("");
  const editable = can(role, "members:write") && status !== "frozen";

  const [confirming, setConfirming] = useState<Member | null>(null);
  const [failed, setFailed] = useState(false);

  async function run(call: () => Promise<{ response: Response; error?: unknown }>, ok: string) {
    try {
      const { response, error } = await call();
      setFailed(!response.ok);
      setMessage(response.ok ? ok : messageOf(error));
    } catch {
      setFailed(true);
      setMessage(NETWORK_ERROR);
    }
    router.refresh();
  }

  const change = (member: Member, next: string) =>
    run(
      () =>
        browserApi(tenantId).PATCH("/v1/members/{user_id}", {
          params: { path: { user_id: member.user_id } },
          body: { role: next as Role },
        }),
      `${member.email} is now ${next}.`,
    );

  async function remove(member: Member) {
    setConfirming(null);
    await run(
      () => browserApi(tenantId).DELETE("/v1/members/{user_id}", { params: { path: { user_id: member.user_id } } }),
      `${member.email} was removed.`,
    );
  }

  return (
    <div className="flex flex-col gap-3">
      <div className="overflow-x-auto rounded-md border border-line bg-surface">
        <table className="w-full text-left text-sm">
          <caption className="sr-only">Members of this workspace</caption>
          <thead>
            <tr className="border-b border-line">
              <th scope="col" className="p-3 font-medium">Member</th>
              <th scope="col" className="p-3 font-medium">Role</th>
              <th scope="col" className="p-3 font-medium">Status</th>
              {editable && <th scope="col" className="p-3 font-medium">Actions</th>}
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {members.map((m) => (
              <tr key={m.user_id}>
                <td className="p-3">
                  <span className="font-medium">{m.display_name ?? m.email}</span>
                  {m.display_name && <span className="block text-muted">{m.email}</span>}
                </td>
                <td className="p-3">
                  {editable ? (
                    <select
                      aria-label={`Role for ${m.email}`}
                      value={m.role}
                      onChange={(e) => change(m, e.target.value)}
                      className="min-h-10 rounded-md border border-edge bg-surface px-2"
                    >
                      {ROLES.map((r) => (
                        <option key={r} value={r}>
                          {r}
                        </option>
                      ))}
                    </select>
                  ) : (
                    m.role
                  )}
                </td>
                <td className="p-3">
                  <Badge tone={m.status === "active" ? "ok" : "neutral"}>{m.status}</Badge>
                </td>
                {editable && (
                  <td className="p-3">
                    {confirming?.user_id === m.user_id ? (
                      <span role="group" aria-label={`Confirm removing ${m.email}`} className="flex gap-2">
                        <Button variant="danger" onClick={() => remove(m)}>
                          Confirm remove<span className="sr-only"> {m.email}</span>
                        </Button>
                        <Button variant="secondary" onClick={() => setConfirming(null)}>
                          Cancel
                        </Button>
                      </span>
                    ) : (
                      <Button variant="danger" disabled={m.user_id === currentUserId} onClick={() => setConfirming(m)}>
                        Remove<span className="sr-only"> {m.email}</span>
                      </Button>
                    )}
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p role={failed ? "alert" : "status"} className={`text-sm ${failed ? "text-danger" : "text-muted"}`}>
        {message}
      </p>
    </div>
  );
}
