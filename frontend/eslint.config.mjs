import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

const eslintConfig = defineConfig([
  ...nextVitals,
  ...nextTs,
  // 工程规范机械化规则：覆盖类型导入、非空断言、原生按钮 type 与界面层直连 axios 限制。
  {
    files: ["src/**/*.{ts,tsx}"],
    rules: {
      "@typescript-eslint/consistent-type-imports": "error",
      "@typescript-eslint/no-non-null-assertion": "error",
      "react/button-has-type": "error",
    },
  },
  {
    files: ["src/app/**/*.{ts,tsx}", "src/features/**/*.{ts,tsx}", "src/components/**/*.{ts,tsx}"],
    rules: {
      "no-restricted-imports": [
        "error",
        {
          paths: [
            {
              name: "axios",
              importNames: ["default"],
              message: "界面层请统一经 src/lib/api 调用接口；判断错误类型请用具名导入 isAxiosError。",
            },
          ],
        },
      ],
    },
  },
  // 2026-12-06 存量违规基线（显式暴露，待后续逐项清理；新增与其他文件已立即受控）：
  {
    files: [
      "src/features/imports/crop-review/RegionPageCanvas.tsx",
      "src/features/reviews/sourceMaterialCache.ts",
      "src/features/settings/CropBindingTable.tsx",
      "src/lib/model-preview.ts",
      "src/lib/question-tables.ts",
    ],
    rules: {
      "@typescript-eslint/no-non-null-assertion": "off",
    },
  },
  {
    files: [
      "src/app/login/page.tsx",
      "src/features/questions/QuestionProcessingPanel.tsx",
      "src/features/settings/RetrievalEmbeddingPanel.tsx",
    ],
    rules: {
      "react/button-has-type": "off",
    },
  },
  {
    files: [
      "src/app/login/page.tsx",
      "src/features/questions/MetadataReviewForm.tsx",
    ],
    rules: {
      "no-restricted-imports": "off",
    },
  },
  // Override default ignores of eslint-config-next.
  globalIgnores([
    // Default ignores of eslint-config-next:
    ".next/**",
    "out/**",
    "build/**",
    "test-results/**",
    "playwright-report/**",
    "next-env.d.ts",
  ]),
]);

export default eslintConfig;
