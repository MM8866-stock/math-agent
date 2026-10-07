/**
 * 模块职责：Java 后端迁移实现（backend-java/src/test/java/com/mathagent/backend/security/FernetTokenTest.java）。
 */
package com.mathagent.backend.security;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.Base64;
import org.junit.jupiter.api.Test;

/**
 * Fernet 与 Python 的互通，用 {@code fernet-vectors.json} 的黄金向量判定。
 *
 * <p>向量由 {@code tools/migration_parity/fixtures/build_fernet_vectors.py} 生成，密钥、IV 与 时间戳全部固定，因此「Java
 * 自己和自己对得上」不算通过 —— 必须与 Python 的字节完全一致。
 */
class FernetTokenTest {
  private static final ObjectMapper JSON = new ObjectMapper();

  private static JsonNode vectors() throws IOException {
    try (InputStream stream = FernetTokenTest.class.getResourceAsStream("/fernet-vectors.json")) {
      assertTrue(stream != null, "fernet-vectors.json 必须在测试类路径上");
      return JSON.readTree(stream);
    }
  }

  private static byte[] key(JsonNode vectors, String name) {
    return Base64.getUrlDecoder().decode(vectors.get(name).asText());
  }

  @Test
  void deterministicEncryptionMatchesPythonByteForByte() throws Exception {
    JsonNode vectors = vectors();
    byte[] current = key(vectors, "key_current");
    byte[] iv = Base64.getUrlDecoder().decode(vectors.get("fixed_iv").asText());
    long timestamp = vectors.get("fixed_timestamp").asLong();
    assertTrue(vectors.get("encrypt").size() > 0);
    for (JsonNode vector : vectors.get("encrypt")) {
      byte[] token =
          FernetToken.encryptAtTime(
              current,
              vector.get("plaintext").asText().getBytes(StandardCharsets.UTF_8),
              timestamp,
              iv);
      assertEquals(
          vector.get("token").asText(),
          new String(token, StandardCharsets.UTF_8),
          vector.get("name").asText());
    }
  }

  @Test
  void decryptsTokensWrittenByPython() throws Exception {
    JsonNode vectors = vectors();
    assertTrue(vectors.get("decrypt").size() > 0);
    for (JsonNode vector : vectors.get("decrypt")) {
      byte[] selected = key(vectors, "key_" + vector.get("key").asText());
      byte[] plaintext =
          FernetToken.decrypt(
              selected, vector.get("token").asText().getBytes(StandardCharsets.UTF_8));
      assertEquals(
          vector.get("plaintext").asText(),
          new String(plaintext, StandardCharsets.UTF_8),
          vector.get("name").asText());
    }
  }

  @Test
  void rejectsMalformedTokensLikePython() throws Exception {
    JsonNode vectors = vectors();
    assertTrue(vectors.get("invalid").size() > 0);
    for (JsonNode vector : vectors.get("invalid")) {
      byte[] selected = key(vectors, "key_" + vector.get("key").asText());
      assertThrows(
          FernetToken.InvalidToken.class,
          () ->
              FernetToken.decrypt(
                  selected, vector.get("token").asText().getBytes(StandardCharsets.UTF_8)),
          vector.get("name").asText());
    }
  }

  @Test
  void roundTripsItsOwnTokens() throws Exception {
    byte[] current = key(vectors(), "key_current");
    for (String plaintext : new String[] {"", "{}", "中文值 🙂", "a".repeat(4096)}) {
      byte[] token = FernetToken.encrypt(current, plaintext.getBytes(StandardCharsets.UTF_8));
      assertArrayEquals(
          plaintext.getBytes(StandardCharsets.UTF_8), FernetToken.decrypt(current, token));
    }
  }

  @Test
  void parsesOnlyThirtyTwoByteKeys() throws Exception {
    JsonNode vectors = vectors();
    assertEquals(32, FernetToken.parseKey(vectors.get("key_current").asText()).length);
    // Python 对「只有空白」与「长度不对」都判配置错误；这里逐项对齐。
    for (String bad : new String[] {"", "   ", "zzzz", "AAAA", "not-a-fernet-key"}) {
      assertThrows(FernetToken.InvalidKey.class, () -> FernetToken.parseKey(bad), bad);
    }
    assertThrows(FernetToken.InvalidKey.class, () -> FernetToken.parseKey(null));
  }

  @Test
  void acceptsKeysPythonAccepts() throws Exception {
    JsonNode vectors = vectors();
    String proper = vectors.get("key_current").asText();
    // Python 的 urlsafe_b64decode 会忽略空白并接受两种字母表，这几种写法在 Python 侧同样可用。
    for (String shape :
        new String[] {
          " " + proper,
          proper + "\n",
          proper.substring(0, 10) + " " + proper.substring(10),
          proper.replace('-', '+').replace('_', '/')
        }) {
      assertEquals(32, FernetToken.parseKey(shape).length, shape);
    }
  }

  @Test
  void encryptedTokensCarryTheFernetVersionByte() throws Exception {
    byte[] token = FernetToken.encrypt(key(vectors(), "key_current"), new byte[0]);
    byte[] raw = Base64.getUrlDecoder().decode(token);
    assertEquals(0x80, raw[0] & 0xFF);
    // 版本(1) + 时间戳(8) + IV(16) + 一个密文块(16) + HMAC(32)
    assertEquals(73, raw.length);
  }
}
