/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/security/ModelSecretCipher.java）。
 */
package com.mathagent.backend.security;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

/**
 * 模型服务密钥的解密、轮换与展示掩码，对照 Python {@code app/services/secrets.py}。
 *
 * <p>密钥来自 {@code MODEL_SECRET_ENCRYPTION_KEY}（当前）与 {@code
 * MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS}（历史，JSON 字符串数组）。轮换语义照搬 Python：
 * 先用当前密钥解，解不开才依次试历史密钥；用历史密钥解出来的结果标 {@code needsRotation}，调用方据此提示重新保存。
 *
 * <p>失败语义也与 Python 对齐，两者不可混用：
 *
 * <ul>
 *   <li>{@link ConfigurationError}：密钥缺失或格式非法 —— 是部署问题，不是数据问题。
 *   <li>{@link DecryptionError}：所有配置的密钥都解不开这段密文。
 * </ul>
 *
 * <p>启动期校验与 Python 的 {@code Settings} 校验器一致：当前密钥为空**不算**启动错误（真正的
 * 报错推迟到首次解密），但非空却非法、或历史密钥里有非法项，都在构造时直接失败。
 */
@Component
public class ModelSecretCipher {
  private static final ObjectMapper JSON = new ObjectMapper();

  /** 当前密钥；未配置时为 null，首次使用时才报配置错误。 */
  private final byte[] currentKey;

  /** 历史密钥，按配置顺序；第一个解开的生效。 */
  private final List<byte[]> previousKeys;

  /** 读取并校验密钥配置；非法配置在此直接失败，与 Python 的启动期校验一致。 */
  public ModelSecretCipher(
      @Value("${MODEL_SECRET_ENCRYPTION_KEY:}") String current,
      @Value("${MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS:[]}") String previous) {
    this.currentKey = blank(current) ? null : parseOrFail(current);
    List<byte[]> keys = new ArrayList<>();
    for (String configured : parseKeyList(previous)) keys.add(parseOrFail(configured));
    this.previousKeys = Collections.unmodifiableList(keys);
  }

  /** 解密结果：明文字节与「是否需要用当前密钥重写」。 */
  public record DecryptedSecret(byte[] bytes, boolean needsRotation) {}

  /** 密钥配置缺失或非法：与 Python {@code ModelSecretConfigurationError} 同义。 */
  public static final class ConfigurationError extends RuntimeException {
    /** 消息与 Python 的提示一致。 */
    public ConfigurationError(String message) {
      super(message);
    }
  }

  /** 所有配置的密钥都解不开：与 Python {@code ModelSecretDecryptionError} 同义。 */
  public static final class DecryptionError extends RuntimeException {
    /** 消息与 Python 的提示一致。 */
    public DecryptionError() {
      super("Stored model secret cannot be decrypted with the configured keys");
    }
  }

  /** 依次用当前与历史密钥解密，并标记是否需要轮换。 */
  public DecryptedSecret decryptWithRotation(byte[] ciphertext) {
    byte[] current = currentKey();
    try {
      return new DecryptedSecret(FernetToken.decrypt(current, ciphertext), false);
    } catch (FernetToken.InvalidToken error) {
      // 当前密钥解不开才轮到历史密钥；与 Python 一致，历史密钥的格式错误在轮到它时才暴露。
    }
    for (byte[] previous : previousKeys) {
      try {
        return new DecryptedSecret(FernetToken.decrypt(previous, ciphertext), true);
      } catch (FernetToken.InvalidToken error) {
        continue;
      }
    }
    throw new DecryptionError();
  }

  /** 用当前密钥加密明文；未配置密钥时按配置错误抛出，与 Python 的 {@code encrypt_secret} 一致。 */
  public byte[] encrypt(String plaintext) {
    return FernetToken.encrypt(currentKey(), plaintext.getBytes(StandardCharsets.UTF_8));
  }

