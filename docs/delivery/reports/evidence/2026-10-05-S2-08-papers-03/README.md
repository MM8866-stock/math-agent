# S2-08 papers-03 试卷标准 PDF 证据

本目录记录 S2-08 第一个纵向切片（`GET /api/v1/papers/{id}/standard-pdf`）的红灯与绿灯原始输出。
所有命令都在独占的隔离 runtime（`backend-tests` profile）内运行，未接触日常数据面。

## 红灯

**前态**：Java 侧尚无该入口。为取真实红灯，把 `api/AssetController.java` 暂时移出构建（其余代码不变，
可正常编译），因此路由在 Java 侧不存在，而 Python 参考侧照常返回 200。

命令：`test_environment run -- java-test -Ppostgres-it -Dit.test=AssetHttpIT verify`
runner 按设计以 `TEST_DOCKER_COMMAND` 拒绝（`reports()` 要求 `code == 0`）；JUnit XML 由 worker 复制到
容器 `/tmp/java-it-reports`，在 `_quiesce` 重置 tmpfs 之前取出，即 `s208-red-failsafe.xml` /
`s208-red-failsafe.txt` / `s208-red-failsafe-summary.xml`。

```
Tests run: 5, Failures: 4, Errors: 0, Skipped: 0
  standardPdfMatchesPythonHeadersAndBytes  expected: <200> but was: <500>
  standardPdfRangeMatchesPython            expected: <206> but was: <500>
  standardPdfUnknownPaperIs404             port=18001 ... expected: <404> but was: <500>
  standardPdfWithoutFileIs404              （同上）
```

**红灯暴露的真实缺陷**：Java 对未匹配任何路由的请求返回 **500**，而 Python 返回 404
（`{"detail": "Not Found"}`）。原因是 `ApiErrors` 的兜底 `@ExceptionHandler(Exception.class)` 把 Spring 的
`NoResourceFoundException` 也吞成了内部错误。已补 `unmatchedRoute()` 处理器映射为 404 与
`{"detail": "Not Found"}`，并由新用例 `unknownRouteUnderPermittedPrefixMatchesPython` 固定。

## 绿灯

命令同上，退出码 0；完整工具输出见 `s208-green-run.json`：

```
tests 6  failures 0  errors 0  skipped 0
suites {'com.mathagent.backend.api.AssetHttpIT': {'errors': 0, 'failures': 0, 'skipped': 0, 'tests': 6}}
```

六个用例分别固定：状态、选定响应头（content-type / content-disposition / content-length / etag /
last-modified / accept-ranges）与 body sha256 与 Python 逐项相同；单区间 Range 的 206 与 content-range
一致；「试卷存在但没有标准文件」与「试卷不存在」两条不同消息的 404；缺 token 的 401；受保护前缀下未匹配
子路径的 404 形状。

## 已知分歧（已登记，未修）

**受保护前缀之外的未知路径**：Java 的安全链先于路由生效，`GET /api/v1/no-such-route` 返回 401；Python 按路由
鉴权，同一请求返回 404。这是两种鉴权模型的差异，不是本切片的入口行为。若要抹平需改动 Spring Security 的整体
放行策略，风险与收益不成比例，故登记而不改。本切片只固定了受保护前缀下的未匹配行为。

## 运行记录

| 项 | 值 |
| --- | --- |
| 红灯 runtime | `mathagent-test-2d64cfb38531`（已 `destroy`） |
| 绿灯 runtime | `mathagent-test-2e66c0b94e2b`（已 `destroy`） |
| schema head | `0037_model_usage_cost` |
| 夹具 | `papers-read-v2`（P1 关联固定 PDF，P2/P3 无） |
| 读取模式 | `NOFOLLOW_WALK`（宿主 macOS 不提供 `SecureDirectoryStream`，见 S2-08 计划里的平台偏差登记） |
