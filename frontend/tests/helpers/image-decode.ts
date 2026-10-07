// 模块职责：前端测试辅助（frontend/tests/helpers/image-decode.ts）。
//
// 让测试环境表现得像“浏览器确认这张图解不出来”，确认材料、候选补图与批量通过共用同一条解码门禁。

/** 把 Image.prototype.decode 换成必然失败的实现；调用方负责在结束后恢复。 */
export function installFailedImageDecode() {
  Object.defineProperty(window.Image.prototype, 'decode', {
    configurable: true,
    value: () => Promise.reject(new Error('image decode failed')),
  })
}

/** 移除测试注入的 decode，交还给 jsdom 原生实现。 */
export function restoreImageDecode() {
  delete (window.Image.prototype as { decode?: unknown }).decode
}
