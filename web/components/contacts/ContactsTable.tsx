import { formatTime } from "@/components/ops/format";
import type { Contact } from "@/lib/contacts";

export function ContactsTable({ contacts }: { contacts: Contact[] }) {
  return (
    <div className="overflow-x-auto rounded-md border border-line bg-surface">
      <table className="w-full text-left text-sm">
        <caption className="sr-only">Contacts</caption>
        <thead>
          <tr className="border-b border-line">
            <th scope="col" className="p-3 font-medium">Name</th>
            <th scope="col" className="p-3 font-medium">Phone</th>
            <th scope="col" className="p-3 font-medium">External ID</th>
            <th scope="col" className="p-3 font-medium">Source</th>
            <th scope="col" className="p-3 font-medium">Calls</th>
            <th scope="col" className="p-3 font-medium">Last called</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {contacts.map((c) => (
            <tr key={c.id}>
              <td className="p-3">{c.name ?? "—"}</td>
              <td className="p-3 font-mono">{c.phone_e164}</td>
              <td className="p-3 font-mono">{c.external_id ?? "—"}</td>
              <td className="p-3">{c.source}</td>
              <td className="p-3">{c.calls_count}</td>
              <td className="p-3">{formatTime(c.last_called_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