  /** 解密为字符串；明文不是合法 UTF-8 时抛 {@link CharacterCodingException}，与 Python 的 decode 一致。 */
  public String decryptToString(byte[] ciphertext) throws CharacterCodingException {
    return strictUtf8(decryptWithRotation(ciphertext).bytes());
  }

  /**
   * 解密提供方的自定义请求头，对照 Python {@code decrypt_provider_headers}。
   *
   * <p>这是**容错**入口：密钥配置错误、解不开、明文不是 UTF-8、不是 JSON、不是对象 —— 一律返回空表。 只有真正解密成功且形如「字符串到字符串」的对象才回填。返回表保持
   * JSON 文档顺序（写入时按 key 排序，因此读回也是有序的）。
   */
  public Map<String, String> decryptProviderHeaders(byte[] ciphertext) {
    if (ciphertext == null || ciphertext.length == 0) return Map.of();
    String plaintext;
    try {
      plaintext = decryptToString(ciphertext);
    } catch (ConfigurationError | DecryptionError | CharacterCodingException error) {
      return Map.of();
    }
    JsonNode value;
    try {
      value = JSON.readTree(plaintext);
    } catch (JsonProcessingException error) {
      return Map.of();
    }
    if (value == null || !value.isObject()) return Map.of();
    Map<String, String> headers = new LinkedHashMap<>();
    for (Iterator<String> names = value.fieldNames(); names.hasNext(); ) {
      String name = names.next();
      JsonNode item = value.get(name);
      if (item != null && item.isTextual()) headers.put(name, item.textValue());
    }
    return headers;
  }

  /** 只展示密钥末四位，对照 Python {@code mask_secret}；按码点切分，避免截断代理对。 */
  public static String maskSecret(String secret) {
    int count = secret.codePointCount(0, secret.length());
    int start = secret.offsetByCodePoints(0, Math.max(0, count - 4));
    return "****" + secret.substring(start);
  }

  /** 取当前密钥；未配置时按 Python 的提示报配置错误。 */
  private byte[] currentKey() {
    if (currentKey == null)
      throw new ConfigurationError(
          "MODEL_SECRET_ENCRYPTION_KEY is required for model secret operations");
    return currentKey;
  }

  /** 解析单个密钥；格式非法按配置错误抛出。 */
  private static byte[] parseOrFail(String configured) {
    try {
      return FernetToken.parseKey(configured);
    } catch (FernetToken.InvalidKey error) {
      throw new ConfigurationError("MODEL_SECRET_ENCRYPTION_KEY must be a valid Fernet key");
    }
  }

  /** 解析历史密钥的 JSON 数组；空白视为空表，格式非法按配置错误抛出。 */
  private static List<String> parseKeyList(String configured) {
    if (blank(configured)) return List.of();
    JsonNode value;
    try {
      value = JSON.readTree(configured);
    } catch (JsonProcessingException error) {
      throw new ConfigurationError(
          "MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS must be a JSON array of Fernet keys");
    }
    if (value == null || !value.isArray()) {
      throw new ConfigurationError(
          "MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS must be a JSON array of Fernet keys");
    }
    List<String> keys = new ArrayList<>();
    for (JsonNode item : value) {
      if (!item.isTextual()) {
        throw new ConfigurationError(
            "MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS must contain only valid Fernet keys");
      }
      keys.add(item.textValue());
    }
    return keys;
  }

  /** 严格 UTF-8 解码；与 Python 的 {@code bytes.decode()} 一致，不静默替换坏字节。 */
  private static String strictUtf8(byte[] bytes) throws CharacterCodingException {
    return StandardCharsets.UTF_8
        .newDecoder()
        .onMalformedInput(CodingErrorAction.REPORT)
        .onUnmappableCharacter(CodingErrorAction.REPORT)
        .decode(ByteBuffer.wrap(bytes))
        .toString();
  }

  /** 空或纯空白。 */
  private static boolean blank(String value) {
    return value == null || value.strip().isEmpty();
  }
}
