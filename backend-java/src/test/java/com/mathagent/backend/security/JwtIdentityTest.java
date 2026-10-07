/**
 * 模块职责：Java
 * 后端自动化测试（backend-java/src/test/java/com/mathagent/backend/security/JwtIdentityTest.java）。
 */
package com.mathagent.backend.security;

import static org.junit.jupiter.api.Assertions.*;

import com.nimbusds.jose.jwk.source.ImmutableSecret;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.Map;
import java.util.UUID;
import javax.crypto.spec.SecretKeySpec;
import org.junit.jupiter.api.Test;
import org.springframework.mock.env.MockEnvironment;
import org.springframework.security.oauth2.jose.jws.MacAlgorithm;
import org.springframework.security.oauth2.jwt.JwsHeader;
import org.springframework.security.oauth2.jwt.JwtClaimsSet;
import org.springframework.security.oauth2.jwt.JwtEncoderParameters;
import org.springframework.security.oauth2.jwt.NimbusJwtEncoder;

/** JWT 身份解析的校验矩阵：角色、声明、时间、算法与密钥强度，全部与 Python 签发行为对齐。 */
class JwtIdentityTest {
  // 测试临时签名样本；不是运行配置或示例生产密钥。
  private static final SecretKeySpec KEY =
      new SecretKeySpec(
          "test-only-key-with-more-than-32-bytes-123".getBytes(StandardCharsets.UTF_8),
          "HmacSHA256");
  private final JwtIdentity identity =
      new SecurityConfig()
          .jwtIdentity(
              new MockEnvironment()
                  .withProperty("JWT_SECRET", "test-only-key-with-more-than-32-bytes-123"));

  /** 用指定算法签发测试令牌；HS384 需要更长的密钥，因此单独构造。 */
  private String token(Map<String, Object> claims, Instant expiry, MacAlgorithm algorithm) {
    var builder = JwtClaimsSet.builder().issuedAt(Instant.now().minusSeconds(10));
    if (expiry != null) builder.expiresAt(expiry);
    claims.forEach(builder::claim);
    var signingKey =
        algorithm.equals(MacAlgorithm.HS384)
            ? new SecretKeySpec(
                "test-only-key-for-hs384-longer-than-forty-eight-bytes-123456789"
                    .getBytes(StandardCharsets.UTF_8),
                "HmacSHA384")
            : KEY;
    return new NimbusJwtEncoder(new ImmutableSecret<>(signingKey))
        .encode(JwtEncoderParameters.from(JwsHeader.with(algorithm).build(), builder.build()))
        .getTokenValue();
  }

  /** 默认以 HS256 签发测试令牌。 */
  private String token(Map<String, Object> claims, Instant expiry) {
    return token(claims, expiry, MacAlgorithm.HS256);
  }

  @Test
  void acceptsUserAdminAndMissingRoleDefaultsToUser() {
    String id = UUID.randomUUID().toString();
    for (String role : new String[] {"user", "admin"}) {
      assertEquals(
          role,
          identity
              .read(token(Map.of("user_id", id, "role", role), Instant.now().plusSeconds(300)))
              .role());
    }
    assertEquals(
        "user", identity.read(token(Map.of("user_id", id), Instant.now().plusSeconds(300))).role());
  }

  @Test
  void acceptsPythonIssuedTokenWithoutIssuedAt() {
    String id = UUID.randomUUID().toString();
    var claims =
        JwtClaimsSet.builder()
            .claim("user_id", id)
            .claim("role", "user")
            .expiresAt(Instant.now().plusSeconds(3600))
            .build();
    String signed =
        new NimbusJwtEncoder(new ImmutableSecret<>(KEY))
            .encode(JwtEncoderParameters.from(JwsHeader.with(MacAlgorithm.HS256).build(), claims))
            .getTokenValue();
    assertEquals(UUID.fromString(id), identity.read(signed).userId());
  }

  @Test
  void explicitNullRoleIsNotTreatedAsMissing() {
    var jwt =
        org.springframework.security.oauth2.jwt.Jwt.withTokenValue("verified")
            .header("alg", "HS256")
            .claim("user_id", UUID.randomUUID().toString())
            .claim("role", null)
            .expiresAt(Instant.now().plusSeconds(60))
            .build();
    assertThrows(InvalidTokenException.class, () -> new JwtIdentity(raw -> jwt).read("verified"));
  }

  @Test
  void rejectsExpiredMissingExpiryUnknownRoleBadUuidAndSubOnly() {
    String id = UUID.randomUUID().toString();
    assertEquals(
        "Token has expired",
        assertThrows(
                InvalidTokenException.class,
                () -> identity.read(token(Map.of("user_id", id), Instant.now().minusSeconds(5))))
            .getMessage());
    assertThrows(
        InvalidTokenException.class, () -> identity.read(token(Map.of("user_id", id), null)));
    assertThrows(
        InvalidTokenException.class,
        () ->
            identity.read(
                token(Map.of("user_id", id, "role", "root"), Instant.now().plusSeconds(60))));
    assertThrows(
        InvalidTokenException.class,
        () -> identity.read(token(Map.of("user_id", "bad"), Instant.now().plusSeconds(60))));
    assertThrows(
        InvalidTokenException.class,
        () -> identity.read(token(Map.of("user_id", "1-1-1-1-1"), Instant.now().plusSeconds(60))));
    assertThrows(
        InvalidTokenException.class,
        () -> identity.read(token(Map.of("sub", id), Instant.now().plusSeconds(60))));
    assertThrows(InvalidTokenException.class, () -> identity.read("broken.jwt.signature"));
  }

  @Test
  void rejectsFutureIssuedNotBeforeAndOtherAlgorithm() {
    String id = UUID.randomUUID().toString();
    assertThrows(
        InvalidTokenException.class,
        () ->
            identity.read(
                token(
                    Map.of("user_id", id, "nbf", Instant.now().plusSeconds(120).getEpochSecond()),
                    Instant.now().plusSeconds(300))));
    assertThrows(
        InvalidTokenException.class,
        () ->
            identity.read(
                token(
                    Map.of("user_id", id, "iat", Instant.now().plusSeconds(120).getEpochSecond()),
                    Instant.now().plusSeconds(300))));
    assertThrows(
        InvalidTokenException.class,
        () ->
            identity.read(
                token(Map.of("user_id", id), Instant.now().plusSeconds(300), MacAlgorithm.HS384)));
  }

  @Test
  void startupRejectsMissingOrWeakSecret() {
    var config = new SecurityConfig();
    assertThrows(IllegalStateException.class, () -> config.jwtIdentity(new MockEnvironment()));
    assertThrows(
        IllegalStateException.class,
        () -> config.jwtIdentity(new MockEnvironment().withProperty("JWT_SECRET", "short")));
    assertThrows(
        IllegalStateException.class,
        () -> config.jwtIdentity(new MockEnvironment().withProperty("JWT_SECRET", "a".repeat(32))));
  }

  @Test
  void startupRejectsSecretShorterThanThirtyTwoUtf8Bytes() {
    var config = new SecurityConfig();
    assertThrows(
        IllegalStateException.class,
        () -> config.jwtIdentity(new MockEnvironment().withProperty("JWT_SECRET", "甲乙丙丁戊己庚辛壬癸")));
    var accepted =
        config.jwtIdentity(new MockEnvironment().withProperty("JWT_SECRET", "甲乙丙丁戊己庚辛壬癸子"));
    assertNotNull(accepted);
  }
}
