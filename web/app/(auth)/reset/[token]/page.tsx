import { AuthCard } from "@/components/auth/AuthCard";
import { ResetConfirmForm } from "@/components/auth/ResetConfirmForm";

export const metadata = { title: "Choose a new password" };

export default async function ResetConfirmPage({ params }: { params: Promise<{ token: string }> }) {
  const { token } = await params;
  return (
    <AuthCard title="Choose a new password">
      <ResetConfirmForm token={token} />
    </AuthCard>
  );
}
