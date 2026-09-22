# 质量规范

> 本文说明前端开发的代码质量约定。

---

## 概览

<!--
在此记录项目的代码质量约定。

需要说明：
- 哪些模式是禁止的？
- 项目执行哪些 lint 规则？
- 有哪些验证要求？
- 代码审查遵循什么标准？
-->

（待项目补充）

---

## 禁止模式

<!-- 记录不得使用的模式及其原因 -->

（待项目补充）

---

## 必须遵循的约定

<!-- 始终必须采用的实现模式 -->

### React 副作用中的状态更新

本项目的 React 静态检查强制执行 `react-hooks/set-state-in-effect`。不要只为了从组件属性或其他状态推导、重置本地界面状态，就在副作用主体中同步调用状态更新函数。应把重置逻辑放在触发状态转换的用户事件或异步加载器中；副作用只应在异步回调或订阅回调中更新状态。

错误写法：

```tsx
useEffect(() => {
  setLoading(true)
  setError(null)
  void loadData(id).then(setData)
}, [id])
```

正确写法：

```tsx
function handleSelect(id: string) {
  setData(null)
  setError(null)
  void selectItem(id)
}

useEffect(() => {
  let canceled = false
  void loadData(id)
    .then((data) => {
      if (!canceled) setData(data)
    })
    .catch((error) => {
      if (!canceled) setError(error.message)
    })
  return () => {
    canceled = true
  }
}, [id])
```

---

## 验证要求

<!-- 说明预期的验证范围 -->

（待项目补充）

---

## 代码审查清单

<!-- 说明审查者需要检查的内容 -->

（待项目补充）
