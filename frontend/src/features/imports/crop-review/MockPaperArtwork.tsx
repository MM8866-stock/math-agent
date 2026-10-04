// 模块职责：前端业务功能模块（frontend/src/features/imports/crop-review/MockPaperArtwork.tsx）。
/**
 * 模块职责：裁剪演示用的模拟试卷 SVG 底图（内置 4 页样例）。
 */

interface MockPaperArtworkProps {
  page: number
  viewBox?: string
  className?: string
}

const textStyle = { fontFamily: 'Songti SC, SimSun, serif', fill: '#263446' }

/** 渲染指定页的模拟试卷底图，用于没有真实原页时的演示。 */
export function MockPaperArtwork({ page, viewBox = '0 0 600 800', className }: MockPaperArtworkProps) {
  return (
    <svg viewBox={viewBox} className={className} role="img" aria-label={`模拟试卷第 ${page} 页`} preserveAspectRatio="xMidYMin meet">
      <rect width="600" height="800" fill="#fffefa" />
      <text x="300" y="57" textAnchor="middle" fontSize="20" fontWeight="700" style={textStyle}>高三数学模拟试卷</text>
      <text x="300" y="83" textAnchor="middle" fontSize="11" style={textStyle}>2025 学年 · 试题卷 · 共 4 页</text>
      <line x1="48" x2="552" y1="103" y2="103" stroke="#c7cdd5" />
      {page === 2 ? <PageTwo /> : page === 3 ? <PageThree /> : page === 4 ? <PageFour /> : <GenericPage />}
      <line x1="48" x2="552" y1="750" y2="750" stroke="#d4d8dd" />
      <text x="300" y="773" textAnchor="middle" fontSize="11" fill="#64748b">第 {page} 页 / 共 4 页</text>
    </svg>
  )
}

function PageTwo() {
  return (
    <g fontSize="16" style={textStyle}>
      <text x="50" y="142" fontSize="13" fontWeight="700">一、选择题（每小题 5 分，共 60 分）</text>
      <text x="54" y="183">1. 已知集合 A = {'{'}x | x² − 3x + 2 ≤ 0{'}'}，B = {'{'}1, 2, 3{'}'}，</text>
      <text x="72" y="212">则 A ∩ B =（　　）</text>
      <text x="78" y="245">A. {'{'}1{'}'}　　 B. {'{'}2{'}'}　　 C. {'{'}1, 2{'}'}　　 D. {'{'}2, 3{'}'}</text>
      <line x1="52" x2="548" y1="280" y2="280" stroke="#e7e8eb" />
      <text x="54" y="329">2. 函数 f(x) = x³ − 3x 的单调递增区间为（　　）</text>
      <text x="78" y="367">A. (−1, 1)　　 B. (−∞, −1) ∪ (1, +∞)</text>
      <text x="78" y="402">C. (−∞, 1)　　 D. (−1, +∞)</text>
      <text x="72" y="446" fontSize="13" fill="#64748b">提示：先求导，再判断导函数的符号。</text>
      <line x1="52" x2="548" y1="478" y2="478" stroke="#e7e8eb" />
      <text x="54" y="557">3. 如图，在 △ABC 中，AB = AC，点 D 为 BC 的中点。</text>
      <text x="72" y="585">求证：AD ⊥ BC，并求 △ABC 的面积。</text>
      <path d="M385 696 L459 602 L534 696 Z M459 602 L459 696" fill="none" stroke="#334155" strokeWidth="2" />
      <text x="379" y="715" fontSize="14">B</text><text x="455" y="591" fontSize="14">A</text><text x="535" y="715" fontSize="14">C</text>
      <text x="455" y="716" fontSize="14">D</text>
      <text x="70" y="681" fontSize="13" fill="#64748b">（请在答题卡对应区域作答）</text>
    </g>
  )
}

function PageThree() {
  return (
    <g fontSize="16" style={textStyle}>
      <text x="50" y="145" fontSize="13" fontWeight="700">二、解答题（共 40 分）</text>
      <text x="54" y="198">4. 已知数列 {'{'}aₙ{'}'} 满足 a₁ = 2，aₙ₊₁ = 2aₙ + 1。</text>
      <text x="72" y="237">（1）求 a₂、a₃ 的值；</text>
      <text x="72" y="276">（2）证明数列 {'{'}aₙ + 1{'}'} 是等比数列；</text>
      <text x="72" y="333">为证明（2），设 bₙ = aₙ + 1。请完成下表：</text>
      <rect x="82" y="365" width="432" height="144" fill="none" stroke="#94a3b8" />
      <line x1="82" x2="514" y1="413" y2="413" stroke="#94a3b8" />
      <line x1="82" x2="514" y1="461" y2="461" stroke="#94a3b8" />
      <line x1="190" x2="190" y1="365" y2="509" stroke="#94a3b8" />
      <line x1="298" x2="298" y1="365" y2="509" stroke="#94a3b8" />
      <line x1="406" x2="406" y1="365" y2="509" stroke="#94a3b8" />
      <text x="126" y="395" fontSize="14">n</text><text x="232" y="395" fontSize="14">1</text><text x="340" y="395" fontSize="14">2</text><text x="449" y="395" fontSize="14">3</text>
      <text x="119" y="444" fontSize="14">aₙ</text><text x="232" y="444" fontSize="14">2</text>
      <text x="119" y="492" fontSize="14">bₙ</text><text x="232" y="492" fontSize="14">3</text>
      <text x="72" y="566">写出数列 {'{'}bₙ{'}'} 的首项与公比，并完成证明。</text>
      <line x1="72" x2="523" y1="610" y2="610" stroke="#d9dde3" />
      <line x1="72" x2="523" y1="650" y2="650" stroke="#d9dde3" />
      <text x="72" y="690" fontSize="13" fill="#64748b">（第 4 题在下一页继续）</text>
    </g>
  )
}

function PageFour() {
  return (
    <g fontSize="16" style={textStyle}>
      <text x="50" y="145" fontSize="13" fontWeight="700">二、解答题（续）</text>
      <text x="54" y="189">4.（续）沿用上一页的数列条件，完成下列小题：</text>
      <text x="72" y="230">（3）求数列 {'{'}aₙ{'}'} 的通项公式；</text>
      <text x="72" y="271">（4）求数列 {'{'}aₙ{'}'} 的前 n 项和。</text>
      <text x="72" y="320" fontSize="13" fill="#64748b">请结合上一页的结论写出完整推导过程。</text>
      <line x1="52" x2="548" y1="380" y2="380" stroke="#e7e8eb" />
      <text x="54" y="430">5. 已知椭圆的中心在原点，焦点在 x 轴上。</text>
      <text x="72" y="466">请根据给定条件，求椭圆的标准方程。</text>
    </g>
  )
}

function GenericPage() {
  return (
    <g fontSize="16" style={textStyle}>
      <text x="50" y="150" fontSize="13" fontWeight="700">考生须知</text>
      <text x="54" y="205">1. 本试卷满分 150 分，考试时间 120 分钟。</text>
      <text x="54" y="260">2. 请将所有答案写在答题卡指定位置。</text>
      <line x1="54" x2="545" y1="342" y2="342" stroke="#e7e8eb" />
      <line x1="54" x2="545" y1="436" y2="436" stroke="#e7e8eb" />
      <line x1="54" x2="545" y1="530" y2="530" stroke="#e7e8eb" />
    </g>
  )
}
