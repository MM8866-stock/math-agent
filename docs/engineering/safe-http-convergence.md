# safe_http 与 model_providers 安全网络栈收敛说明

日期：2026-07-27

## 现状

- `app/services/safe_http.py`（约 140 行）提供通用 DNS 公网校验 + IP 钉死 HTTPS 传输。
  调用方：`pipeline/mineru_client.py`、`services/zjw/collector.py`。
- `app/services/settings/model_providers.py` 内另有约 250 行同构实现：
  `SystemProviderResolver` / `validate_provider_target` /
  `PinnedNetworkBackend` / `PinnedAsyncHTTPTransport`，**零 import safe_http**。

两套都做 SSRF 防护（拒绝私网/回环/链路本地等），但 model_providers 额外有：

1. **Clash fake-IP 检测 + Cloudflare DoH 回退**（本机代理环境常见）；
2. 错误类型是 `BusinessError`，不是 `ValueError`；
3. 每次请求新建 AsyncClient（无连接复用；与性能项相关）。

## 为何本轮未直接合并

- 安全代码合并必须保证行为不回退：尤其是 fake-IP → DoH 路径，
  若直接删掉 model_providers 副本，Mac 上开 Clash 的开发环境可能
  立刻无法测 embedding 连通性。
- 错误类型与调用约定不同，硬替换会牵动 settings API 的错误码契约
  与一批测试。
- 更合适的形状是：**safe_http 吸收可选 resolver 插件**（默认
  SystemPublicResolver；可选 ClashAwareResolver），model_providers
  只做 BusinessError 适配层。这是一次有设计面的改动，不宜与本轮
  其它性能/前端批次混在同一提交。

## 建议落地步骤（后续单独 PR）

1. 在 `safe_http` 增加 `ClashAwareResolver`（把 fake-IP 检测 + DoH 从
   model_providers 挪过来），`resolve_public_https_target` 接受任意
   `PublicResolver`。
2. 增加 `read_bounded_response` 公共工具（DoH / embed / collector 三处
   流式读上限逻辑收敛）。
3. model_providers 改为组合 safe_http，仅保留
   `ValueError → BusinessError` 适配与 provider 领域校验。
4. 测试：现有 mineru / zjw / provider 连通性测试 + 新增 fake-IP 回退用例。
5. 顺带：任务级复用 AsyncClient / DoH 结果 TTL 缓存（性能项）。

## 临时缓解

在收敛完成前，任何对公网 IP 校验、redirect 拒绝、钉死传输的修补，
**必须同步改 safe_http 与 model_providers 两处**，并在 PR 描述里点名。
