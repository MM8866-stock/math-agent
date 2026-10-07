# J2-2 试卷删除（papers-08/09）证据

**隔离 runtime**：`mathagent-test-751cd5131e8a`（已 `destroy`，零残留）
**夹具**：`stage2-delete-v1`

```
PaperDeletionIT: Tests run: 3, Failures: 0, Errors: 0, Skipped: 0
```

三例：批删 [甲,乙,丙] → 200 `deleted_count=2 / failed_count=1`，甲丙消失、**乙的产物与题图引用保留**；
非管理员批删 403；非管理员历史结果删除 403。

## 取灯过程修掉的问题（按发现顺序）

1. **`create` 的 preflight 失败被掩盖**：`test_env_io.directory` 的 `except (OSError, ValueError,
   TypeError)` 会把 with-body 里抛的任何这类异常重写成 `TEST_ENV_IO`，真实原因看不到。把包装脚本注入
   java 容器、traceback 打到 stdout 才定位到真因。
2. **拒绝探针撞上新增授权**：`DELETE FROM public.import_batches` 原本是「必须被拒」的探针，我把它加进
   DELETE 授权后它不再被拒 → 探针 `require(False)` 失败。换成仍未授权的 `model_providers`。
3. **`files` 缺 UPDATE**：`SELECT ... FOR UPDATE` 需要 UPDATE 权限，否则 42501。加进行锁表。
4. **真 bug —— 试卷不存在应记一条 failed**：`deletePapers` 只捕获 `DeletionFailure`，`PaperNotFound`
   会让整批 500，而 Python 是记成一条 `failed`。改为抛 `DeletionFailure("RESOURCE_NOT_FOUND", ...)`。
5. **补 Python 有的外键兜底**：删产物撞 `fk_question_figure_references_artifact` 时映射成
   `RESOURCE_IN_USE` 而不是 500。
6. **`IN (:collection)` 绑定不可靠**：`referencedQuestionIds` 等查询用 `IN (:jobIds)`，Java 侧返回空，
   于是**产物引用保护完全没触发**（乙被误删）。仓库其它原生查询（如 `QuestionEditQueries`）一律手工拼
   `:artifact0,:artifact1` 标记，我照抄了 `IN (:list)` 的写法。统一改为逐项标记后引用保护生效。
   **这是本轮最关键的一处** —— 它静默失效，不报错，只是不拦。
7. **夹具**：共享题的两条关联原先都挂在 jobB 上，会让引用保护把它误判为「随本次删除消失」。
   改为各挂到它自己试卷的任务（`deletion_seed.py`）。
8. **测试顺序依赖**：`batchDeleteRequiresAdmin` 原用甲，而批删用例会真删甲 → 换用乙（引用保护会保住它）。
