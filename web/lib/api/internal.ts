export const apiInternalUrl = (): string => (process.env.KAHIYE_API_INTERNAL_URL ?? "http://127.0.0.1:8000").replace(/\/+$/, "");
