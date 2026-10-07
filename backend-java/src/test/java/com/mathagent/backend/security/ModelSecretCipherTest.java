/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/test/java/com/mathagent/backend/security/ModelSecretCipherTest.java）。
 */
package com.mathagent.backend.security;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.Map;
import org.junit.jupiter.api.Test;

/**
 * 密钥轮换、失败语义与展示掩码的契约，同样以 Python 生成的黄金向量为准。
 *
 * <p>重点在两处容易做错的地方：历史密钥解出来的结果必须标 {@code needsRotation}，而 密钥配置问题（{@code
 * ConfigurationError}）与数据解不开（{@code DecryptionError}）必须是两种错误 —— 前者是部署问题，后者是数据问题，混用会让排障走错方向。
 */
class ModelSecretCipherTest {
  private static final ObjectMapper JSON = new ObjectMapper();

  private static JsonNode vectors() throws IOException {
    try (InputStream stream =
        ModelSecretCipherTest.class.getResourceAsStream("/fernet-vectors.json")) {
      assertTrue(stream != null, "fernet-vectors.json 必须在测试类路径上");
      return JSON.readTree(stream);
    }
  }

  private static byte[] token(JsonNode vector) {
    return vector.get("token").asText().getBytes(StandardCharsets.UTF_8);
  }

  /** 只有当前密钥的密码器。 */
  private static ModelSecretCipher currentOnly() throws IOException {
    return new ModelSecretCipher(vectors().get("key_current").asText(), "[]");
  }

  /** 当前密钥 + 一把历史密钥的密码器，覆盖轮换路径。 */
  private static ModelSecretCipher withPrevious() throws IOException {
    JsonNode data = vectors();
    String previous = JSON.createArrayNode().add(data.get("key_previous").asText()).toString();
    return new ModelSecretCipher(data.get("key_current").asText(), previous);
  }

  @Test
  void decryptsCurrentKeyTokensWithoutRotation() throws Exception {
    ModelSecretCipher cipher = withPrevious();
    int checked = 0;
    for (JsonNode vector : vectors().get("decrypt")) {
      if (!"current".equals(vector.get("key").asText())) continue;
      var decrypted = cipher.decryptWithRotation(token(vector));
      assertFalse(decrypted.needsRotation(), vector.get("name").asText());
      assertEquals(
          vector.get("plaintext").asText(),
          new String(decrypted.bytes(), StandardCharsets.UTF_8),
          vector.get("name").asText());
      checked++;
    }
    assertTrue(checked > 0, "向量里必须有当前密钥的样本");
  }

  @Test
  void decryptsPreviousKeyTokensAndFlagsRotation() throws Exception {
    ModelSecretCipher cipher = withPrevious();
    int checked = 0;
    for (JsonNode vector : vectors().get("decrypt")) {
      if (!"previous".equals(vector.get("key").asText())) continue;
      var decrypted = cipher.decryptWithRotation(token(vector));
      assertTrue(decrypted.needsRotation(), vector.get("name").asText());
      assertEquals(
          vector.get("plaintext").asText(),
          new String(decrypted.bytes(), StandardCharsets.UTF_8),
          vector.get("name").asText());
      checked++;
    }
    assertTrue(checked > 0, "向量里必须有历史密钥的样本");
  }

  @Test
  void blankCurrentKeyFailsOnlyWhenUsed() throws Exception {
    // Python 只在生产环境把「未配置」当启动错误，开发环境推迟到首次解密。
    ModelSecretCipher cipher = new ModelSecretCipher("", "[]");
    var error =
        assertThrows(
            ModelSecretCipher.ConfigurationError.class,
            () -> cipher.decryptWithRotation(token(vectors().get("decrypt").get(0))));
    assertTrue(error.getMessage().contains("MODEL_SECRET_ENCRYPTION_KEY"));
  }

  @Test
  void invalidCurrentKeyFailsFast() throws Exception {
    assertThrows(
        ModelSecretCipher.ConfigurationError.class, () -> new ModelSecretCipher("not-a-key", "[]"));
    assertThrows(
        ModelSecretCipher.ConfigurationError.class,
        () -> new ModelSecretCipher("   ", "[]").decryptWithRotation(new byte[] {1}));
  }

  @Test
  void invalidPreviousKeysFailFast() throws Exception {
    String current = vectors().get("key_current").asText();
    for (String previous : new String[] {"not json", "{\"a\":1}", "[1]", "[\"zzzz\"]"}) {
      assertThrows(
          ModelSecretCipher.ConfigurationError.class,
          () -> new ModelSecretCipher(current, previous),
          previous);
    }
    // 空白与空数组是合法的「没有历史密钥」。
    new ModelSecretCipher(current, "");
    new ModelSecretCipher(current, "[]");
  }

  @Test
  void reportsDecryptionErrorWhenNoConfiguredKeyFits() throws Exception {
    JsonNode found = null;
    for (JsonNode candidate : vectors().get("invalid")) {
      if ("wrong_key".equals(candidate.get("name").asText())) found = candidate;
    }
    assertTrue(found != null, "向量里必须有 wrong_key 样本");
    byte[] wrongKeyToken = token(found);
    // wrong_key 是用当前密钥写出的合法密文。把它交给「只认历史密钥」的密码器，正是轮换丢了
    // 旧密钥的场景：结构合法、认证也过不去，属于数据问题而非配置问题。
    ModelSecretCipher rotatedAway =
        new ModelSecretCipher(vectors().get("key_previous").asText(), "[]");
    assertThrows(
        ModelSecretCipher.DecryptionError.class,
        () -> rotatedAway.decryptWithRotation(wrongKeyToken));
  }

  @Test
  void providerHeaderProjectionMatchesPython() throws Exception {
    ModelSecretCipher cipher = withPrevious();
    for (JsonNode vector : vectors().get("headers")) {
      Map<String, String> expected = new LinkedHashMap<>();
      vector
          .get("expected")
          .fields()
          .forEachRemaining(entry -> expected.put(entry.getKey(), entry.getValue().asText()));
      assertEquals(
          expected, cipher.decryptProviderHeaders(token(vector)), vector.get("name").asText());
    }
  }

  @Test
  void providerHeaderProjectionTreatsMissingCiphertextAsEmpty() throws Exception {
    ModelSecretCipher cipher = currentOnly();
    assertEquals(Map.of(), cipher.decryptProviderHeaders(null));
    assertEquals(Map.of(), cipher.decryptProviderHeaders(new byte[0]));
  }

  @Test
  void maskSecretMatchesPython() throws Exception {
    for (JsonNode vector : vectors().get("mask")) {
      assertEquals(
          vector.get("masked").asText(),
          ModelSecretCipher.maskSecret(vector.get("secret").asText()),
          vector.get("secret").asText());
    }
  }
}
