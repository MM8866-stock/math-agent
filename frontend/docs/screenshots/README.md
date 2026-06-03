# 前端页面截图

本目录不提交 PNG 等二进制截图文件，避免 PR 平台因二进制文件预览限制而创建失败。

如需重新生成截图，请在 `frontend` 目录启动本地服务后执行：

```bash
npm run dev
npx playwright screenshot http://localhost:3000 test-results/screenshots/upload-page.png
npx playwright screenshot http://localhost:3000/questions test-results/screenshots/questions-page.png
```

生成的截图会保存在 `frontend/test-results/screenshots/`，该目录已被 `.gitignore` 忽略，适合作为本地或 CI artifact 查看。
