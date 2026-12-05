import Link from "next/link";
import { AuthCard } from "@/components/auth/AuthCard";
import { LoginForm } from "@/components/auth/LoginForm";
import { safeNext } from "@/lib/auth";

export const metadata = { title: "Sign in" };

export default async function LoginPage({ searchParams }: { searchParams: Promise<{ next?: string | string[] }> }) {
  const { next } = await searchParams;
  return (
    <AuthCard title="Sign in">
      <LoginForm next={safeNext(typeof next === "string" ? next : undefined)} />
      <p className="mt-4 text-sm">
        <Link href="/reset" className="text-accent underline">
          Forgot your password?
        </Link>
      </p>
    </AuthCard>
  );
}
