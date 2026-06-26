import { ImportStagePage } from "@/features/import-stage/ImportStagePage";

/**
 * 渲染 MinerU 解析阶段页面。
 *
 * 返回:
 * 绑定到 mineru 阶段的三阶段导入页面。
 */
export default function ImportMineruPage() {
  return <ImportStagePage step="mineru" />;
}
