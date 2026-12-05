export function formatTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

export function formatCost(cost: string | null): string {
  return cost === null ? "—" : `₹${cost}`;
}

export function formatSeconds(seconds: number | null): string {
  return seconds === null ? "—" : `${seconds} s`;
}
