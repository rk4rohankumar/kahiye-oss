import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

const config = [
  ...nextVitals,
  ...nextTs,
  {
    rules: {
      "no-restricted-imports": [
        "error",
        {
          patterns: [
            {
              group: ["@pipecat-ai/*"],
              allowTypeImports: true,
              message: "Load @pipecat-ai/* only with import() in components/testcall/session.ts, so no page ships it in its initial bundle.",
            },
          ],
        },
      ],
    },
  },
  { ignores: [".next/**", "node_modules/**", "lib/api/schema.d.ts", "next-env.d.ts", "test-results/**", "playwright-report/**", ".lighthouse/**"] },
];

export default config;
