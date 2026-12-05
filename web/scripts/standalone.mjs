import { cpSync, existsSync, mkdirSync } from "node:fs";

const out = ".next/standalone";
mkdirSync(`${out}/.next`, { recursive: true });
if (existsSync("public")) cpSync("public", `${out}/public`, { recursive: true });
cpSync(".next/static", `${out}/.next/static`, { recursive: true });
