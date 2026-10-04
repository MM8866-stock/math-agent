// 组卷网题目预览的样式表：只有选项布局的单元格去掉边框，嵌套的数学数据表保留边框。
// Only option-layout cells lose their borders; nested mathematical data tables keep theirs.
export const questionStylesheet = `<style>
  body { margin: 0; background: white; color: black; }
  .question-preview { width: 884px; padding: 16px; font: 18px/1.7 Arial, sans-serif; overflow-wrap: anywhere; }
  img { max-width: 100%; vertical-align: middle; }
  table { border-collapse: collapse; }
  td, th { border: 1px solid #888; padding: 4px; }
  .op-item:not(td):not(th) { display: inline-block; margin-right: 24px; }
  td.op-item, th.op-item,
  .ques-option > tbody > tr > td, .ques-option > tr > td,
  .ques-option > tbody > tr > th, .ques-option > tr > th {
    border: 0 !important; padding: 6px 24px 6px 0; vertical-align: top;
  }
  table.ques-option { border: 0 !important; width: 100%; }
</style>`;
