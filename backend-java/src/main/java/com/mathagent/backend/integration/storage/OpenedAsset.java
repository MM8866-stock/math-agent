/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/integration/storage/OpenedAsset.java）。
 */
package com.mathagent.backend.integration.storage;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.ByteBuffer;
import java.nio.channels.Channels;
import java.nio.channels.SeekableByteChannel;
import java.nio.file.attribute.FileTime;

/**
 * 已通过安全打开与大小/摘要核验的文件句柄，只能由 {@link AuthorizedAssetReader} 产出。
 *
 * <p>长度、摘要与修改时间都在打开时用同一个句柄算出并冻结，发送响应时不再重新读取路径 —— 因此授权之后替换路径不会改变已发送的字节。 句柄必须由调用方关闭，否则泄漏文件描述符。
 */
public final class OpenedAsset implements AutoCloseable {
  /** 发送缓冲固定大小，不把整个文件读进内存。 */
  private static final int TRANSFER_BYTES = 64 * 1024;

  private final SeekableByteChannel channel;
  private final long length;
  private final String sha256;
  private final FileTime lastModified;

  /** 只允许读取器在核验完成后构造。 */
  OpenedAsset(SeekableByteChannel channel, long length, String sha256, FileTime lastModified) {
    this.channel = channel;
    this.length = length;
    this.sha256 = sha256;
    this.lastModified = lastModified;
  }

  /** 已核验的字节数。 */
  public long length() {
    return length;
  }

  /** 已核验的 sha256 十六进制摘要。 */
  public String sha256() {
    return sha256;
  }

  /** 打开时读到的文件修改时间；ETag 与 Last-Modified 都由它与长度派生。 */
  public FileTime lastModified() {
    return lastModified;
  }

  /** 读取开头的若干字节用于魔数判定；不关闭句柄，读完把位置复位。 */
  public byte[] head(int count) throws IOException {
    channel.position(0);
    java.nio.ByteBuffer buffer = java.nio.ByteBuffer.allocate(count);
    while (buffer.hasRemaining()) {
      if (channel.read(buffer) < 0) break;
    }
    channel.position(0);
    byte[] read = new byte[buffer.position()];
    buffer.flip();
    buffer.get(read);
    return read;
  }

  /** 从头开始读取已核验的字节；返回的流关闭时会一并关闭底层句柄。 */
  public InputStream stream() throws IOException {
    channel.position(0);
    return Channels.newInputStream(channel);
  }

  /**
   * 从 {@code from} 起把 {@code count} 个字节写进输出流；定位与读取都发生在同一个已核验句柄上。
   *
   * <p>区间读取不能走「重新打开路径」—— 那会在授权之后被替换掉；这里只在已核验的句柄上移动读写位置。
   */
  public void transferRange(long from, long count, OutputStream output) throws IOException {
    if (count <= 0) return;
    channel.position(from);
    ByteBuffer buffer = ByteBuffer.allocate(TRANSFER_BYTES);
    long remaining = count;
    while (remaining > 0) {
      buffer.clear();
      buffer.limit((int) Math.min(TRANSFER_BYTES, remaining));
      int read = channel.read(buffer);
      if (read < 0) break;
      output.write(buffer.array(), 0, read);
      remaining -= read;
    }
  }

  /** 释放句柄。 */
  @Override
  public void close() throws IOException {
    channel.close();
  }
}
