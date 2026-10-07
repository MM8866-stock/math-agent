/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/integration/storage/AuthorizedAsset.java）。
 */
package com.mathagent.backend.integration.storage;

/**
 * 一次资产读取的授权结果：只描述「读什么」与「预期是什么」，不含任何客户端路径。
 *
 * <p>{@code storageKey} 必须来自数据库列（相对存储根的路径），绝不允许由请求参数拼出。读取器只接受本类型， 因此调用方无法把任意磁盘路径递给它。
 *
 * <p>{@code expectedSize} 与 {@code expectedSha256} 为 null 表示该入口不做该项校验；非 null 时读取器必须在发送任何字节之前
 * 用同一句柄核验，不一致按版本冲突处理。
 *
 * @param storageKey 数据库里的相对存储键
 * @param mimeType 响应 Content-Type
 * @param expectedSize 预期字节数，null 表示不校验
 * @param expectedSha256 预期 sha256 十六进制摘要，null 表示不校验
 * @param displayFilename 响应 Content-Disposition 里的文件名
 */
public record AuthorizedAsset(
    String storageKey,
    String mimeType,
    Long expectedSize,
    String expectedSha256,
    String displayFilename) {}
