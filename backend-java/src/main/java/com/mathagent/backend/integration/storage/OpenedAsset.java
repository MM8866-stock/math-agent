/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/integration/storage/OpenedAsset.java）。
 */
package com.mathagent.backend.integration.storage;

import java.io.IOException;
import java.io.InputStream;
import java.nio.channels.Channels;
import java.nio.channels.SeekableByteChannel;

/**
 * 已通过安全打开与大小/摘要核验的文件句柄，只能由 {@link AuthorizedAssetReader} 产出。
 *
 * <p>长度与摘要在打开时用同一个句柄算出并冻结，发送响应时不再重新读取路径 —— 因此授权之后替换路径不会改变已发送的字节。 句柄必须由调用方关闭，否则泄漏文件描述符。
 */
public final class OpenedAsset implements AutoCloseable {
  private final SeekableByteChannel channel;
  private final long length;
  private final String sha256;

  /** 只允许读取器在核验完成后构造。 */
  OpenedAsset(SeekableByteChannel channel, long length, String sha256) {
    this.channel = channel;
    this.length = length;
    this.sha256 = sha256;
  }

  /** 已核验的字节数。 */
  public long length() {
    return length;
  }

  /** 已核验的 sha256 十六进制摘要。 */
  public String sha256() {
    return sha256;
  }

  /** 从头开始读取已核验的字节；返回的流关闭时会一并关闭底层句柄。 */
  public InputStream stream() throws IOException {
    channel.position(0);
    return Channels.newInputStream(channel);
  }

  /** 释放句柄。 */
  @Override
  public void close() throws IOException {
    channel.close();
  }
}
