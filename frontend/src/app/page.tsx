import Link from "next/link";

const sections = [
  // 首页不是营销页，而是把“导入流水线”和“审核入库”两个真实工作区分开。
  {
    title: "导入区",
    description: "按 MinerU 解析、切题、分类三步逐段推进，可随时停止并在后续继续。",
    links: [
      { href: "/import/mineru", label: "进入 MinerU 解析" },
      { href: "/import/split", label: "进入切题阶段" },
      { href: "/import/classify", label: "进入分类阶段" },
    ],
  },
  {
    title: "审核区",
    description: "对已完成分类的草稿做人工修订、确认入库与批量发布。",
    links: [
      { href: "/review", label: "进入审核页" },
      { href: "/files", label: "查看文件库" },
      { href: "/questions", label: "浏览正式题库" },
    ],
  },
];

/**
 * 渲染工作区首页。
 *
 * 返回:
 * 导入区、审核区和题库入口导航。
 */
export default function HomePage() {
  return (
    <main className="min-h-screen bg-slate-50 p-6">
      <div className="mx-auto max-w-6xl space-y-8">
        <header className="space-y-3 py-6">
          <h1 className="text-4xl font-bold text-slate-900">题库导入与审核中心</h1>
          <p className="max-w-3xl text-sm text-slate-500">
            导入与审核已经拆开。导入按三阶段独立运行，你可以先批量完成 Markdown 解析，后续再单独执行切题和分类。
          </p>
        </header>

        <section className="grid gap-6 lg:grid-cols-2">
          {sections.map((section) => (
            <div key={section.title} className="rounded-2xl border bg-white p-6 shadow-sm">
              <h2 className="text-2xl font-semibold text-slate-900">{section.title}</h2>
              <p className="mt-2 text-sm text-slate-500">{section.description}</p>
              <div className="mt-6 flex flex-wrap gap-3">
                {section.links.map((link) => (
                  <Link
                    key={link.href}
                    href={link.href}
                    className="rounded-lg border bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
                  >
                    {link.label}
                  </Link>
                ))}
              </div>
            </div>
          ))}
        </section>
      </div>
    </main>
  );
}
