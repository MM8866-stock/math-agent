# 英语固定搭配编译词典与许可声明（NOTICE）

本目录存放供英语正式题入库与重算后台任务离线加载的编译版英语固定搭配词典产物（`collocations_v1.json.gz`）。原始下载数据包体积较大，不纳入版本库。

## 1. 数据来源与许可协议（NOTICE）

`collocations_v1.json.gz` 由以下两份公开词典数据经词频过滤、spaCy 词形还原、词头优选、不可匹配噪声剪枝及确定性词性序列归类编译生成：

1. **English Wiktionary（经 kaikki.org / wiktextract 结构化导出）**
   - 使用文件：按词性导出的英文条目 JSONL（`wk-verb.jsonl`、`wk-prep.jsonl`、`wk-prep_phrase.jsonl`、`wk-phrase.jsonl`、`wk-adv.jsonl`，2026 年快照）。
   - 许可协议：**Creative Commons Attribution-ShareAlike 4.0 International（CC BY-SA 4.0）** 及 **GNU Free Documentation License（GFDL）**（源自 Wikimedia Foundation 托管的英文维基词典贡献者集体创作，经 Tatu Ylonen / kaikki.org 抽取）。
   - 合规要求：在系统内部使用无需额外外部动作；**若将本派生词典文件（`collocations_v1.json.gz`）或其衍生词表对外分发，必须保留本署名与来源说明，并以相同或兼容的 CC BY-SA 许可协议共享派生词典部分**。

2. **ECDICT（开源英汉词典，skywind3000/ECDICT）**
   - 使用文件：`ecdict.csv`（含 BNC / 当代语料库词频排名 `frq`/`bnc`、多词短语词条与简明中文释义）。
   - 许可协议：**MIT License**（Copyright (c) skywind3000）。
   - 合规要求：对外分发软件或数据副本时保留上述版权与 MIT 许可声明。

## 2. 编译版本与重编命令

- 产物文件：`backend/app/data/english/collocations_v1.json.gz`
- 格式版本：`version = 1`
- 词形还原与词性标注模型：`spacy` `3.8.x` + `en_core_web_sm-3.8.0`
- 常用词频阈值：组成词（表面词形或还原词根）在 ECDICT `frq`/`bnc` 排名前 `20000`（或属标准占位词 `sb` / `sth` / `one's` / `oneself` / `doing`），同时剔除全部义项均标为 `obsolete` / `archaic` / `slang` / `vulgar` / `dated` / `rare` / `dialectal` 等标签的词条。

重编命令（需先将 Wiktionary 五个词性 JSONL 与 `ecdict.csv` 置于本地临时目录，切勿提交原始大文件）：

- 在 `backend` 目录下使用虚拟环境解释器运行 `scripts/build_english_collocation_dict.py`，传入 `--wiktionary-dir <原始JSONL目录>`、`--ecdict-csv <ecdict.csv路径>` 与 `--output app/data/english/collocations_v1.json.gz`（可选 `--freq-limit 20000`）。

## 3. 字段契约

顶层 JSON 包含 `version`、`freq_limit`、`spacy_model`、`entry_count` 与 `entries` 数组；`entries` 中每条记录使用紧凑键名：

- `k`：稳定的原形模式键（`collocation_key`，如 `accord to`、`make up`、`raise one's hand`）。
- `d`：面向展示的真实词典词头写法（`display`，优先采用 Wiktionary 非 `form-of` 原词词头，如 `according to`、`based on`、`make up`、`be born yesterday`、`come to terms`）。
- `p`：匹配模式序列（普通元素为小写词根，`$SB` / `$STH` / `$POSS` / `$SELF` / `$DOING` 为语法槽位）。
- `t`：词条匹配语法子类型（`verb` / `prep` / `phrase` / `unknown`）。
- `c`：八分类归属（`phrasal_verb` / `verb_prep` / `verb_nonfinite` / `adj_prep` / `verb_noun` / `linking` / `prep_phrase` / `other`）。
- `s`：来源数组（`["wiktionary"]`、`["ecdict"]` 或 `["ecdict", "wiktionary"]`）。
- `z`（可选）：ECDICT 首行简明中文释义（最长 60 字符）。

## 4. 英语课标最低等级表（内部教学科研使用）

`curriculum_levels.json` 由下列两份本地资料编译，仅用于本项目内部教学科研，不对外分发。原始 PDF 不进版本库。本节资料不适用上文 Wiktionary 或 ECDICT 的许可。

- 英国文化协会发布的《义务教育英语课程标准（2022 年版）》英文翻译版，Appendix III 的 Level 2、Level 3 及数字、月份、星期、地理名称和不规则动词附表。译本首页声明仅供教师和研究人员内部教学科研参考，不得出版、发行或用于其他商业活动。
- 《普通高中英语课程标准（2017 年版 2020 年修订）》附录 2 词汇表。无星号、单星号、双星号分别表示义务教育、高中必修和高中选择性必修。仅取主词表，末尾国家名称参考表不重复导入。

重建需安装 Poppler。在仓库根目录的 `.runtime/sources/english-curriculum/` 放置 `compulsory_2022_cnec_en.pdf` 和 `senior_high_2020_vocab.pdf`，然后在 `backend` 目录运行 `.venv/bin/python scripts/build_english_curriculum.py`。可用 `--source-dir` 和 `--output` 指定输入目录与输出文件。标准输出为 JSON 构建报告，含声明数差异、三级标星差异、高中无星号补入初中的完整清单及未解析行。未解析行非空时不覆盖原词表。

`levels` 是小写词头和明示别名到最低等级的索引，`aliases` 保留变体关系，`geographical` 单独标记义教地名附表写法。多词词条整条保留。数字、月份、星期为二三级共用附表，按最低适用等级计入小学。动词变化随原形，地名附表补入初中，义教主表更低等级优先。不根据派生规则补词。级别仅用于单词统计展示和基础词排除，不影响搭配、识别、分级或例句记录。
