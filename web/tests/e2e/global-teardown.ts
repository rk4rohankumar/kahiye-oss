import { pathToFileURL } from "node:url";
import { hasStack, readStack, stopStack } from "./stack.ts";

export default async function globalTeardown() {
  if (process.env.PW_KEEP_STACK || !hasStack()) return;
  await stopStack(readStack());
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  if (hasStack()) await stopStack(readStack());
  else console.log("no e2e stack to tear down");
}
