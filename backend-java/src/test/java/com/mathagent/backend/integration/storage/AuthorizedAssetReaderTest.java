/**
 * 模块职责：Java
 * 后端自动化测试（backend-java/src/test/java/com/mathagent/backend/integration/storage/AuthorizedAssetReaderTest.java）。
 */
package com.mathagent.backend.integration.storage;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.DirectoryStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.SecureDirectoryStream;
import java.security.MessageDigest;
import java.util.HexFormat;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

/**
 * S2-08 安全读取器的本地行为：固定根之外一个字节都不得返回。
 *
 * <p>所有反例都断言「抛错」而不是「返回空」，因为静默返回空会让调用方发出 200 空体。根外秘密的字节内容在正例里用于 反向确认：任何一条拒绝路径若真的读到了秘密，下面的字节比较会失败。
 */
class AuthorizedAssetReaderTest {
  private static final String SECRET = "TOP-SECRET-BYTES";

  @TempDir Path scratch;

  /** 固定存储根：只有它下面的普通文件可读。 */
  private Path root;

  /** 根外的秘密文件，作为所有逃逸反例的目标。 */
  private Path secret;

  private String secretSha;

  private AuthorizedAssetReader reader;

  @BeforeEach
  void setUp() throws IOException {
    root = Files.createDirectories(scratch.resolve("root"));
    secret = Files.writeString(scratch.resolve("secret.txt"), SECRET);
    secretSha = sha256(SECRET);
    reader = new AuthorizedAssetReader(root);
  }

  @Test
  void reportsTheModeThePlatformActuallyProvides() throws IOException {
    // 读取器必须如实暴露实际生效的打开方式，供验收证据记录，不得静默降级。
    boolean platformProvidesSecure;
    try (DirectoryStream<Path> stream = Files.newDirectoryStream(root)) {
      platformProvidesSecure = stream instanceof SecureDirectoryStream;
    }
    assertEquals(
        platformProvidesSecure
            ? AuthorizedAssetReader.Mode.SECURE_DIRECTORY_STREAM
            : AuthorizedAssetReader.Mode.NOFOLLOW_WALK,
        reader.mode());
  }

  @Test
  void opensRegularFileAndReportsLengthAndDigest() throws Exception {
    byte[] content = "PDF-BYTES-EXAMPLE".getBytes(StandardCharsets.UTF_8);
    Files.write(root.resolve("asset.pdf"), content);
    var asset =
        new AuthorizedAsset(
            "asset.pdf", "application/pdf", (long) content.length, sha256(content), "卷.pdf");

    try (OpenedAsset opened = reader.open(asset)) {
      assertEquals(content.length, opened.length());
      assertEquals(sha256(content), opened.sha256());
      try (InputStream stream = opened.stream()) {
        assertArrayEquals(content, stream.readAllBytes());
      }
    }
  }

  @Test
  void opensNestedRelativeKey() throws Exception {
    Files.createDirectories(root.resolve("imports").resolve("2026"));
    byte[] content = "NESTED".getBytes(StandardCharsets.UTF_8);
    Files.write(root.resolve("imports").resolve("2026").resolve("a.png"), content);
    var asset =
        new AuthorizedAsset(
            "imports/2026/a.png", "image/png", (long) content.length, sha256(content), "a.png");

    try (OpenedAsset opened = reader.open(asset)) {
      try (InputStream stream = opened.stream()) {
        assertArrayEquals(content, stream.readAllBytes());
      }
    }
  }

  @Test
  void rejectsParentTraversal() {
    assertThrows(
        AuthorizedAssetReader.NotFound.class,
        () -> reader.open(new AuthorizedAsset("../secret.txt", "text/plain", null, null, "s")));
  }

  @Test
  void rejectsTraversalHiddenInTheMiddleOfAKey() {
    assertThrows(
        AuthorizedAssetReader.NotFound.class,
        () ->
            reader.open(new AuthorizedAsset("a/../../secret.txt", "text/plain", null, null, "s")));
  }

  @Test
  void rejectsAbsoluteKey() {
    assertThrows(
        AuthorizedAssetReader.NotFound.class,
        () -> reader.open(new AuthorizedAsset(secret.toString(), "text/plain", null, null, "s")));
    assertThrows(
        AuthorizedAssetReader.NotFound.class,
        () -> reader.open(new AuthorizedAsset("/etc/passwd", "text/plain", null, null, "s")));
  }

  @Test
  void rejectsEncodedTraversalWithoutDecodingIt() {
    // 存储键来自数据库，读取器不得做 URL 解码；编码串只能被当成字面文件名而找不到。
    assertThrows(
        AuthorizedAssetReader.NotFound.class,
        () -> reader.open(new AuthorizedAsset("%2e%2e/secret.txt", "text/plain", null, null, "s")));
    assertThrows(
        AuthorizedAssetReader.NotFound.class,
        () -> reader.open(new AuthorizedAsset("..%2fsecret.txt", "text/plain", null, null, "s")));
  }

  @Test
  void rejectsSymlinkedIntermediateDirectory() throws IOException {
    Files.createSymbolicLink(root.resolve("link"), scratch);
    assertThrows(
        AuthorizedAssetReader.NotFound.class,
        () -> reader.open(new AuthorizedAsset("link/secret.txt", "text/plain", null, null, "s")));
  }

