import Link from "next/link";

export const metadata = { title: "Not found" };

export default function NotFound() {
  return (
    <main id="main" tabIndex={-1} className="mx-auto max-w-md px-4 py-24">
      <h1 className="text-2xl font-semibold">Page not found</h1>
      <p className="mt-2 text-muted">The page does not exist, or you do not have access to it.</p>
      <Link href="/" className="mt-6 inline-block text-accent underline">
        Go to the start page
      </Link>
    </main>
  );
}
