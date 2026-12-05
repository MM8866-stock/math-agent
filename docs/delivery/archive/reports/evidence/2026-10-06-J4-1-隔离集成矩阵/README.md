# J4-1 保留业务隔离集成矩阵：原始输出

全部在 `tools/migration_parity/test_environment.py` 的专属 runtime 上执行，
不接触日常 PostgreSQL / Redis / storage。

| 文件 | 内容 |
|---|---|
| `matrix-v1-按夹具合并.txt` | 第一次矩阵：按「同一夹具」把 IT 类合并成一次 run。`questions-v1` 与 `stage2-models-v1` 两组红。 |
| `逐类定位-红绿对照.txt` | 逐类单跑定位：`QuestionDeletionIT` / `PaperEditIT` / `ModelUsageIT` / `ModelPriceIT` 单跑全绿；四个 `questions-v1` 类合跑红。 |
| `rpc-tests-修正profile后绿灯.txt` | RPC 组需 `-Ppostgres-it,rpc-it`（第一次矩阵误用 `-Ppostgres-it`，被策略层拒绝，非产品失败）；修正后 40/40 绿。 |
| `matrix-v2-按IT集分组.txt` | 修正分组后的完整矩阵：24 次 `backend-tests` 全绿（209 条用例）。 |
| `rpc-tests-正确profile重跑.txt` | RPC 组用 `-Ppostgres-it,rpc-it` 重跑：`tests=40 failures=0 errors=0 skipped=0`。 |
| `停机重启演练.txt` | 停应用容器 → 确认不可达 → 重启 pg/redis 与应用 → 复跑同一 IT 组：`POST_RESTART_OK`，计数前后一致。 |
| `python参考组.txt` | 11 个 Python 参考测试文件，11/11 全绿。 |

## 第一次矩阵里两处红的真因

不是实现缺陷，是**一次 run 只装一次夹具**：

- `QuestionDeletionIT` 删除 Q1、`PaperEditIT` 改试卷标题；
- 同一次 run 里后跑的 `QuestionReadIT` / `QuestionQueriesIT` 仍按原夹具断言 → 红。

诊断打印的对照（读类红、写类绿）：

```
com.mathagent.backend.api.QuestionReadIT             tests=9 failures=7 errors=0 skipped=0
com.mathagent.backend.persistence.QuestionQueriesIT  tests=4 failures=3 errors=0 skipped=0
com.mathagent.backend.application.PaperEditIT        tests=5 failures=0 errors=0 skipped=0
com.mathagent.backend.application.QuestionDeletionIT tests=3 failures=0 errors=0 skipped=0
```

`rpc-tests` 那次红是**调用参数写错**（少了 `rpc-it` profile），策略层在动任何资源之前就拒绝；
改成 `-Ppostgres-it,rpc-it` 后 30/30 + 10/10 全绿。
