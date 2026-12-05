import Link from "next/link";
import { AuthCard } from "@/components/auth/AuthCard";

export const metadata = { title: "Accept invitation" };

export default function InviteLinkPage() {
  return (
    <AuthCard title="Accept your invitation">
      <p className="text-sm">To finish setting up your account, open the invitation link from your email again. For your security the link is removed from the address bar once the page opens.</p>
      <p className="mt-4 text-sm">
        <Link href="/login" className="text-accent underline">
          Go to sign in
        </Link>
      </p>
    </AuthCard>
  );
}
