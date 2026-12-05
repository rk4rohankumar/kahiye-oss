import { PasswordChangeForm } from "@/components/auth/PasswordChangeForm";
import { SessionList } from "@/components/auth/SessionList";
import { getMe, serverApi } from "@/lib/api/server";

export const metadata = { title: "Account" };

export default async function AccountPage() {
  const me = await getMe();
  const { data, response } = await (await serverApi()).GET("/v1/auth/sessions");
  return (
    <main id="main" tabIndex={-1} className="mx-auto flex max-w-3xl flex-col gap-10 px-4 py-10">
      <header>
        <h1 className="text-2xl font-semibold">Account</h1>
        <p className="mt-1 text-muted">
          {me.user.display_name ? `${me.user.display_name} · ` : ""}
          {me.user.email}
        </p>
      </header>
      <section aria-labelledby="password-heading" className="flex flex-col gap-4">
        <h2 id="password-heading" className="text-lg font-semibold">
          Change password
        </h2>
        <PasswordChangeForm />
      </section>
      <section aria-labelledby="sessions-heading" className="flex flex-col gap-4">
        <h2 id="sessions-heading" className="text-lg font-semibold">
          Signed-in devices
        </h2>
        {data ? (
          <SessionList initial={data} />
        ) : (
          <p role="alert" className="rounded-md border border-danger bg-surface px-4 py-3 text-sm text-danger">
            Could not load your signed-in devices ({response.status}). Reload the page to try again.
          </p>
        )}
      </section>
    </main>
  );
}
