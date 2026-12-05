type Builtins = Record<"transfer_to_human" | "switch_language" | "schedule_callback" | "send_link", boolean>;
type Key = keyof Builtins;

const TOGGLES: { key: Key; label: string; available: boolean }[] = [
  { key: "transfer_to_human", label: "Transfer to a human", available: true },
  { key: "switch_language", label: "Switch language", available: true },
  { key: "schedule_callback", label: "Schedule a callback", available: false },
  { key: "send_link", label: "Send a link", available: false },
];

export function BuiltinToggles({ value, disabled, onChange }: { value: Partial<Builtins>; disabled?: boolean; onChange: (key: Key, on: boolean) => void }) {
  return (
    <fieldset className="flex flex-col gap-2">
      <legend className="mb-1 text-sm font-medium">Built-in tools</legend>
      {TOGGLES.map((t) => (
        <div key={t.key}>
          <label className="flex min-h-10 items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={Boolean(value[t.key])}
              disabled={disabled || (!t.available && !value[t.key])}
              aria-describedby={t.available ? undefined : `builtin-${t.key}-note`}
              onChange={(e) => onChange(t.key, e.target.checked)}
            />
            {t.label}
          </label>
          {!t.available && (
            <p id={`builtin-${t.key}-note`} className="ml-6 text-sm text-muted">
              Available in a later release
            </p>
          )}
        </div>
      ))}
    </fieldset>
  );
}
