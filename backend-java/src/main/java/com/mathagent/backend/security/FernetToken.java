/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/security/FernetToken.java）。 */
package com.mathagent.backend.security;

import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.Arrays;
import java.util.Base64;
import javax.crypto.Cipher;
import javax.crypto.Mac;
import javax.crypto.spec.IvParameterSpec;
import javax.crypto.spec.SecretKeySpec;

/**
 * Fernet 令牌的加解密，对照 Python {@code cryptography.fernet.Fernet}。
 *
 * <p>令牌布局（全部 base64url，含填充）：
 *
 * <pre>
 *   version(1，固定 0x80) ‖ timestamp(8，大端) ‖ iv(16) ‖ ciphertext ‖ hmac(32)
 * </pre>
 *
 * <p>HMAC-SHA256 覆盖 version 到 ciphertext 的全部字节；密钥是 32 字节，前 16 字节签名、 后 16 字节作 AES-128-CBC 密钥，明文按
 * PKCS7 填充。Python 侧 {@code decrypt} 不传 ttl，因此时间戳只占位、不参与校验。
 *
 * <p>与 Python 的两处有意差异，都写在方法上：base64 解码更宽容（见 {@link #decodeLenient}）， 而越界长度提前拒绝（见 {@link
 * #decrypt}）。两者都不改变真实数据的结果 —— 真实令牌总是 Python 自己用 {@code urlsafe_b64encode} 写出的规范填充串。
 */
public final class FernetToken {
  /** Fernet 版本字节，Python 侧 {@code data[0] != 0x80} 即判无效。 */
  private static final byte VERSION = (byte) 0x80;

  /** 密钥总长：前 16 字节签名、后 16 字节加密。 */
  private static final int KEY_BYTES = 32;

  private static final int SIGNING_BYTES = 16;
  private static final int IV_BYTES = 16;
  private static final int MAC_BYTES = 32;
  private static final int BLOCK_BYTES = 16;

  /** 版本字节 + 8 字节时间戳。 */
  private static final int HEADER_BYTES = 9;

  /** 最短合法令牌：头 + IV + 一个密文块 + HMAC。 */
  private static final int MIN_TOKEN_BYTES = HEADER_BYTES + IV_BYTES + BLOCK_BYTES + MAC_BYTES;

  private static final SecureRandom RANDOM = new SecureRandom();

  private FernetToken() {}

  /** 令牌无法解密：与 Python {@code InvalidToken} 同义，调用方据此判定「解不开」。 */
  public static final class InvalidToken extends Exception {
    /** 单例式构造，不携带密文细节，避免把敏感数据带进日志。 */
    public InvalidToken() {
      super("Fernet token is invalid");
    }
  }

  /** 配置的密钥不是合法的 Fernet 密钥：与 Python {@code ModelSecretConfigurationError} 同义。 */
  public static final class InvalidKey extends Exception {
    /** 消息与 Python 的提示一致。 */
    public InvalidKey() {
      super("Fernet key must be 32 url-safe base64-encoded bytes");
    }
  }

  /** 解析配置里的 base64url 密钥为 32 字节；空白与格式错误都算配置错误。 */
  public static byte[] parseKey(String configured) throws InvalidKey {
    // Python 先判 strip() 为空，再用**未 strip** 的原串解码；这里的宽容解码会忽略空白，
    // 因此两者对「只有空白」与「含空白」的输入结论一致。
    if (configured == null || configured.strip().isEmpty()) throw new InvalidKey();
    byte[] decoded = decodeLenient(configured.getBytes(StandardCharsets.UTF_8));
    if (decoded == null || decoded.length != KEY_BYTES) throw new InvalidKey();
    return decoded;
  }

  /** 用当前密钥解密令牌；任何格式或认证失败都收敛成 {@link InvalidToken}。 */
  public static byte[] decrypt(byte[] key, byte[] token) throws InvalidToken {
    if (key == null || key.length != KEY_BYTES) throw new InvalidToken();
    if (token == null) throw new InvalidToken();
    byte[] data = decodeLenient(token);
    // Python 依次判「非空且首字节为 0x80」与「长度 ≥ 9」，之后由 HMAC 兜底。这里把两者
    // 合并成最短长度判定：能通过 HMAC 的令牌必然不短于 MIN_TOKEN_BYTES，结论一致。
    if (data == null || data.length < MIN_TOKEN_BYTES || data[0] != VERSION)
      throw new InvalidToken();
    // 先验签再解密：与 Python 同序，绝不对未认证的密文做 CBC 解密。
    byte[] expected = hmac(key, data, 0, data.length - MAC_BYTES);
    if (!MessageDigest.isEqual(
        expected, Arrays.copyOfRange(data, data.length - MAC_BYTES, data.length)))
      throw new InvalidToken();
    byte[] iv = Arrays.copyOfRange(data, HEADER_BYTES, HEADER_BYTES + IV_BYTES);
    byte[] ciphertext = Arrays.copyOfRange(data, HEADER_BYTES + IV_BYTES, data.length - MAC_BYTES);
    try {
      Cipher cipher = Cipher.getInstance("AES/CBC/PKCS5Padding");
      cipher.init(
          Cipher.DECRYPT_MODE,
          new SecretKeySpec(encryptionKey(key), "AES"),
          new IvParameterSpec(iv));
      return cipher.doFinal(ciphertext);
    } catch (GeneralSecurityException error) {
      // 块长不整或填充非法：Python 侧分别是 ValueError 与 InvalidToken，实际都到不了这里
      // （HMAC 已先挡住），统一收敛成 InvalidToken 最安全。
      throw new InvalidToken();
    }
  }

