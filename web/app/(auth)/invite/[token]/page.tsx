import { AcceptInviteForm } from "@/components/auth/AcceptInviteForm";
import { AuthCard } from "@/components/auth/AuthCard";

export const metadata = { title: "Accept invitation" };

export default async function InvitePage({ params }: { params: Promise<{ token: string }> }) {
  const { token } = await params;
  return (
    <AuthCard title="Accept your invitation" intro="Tell us your name and choose a password to finish setting up your account.">
      <AcceptInviteForm token={token} />
    </AuthCard>
  );
}
