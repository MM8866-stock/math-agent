/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/security/JwtIdentity.java）。 */
package com.mathagent.backend.security;

import java.time.Instant;
import java.util.UUID;
import org.springframework.security.oauth2.jwt.Jwt;
import org.springframework.security.oauth2.jwt.JwtDecoder;
import org.springframework.security.oauth2.jwt.JwtException;

/** 与 Python dependencies.py 对照：仅 user_id 身份，role 缺失才默认 user。 */
public final class JwtIdentity {
  private final JwtDecoder decoder;

  /** 绑定 JWT 解码器；解码器由 SecurityConfig 按 HS256 与 JWT_SECRET 构建。 */
  public JwtIdentity(JwtDecoder decoder) {
    this.decoder = decoder;
  }

  /** 令牌中的身份：用户 ID 与角色（仅允许 user / admin）。 */
  public record Identity(UUID userId, String role) {}

  /** 解析并校验令牌，返回其中的身份；任一校验失败都抛 {@link InvalidTokenException}。 */
  public Identity read(String token) {
    try {
      Jwt jwt = decoder.decode(token);
      Instant now = Instant.now();
      if (jwt.getExpiresAt() == null) throw new InvalidTokenException("Invalid token");
      if (!jwt.getExpiresAt().isAfter(now)) throw new InvalidTokenException("Token has expired");
      // nbf/iat 若存在且落在未来，与已过期同样视为非法。
      if (jwt.getNotBefore() != null && now.isBefore(jwt.getNotBefore()))
        throw new InvalidTokenException("Invalid token");
      if (jwt.getIssuedAt() != null && now.isBefore(jwt.getIssuedAt()))
        throw new InvalidTokenException("Invalid token");
      Object rawId = jwt.getClaims().get("user_id");
      if (!(rawId instanceof String id)) throw new InvalidTokenException("Token missing user_id");
      // user_id 必须是标准 8-4-4-4-12 形式（大小写不敏感）。
      if (!id.matches("(?i)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"))
        throw new InvalidTokenException("Invalid user_id in token");
      UUID userId;
      try {
        userId = UUID.fromString(id);
      } catch (IllegalArgumentException ex) {
        throw new InvalidTokenException("Invalid user_id in token");
      }
      // role 缺失时默认 user；显式 null 或未知取值都按非法处理。
      Object rawRole = jwt.getClaims().containsKey("role") ? jwt.getClaims().get("role") : "user";
      if (!(rawRole instanceof String role) || !(role.equals("user") || role.equals("admin"))) {
        throw new InvalidTokenException("Invalid role in token");
      }
      return new Identity(userId, role);
    } catch (JwtException | IllegalArgumentException ex) {
      // Only static, reviewed diagnostics; never expose decoder messages or token bytes.
      if (token.chars().filter(c -> c == '.').count() < 2)
        throw new InvalidTokenException("Invalid token: Not enough segments");
      try {
        var header = com.nimbusds.jwt.JWTParser.parse(token).getHeader();
        if (!header.getAlgorithm().getName().equals("HS256"))
          throw new InvalidTokenException("Invalid token: The specified alg value is not allowed");
      } catch (java.text.ParseException ignored) {
        // Other unreviewed decoder failures retain the safe generic response.
      }
      throw new InvalidTokenException("Invalid token");
    }
  }
}
