/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/integration/storage/AuthorizedAssetReader.java）。
 */
package com.mathagent.backend.integration.storage;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.channels.SeekableByteChannel;
import java.nio.file.DirectoryStream;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.SecureDirectoryStream;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.BasicFileAttributeView;
import java.nio.file.attribute.BasicFileAttributes;
import java.nio.file.attribute.FileTime;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.List;
import java.util.Set;

/**
 * 固定存储根下的安全读取器：只接受 {@link AuthorizedAsset}，逐段无跟随打开并核验大小与摘要。
 *
 * <p>不接受任意磁盘路径，也不做 {@code resolve} 之后普通 {@code open}（那会在检查与打开之间被符号链接替换）。两种打开方式：
 *
 * <ul>
 *   <li>{@link Mode#SECURE_DIRECTORY_STREAM}：平台提供 {@link SecureDirectoryStream}
 *       时，逐段用无跟随目录句柄下钻，最终条目用 {@code NOFOLLOW_LINKS} 取句柄 —— 检查与打开是同一个内核对象，没有替换窗口。
 *   <li>{@link Mode#NOFOLLOW_WALK}：平台不提供该能力时的退路。逐段 {@code NOFOLLOW_LINKS} 读属性确认是目录且不是符号链接，最终条目 用
 *       {@code NOFOLLOW_LINKS} 打开，随后仍从同一句柄核验大小与摘要。中间目录的检查与打开之间存在替换窗口，但替换后要么打开失败， 要么字节摘要不符而拒绝 ——
 *       不会送出未核验的字节。
 * </ul>
 *
 * <p>当前宿主（macOS + OpenJDK 21）落在第二种模式：JDK 的 {@code Files.newDirectoryStream} 仅在 {@code openat} 与
 * {@code O_NOFOLLOW} 都可用时才返回安全流，本机该能力位为 false。模式由 {@link #mode()} 如实暴露， 不静默降级，供验收证据记录。
 */
public class AuthorizedAssetReader {
  /** 实际生效的打开方式。 */
  public enum Mode {
    /** 平台提供 SecureDirectoryStream：逐段无跟随句柄。 */
    SECURE_DIRECTORY_STREAM,
    /** 平台不提供：逐段 NOFOLLOW 校验加同句柄摘要核验的退路。 */
    NOFOLLOW_WALK
  }

  /** 摘要与暂存都用固定缓冲，不把整个文件读进内存。 */
  private static final int BUFFER_BYTES = 64 * 1024;

  private final Path root;
  private Mode mode;

  /** 绑定存储根；根目录在构造时固定，运行期不接受替换。 */
  public AuthorizedAssetReader(Path root) {
    this.root = root.toAbsolutePath().normalize();
  }

  /** 当前实际生效的打开方式；首次调用时探测并缓存。 */
  public synchronized Mode mode() {
    if (mode == null) mode = detectMode();
    return mode;
  }

  /** 打开并核验资产；失败一律抛出，绝不返回未核验的字节。 */
  public OpenedAsset open(AuthorizedAsset asset) throws StorageAccessException {
    List<String> segments = segments(asset.storageKey());
    try {
      return mode() == Mode.SECURE_DIRECTORY_STREAM
          ? openSecure(segments, asset)
          : openNoFollowWalk(segments, asset);
    } catch (StorageAccessException error) {
      throw error;
    } catch (IOException error) {
      // 目标缺失、被换成符号链接、不是普通文件或不可读都收敛成同一种拒绝，不泄露根外信息。
      throw new NotFound();
    }
  }

  /** 探测平台是否真的提供安全目录流：只有根目录本身可枚举时才算具备。 */
  private Mode detectMode() {
    try (DirectoryStream<Path> stream = Files.newDirectoryStream(root)) {
      return stream instanceof SecureDirectoryStream
          ? Mode.SECURE_DIRECTORY_STREAM
          : Mode.NOFOLLOW_WALK;
    } catch (IOException error) {
      return Mode.NOFOLLOW_WALK;
    }
  }

  /** 把存储键拆成不含空段、点段与根前缀的路径段；任何可疑形态直接拒绝。 */
  private static List<String> segments(String storageKey) throws NotFound {
    if (storageKey == null || storageKey.isEmpty()) throw new NotFound();
    if (storageKey.startsWith("/") || storageKey.endsWith("/")) throw new NotFound();
    List<String> parts = new ArrayList<>();
    for (String part : storageKey.split("/", -1)) {
      if (part.isEmpty() || ".".equals(part) || "..".equals(part)) throw new NotFound();
      parts.add(part);
    }
    if (parts.isEmpty()) throw new NotFound();
    return parts;
  }

