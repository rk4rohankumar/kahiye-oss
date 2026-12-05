import Link from "next/link";
import { AuthCard } from "@/components/auth/AuthCard";
import { ResetRequestForm } from "@/components/auth/ResetRequestForm";
import { Alert } from "@/components/ui/Alert";

export const metadata = { title: "Reset password" };

export default async function ResetPage({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const { from } = await searchParams;
  return (
    <AuthCard title="Reset your password" intro="Enter your email and we will send a link to choose a new password.">
      {from === "email" && (
        <div className="mb-4">
          <Alert>To choose a new password, open the link from your email again, or request a new link below.</Alert>
        </div>
      )}
      <ResetRequestForm />
      <p className="mt-4 text-sm">
        <Link href="/login" className="text-accent underline">
          Back to sign in
        </Link>
      </p>
    </AuthCard>
  );
}
