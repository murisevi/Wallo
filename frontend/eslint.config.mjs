import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

const MONEY_RULE_MESSAGE =
  "Muestra el dinero con <Amount> o useAmountText, para que el ojo pueda ocultarlo.";

const RELOAD_RULE = {
  selector:
    "CallExpression[callee.property.name='reload']:matches([callee.object.name='location'], [callee.object.property.name='location'])",
  message:
    "Una recarga cuenta como petición del usuario a sus bancos: el código no puede hacerla.",
};

const eslintConfig = defineConfig([
  ...nextVitals,
  ...nextTs,
  {
    files: ["src/**/*.ts", "src/**/*.tsx"],
    rules: { "no-restricted-syntax": ["error", RELOAD_RULE] },
  },
  {
    files: ["src/**/*.ts", "src/**/*.tsx"],
    ignores: [
      "src/lib/**",
      "src/hooks/useHiddenAmounts.ts",
      "src/components/features/amounts/**",
      "src/components/features/investments/format.ts",
    ],
    rules: {
      "no-restricted-imports": [
        "error",
        {
          paths: [
            {
              name: "@/lib/format",
              importNames: ["formatCurrency", "convertedLabel", "numberFormat"],
              message: MONEY_RULE_MESSAGE,
            },
          ],
          patterns: [
            {
              group: ["**/investments/format", "./format"],
              importNames: ["formatMoney", "formatQuantity"],
              message: MONEY_RULE_MESSAGE,
            },
          ],
        },
      ],
      // It replaces the one above, so it needs its rule too.
      "no-restricted-syntax": [
        "error",
        RELOAD_RULE,
        {
          selector:
            "MemberExpression[object.name='Intl'][property.name='NumberFormat']",
          message: MONEY_RULE_MESSAGE,
        },
        {
          selector: "CallExpression[callee.property.name='toLocaleString']",
          message: MONEY_RULE_MESSAGE,
        },
      ],
    },
  },
  // Override default ignores of eslint-config-next.
  globalIgnores([
    // Default ignores of eslint-config-next:
    ".next/**",
    "out/**",
    "build/**",
    "next-env.d.ts",
  ]),
]);

export default eslintConfig;