  @Test
  void rejectsSymlinkedFinalEntry() throws IOException {
    Files.createSymbolicLink(root.resolve("alias.txt"), secret);
    assertThrows(
        AuthorizedAssetReader.NotFound.class,
        () -> reader.open(new AuthorizedAsset("alias.txt", "text/plain", null, null, "s")));
  }

  @Test
  void rejectsNonRegularFile() throws IOException {
    Files.createDirectories(root.resolve("adir"));
    assertThrows(
        AuthorizedAssetReader.NotFound.class,
        () -> reader.open(new AuthorizedAsset("adir", "text/plain", null, null, "s")));
  }

  @Test
  void rejectsEmptyAndDotSegments() {
    assertThrows(
        AuthorizedAssetReader.NotFound.class,
        () -> reader.open(new AuthorizedAsset("", "text/plain", null, null, "s")));
    assertThrows(
        AuthorizedAssetReader.NotFound.class,
        () -> reader.open(new AuthorizedAsset(".", "text/plain", null, null, "s")));
    assertThrows(
        AuthorizedAssetReader.NotFound.class,
        () -> reader.open(new AuthorizedAsset("a//b.txt", "text/plain", null, null, "s")));
  }

  @Test
  void doesNotReturnSecretWhenFinalEntryIsSwappedForASymlink() throws Exception {
    Path target = root.resolve("asset.bin");
    byte[] content = "ORIGINAL".getBytes(StandardCharsets.UTF_8);
    Files.write(target, content);
    var asset =
        new AuthorizedAsset(
            "asset.bin",
            "application/octet-stream",
            (long) content.length,
            sha256(content),
            "asset.bin");

    // 授权之后、打开之前把最终路径换成指向根外秘密的符号链接。
    Files.delete(target);
    Files.createSymbolicLink(target, secret);

    assertThrows(AuthorizedAssetReader.NotFound.class, () -> reader.open(asset));
  }

  @Test
  void doesNotReturnSecretWhenIntermediateDirectoryIsSwappedForASymlink() throws Exception {
    Files.createDirectories(root.resolve("dir"));
    Path target = root.resolve("dir").resolve("asset.bin");
    byte[] content = "ORIGINAL".getBytes(StandardCharsets.UTF_8);
    Files.write(target, content);
    var asset =
        new AuthorizedAsset(
            "dir/asset.bin",
            "application/octet-stream",
            (long) content.length,
            sha256(content),
            "asset.bin");

    // 授权之后把中间目录整体换成指向根外的符号链接。
    Files.delete(target);
    Files.delete(root.resolve("dir"));
    Files.createSymbolicLink(root.resolve("dir"), scratch);

    assertThrows(AuthorizedAssetReader.NotFound.class, () -> reader.open(asset));
  }

  @Test
  void reportsMismatchWhenSizeDiffers() throws IOException {
    byte[] content = "REAL-BYTES".getBytes(StandardCharsets.UTF_8);
    Files.write(root.resolve("asset.bin"), content);
    var asset =
        new AuthorizedAsset(
            "asset.bin", "application/octet-stream", (long) content.length + 1, null, "a.bin");

    assertThrows(AuthorizedAssetReader.Mismatch.class, () -> reader.open(asset));
  }

  @Test
  void reportsMismatchWhenDigestDiffers() throws IOException {
    byte[] content = "REAL-BYTES".getBytes(StandardCharsets.UTF_8);
    Files.write(root.resolve("asset.bin"), content);
    var asset =
        new AuthorizedAsset(
            "asset.bin", "application/octet-stream", (long) content.length, secretSha, "a.bin");

    assertThrows(AuthorizedAssetReader.Mismatch.class, () -> reader.open(asset));
  }

  @Test
  void reportsMismatchWhenTamperedBytesKeepTheSameLength() throws IOException {
    // 长度相同但字节被篡改：只比长度不足以发现，必须真的算摘要。
    byte[] original = "ORIGINAL".getBytes(StandardCharsets.UTF_8);
    byte[] tampered = "TAMPERED".getBytes(StandardCharsets.UTF_8);
    assertEquals(original.length, tampered.length);
    Files.write(root.resolve("asset.bin"), tampered);
    var asset =
        new AuthorizedAsset(
            "asset.bin",
            "application/octet-stream",
            (long) original.length,
            sha256(original),
            "asset.bin");

    assertThrows(AuthorizedAssetReader.Mismatch.class, () -> reader.open(asset));
  }

  @Test
  void rejectedPathsNeverExposeSecretBytes() {
    var asset = new AuthorizedAsset("../secret.txt", "text/plain", null, null, "s");
    var error =
        assertThrows(AuthorizedAssetReader.StorageAccessException.class, () -> reader.open(asset));
    assertTrue(error.getMessage() == null || !error.getMessage().contains(SECRET));
  }

  private static String sha256(byte[] content) {
    try {
      return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(content));
    } catch (Exception error) {
      throw new IllegalStateException(error);
    }
  }

  private static String sha256(String content) {
    return sha256(content.getBytes(StandardCharsets.UTF_8));
  }
}
