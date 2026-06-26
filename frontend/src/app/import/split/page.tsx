import { ImportStagePage } from "@/features/import-stage/ImportStagePage";

/**
 * 渲染切题阶段页面。
 *
 * 返回:
 * 绑定到 split 阶段的三阶段导入页面。
 */
export default function ImportSplitPage() {
  return <ImportStagePage step="split" />;
}