  /** 安全目录流模式：逐段持有目录句柄下钻，最终条目用无跟随句柄打开。 */
  private OpenedAsset openSecure(List<String> segments, AuthorizedAsset asset)
      throws StorageAccessException, IOException {
    DirectoryStream<Path> opened = Files.newDirectoryStream(root);
    if (!(opened instanceof SecureDirectoryStream<Path> secure)) {
      opened.close();
      throw new Unsupported();
    }
    List<SecureDirectoryStream<Path>> chain = new ArrayList<>();
    chain.add(secure);
    try {
      for (int index = 0; index < segments.size() - 1; index++) {
        SecureDirectoryStream<Path> child =
            chain
                .get(chain.size() - 1)
                .newDirectoryStream(Path.of(segments.get(index)), LinkOption.NOFOLLOW_LINKS);
        chain.add(child);
      }
      Path name = Path.of(segments.get(segments.size() - 1));
      SecureDirectoryStream<Path> parent = chain.get(chain.size() - 1);
      BasicFileAttributes attributes =
          parent
              .getFileAttributeView(name, BasicFileAttributeView.class, LinkOption.NOFOLLOW_LINKS)
              .readAttributes();
      SeekableByteChannel channel =
          parent.newByteChannel(name, Set.of(StandardOpenOption.READ, LinkOption.NOFOLLOW_LINKS));
      return verify(channel, asset, attributes.lastModifiedTime());
    } finally {
      // 句柄链从内到外释放；最终文件句柄已交给 OpenedAsset，这里只关目录。
      for (int index = chain.size() - 1; index >= 0; index--) {
        chain.get(index).close();
      }
    }
  }

  /** 退路模式：逐段无跟随校验后下钻，最终条目无跟随打开。 */
  private OpenedAsset openNoFollowWalk(List<String> segments, AuthorizedAsset asset)
      throws StorageAccessException, IOException {
    Path current = root;
    for (int index = 0; index < segments.size() - 1; index++) {
      current = current.resolve(segments.get(index));
      BasicFileAttributes attributes =
          Files.readAttributes(current, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
      if (!attributes.isDirectory()) throw new NotFound();
    }
    Path target = current.resolve(segments.get(segments.size() - 1));
    BasicFileAttributes attributes =
        Files.readAttributes(target, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
    SeekableByteChannel channel =
        Files.newByteChannel(target, Set.of(StandardOpenOption.READ, LinkOption.NOFOLLOW_LINKS));
    return verify(channel, asset, attributes.lastModifiedTime());
  }

  /** 从已打开的同一句柄核验大小与摘要；任何不符都先关句柄再拒绝。 */
  private static OpenedAsset verify(
      SeekableByteChannel channel, AuthorizedAsset asset, FileTime lastModified)
      throws StorageAccessException, IOException {
    long length = channel.size();
    String digest = digest(channel);
    boolean sizeMismatch = asset.expectedSize() != null && asset.expectedSize() != length;
    boolean digestMismatch =
        asset.expectedSha256() != null && !asset.expectedSha256().equalsIgnoreCase(digest);
    if (sizeMismatch || digestMismatch) {
      channel.close();
      throw new Mismatch();
    }
    return new OpenedAsset(channel, length, digest, lastModified);
  }

  /** 双遍同句柄：有界缓冲读完整文件算摘要，读完把位置复位到 0。 */
  private static String digest(SeekableByteChannel channel) throws IOException {
    MessageDigest digest;
    try {
      digest = MessageDigest.getInstance("SHA-256");
    } catch (NoSuchAlgorithmException error) {
      throw new IllegalStateException(error);
    }
    channel.position(0);
    ByteBuffer buffer = ByteBuffer.allocate(BUFFER_BYTES);
    while (true) {
      buffer.clear();
      int read = channel.read(buffer);
      if (read < 0) break;
      buffer.flip();
      digest.update(buffer);
    }
    channel.position(0);
    return HexFormat.of().formatHex(digest.digest());
  }

  /** 资产不可读或不可信时的统一失败类型；调用方按具体子类映射 HTTP 状态。 */
  public static class StorageAccessException extends Exception {
    /** 记录面向调用方的稳定原因。 */
    public StorageAccessException(String message) {
      super(message);
    }
  }

  /** 路径越界、目标缺失或不是普通文件 —— 对外表现为 404。 */
  public static final class NotFound extends StorageAccessException {
    /** 固定原因，不泄露根外路径。 */
    public NotFound() {
      super("asset not found");
    }
  }

  /** 大小或摘要与授权时记录的不一致 —— 对外表现为 409。 */
  public static final class Mismatch extends StorageAccessException {
    /** 固定原因，不泄露实际摘要。 */
    public Mismatch() {
      super("asset content mismatch");
    }
  }

  /** 运行平台不具备安全打开能力：失败关闭，不降级为普通读取。 */
  public static final class Unsupported extends StorageAccessException {
    /** 固定原因。 */
    public Unsupported() {
      super("secure directory stream unavailable");
    }
  }
}