  /** 用当前密钥加密明文：IV 随机、时间戳取当前秒，与 Python {@code encrypt} 同形。 */
  public static byte[] encrypt(byte[] key, byte[] plaintext) {
    byte[] iv = new byte[IV_BYTES];
    RANDOM.nextBytes(iv);
    return encryptAtTime(key, plaintext, System.currentTimeMillis() / 1000L, iv);
  }

  /** 指定时间戳与 IV 的加密，供黄金向量比对；Python 侧对应 {@code _encrypt_from_parts}。 */
  public static byte[] encryptAtTime(byte[] key, byte[] plaintext, long timestamp, byte[] iv) {
    if (key == null || key.length != KEY_BYTES) throw new IllegalArgumentException("key");
    if (iv == null || iv.length != IV_BYTES) throw new IllegalArgumentException("iv");
    byte[] ciphertext;
    try {
      Cipher cipher = Cipher.getInstance("AES/CBC/PKCS5Padding");
      cipher.init(
          Cipher.ENCRYPT_MODE,
          new SecretKeySpec(encryptionKey(key), "AES"),
          new IvParameterSpec(iv));
      ciphertext = cipher.doFinal(plaintext);
    } catch (GeneralSecurityException error) {
      throw new IllegalStateException("AES-CBC encryption failed", error);
    }
    byte[] body = new byte[HEADER_BYTES + IV_BYTES + ciphertext.length];
    body[0] = VERSION;
    for (int index = 0; index < 8; index++)
      body[1 + index] = (byte) (timestamp >>> (8 * (7 - index)));
    System.arraycopy(iv, 0, body, HEADER_BYTES, IV_BYTES);
    System.arraycopy(ciphertext, 0, body, HEADER_BYTES + IV_BYTES, ciphertext.length);
    byte[] mac = hmac(key, body, 0, body.length);
    byte[] token = Arrays.copyOf(body, body.length + MAC_BYTES);
    System.arraycopy(mac, 0, token, body.length, MAC_BYTES);
    // Python 用 urlsafe_b64encode，带填充；Java 的 URL 编码器默认同样带填充。
    return Base64.getUrlEncoder().encode(token);
  }

  /** 密钥的前 16 字节。 */
  private static byte[] signingKey(byte[] key) {
    return Arrays.copyOfRange(key, 0, SIGNING_BYTES);
  }

  /** 密钥的后 16 字节。 */
  private static byte[] encryptionKey(byte[] key) {
    return Arrays.copyOfRange(key, SIGNING_BYTES, KEY_BYTES);
  }

  /** HMAC-SHA256，取密钥前 16 字节。 */
  private static byte[] hmac(byte[] key, byte[] data, int offset, int length) {
    try {
      Mac mac = Mac.getInstance("HmacSHA256");
      mac.init(new SecretKeySpec(signingKey(key), "HmacSHA256"));
      mac.update(data, offset, length);
      return mac.doFinal();
    } catch (GeneralSecurityException error) {
      throw new IllegalStateException("HmacSHA256 unavailable", error);
    }
  }

  /**
   * 按 Python 的宽容规则解 base64url：丢弃字母表外字符，两种字母表都接受，填充统一重算。
   *
   * <p>Python 的 {@code urlsafe_b64decode} 走 {@code b64decode(validate=False)}，会忽略空白与
   * 标点。这里比它更宽容的一点是「填充可缺可多」，但因为 {@link #decrypt} 之后必然过 HMAC、 {@link #parseKey} 之后必然查 32
   * 字节长度，宽容只会把「本来也解不开的输入」 变成同样的失败，不会把坏数据当好的用。
   *
   * @return 解码结果；长度模 4 余 1（base64 不可能）或解码失败时返回 null
   */
  private static byte[] decodeLenient(byte[] input) {
    StringBuilder cleaned = new StringBuilder(input.length);
    for (byte raw : input) {
      char value = (char) (raw & 0xFF);
      if (value == '+') cleaned.append('-');
      else if (value == '/') cleaned.append('_');
      else if (value == '-' || value == '_' || isAlphanumeric(value)) cleaned.append(value);
      // 其余字符（空白、'='、标点、非 ASCII）一律丢弃：与 Python 的非严格解码同向。
    }
    int remainder = cleaned.length() % 4;
    if (remainder == 1) return null;
    cleaned.append("=".repeat((4 - remainder) % 4));
    try {
      return Base64.getUrlDecoder().decode(cleaned.toString());
    } catch (IllegalArgumentException error) {
      return null;
    }
  }

  /** base64 字母表内的字符。 */
  private static boolean isAlphanumeric(char value) {
    return (value >= 'A' && value <= 'Z')
        || (value >= 'a' && value <= 'z')
        || (value >= '0' && value <= '9');
  }
}
