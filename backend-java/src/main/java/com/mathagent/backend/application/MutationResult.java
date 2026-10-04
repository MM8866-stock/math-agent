/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/MutationResult.java）。
 */
package com.mathagent.backend.application;

/**
 * 写操作的同步结果：新值，以及「题目向量内容是否发生变化」这一事实。
 *
 * <p>本阶段只表达事实，不代表任何任务已入队。阶段 3 才把 durable intent 接进同一个事务；在此之前 不得用 {@code queued=true} 之类的空壳冒充异步已闭环。
 */
public record MutationResult<T>(T value, boolean vectorContentChanged) {}
