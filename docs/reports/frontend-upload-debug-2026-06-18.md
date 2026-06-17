# 前端上传交互排障记录

**日期**: 2026-06-18  
**范围**: `frontend/src/app/page.tsx`、`frontend/next.config.ts`、上传交互与本地开发联调  
**状态**: ✅ 已修复并完成浏览器级验证

---

## 问题现象

本轮前端上传区出现了两类直接影响联调的问题：

1. 点击“选择文件”按钮没有反应。
2. 点击“选择文件夹”按钮没有反应。
3. 浏览器控制台持续报错：
   - `WebSocket connection to 'ws://127.0.0.1:3000/_next/webpack-hmr?...' failed`

用户侧体感是：

- 上传区看起来可点，但按钮不稳定或完全失效。
- 控制台持续报 HMR WebSocket 错误，难以判断是功能问题还是开发环境问题。
- 不能只靠单元测试判断修复是否生效，必须做真实浏览器验证。

---

## 原因分析

### 1. “选择文件”按钮失效

上传页使用了 `react-dropzone`。此前实现混用了：

- 自己维护的隐藏 `input[type=file]`
- `ref.current.click()`
- dropzone 根节点点击逻辑

这会带来两个问题：

1. 上传大框点击、按钮点击、隐藏 input 点击三套逻辑互相叠加，事件边界不清晰。
2. “选择文件”按钮并没有稳定走 `react-dropzone` 官方推荐的 `open()` 路径，导致按钮点击在部分情况下不触发系统文件选择器。

### 2. “选择文件夹”按钮失效

目录选择本身仍需要依赖单独的隐藏 input（`webkitdirectory` / `directory`）。此前按钮行为和上传大框 click 冒泡混在一起，导致目录按钮点击可能被外层区域行为干扰。

### 3. HMR WebSocket 报错

本地服务实际通过 `127.0.0.1:3000` 访问，但 Next dev server 默认同时暴露 `localhost:3000`。开发模式下 HMR 对 origin 较敏感，未显式允许 `127.0.0.1` 时，会出现 `webpack-hmr` websocket 连接失败。

这类问题不一定影响业务请求，但会污染控制台，干扰联调判断。

---

## 修复方案

### 1. 统一文件选择入口

在 [`frontend/src/app/page.tsx`](/C:/Users/Meng/Documents/CodexProject/math-agent/frontend/src/app/page.tsx) 中：

- 去掉自管的 `fileInputRef`
- `useDropzone(...)` 改为使用返回的 `open()`
- 配置：
  - `noClick: true`
  - `noKeyboard: true`
- 上传大框点击时：
  - 若点击目标在按钮内，不触发外层选择逻辑
  - 否则调用 `open()`
- “选择文件”按钮点击时：
  - `event.stopPropagation()`
  - 调用 `open()`

这样文件选择只保留一条受控路径，减少事件重叠。

### 2. 独立保留目录选择 input

同文件中：

- 保留 `folderInputRef`
- “选择文件夹”按钮点击时：
  - `event.stopPropagation()`
  - `folderInputRef.current?.click()`
- 隐藏目录 input 使用：
  - `type="file"`
  - `multiple`
  - `webkitdirectory`
  - `directory`

这样目录选择和普通文件选择各走各的原生入口，不再互相干扰。

### 3. 隐藏 input 的视觉与交互隔离

dropzone 内部 input 显式增加：

- `className: "hidden"`
- `tabIndex: -1`

目的：

- 避免原生 `Choose File` 文案意外出现在页面上
- 避免隐藏 input 参与焦点和视觉反馈

### 4. 修复开发模式 origin 配置

在 [`frontend/next.config.ts`](/C:/Users/Meng/Documents/CodexProject/math-agent/frontend/next.config.ts) 中增加：

```ts
allowedDevOrigins: ["127.0.0.1", "localhost"]
```

用于兼容本地通过 `127.0.0.1` 和 `localhost` 两种地址访问前端时的 dev origin / HMR websocket 行为。

---

## 验证结果

### 1. 静态检查

已通过：

- `npm run lint`
- `npm test -- --run tests/unit/UploadPage.test.tsx tests/unit/FileUploader.test.tsx`

### 2. 浏览器级验证

新增 E2E：

- [`frontend/tests/e2e/upload-controls.spec.ts`](/C:/Users/Meng/Documents/CodexProject/math-agent/frontend/tests/e2e/upload-controls.spec.ts)

覆盖两条关键链路：

1. 点击“选择文件”后触发 `filechooser`，并成功把测试 PDF 加入页面列表。
2. 点击“选择文件夹”后触发目录选择器，并成功把目录中的多个测试文件加入页面列表。

实际执行命令：

```powershell
npx playwright test tests/e2e/upload-controls.spec.ts --project=chromium
```

结果：

- 2 个用例全部通过。

### 3. 控制台验证

在 `http://127.0.0.1:3000/` 打开页面后，针对 `webpack-hmr` / `WebSocket connection` 的错误日志进行了检查，修复后未再复现该报错。

---

## 结论

这次问题本质上分为两层：

1. **上传交互实现问题**：文件按钮、目录按钮、dropzone 根节点点击逻辑混杂，导致按钮触发不稳定。
2. **本地开发环境问题**：Next dev server 对 `127.0.0.1` 的 HMR origin 未显式放行，导致 websocket 报错。

最终修复后的状态是：

- “选择文件”可正常弹出系统文件选择器。
- “选择文件夹”可正常弹出系统目录选择器。
- 文件/目录选中后能进入上传工作台。
- `127.0.0.1:3000` 下未再复现 HMR websocket 报错。
- 已有可复用的浏览器级回归测试，后续再改上传区时可直接复跑。

---

## 相关提交

- `8bdabe2` 修复上传按钮并补充浏览器级测试

