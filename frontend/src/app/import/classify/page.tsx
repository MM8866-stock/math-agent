import { ImportStagePage } from "@/features/import-stage/ImportStagePage";

/**
 * 渲染分类阶段页面。
 *
 * 返回:
 * 绑定到 classify 阶段的三阶段导入页面。
 */
export default function ImportClassifyPage() {
  return <ImportStagePage step="classify" />;
}
